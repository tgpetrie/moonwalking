import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as backend_app


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(backend_app, "_mw_ensure_background_started", lambda: None)
    return backend_app.app.test_client()


def _intel(symbol):
    return {"symbol": symbol, "status": "live", "events": {"items": []}}


def test_a_burst_cannot_hold_more_than_the_allowed_number_at_once(api, monkeypatch):
    monkeypatch.setattr(backend_app, "_COIN_INTEL_SLOTS", threading.BoundedSemaphore(1))
    started, finish, asked = threading.Event(), threading.Event(), []

    def slow(symbol):
        asked.append(symbol)
        started.set()
        finish.wait(10)
        return _intel(symbol)

    monkeypatch.setattr(backend_app, "fetch_coin_intel", slow)
    answers = {}
    first = threading.Thread(
        target=lambda: answers.update(
            first=backend_app.app.test_client().get("/api/coin-intel?symbol=aaa")
        )
    )
    first.start()
    assert started.wait(10)

    # While one is waiting on outside services, the next is answered at once.
    busy = api.get("/api/coin-intel?symbol=bbb")
    assert busy.status_code == 200
    assert busy.get_json()["status"] == "offline"
    assert busy.get_json()["events"]["error"] == "busy"
    assert asked == ["AAA"]

    finish.set()
    first.join(10)
    assert answers["first"].get_json()["status"] == "live"


def test_the_place_is_given_back_even_when_the_lookup_fails(api, monkeypatch):
    monkeypatch.setattr(backend_app, "_COIN_INTEL_SLOTS", threading.BoundedSemaphore(1))

    def broken(symbol):
        raise OSError("no answer")

    monkeypatch.setattr(backend_app, "fetch_coin_intel", broken)
    assert (
        api.get("/api/coin-intel?symbol=aaa").get_json()["events"]["error"]
        == "unavailable"
    )

    monkeypatch.setattr(backend_app, "fetch_coin_intel", _intel)
    assert api.get("/api/coin-intel?symbol=aaa").get_json()["status"] == "live"


def test_no_symbol_asks_nothing(api, monkeypatch):
    monkeypatch.setattr(backend_app, "fetch_coin_intel", pytest.fail)
    payload = api.get("/api/coin-intel").get_json()
    assert payload["symbol"] == "" and payload["social"]["error"] == "symbol_missing"
