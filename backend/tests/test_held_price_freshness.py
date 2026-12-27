"""Held coins keep a live price of their own when the shared price round is late."""

from datetime import datetime, timezone
from pathlib import Path
import sys
import threading
import time
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as backend_app  # noqa: E402
import holding_feed  # noqa: E402
import holdings_brief  # noqa: E402
import holdings_watch  # noqa: E402
import portfolio_mode  # noqa: E402
import telegram_delivery  # noqa: E402
import watchlist  # noqa: E402

# Made-up positions. AURORA is the coin from the report: already under its stop.
LIQUID = {
    "AURORA": 0.025757,
    "QNT": 117.87,
    "SOL": 142.5,
    "ZEC": 610.0,
    **{f"COIN{i}": 10.0 + i for i in range(11)},
}
DUST = "OLDDUST"


def _row(pair, price, **extra):
    return {
        "product_id": pair,
        "quote_currency_id": pair.rsplit("-", 1)[-1],
        "status": "online",
        "is_disabled": False,
        "trading_disabled": False,
        "price": str(price),
        **extra,
    }


class _Coinbase:
    """Answers the short request as Coinbase does: rows for real pairs only."""

    def __init__(self, rows, status=200):
        self.rows, self.status, self.asked = rows, status, []

    def get(self, url, params=None, timeout=None):
        assert url == backend_app.COINBASE_MARKET_PRODUCTS_URL
        self.asked.append(list(params["product_ids"]))
        rows = [r for r in self.rows if r["product_id"] in params["product_ids"]]
        return Mock(status_code=self.status, json=Mock(return_value={"products": rows}))

    def symbols(self):
        """The coins named in each request, whichever pairs were asked for."""
        return [sorted({p.rsplit("-", 1)[0] for p in ids}) for ids in self.asked]


@pytest.fixture
def desk(monkeypatch, tmp_path):
    """An owner with 15 liquid coins and one that no longer trades."""
    monkeypatch.setattr(backend_app, "_mw_ensure_background_started", lambda: None)
    monkeypatch.setattr(backend_app, "_HELD_PRICE_CACHE", {"ts": 0.0, "ids": []})
    store = holdings_brief.HoldingsBriefStore(tmp_path / "brief.sqlite")
    monkeypatch.setattr(holdings_brief, "get_store", lambda: store)
    monkeypatch.setattr(watchlist, "get_authenticated_user", lambda: {"id": 7})
    monkeypatch.setattr(portfolio_mode, "_is_portfolio_owner", lambda user_id: True)
    entries = [
        {
            "symbol": symbol,
            "available": True,
            "quantity": 100.0,
            "price": price * 1.05,
            "stop_trigger": 0.026309 if symbol == "AURORA" else price * 0.9,
        }
        for symbol, price in LIQUID.items()
    ]
    entries.append({"symbol": DUST, "available": False, "quantity": 3.0, "price": None})
    store.record(entries, [], now=time.time() - 60)

    desk = Mock(store=store)
    desk.coinbase = _Coinbase([_row(f"{s}-USD", p) for s, p in LIQUID.items()])
    monkeypatch.setattr(backend_app, "_coinbase_http", lambda: desk.coinbase)

    def shared_round(age, prices):
        monkeypatch.setattr(
            backend_app,
            "last_current_prices",
            {"timestamp": time.time() - age, "data": dict(prices)},
        )

    def page():
        body = backend_app.app.test_client().get("/api/holdings-brief").get_json()
        rows = {e["symbol"]: e for e in body["snapshot"]["entries"]}
        return rows, body["freshness"]

    desk.shared_round, desk.page = shared_round, page
    return desk


