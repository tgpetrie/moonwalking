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


def _fetch_recorder(monkeypatch, symbols):
    """Record fetches of this test's symbols only: other tests' background
    threads can call the same patched function meanwhile."""
    fetched = []

    def fetch(product_id, granularity=60, count=70):
        symbol = product_id.split("-")[0]
        if symbol in symbols:
            fetched.append(symbol)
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
    symbols = {"AAA", "BBB", "ZZZ", "MMM", "QNT"}
    fetched = _fetch_recorder(monkeypatch, symbols)

    backend_app._gather_levels_for_symbols(symbols, {s: 1.0 for s in symbols})

    assert sorted(fetched) == ["QNT", "ZZZ"]  # never fetched, then oldest


def test_background_callers_can_refresh_every_coin(monkeypatch):
    monkeypatch.setattr(backend_app, "_LEVELS_CANDLE_CACHE", {})
    monkeypatch.setattr(backend_app, "_LEVELS_FETCH_PER_REQUEST", 2)
    symbols = {f"C{i}" for i in range(7)}
    fetched = _fetch_recorder(monkeypatch, symbols)

    backend_app._gather_levels_for_symbols(
        symbols, {s: 1.0 for s in symbols}, fetch_cap=len(symbols)
    )

    assert sorted(fetched) == sorted(symbols)


def test_a_slow_brief_never_pauses_the_watch(monkeypatch):
    import threading

    release = threading.Event()
    briefs, ticks = [], []
    stop = threading.Event()

    def cycle(now=None):
        briefs.append(1)
        if len(briefs) > 1:  # later briefs are slow
            release.wait(5)

    def tick(now=None):
        ticks.append(1)
        if len(ticks) >= 5:
            stop.set()

    class Loop:
        def is_set(self):
            return stop.is_set()

        def wait(self, seconds):
            return stop.is_set()

    monkeypatch.setattr(backend_app, "_holdings_brief_cycle", cycle)
    monkeypatch.setattr(backend_app, "_holdings_watch_tick", tick)
    monkeypatch.setattr(holdings_brief, "next_run_ts", lambda now, interval: 0)
    monkeypatch.setattr(backend_app, "_holdings_levels_recent", lambda: False)
    monkeypatch.setenv("MW_HOLDINGS_WATCH_ENABLED", "1")
    try:
        backend_app._holdings_brief_loop(Loop())
    finally:
        release.set()

    assert len(ticks) == 5  # the watch kept ticking while the brief ran
    assert len(briefs) == 2  # the startup brief, then one in flight at a time


def test_level_refresh_is_paced(monkeypatch):
    monkeypatch.setattr(backend_app, "_LEVELS_CANDLE_CACHE", {})
    monkeypatch.setattr(backend_app, "_LEVELS_NEXT_FETCH", [0.0])
    monkeypatch.setenv("MW_LEVELS_FETCH_RPS", "10")
    starts = []

    def fetch(product_id, granularity=60, count=70):
        if product_id.split("-")[0] in symbols:
            starts.append(backend_app.time.monotonic())
        return None

    monkeypatch.setattr(backend_app, "_fetch_coinbase_candles", fetch)
    symbols = {f"C{i}" for i in range(8)}

    backend_app._gather_levels_for_symbols(
        symbols, {s: 1.0 for s in symbols}, fetch_cap=len(symbols)
    )

    starts.sort()
    assert len(starts) == 8
    # 7 gaps at 10 a second; Windows timers are ~15 ms coarse.
    assert starts[-1] - starts[0] >= 0.6


def test_coins_without_a_price_are_never_fetched(monkeypatch):
    monkeypatch.setattr(backend_app, "_LEVELS_CANDLE_CACHE", {})
    fetched = _fetch_recorder(monkeypatch, {"SOL", "EOS"})
    # Delisted coins reach the brief with no price, so they never enter the map.
    backend_app._portfolio_risk_payload(
        [
            {"symbol": "SOL", "quantity": 1.0, "price_usd": 100.0},
            {"symbol": "EOS", "quantity": 1.0, "price_usd": None},
        ],
        source="portfolio",
        quote_as_of=backend_app.time.time(),
        include_chart=False,
        fetch_all=True,
    )
    assert fetched == ["SOL"]


def test_failed_coins_queue_behind_coins_with_data(monkeypatch):
    now = backend_app.time.time()
    monkeypatch.setattr(
        backend_app,
        "_LEVELS_CANDLE_CACHE",
        {"OLD-USD": {"candles": [[0, 1, 1, 1, 1, 1]], "ts": now - 3_600}},
    )
    monkeypatch.setattr(backend_app, "_LEVELS_FETCH_FAILED_TS", {})
    symbols = {"DEAD", "OLD", "NEW"}
    fetched = _fetch_recorder(monkeypatch, symbols)
    prices = {s: 1.0 for s in symbols}

    backend_app._gather_levels_for_symbols({"DEAD"}, prices, fetch_cap=1)
    assert fetched == ["DEAD"]  # never tried: first in line
    fetched.clear()

    backend_app._gather_levels_for_symbols(symbols, prices, fetch_cap=2)
    assert sorted(fetched) == ["NEW", "OLD"]  # the failed coin waits its turn


def _hourly_candles(newest_start, count=50, price=1.0):
    """Coinbase order, newest first: [time, low, high, open, close, volume]."""
    return [
        [newest_start - i * 3600, price * 0.98, price * 1.02, price, price, 10.0]
        for i in range(count)
    ]


def test_unpriced_holdings_get_no_levels_from_cached_candles(monkeypatch):
    # The portfolio intel passes every held coin, priced or not. A delisted
    # coin's last close must never stand in for its missing price.
    now = backend_app.time.time()
    candles = _hourly_candles(now - 7200)
    monkeypatch.setattr(
        backend_app,
        "_LEVELS_CANDLE_CACHE",
        {
            "SOL-USD": {"candles": candles, "ts": now},
            "OMNI-USD": {"candles": candles, "ts": now},
            "EOS-USD": {"candles": candles, "ts": now},
        },
    )
    fetched = _fetch_recorder(monkeypatch, {"SOL", "OMNI", "EOS"})

    levels = backend_app._gather_levels_for_symbols(
        {"SOL", "OMNI", "EOS"}, {"SOL": 1.0, "OMNI": None, "EOS": 0}
    )

    assert set(levels) == {"SOL"}
    assert fetched == []


def test_months_old_candles_give_no_levels(monkeypatch):
    # Coinbase keeps serving a delisted product's last candles.
    now = backend_app.time.time()
    monkeypatch.setattr(
        backend_app,
        "_LEVELS_CANDLE_CACHE",
        {
            "OLD-USD": {"candles": _hourly_candles(now - 120 * 86400), "ts": now},
            "NEW-USD": {"candles": _hourly_candles(now - 7200), "ts": now},
        },
    )
    _fetch_recorder(monkeypatch, {"OLD", "NEW"})

    levels = backend_app._gather_levels_for_symbols(
        {"OLD", "NEW"}, {"OLD": 1.0, "NEW": 1.0}
    )

    assert set(levels) == {"NEW"}
