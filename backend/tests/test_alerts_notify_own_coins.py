"""The notify list in GET /api/alerts uses the signed-in person's own coins."""

import ast
import inspect
import os
import sqlite3
import sys
import textwrap
import time
from collections import deque
from types import SimpleNamespace

import pytest
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import alert_rules
import app as backend_app
import portfolio_mode
import watchlist

# Made-up coins. A LOUD signal is strong enough to notify everybody. The others
# only reach the notify list of someone who follows that coin.
LOUD = {"ALOUD", "BLOUD", "SLOUD", "NLOUD"}
QUIET = {"AHELD", "AWATCH", "BHELD", "BWATCH", "SHELD", "SWATCH", "NQUIET", "NUSD"}


def _alert(symbol):
    kind, severity = (
        ("moonshot", "critical") if symbol in LOUD else ("breakout", "high")
    )
    return {
        "id": f"{kind}-{symbol}",
        "symbol": f"{symbol}-USD",
        "type": kind,
        "type_key": kind,
        "severity": severity,
        "direction": "up",
        "event_ts_ms": int(time.time() * 1000) - 5_000,
        "evidence": {"pct_1m": 1.2},
    }


def _person(name, *, holds=(), watches=(), linked=False):
    now = watchlist._utc_now_iso()
    made_up = "made-up" if linked else None
    conn = watchlist._db_connect()
    try:
        user_id = conn.execute(
            """INSERT INTO users (email, password_hash, display_name, username, plan,
               created_at, updated_at, coinbase_oauth_access_token,
               coinbase_oauth_refresh_token, coinbase_oauth_expires_at)
               VALUES (?, 'x', ?, ?, 'Free Account', ?, ?, ?, ?, ?)""",
            (f"{name}@example.test", name, name, now, now, made_up, made_up)
            + ("2020-01-01T00:00:00Z" if linked else None,),
        ).lastrowid
        conn.execute(
            """INSERT INTO watchlists (id, user_id, name, created_at, updated_at)
               VALUES (?, ?, 'List', ?, ?)""",
            (f"list-{name}", user_id, now, now),
        )
        for symbol in watches:
            conn.execute(
                """INSERT INTO watchlist_items
                   (id, watchlist_id, item_key, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (f"item-{name}-{symbol}", f"list-{name}", symbol, now, now),
            )
        conn.commit()
    finally:
        conn.close()
    for symbol in holds:
        assert watchlist.set_manual_cost_basis(user_id, symbol, 1.0)
    return user_id


class _NoNetwork:
    """A Coinbase client nothing may call."""

    def __getattr__(self, name):
        raise AssertionError(f"Coinbase was asked for {name}")


@pytest.fixture
def people(tmp_path, monkeypatch):
    """Two people and the server owner, each following different coins."""
    monkeypatch.setattr(watchlist, "_WATCHLIST_DB_PATH", tmp_path / "wl.sqlite")
    monkeypatch.setattr(alert_rules, "_schema_ready", False)
    watchlist._ensure_watchlist_schema()

    # The server's own Coinbase account, as the background refresher leaves it.
    service = portfolio_mode.PortfolioService(_NoNetwork())
    service._cache = {"holdings": [{"symbol": "SHELD"}, {"symbol": "SLOUD"}]}
    monkeypatch.setattr(portfolio_mode, "_SERVICE", service)
    monkeypatch.setenv("COINBASE_PORTFOLIO_OWNER_EMAIL", "owner@example.test")
    # The global watchlist set, which the background pass also uses.
    everyone = {"AWATCH", "BWATCH", "SWATCH"}
    monkeypatch.setattr(watchlist, "watchlist_db", everyone)
    monkeypatch.setattr(backend_app, "watchlist_db", everyone)

    alerts = deque(_alert(symbol) for symbol in sorted(LOUD | QUIET))
    monkeypatch.setattr(backend_app, "alerts_log_main", alerts)
    monkeypatch.setitem(backend_app._MW_COMPONENT_SNAPSHOTS, "alerts", None)
    monkeypatch.setattr(backend_app, "_MW_LAST_GOOD_ALERTS", [])
    monkeypatch.setattr(backend_app, "_MW_LAST_GOOD_ALERTS_TS", None)

    return SimpleNamespace(
        a=_person("a", holds=["AHELD", "ALOUD"], watches=["AWATCH"]),
        b=_person("b", holds=["BHELD", "BLOUD"], watches=["BWATCH"]),
        owner=_person("owner", watches=["SWATCH"]),
    )


def _browser(user_id=None):
    client = backend_app.app.test_client()
    if user_id:
        with client.session_transaction() as session:
            session[watchlist._SESSION_USER_KEY] = user_id
    return client


def _ask(user_id=None):
    response = _browser(user_id).get("/api/alerts")
    assert response.status_code == 200
    return response


def _base(entry):
    return entry["symbol"].split("-")[0]


def _notified(response):
    return {_base(entry) for entry in response.json["notify"]}


def _marked(value):
    """Coins marked as the person's own, anywhere in the answer."""
    if isinstance(value, list):
        return set().union(*(_marked(item) for item in value))
    if not isinstance(value, dict):
        return set()
    found = set().union(*(_marked(item) for item in value.values()))
    if (
        value.get("priority") == "holding"
        or value.get("notify_reason") == "holding_priority"
    ):
        found.add(_base(value))
    return found


def test_nobody_signed_in_gets_the_plain_list(people):
    response = _ask()

    assert _notified(response) == LOUD
    assert _marked(response.json) == set()
    assert "holding_priority" not in response.text


def test_a_signed_in_person_gets_only_their_own_coins(people):
    for user_id, own in (
        (people.a, {"AHELD", "ALOUD", "AWATCH"}),
        (people.b, {"BHELD", "BLOUD", "BWATCH"}),
        (people.owner, {"SHELD", "SLOUD", "SWATCH"}),
    ):
        response = _ask(user_id)
        assert _marked(response.json) == own
        assert _notified(response) == LOUD | own

    # Somebody else's answer is not left over for the next visitor.
    assert _marked(_ask().json) == set()


@pytest.mark.parametrize(
    ("saved_as", "coin"),
    [("NQUIET-USD", "NQUIET"), ("NQUIET", "NQUIET"), ("NUSD", "NUSD")],
)
def test_a_saved_coin_counts_however_it_was_saved(people, saved_as, coin):
    """Starring a coin saves it as AAA-USD, typing it in saves plain AAA."""
    user_id = _person("saver")
    saved = _browser(user_id).post(
        "/api/watchlists/list-saver/items", json={"itemKey": saved_as}
    )
    assert saved.status_code == 201

    assert _marked(_ask(user_id).json) == {coin}


def test_a_sign_in_that_cannot_be_read_counts_as_nobody(people, monkeypatch):
    def locked():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(watchlist, "_db_connect", locked)
    response = _ask(people.a)

    assert _notified(response) == LOUD
    assert _marked(response.json) == set()


def test_a_sign_in_for_a_missing_account_counts_as_nobody(people):
    response = _ask(people.owner + 1)

    assert _notified(response) == LOUD
    assert _marked(response.json) == set()


def test_a_signed_in_answer_is_private(people):
    assert _ask(people.a).headers["Cache-Control"] == "private, no-store"
    assert _ask(people.owner).headers["Cache-Control"] == "private, no-store"


def test_an_answer_never_waits_on_the_network(people, monkeypatch):
    """Not even for a linked Coinbase account whose sign-in has run out."""
    for name in ("ID", "SECRET"):
        monkeypatch.setenv(f"COINBASE_OAUTH_CLIENT_{name}", "made-up")
    linked = _person("linked", holds=["NQUIET"], linked=True)
    asked = []

    def record(_session, method, url, **_kwargs):
        asked.append((method, url))
        raise requests.ConnectionError("no network in this test")

    monkeypatch.setattr(requests.Session, "request", record)

    assert _marked(_ask(linked).json) == {"NQUIET"}
    assert asked == []


def test_background_delivery_still_uses_the_server_owners_coins(people):
    source = inspect.getsource(backend_app._compute_snapshots_from_cache)
    lookups = [
        ast.unparse(node)
        for node in ast.walk(ast.parse(textwrap.dedent(source)))
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", None) == "_notification_priority_symbols"
    ]

    # It sends messages and has no session, so it asks for no one in particular.
    assert lookups == ["_notification_priority_symbols(fetch=False)"]
    assert backend_app._notification_priority_symbols(fetch=False) == {
        "SHELD",
        "SLOUD",
        "AWATCH",
        "BWATCH",
        "SWATCH",
    }