@pytest.fixture
def levels(desk, monkeypatch):
    """The half-hourly brief, with made-up candles for each coin it asks about."""
    monkeypatch.setattr(backend_app, "_holdings_brief_owner_user_id", lambda: 7)
    monkeypatch.setattr(backend_app, "_risk_level_signal_context", lambda symbol: {})
    monkeypatch.setattr(backend_app, "_HOLDINGS_BRIEF_STATE", {})
    monkeypatch.setattr(watchlist, "_db_connect", Mock())
    monkeypatch.setattr(watchlist, "_serialize_watchlists", lambda *a: [])
    nobody = Mock(configured=Mock(return_value=False))
    monkeypatch.setattr(telegram_delivery, "sender", nobody)
    service = Mock()
    monkeypatch.setattr(portfolio_mode, "get_portfolio_service", lambda: service)
    levels = Mock(asked=[])

    def balances(age, prices):
        loaded = datetime.fromtimestamp(time.time() - age, timezone.utc)
        service.snapshot.return_value = {
            "status": "live" if age <= 30 else "stale",
            "updated_at": loaded.isoformat(),
            "summary": {"total_value_usd": 10_000},
            "holdings": [
                {"symbol": s, "quantity": 2, "price_usd": p} for s, p in prices.items()
            ],
        }

    def gather(symbols, prices, **_):
        levels.asked.append({s: prices[s] for s in symbols})
        return {
            s: {
                "support": prices[s] * 0.95,
                "resistance": prices[s] * 1.12,
                "atr": prices[s] * 0.02,
                "band_low": prices[s] * 0.98,
                "range_position_pct": 60,
                "range_zone": "mid_range",
                "momentum_1h_pct": 1,
                "volume_ratio": 1,
                "window_hours": 50,
                "candle_count": 50,
            }
            for s in symbols
        }

    def rows():
        data, skipped = backend_app._holdings_brief_rows()
        assert skipped is None
        return {row["symbol"]: row for row in data["rows"]}

    monkeypatch.setattr(backend_app, "_gather_levels_for_symbols", gather)
    levels.balances, levels.rows = balances, rows
    return levels


def test_a_late_shared_round_leaves_every_held_coin_live(desk):
    desk.shared_round(600, {s: p * 1.05 for s, p in LIQUID.items()})
    rows, freshness = desk.page()
    assert {rows[s]["feed_state"] for s in LIQUID} == {"STALE_FEED"}
    assert freshness["price_feed_stale"] is True

    backend_app._refresh_held_prices()
    rows, freshness = desk.page()
    assert {s: rows[s]["feed_state"] for s in LIQUID} == dict.fromkeys(LIQUID, "LIVE")
    assert {s: rows[s]["price"] for s in LIQUID} == LIQUID
    assert freshness["price_feed_stale"] is False and freshness["stale"] is False
    # The age shown is the held coins' own, not that of the late round.
    assert freshness["price_feed_age_seconds"] <= 5
    # AURORA's stop is measured from the new price: it is above it, so passed.
    assert rows["AURORA"]["stop_distance_pct"] == pytest.approx(2.143, abs=0.01)


def test_unpriced_dust_never_marks_the_coins_around_it_stale(desk):
    desk.shared_round(600, {})
    backend_app._refresh_held_prices()
    rows, freshness = desk.page()
    assert {rows[s]["feed_state"] for s in LIQUID} == {"LIVE"}
    assert rows[DUST]["feed_state"] == "NO_MARKET"
    assert freshness["price_feed_stale"] is False


def test_dust_alone_is_not_a_stale_feed(desk):
    desk.store.record([{"symbol": DUST, "quantity": 3.0}], [], now=time.time())
    desk.shared_round(2, {"BTC": 50000.0})
    backend_app._refresh_held_prices()
    rows, freshness = desk.page()
    assert rows[DUST]["feed_state"] == "NO_MARKET"
    assert freshness["price_feed_stale"] is False


def test_a_fresh_round_without_any_held_coin_is_not_called_live(desk):
    desk.shared_round(2, {"BTC": 50000.0})
    rows, freshness = desk.page()
    assert {rows[s]["feed_state"] for s in LIQUID} == {"STALE_FEED"}
    assert freshness["price_feed_stale"] is True
    # No held coin was ever priced, so there is no age to show: never "STALE 2s".
    assert freshness["price_feed_age_seconds"] is None

    holding_feed.remember(LIQUID, time.time() - 90)
    freshness = desk.page()[1]
    assert freshness["price_feed_stale"] is True
    assert 90 <= freshness["price_feed_age_seconds"] <= 95


def test_a_closed_pair_has_no_market_until_it_trades_again(desk):
    desk.coinbase.rows = [
        _row("QNT-USD", 117.87, trading_disabled=True),
        *[r for r in desk.coinbase.rows if r["product_id"] != "QNT-USD"],
    ]
    desk.shared_round(600, {})
    backend_app._refresh_held_prices()
    assert desk.page()[0]["QNT"]["feed_state"] == "NO_MARKET"
    # The shared round sees it trading again: its price counts at once.
    holding_feed.remember({"QNT": 118.0}, time.time())
    row = desk.page()[0]["QNT"]
    assert (row["feed_state"], row["price"]) == ("LIVE", 118.0)


