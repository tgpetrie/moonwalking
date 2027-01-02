"""The server's settings change only for the portfolio owner, and every other
address that changes something asks who is signed in."""

import json
import os
import re
import socket
import sys
import threading
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import app as backend_app
import portfolio_mode
import watchlist

# One valid change for each address that changes the server's settings.
CHANGES = {
    "/api/config": {"CACHE_TTL": 77, "ALERT_IMPULSE_1M_PCT": 9.5},
    "/api/thresholds": {"narrowing_vol_sd_max": 0.9},
}

# Nobody is signed in yet while signing up or in, and anyone may ask a question.
FOR_EVERYONE = ("/api/auth/", "/api/ask-codex")


def _person(name):
    now = watchlist._utc_now_iso()
    conn = watchlist._db_connect()
    try:
        user_id = conn.execute(
            """INSERT INTO users (email, password_hash, display_name, username,
               plan, created_at, updated_at)
               VALUES (?, 'x', ?, ?, 'Free Account', ?, ?)""",
            (f"{name}@example.test", name, name, now, now),
        ).lastrowid
        conn.commit()
        return user_id
    finally:
        conn.close()


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A server with an owner, somebody else, two made-up coins and its own
    settings. No request may go over the network: one worker serves the site."""
    monkeypatch.setattr(watchlist, "_WATCHLIST_DB_PATH", tmp_path / "wl.sqlite")
    watchlist._ensure_watchlist_schema()
    monkeypatch.setenv("COINBASE_PORTFOLIO_OWNER_EMAIL", "owner@example.test")
    accounts = {name: _person(name) for name in ("owner", "somebody")}

    levels = tmp_path / "thresholds.json"
    monkeypatch.setattr(backend_app, "_THRESHOLDS_FILE", str(levels))
    for name in ("CONFIG", "THRESHOLDS", "cache"):
        monkeypatch.setattr(backend_app, name, dict(getattr(backend_app, name)))
    for name in ("ALERT_IMPULSE_1M_THRESH", "ALERT_IMPULSE_3M_THRESH"):
        monkeypatch.setattr(backend_app, name, getattr(backend_app, name))

    followed = backend_app.watchlist_db  # the set the background loops read
    others = set(followed)
    followed.clear()
    followed.update({"AAA", "BBB"})

    asked = []
    connect = socket.socket.connect

    def record(sock, address):
        if threading.current_thread() is not threading.main_thread():
            return connect(sock, address)  # a loop another test left running
        asked.append(address)
        raise OSError("no network in this test")

    monkeypatch.setattr(socket.socket, "connect", record)

    def browser(who=None):
        client = backend_app.app.test_client()
        if who:
            with client.session_transaction() as session:
                session[watchlist._SESSION_USER_KEY] = accounts[who]
        return client

    def state():
        return json.dumps(
            [
                backend_app.CONFIG,
                backend_app.THRESHOLDS,
                levels.read_text() if levels.exists() else None,
                backend_app.cache["ttl"],
                backend_app.ALERT_IMPULSE_1M_THRESH,
                backend_app.ALERT_IMPULSE_3M_THRESH,
                sorted(followed),
            ]
        )

    yield SimpleNamespace(browser=browser, state=state, levels=levels)
    followed.clear()
    followed.update(others)
    assert asked == []


def _names_a_coin(response):
    return "AAA" in response.text or "BBB" in response.text


@pytest.mark.parametrize("address", CHANGES)
@pytest.mark.parametrize(("who", "status"), [(None, 401), ("somebody", 403)])
def test_only_the_owner_changes_a_setting(server, address, who, status):
    before = server.state()
    response = server.browser(who).post(address, json=CHANGES[address])

    assert response.status_code == status
    assert set(response.json) == {"error"}
    assert not _names_a_coin(response)
    assert server.state() == before


def test_the_owner_changes_a_setting(server):
    owner = server.browser("owner")

    response = owner.post("/api/config", json=CHANGES["/api/config"])
    assert response.status_code == 200
    assert response.json["applied"] == CHANGES["/api/config"]
    assert backend_app.CONFIG["CACHE_TTL"] == backend_app.cache["ttl"] == 77
    assert backend_app.ALERT_IMPULSE_1M_THRESH == 9.5

    response = owner.post("/api/thresholds", json=CHANGES["/api/thresholds"])
    assert response.status_code == 200
    assert backend_app.THRESHOLDS["narrowing_vol_sd_max"] == 0.9
    assert json.loads(server.levels.read_text()) == backend_app.THRESHOLDS


@pytest.mark.parametrize("address", CHANGES)
def test_without_an_owner_nobody_changes_a_setting(server, monkeypatch, address):
    monkeypatch.delenv("COINBASE_PORTFOLIO_OWNER_EMAIL")
    before = server.state()

    response = server.browser("owner").post(address, json=CHANGES[address])
    assert response.status_code == 403
    assert server.state() == before


@pytest.mark.parametrize("address", CHANGES)
def test_the_servers_own_computer_is_asked_too(server, monkeypatch, address):
    """Some desk pages let it in without a sign-in. The settings do not."""
    monkeypatch.setattr(backend_app, "_local_desk_access", lambda: True)
    before = server.state()

    assert server.browser().post(address, json=CHANGES[address]).status_code == 401
    assert server.state() == before


def test_reading_the_settings_needs_no_sign_in(server):
    """scripts/verify_alerts.sh reads the two impulse levels."""
    settings = server.browser().get("/api/config")
    for name in ("ALERT_IMPULSE_1M_PCT", "ALERT_IMPULSE_3M_PCT"):
        assert settings.json[name] == backend_app.CONFIG[name]
    assert not _names_a_coin(settings)

    levels = server.browser().get("/api/thresholds")
    assert levels.json == {"thresholds": backend_app.THRESHOLDS}


@pytest.mark.parametrize("who", [None, "owner"])
@pytest.mark.parametrize("address", [*CHANGES, "/api/config_legacy"])
def test_reading_never_changes_a_setting(server, address, who):
    """Not even when the request carries a change."""
    change = {**CHANGES["/api/config"], **CHANGES["/api/thresholds"]}
    before = server.state()

    for method in ("GET", "HEAD"):
        response = server.browser(who).open(address, method=method, json=change)
        assert response.status_code == 200
    assert server.state() == before


def test_every_address_that_changes_something_asks_for_a_sign_in(server):
    before = server.state()
    answers = {}
    for rule in backend_app.app.url_map.iter_rules():
        if rule.rule.startswith(FOR_EVERYONE):
            continue
        address = re.sub(r"<[^>]+>", "1", rule.rule)
        for method in rule.methods - {"GET", "HEAD", "OPTIONS"}:
            response = server.browser().open(address, method=method, json={})
            answers[method, rule.rule] = response.status_code
            assert not _names_a_coin(response), rule.rule

    assert {asked: status for asked, status in answers.items() if status != 401} == {}
    assert {("POST", address) for address in CHANGES} <= answers.keys()
    assert server.state() == before


def test_addresses_nothing_uses_are_gone():
    """People's own lists are under /api/watchlists."""
    unused = re.compile(r"/api/watchlist(/|$)|/api/clear-cache|/__dev/")
    rules = [rule.rule for rule in backend_app.app.url_map.iter_rules()]

    assert [rule for rule in rules if unused.match(rule)] == []


def test_background_messages_follow_every_saved_list(server, monkeypatch):
    """They are about the owner's holdings and the coins people saved."""
    monkeypatch.setattr(portfolio_mode, "owner_held_symbols", lambda **_: {"CCC"})
    somebody = server.browser("somebody")

    def coins():
        return backend_app._notification_priority_symbols(fetch=False)

    assert coins() == {"AAA", "BBB", "CCC"}

    saved = somebody.post("/api/watchlists", json={"name": "Coins"}).json["watchlist"]
    items = f"/api/watchlists/{saved['id']}/items"
    saved = somebody.post(items, json={"itemKey": "NEWCOIN"}).json["watchlist"]
    assert coins() == {"AAA", "BBB", "CCC", "NEWCOIN"}

    assert somebody.delete(f"{items}/{saved['items'][0]['id']}").status_code == 200
    assert coins() == {"AAA", "BBB", "CCC"}
