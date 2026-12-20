"""Held coins get live prices and refreshed levels, whatever their name."""

from pathlib import Path
import sys
from unittest.mock import Mock

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import app as backend_app  # noqa: E402
import holdings_brief  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_held_cache(monkeypatch):
    monkeypatch.setattr(backend_app, "_HELD_PRICE_CACHE", {"ts": 0.0, "ids": []})


def _store_with(tmp_path, symbols):
    store = holdings_brief.HoldingsBriefStore(tmp_path / "brief.sqlite")
    entries = [{"symbol": s, "price": 1.0, "available": False} for s in symbols]
    store.record(entries, [], now=1.0, meta={})
    return store


def test_held_ids_come_from_the_latest_brief(tmp_path, monkeypatch):
    store = _store_with(tmp_path, ["SOL", "AMP", "bad symbol"])
    monkeypatch.setattr(holdings_brief, "get_store", lambda: store)
    assert backend_app._held_price_product_ids(now=100.0) == ["AMP-USD", "SOL-USD"]


def test_held_ids_are_cached_for_a_minute(tmp_path, monkeypatch):
    store = _store_with(tmp_path, ["SOL"])
    monkeypatch.setattr(holdings_brief, "get_store", lambda: store)
    assert backend_app._held_price_product_ids(now=100.0) == ["SOL-USD"]
    store.record([{"symbol": "ETH"}], [], now=2.0, meta={})
    assert backend_app._held_price_product_ids(now=130.0) == ["SOL-USD"]
    assert backend_app._held_price_product_ids(now=161.0) == ["ETH-USD"]


def test_held_ids_never_create_a_brief_database(tmp_path, monkeypatch):
    store = holdings_brief.HoldingsBriefStore(tmp_path / "missing.sqlite")
    monkeypatch.setattr(holdings_brief, "get_store", lambda: store)
    assert backend_app._held_price_product_ids(now=100.0) == []
    assert not store.db_path.exists()


def test_held_ids_can_be_switched_off(tmp_path, monkeypatch):
    store = _store_with(tmp_path, ["SOL"])
    monkeypatch.setattr(holdings_brief, "get_store", lambda: store)
    monkeypatch.setenv("MW_PRICE_HELD_COINS", "0")
    assert backend_app._held_price_product_ids(now=100.0) == []


def test_held_ids_keep_the_last_list_when_the_brief_is_unreadable(monkeypatch):
    monkeypatch.setattr(
        backend_app, "_HELD_PRICE_CACHE", {"ts": 0.0, "ids": ["SOL-USD"]}
    )
    monkeypatch.setattr(holdings_brief, "get_store", Mock(side_effect=OSError))
    assert backend_app._held_price_product_ids(now=100.0) == ["SOL-USD"]


def _fetch_recorder(monkeypatch):
    fetched = []

    def fetch(product_id, granularity=60, count=70):
        fetched.append(product_id.split("-")[0])
        return None  # no candles: nothing is cached or computed

    monkeypatch.setattr(backend_app, "_fetch_coinbase_candles", fetch)
    return fetched


def test_level_refresh_takes_the_stalest_coins_first(monkeypatch):
    now = backend_app.time.time()
    old = now - 10 * backend_app._LEVELS_CANDLE_TTL_S
    cache = {
        "AAA-USD": {"candles": [], "ts": old + 30},
        "BBB-USD": {"candles": [], "ts": old + 20},
        "ZZZ-USD": {"candles": [], "ts": old},
        "MMM-USD": {"candles": [], "ts": now},  # fresh: not refetched
    }
    monkeypatch.setattr(backend_app, "_LEVELS_CANDLE_CACHE", cache)
    monkeypatch.setattr(backend_app, "_LEVELS_FETCH_PER_REQUEST", 2)
    fetched = _fetch_recorder(monkeypatch)
    symbols = {"AAA", "BBB", "ZZZ", "MMM", "QNT"}

    backend_app._gather_levels_for_symbols(symbols, {s: 1.0 for s in symbols})

    assert sorted(fetched) == ["QNT", "ZZZ"]  # never fetched, then oldest


def test_background_callers_can_refresh_every_coin(monkeypatch):
    monkeypatch.setattr(backend_app, "_LEVELS_CANDLE_CACHE", {})
    monkeypatch.setattr(backend_app, "_LEVELS_FETCH_PER_REQUEST", 2)
    fetched = _fetch_recorder(monkeypatch)
    symbols = {f"C{i}" for i in range(7)}

    backend_app._gather_levels_for_symbols(
        symbols, {s: 1.0 for s in symbols}, fetch_cap=len(symbols)
    )

    assert sorted(fetched) == sorted(symbols)