def test_only_held_coins_that_are_behind_are_asked_for(desk):
    now = time.time()
    desk.shared_round(5, {**LIQUID, DUST: 0.01})
    backend_app._refresh_held_prices(now)
    assert desk.coinbase.asked == []

    desk.shared_round(5, {s: p for s, p in LIQUID.items() if s != "QNT"} | {DUST: 0.01})
    backend_app._refresh_held_prices(now)
    assert desk.coinbase.symbols() == [["QNT"]]


def test_a_coin_with_no_market_is_asked_about_once_a_minute(desk):
    now = time.time()
    desk.shared_round(5, LIQUID)
    for later in (0, 10, 50, 70):
        desk.shared_round(5 - later, LIQUID)
        backend_app._refresh_held_prices(now + later)
    assert desk.coinbase.symbols() == [[DUST], [DUST]]


def test_a_coin_that_only_trades_against_usdc_is_priced(desk):
    desk.coinbase.rows = [
        _row("SOL-USDC", 142.5),
        _row("QNT-USD", 117.87),
        _row("QNT-USDC", 1.0),
        # A closed USD pair does not hide the open USDC one.
        _row("ZEC-USD", 1.0, status="delisted"),
        _row("ZEC-USDC", 610.0),
    ]
    desk.shared_round(600, {})
    backend_app._refresh_held_prices()
    rows, _ = desk.page()
    assert {s: rows[s]["price"] for s in ("SOL", "QNT", "ZEC")} == {
        "SOL": 142.5,
        "QNT": 117.87,
        "ZEC": 610.0,
    }


def test_a_halted_usd_pair_does_not_halt_a_coin_that_trades_against_usdc(
    desk, monkeypatch
):
    now = time.time()
    before = {"ZEC": 610.0, "QNT": 117.87, "SOL": 142.5}
    halted = {f"{s}-USD": ("offline", now) for s in before}
    monkeypatch.setattr(holding_feed, "statuses", halted)
    # ZEC still trades against USDC, and has fallen under its stop at 549. The
    # product list has not caught up with SOL's halt, so its price is not used.
    desk.coinbase.rows = [
        _row("ZEC-USD", 610.0, status="offline"),
        _row("ZEC-USDC", 540.0),
        _row("QNT-USD", 117.87, status="offline"),
        _row("SOL-USD", 142.5),
        _row("SOL-USDC", 142.5),
    ]

    def seen():
        rows, _ = desk.page()
        return {s: (rows[s]["feed_state"], rows[s]["price"]) for s in before}

    # The last prices before the halt are recent, but nothing trades at them.
    desk.shared_round(30, before)
    stopped = {s: ("PAIR_HALTED", p) for s, p in before.items()}
    assert seen() == stopped

    backend_app._refresh_held_prices(now)
    assert seen() == {**stopped, "ZEC": ("LIVE", 540.0)}
    # So the watch sends ZEC's stop alert, and calls only the others halted.
    holdings_watch.HoldingsWatcher().tick(
        store=desk.store,
        sender=Mock(configured=Mock(return_value=False)),
        prices=backend_app._live_price_map(),
        prices_ts=now - 30,
        now=now,
    )
    sent = {(a["symbol"], a["kind"]) for a in desk.store.recent_alerts()}
    assert sent == {
        ("ZEC", "stop_hit"),
        ("QNT", "pair_halted"),
        ("SOL", "pair_halted"),
    }


def test_a_halt_counts_only_against_the_pair_a_price_came_from(monkeypatch):
    monkeypatch.setattr(holding_feed, "statuses", {"ZEC-USD": ("offline", 1000)})

    def seen(now, *shared):
        prices, ts = shared or ({}, None)
        rows, live = holding_feed.merge([{"symbol": "ZEC"}], prices, ts, now)
        return rows[0]["product_status"], live.get("ZEC")

    holding_feed.remember({"ZEC": 610.0}, 990)
    assert seen(1000) == ("offline", 610.0)
    holding_feed.remember({"ZEC": 609.0}, 1010, {"ZEC": "ZEC-USDC"})
    assert seen(1011) == (None, 609.0)
    # The shared round only prices USD pairs.
    assert seen(1013, {"ZEC": 610.0}, 1012) == ("offline", 610.0)
    # Once that price is old, all that is known is that the USD pair is halted.
    assert seen(1071) == ("offline", None)
    # The USDC pair can be halted as well.
    holding_feed.statuses["ZEC-USDC"] = ("offline", 1012)
    assert seen(1013) == ("offline", 609.0)
    # The USD pair trades again, and its next price brings its own status back.
    holding_feed.statuses["ZEC-USD"] = ("online", 1020)
    holding_feed.remember({"ZEC": 611.0}, 1021)
    assert seen(1022) == ("online", 611.0)


def test_a_failed_request_keeps_the_last_prices_and_asks_again(desk):
    now = time.time()
    desk.shared_round(600, {})
    backend_app._refresh_held_prices(now - 50)
    desk.coinbase.status = 503
    with pytest.raises(ConnectionError):
        backend_app._refresh_held_prices(now - 10)
    rows, freshness = desk.page()
    assert {rows[s]["feed_state"] for s in LIQUID} == {"LIVE"}
    assert 50 <= freshness["price_feed_age_seconds"] <= 55
    desk.coinbase.status = 200
    backend_app._refresh_held_prices(now)
    # The coin with no market waits its minute; the others are asked for again.
    assert desk.coinbase.symbols()[1:] == [sorted(LIQUID)] * 2
    assert desk.page()[1]["price_feed_age_seconds"] <= 5


def test_a_price_goes_stale_after_a_minute_without_an_answer(desk):
    desk.shared_round(600, {})
    backend_app._refresh_held_prices(time.time() - 61)
    rows, freshness = desk.page()
    assert {rows[s]["feed_state"] for s in LIQUID} == {"STALE_FEED"}
    assert freshness["price_feed_stale"] is True
    assert 61 <= freshness["price_feed_age_seconds"] <= 66


def test_a_round_that_misses_a_coin_keeps_that_coins_own_price():
    held = [{"symbol": "SOL"}, {"symbol": "QNT"}]
    holding_feed.remember({"SOL": 142.0, "QNT": 117.87}, 1000)
    rows, live = holding_feed.merge(held, {"SOL": 143.0}, 1018, 1020)
    assert live == {"SOL": 143.0, "QNT": 117.87}
    assert [r["quote_ts"] for r in rows] == [1018, 1000]
    # Its own minute still runs out, whatever the shared round's age.
    rows, live = holding_feed.merge(held, {"SOL": 143.0}, 1058, 1061)
    assert live == {"SOL": 143.0}
    assert rows[1]["quote_ts"] == 1000


def test_an_older_answer_never_replaces_a_newer_price():
    holding_feed.remember({"QNT": 118.0}, 1000)
    holding_feed.remember({"QNT": 117.0}, 990)
    _, live = holding_feed.merge([{"symbol": "QNT"}], {}, None, 1001)
    assert live == {"QNT": 118.0}


def test_a_round_that_took_minutes_does_not_replace_a_newer_price():
    now = time.time()
    holding_feed.remember({"QNT": 118.0}, now - 5)
    # The shared round was asked for long before that, and answers only now.
    holding_feed.remember({"QNT": 117.0, "SOL": 142.5}, now - 200)
    assert holding_feed.newest("QNT", {}, None, now)[:2] == (118.0, now - 5)
    assert holding_feed.newest("SOL", {}, None, now)[:2] == (142.5, now - 200)


def test_a_clock_that_is_set_back_does_not_freeze_prices(monkeypatch):
    held = [{"symbol": "QNT"}]
    # Kept while the clock ran ten minutes ahead, then the clock was corrected.
    holding_feed.remember({"QNT": 118.0}, 2000)
    holding_feed.without_market(["GONE"], 2000)
    monkeypatch.setattr(holding_feed.time, "time", lambda: 1402.0)
    assert holding_feed.merge(held, {"QNT": 117.0}, 1399, 1400)[1] == {"QNT": 117.0}
    assert holding_feed.behind(["QNT", "GONE"], {}, None, 1400, 25) == ["QNT", "GONE"]
    holding_feed.remember({"QNT": 117.5}, 1402)
    assert holding_feed.merge(held, {}, None, 1403)[1] == {"QNT": 117.5}


def test_a_socket_price_survives_a_newer_round_without_that_coin(monkeypatch):
    monkeypatch.setattr(holding_feed, "heartbeat", 1000)
    monkeypatch.setattr(holding_feed, "quotes", {"QNT-USD": (117.87, 1000)})
    rows, live = holding_feed.merge([{"symbol": "QNT"}], {}, 1004, 1005)
    assert live == {"QNT": 117.87} and rows[0]["quote_ts"] == 1000


def test_a_tick_that_lands_while_the_page_is_loading_is_live(monkeypatch):
    monkeypatch.setattr(holding_feed, "heartbeat", 1000)
    monkeypatch.setattr(holding_feed, "quotes", {"QNT-USD": (117.87, 1000.4)})
    rows, live = holding_feed.merge([{"symbol": "QNT"}], {}, 990, 1000)
    assert live == {"QNT": 117.87} and rows[0]["quote_ts"] == 1000
    # A clock that is minutes out is still not believed.
    monkeypatch.setattr(holding_feed, "quotes", {"QNT-USD": (117.87, 1600)})
    assert holding_feed.merge([{"symbol": "QNT"}], {}, 990, 1000)[1] == {}


def test_each_shared_round_is_remembered(monkeypatch):
    monkeypatch.setattr(backend_app, "get_coinbase_prices", lambda: {"SOL": 142.5})
    before = time.time()
    assert backend_app.get_current_prices() == {"SOL": 142.5}
    price, stamp, product = holding_feed.spot["SOL"]
    assert price == 142.5 and before <= stamp <= time.time()
    assert product == "SOL-USD"


def test_the_order_preview_and_the_watch_use_the_same_price(desk):
    desk.shared_round(600, {})
    backend_app._refresh_held_prices()
    assert backend_app._order_live_price("AURORA") == {
        "state": "LIVE",
        "price": 0.025757,
    }
    result = holdings_watch.HoldingsWatcher().tick(
        store=desk.store,
        sender=Mock(configured=Mock(return_value=False)),
        prices=backend_app._live_price_map(),
        prices_ts=time.time() - 600,
        now=time.time(),
    )
    assert "skipped" not in result


def _price_age(row):
    return time.time() - row["plan"]["price_as_of"]


def test_levels_are_still_worked_out_while_the_shared_round_is_late(desk, levels):
    levels.balances(5, {"QNT": 121.0})
    desk.shared_round(600, {"QNT": 125.0})
    backend_app._refresh_held_prices()
    row = levels.rows()["QNT"]
    assert row["plan"]["available"] is True
    assert row["price_usd"] == 117.87 and _price_age(row) <= 6


def test_one_fresh_coin_never_vouches_for_the_others(desk, levels):
    half_an_hour_ago = int(time.time() - 1800)
    saved = {"available": True, "quantity": 2, "as_of": half_an_hour_ago}
    desk.store.record(
        [
            {"symbol": "SOL", "price": 150.0, "stop_trigger": 130.0, **saved},
            {"symbol": "QNT", "price": 125.0, "stop_trigger": 110.0, **saved},
        ],
        [],
        now=half_an_hour_ago,
    )
    # QNT stops trading, so only SOL gets a new price.
    desk.coinbase.rows = [_row("SOL-USD", 142.5)]
    levels.balances(5, {"SOL": 142.0, "QNT": 125.0})
    desk.shared_round(600, {"SOL": 150.0, "QNT": 125.0})
    backend_app._refresh_held_prices()

    rows = levels.rows()
    assert rows["SOL"]["plan"]["available"] is True and _price_age(rows["SOL"]) <= 6
    # QNT's price is ten minutes old and says so: no plan, no candles asked for.
    assert rows["QNT"]["plan"]["available"] is False
    assert "fresh quote" in rows["QNT"]["plan"]["reason"]
    assert _price_age(rows["QNT"]) >= 600 and rows["QNT"]["price_usd"] == 125.0
    assert levels.asked == [{"SOL": 142.5}]

    # The saved brief keeps QNT's last levels, marked old, and renews only SOL's.
    assert "error" not in backend_app._holdings_brief_cycle()
    entries = {e["symbol"]: e for e in desk.store.latest()["entries"]}
    assert not entries["SOL"].get("stale")
    assert entries["SOL"]["as_of"] > half_an_hour_ago
    assert entries["QNT"]["stale"] is True
    assert entries["QNT"]["as_of"] == half_an_hour_ago
    assert entries["QNT"]["stop_trigger"] == 110.0


def test_a_round_that_misses_a_coin_does_not_cost_it_its_levels(desk, levels):
    holding_feed.remember({"QNT": 118.0}, time.time() - 50)
    desk.shared_round(2, {"BTC": 50000.0})
    levels.balances(200, {"QNT": 117.87})
    row = levels.rows()["QNT"]
    assert row["plan"]["available"] is True and row["price_usd"] == 118.0
    assert 50 <= _price_age(row) <= 56


@pytest.mark.parametrize(
    "age,price,available",
    [(5, 117.87, True), (200, 117.87, False), (5, None, False)],
)
def test_a_coin_the_feed_has_lost_goes_by_the_balances(
    desk, levels, age, price, available
):
    # The shared round is fresh but no longer has QNT, last priced an hour ago.
    holding_feed.remember({"QNT": 125.0}, time.time() - 3600)
    desk.shared_round(2, {"BTC": 50000.0})
    levels.balances(age, {"QNT": price})
    row = levels.rows()["QNT"]
    # Without a price from Coinbase it has none, not the one from an hour ago.
    assert row["price_usd"] == price
    assert row["plan"]["available"] is available
    # A price from the balances is as old as they are, not as the shared round.
    assert row["price_as_of"] == row["plan"]["price_as_of"]
    assert _price_age(row) == pytest.approx(age, abs=3)


def test_held_prices_refresh_on_their_own_schedule(monkeypatch):
    calls, stop, enough = [], threading.Event(), threading.Event()
    failed = holding_feed.health().get("held prices", 0)

    def refresh():
        calls.append(time.monotonic())
        if len(calls) == 1:
            raise OSError("one bad round")
        if len(calls) == 3:
            enough.set()

    monkeypatch.setattr(backend_app, "_HELD_PRICE_CHECK_S", 0.01)
    monkeypatch.setattr(backend_app, "_HELD_PRICE_STOP", stop)
    monkeypatch.setattr(backend_app, "_refresh_held_prices", refresh)
    thread = threading.Thread(target=backend_app._held_price_refresh_loop, daemon=True)
    thread.start()
    # Nobody opened a page or pressed Refresh, and the error did not end it.
    assert enough.wait(5)
    stop.set()
    thread.join(5)
    assert not thread.is_alive()
    # The owner endpoint counts it, next to the watch's other failures.
    assert holding_feed.health()["held prices"] == failed + 1


def test_the_refresher_starts_with_the_backend(monkeypatch):
    class Started(Exception):
        pass

    monkeypatch.delenv("FLASK_DEBUG", raising=False)
    monkeypatch.setattr(backend_app, "ensure_price_db", lambda: None)
    monkeypatch.setattr(backend_app, "_maybe_start_1h_backfill", lambda: None)
    monkeypatch.setattr(
        backend_app, "_maybe_start_held_price_refresher", Mock(side_effect=Started)
    )
    with pytest.raises(Started):
        backend_app._mw_ensure_background_started()


@pytest.mark.parametrize(
    "switch", ["MW_HELD_PRICE_REFRESH_ENABLED", "COINBASE_BATCH_PRICES"]
)
def test_the_refresher_starts_once_and_can_be_switched_off(monkeypatch, switch):
    stop = threading.Event()
    monkeypatch.setattr(backend_app, "_HELD_PRICE_STOP", stop)
    monkeypatch.setattr(backend_app, "_HELD_PRICE_THREAD", None)
    monkeypatch.setattr(backend_app, "_refresh_held_prices", lambda: None)
    monkeypatch.setenv("MW_HELD_PRICE_REFRESH_ENABLED", "1")
    monkeypatch.setenv(switch, "0")
    backend_app._maybe_start_held_price_refresher()
    assert backend_app._HELD_PRICE_THREAD is None

    monkeypatch.setenv(switch, "1")
    try:
        backend_app._maybe_start_held_price_refresher()
        thread = backend_app._HELD_PRICE_THREAD
        backend_app._maybe_start_held_price_refresher()
        assert thread.is_alive() and backend_app._HELD_PRICE_THREAD is thread
    finally:
        stop.set()
        thread.join(5)
