import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as backend_app
import holding_levels
import holdings_brief
import holdings_watch
import market_movers
import portfolio_mode
import watchlist
import telegram_delivery

LEVELS = {
    "support": 95,
    "resistance": 112,
    "atr": 2,
    "band_low": 98,
    "range_position_pct": 60,
    "range_zone": "mid_range",
    "momentum_1h_pct": 1,
    "volume_ratio": 1,
    "window_hours": 50,
    "candle_count": 50,
}


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setattr(backend_app, "_mw_ensure_background_started", lambda: None)
    store = holdings_brief.HoldingsBriefStore(tmp_path / "brief.sqlite")
    monkeypatch.setattr(holdings_brief, "get_store", lambda: store)
    movers = market_movers.MoverStore(tmp_path / "movers.sqlite")
    monkeypatch.setattr(market_movers.scanner, "store", movers)
    monkeypatch.setattr(watchlist, "get_authenticated_user", lambda: None)
    for name in (
        "MW_TELEGRAM_BOT_TOKEN",
        "MW_TELEGRAM_CHAT_ID",
        "MW_WATCH_MAX_MINOR_PER_DAY",
    ):
        monkeypatch.delenv(name, raising=False)
    client = backend_app.app.test_client()
    client.store = store
    return client


def _sign_in(monkeypatch, *, owner):
    monkeypatch.setattr(watchlist, "get_authenticated_user", lambda: {"id": 7})
    monkeypatch.setattr(portfolio_mode, "_is_portfolio_owner", lambda user_id: owner)


def test_past_alerts_are_the_owners_only(api, monkeypatch):
    assert api.get("/api/holdings-brief/alerts").status_code == 401
    _sign_in(monkeypatch, owner=False)
    assert api.get("/api/holdings-brief/alerts").status_code == 403
    _sign_in(monkeypatch, owner=True)
    payload = api.get("/api/holdings-brief/alerts?days=99").get_json()
    assert payload["alerts"] == [] and payload["days"] == 14


def test_the_scorecard_asks_for_each_alerted_coins_ordinary_hour(api, monkeypatch):
    _sign_in(monkeypatch, owner=True)
    with holdings_watch.closing(api.store._connect()) as db, db:
        for symbol, reason in (("SOL", None), ("DUST", "skipped:small_holding")):
            event = {
                "symbol": symbol,
                "kind": "sharp_rise",
                "tier": "large",
                "urgent": False,
                "price": 100.0,
                "severity": 1.6,
            }
            holding_levels.record(db, event, time.time() - 7200, reason, False)
    asked = []
    usual = Mock()
    usual.lookup.side_effect = lambda symbols: (asked.extend(symbols) or ({}, 1))
    monkeypatch.setattr(backend_app, "_usual_hours_cache", usual)

    payload = api.get("/api/holdings-brief/alerts?days=14&usual=1").get_json()
    # Very small positions are not on the Scorecard, so they are not fetched.
    assert asked == ["SOL"]
    assert payload["usual"] == {} and payload["waiting"] == 1
    assert "usual" not in api.get("/api/holdings-brief/alerts").get_json()


def test_guest_gets_401(api):
    assert api.get("/api/holdings-brief").status_code == 401
    assert api.post("/api/holdings-brief/test", json={}).status_code == 401


def test_non_owner_gets_403(api, monkeypatch):
    _sign_in(monkeypatch, owner=False)
    assert api.get("/api/holdings-brief").status_code == 403
    assert api.post("/api/holdings-brief/test", json={}).status_code == 403


def test_owner_sees_pending_then_latest_snapshot(api, monkeypatch):
    _sign_in(monkeypatch, owner=True)
    payload = api.get("/api/holdings-brief").get_json()
    assert payload["status"] == "pending" and payload["snapshot"] is None
    assert payload["delivery"]["configured"] is False
    assert payload["delivery"]["channel"] == "telegram"
    assert "MW_TELEGRAM_BOT_TOKEN" in payload["delivery"]["missing"]

    api.store.record([{"symbol": "SOL", "available": True}], [], now=time.time())
    api.store.record(
        [{"symbol": "SOL", "available": True}],
        [{"kind": "removed", "symbol": "ETH"}],
        now=time.time(),
    )
    payload = api.get("/api/holdings-brief").get_json()
    assert payload["status"] == "live"
    assert payload["snapshot"]["entries"][0]["symbol"] == "SOL"
    assert payload["recent_changes"][0]["items"] == [
        {"kind": "removed", "symbol": "ETH", "text": "ETH no longer held"}
    ]
    assert payload["recent_alerts"] == []
    assert payload["watch"]["tiers"]["large_usd"] == 5000
    assert payload["methodology"]["outcome_validated"] is False
    assert payload["freshness"]["brief_stale"] is False


def _mover(symbol, kind="breakout"):
    return {
        "symbol": symbol,
        "kind": kind,
        "tier": 50,
        "pct_24h": 58.04,
        "pct_1h": 17.0,
        "price": 1.0,
        "volume_usd": 5e6,
    }


def test_history_includes_sent_market_movers_in_time_order(api, monkeypatch):
    _sign_in(monkeypatch, owner=True)
    store = market_movers.scanner.store
    store.record_alert(100, _mover("META"), "Unheld Opportunity", "sent")
    store.record_alert(300, _mover("ZEN", "burst"), "In Portfolio", "sent")
    store.record_alert(400, _mover("LOST"), "Unheld Opportunity", "failed:network:x")
    base = dict(tier="large", urgent=False, severity=1, delivery="sent")
    api.store.record_alert(now=200, symbol="SOL", kind="near_trim", text="SOL", **base)
    alerts = api.get("/api/holdings-brief").get_json()["recent_alerts"]
    assert [(a["symbol"], a["kind"]) for a in alerts] == [
        ("ZEN", "market_mover"),
        ("SOL", "near_trim"),
        ("META", "market_mover"),
    ]
    assert alerts[0]["text"] == "ZEN rose 17.0% within an hour"
    assert alerts[2]["text"] == "META is up 58.0% in 24 hours"


def test_a_broken_mover_store_does_not_break_the_brief(api, monkeypatch):
    _sign_in(monkeypatch, owner=True)
    broken = Mock(recent=Mock(side_effect=OSError))
    monkeypatch.setattr(market_movers.scanner, "store", broken)
    response = api.get("/api/holdings-brief")
    assert response.status_code == 200
    assert response.get_json()["recent_alerts"] == []


def test_freshness_flags_a_stale_brief_and_feed(api, monkeypatch):
    _sign_in(monkeypatch, owner=True)
    now = time.time()
    monkeypatch.setattr(
        backend_app,
        "last_current_prices",
        {"timestamp": now - 600, "data": {"SOL": 100.0}},
    )
    api.store.record([{"symbol": "SOL", "available": True}], [], now=now - 3 * 3600)
    fresh = api.get("/api/holdings-brief").get_json()["freshness"]
    assert fresh["brief_stale"] is True and fresh["price_feed_stale"] is True
    assert fresh["stale"] is True
    assert 590 <= fresh["price_feed_age_seconds"] <= 620

    monkeypatch.setattr(
        backend_app, "last_current_prices", {"timestamp": now, "data": {"SOL": 100.0}}
    )
    api.store.record([{"symbol": "SOL", "available": True}], [], now=now - 60)
    fresh = api.get("/api/holdings-brief").get_json()["freshness"]
    assert fresh == {
        **fresh,
        "brief_stale": False,
        "price_feed_stale": False,
        "stale": False,
    }


def test_test_send_gates(api, monkeypatch):
    _sign_in(monkeypatch, owner=True)
    assert api.post("/api/holdings-brief/test", data="x").status_code == 400
    assert (
        api.post("/api/holdings-brief/test", json={}).get_json()["detail"]
        == "not_configured"
    )

    fake = Mock()
    fake.configured.return_value = True
    fake.send_test.return_value = (True, "sent")
    fake.status.return_value = {
        "channel": "telegram",
        "configured": True,
        "missing": [],
    }
    monkeypatch.setattr(telegram_delivery, "sender", fake)
    monkeypatch.setenv("MW_WATCH_MAX_MINOR_PER_DAY", "1")
    first = api.post("/api/holdings-brief/test", json={})
    assert first.status_code == 200 and first.get_json()["ok"] is True
    second = api.post("/api/holdings-brief/test", json={})
    assert second.status_code == 429
    assert fake.send_test.call_count == 1
    # test sends count toward the cap but are not shown as alerts
    assert api.get("/api/holdings-brief").get_json()["recent_alerts"] == []


def test_recent_alerts_are_listed(api, monkeypatch):
    _sign_in(monkeypatch, owner=True)
    api.store.record_alert(
        now=time.time(),
        symbol="SOL",
        kind="stop_hit",
        tier="large",
        urgent=True,
        severity=2.5,
        text="SOL is at or below its stop",
        delivery="sent",
    )
    alerts = api.get("/api/holdings-brief").get_json()["recent_alerts"]
    assert alerts[0]["symbol"] == "SOL" and alerts[0]["urgent"] is True
    assert alerts[0]["text"] == "SOL is at or below its stop"


def test_rows_cover_all_holdings_and_mark_the_watchlist(monkeypatch):
    monkeypatch.setattr(backend_app, "_holdings_brief_owner_user_id", lambda: 7)
    service = Mock()
    service.snapshot.return_value = {
        "status": "live",
        "holdings": [
            {"symbol": "SOL", "quantity": 3, "price_usd": 90},
            {"symbol": "DOGE", "quantity": 100, "price_usd": 0.1},
            {"symbol": "USD", "quantity": 50, "is_cash": True},
        ],
        "summary": {"total_value_usd": 360},
    }
    monkeypatch.setattr(portfolio_mode, "get_portfolio_service", lambda: service)
    monkeypatch.setattr(watchlist, "_db_connect", lambda: Mock())
    monkeypatch.setattr(
        watchlist,
        "_serialize_watchlists",
        lambda conn, user_id: [{"items": [{"itemKey": "SOL-USD"}, {"itemKey": "ETH"}]}],
    )
    monkeypatch.setattr(
        backend_app,
        "last_current_prices",
        {"timestamp": time.time(), "data": {"SOL-USD": 100, "DOGE-USD": 0.1}},
    )
    monkeypatch.setattr(backend_app, "_risk_level_signal_context", lambda symbol: {})
    gather = Mock(return_value={"SOL": LEVELS})
    monkeypatch.setattr(backend_app, "_gather_levels_for_symbols", gather)

    data, skipped = backend_app._holdings_brief_rows()
    assert skipped is None
    rows = {row["symbol"]: row for row in data["rows"]}
    assert set(rows) == {"SOL", "DOGE"}
    assert rows["SOL"]["price_usd"] == 100
    assert rows["SOL"]["plan"]["available"] is True
    assert data["total_usd"] == 360
    assert data["watchlist"] == ["SOL-USD", "ETH"]
    symbols, prices = gather.call_args.args
    assert gather.call_args.kwargs["fetch_cap"] == 2  # the brief refreshes every coin
    assert symbols == {"SOL", "DOGE"} and prices["SOL"] == 100


def test_unavailable_portfolio_skips_the_cycle(monkeypatch):
    monkeypatch.setattr(backend_app, "_holdings_brief_owner_user_id", lambda: 7)
    service = Mock()
    service.snapshot.side_effect = portfolio_mode.PortfolioNotConfigured("no keys")
    monkeypatch.setattr(portfolio_mode, "get_portfolio_service", lambda: service)
    rows, skipped = backend_app._holdings_brief_rows()
    assert rows is None and skipped.startswith("portfolio_unavailable")


def test_cycle_never_raises(monkeypatch):
    monkeypatch.setattr(
        backend_app, "_holdings_brief_rows", Mock(side_effect=RuntimeError("boom"))
    )
    assert backend_app._holdings_brief_cycle(now=1.0) == {"error": "RuntimeError"}


@pytest.mark.parametrize("quote_age,expected", [(5, {"ZEC": 730.66}), (65, {})])
def test_cycle_supplies_fresh_delivery_spot(monkeypatch, quote_age, expected):
    import holding_feed

    quotes = {"timestamp": time.time() - quote_age, "data": {"ZEC-USD": 730.66}}
    monkeypatch.setattr(backend_app, "last_current_prices", quotes)
    monkeypatch.setattr(holding_feed, "quotes", {})
    data = {
        "rows": [{"symbol": "ZEC", "price_usd": 727.92}],
        "total_usd": 10000,
        "watchlist": [],
    }
    monkeypatch.setattr(backend_app, "_holdings_brief_rows", lambda: (data, None))
    monkeypatch.setattr(backend_app, "_gather_levels_for_symbols", Mock())
    cycle = Mock(return_value={"delivery": "none"})
    monkeypatch.setattr(holdings_brief, "run_cycle", cycle)
    backend_app._holdings_brief_cycle()
    assert cycle.call_args.kwargs["live_prices"] == expected


def test_watch_tick_never_raises(monkeypatch):
    import holdings_brief

    monkeypatch.setattr(
        holdings_brief, "get_store", Mock(side_effect=RuntimeError("boom"))
    )
    assert backend_app._holdings_watch_tick(now=1.0) == {"error": "RuntimeError"}


def test_watch_and_owner_route_share_live_bands(api, monkeypatch):
    import holdings_watch as watch

    monkeypatch.setenv("MW_WATCH_PROXIMITY_MODE", "legacy")
    _sign_in(monkeypatch, owner=True)
    now = int(time.time())
    monkeypatch.setenv("MW_WATCH_SENSITIVITY", "2")
    monkeypatch.setattr(
        backend_app, "last_current_prices", dict(timestamp=now, data={"SOL-USD": 100})
    )
    entry = dict(
        symbol="SOL",
        quantity=60,
        price=119,
        stop_trigger=96,
        first_trim=125,
        available=True,
        tier="small",
    )
    api.store.record([entry], [], now=now - 900, meta={"portfolio_total_usd": 100000})
    row = api.get("/api/holdings-brief").get_json()["snapshot"]["entries"][0]
    (event,) = watch.evaluate(
        [entry], {"SOL": 100}, tape=watch.PriceTape(), now=now, total_usd=100000
    )
    assert row["price"] == event["price"] == 100
    assert row["tier"] == event["tier"] == "large"
    assert row["near_stop"] and event["kind"] == "near_stop"
    assert row["stop_distance_pct"] == -event["stop_dist"] == -4


def test_watch_and_owner_route_share_state_lines(api, monkeypatch):
    import holdings_watch as watch

    monkeypatch.setenv("MW_WATCH_PROXIMITY_MODE", "state")
    _sign_in(monkeypatch, owner=True)
    now = int(time.time())
    monkeypatch.setenv("MW_WATCH_SENSITIVITY", "2")
    monkeypatch.setattr(
        backend_app, "last_current_prices", dict(timestamp=now, data={"SOL-USD": 100})
    )
    entry = dict(
        symbol="SOL",
        quantity=60,
        price=119,
        stop_trigger=96,
        first_trim=125,
        atr_pct=2.0,
        available=True,
        tier="small",
    )
    api.store.record([entry], [], now=now - 900, meta={"portfolio_total_usd": 100000})
    payload = api.get("/api/holdings-brief").get_json()
    row = payload["snapshot"]["entries"][0]
    observations = []
    events = watch.evaluate(
        [entry],
        {"SOL": 100},
        tape=watch.PriceTape(),
        now=now,
        total_usd=100000,
        observations=observations,
    )
    assert events == []  # the state tracker, not the tick, sends level alerts
    (obs,) = observations
    assert obs["tier"] == row["tier"] == "large"
    # no zone above the stop: large near-stop line = stop + 1.5 ATR x sensitivity
    assert obs["lines"]["near_stop"] == pytest.approx(96 + 1.5 * 2.0 * 2)
    assert row["proximity_lines"]["near_stop"] == pytest.approx(
        obs["lines"]["near_stop"]
    )
    assert row["near_stop"] and row["proximity_raw"] == "NEAR_STOP"
    assert payload["thresholds"]["proximity_mode"] == "state"


@pytest.mark.parametrize(
    "levels,volume,count",
    [("v1", "v1", 20), ("shadow", "v1", 20), ("v2", "v1", 25), ("shadow", "v2", 25)],
)
def test_refresh_cap(monkeypatch, levels, volume, count):
    monkeypatch.setenv("SELL_LEVELS_MODE", levels)
    monkeypatch.setenv("VOLUME_FEED_MODE", volume)
    monkeypatch.setitem(backend_app._HOLDINGS_WATCH_STATE, "volume_refresh_ts", 100)
    read = Mock(return_value=[])
    monkeypatch.setattr(backend_app, "_get_candle_volume_for_symbols", read)
    backend_app._holdings_volume_ratios(
        [dict(symbol=str(i), tier="large") for i in range(25)], 101
    )
    assert len(read.call_args.args[0]) == count


def test_a_small_holdings_far_stop_is_shown_at_the_loss_limit(api, monkeypatch):
    _sign_in(monkeypatch, owner=True)
    now = int(time.time())
    monkeypatch.setattr(
        backend_app,
        "last_current_prices",
        dict(timestamp=now, data={"SOL-USD": 100, "BIG-USD": 100}),
    )
    small = dict(
        symbol="SOL",
        quantity=0.5,
        price=119,
        stop_trigger=43,
        first_trim=125,
        available=True,
        tier="small",
    )
    big = dict(small, symbol="BIG", quantity=60)
    api.store.record(
        [small, big], [], now=now - 900, meta={"portfolio_total_usd": 100000}
    )
    payload = api.get("/api/holdings-brief").get_json()
    rows = {row["symbol"]: row for row in payload["snapshot"]["entries"]}
    shown = rows["SOL"]
    assert (shown["stop_trigger"], shown["active_stop"]) == (92, 92)
    assert shown["stop_distance_pct"] == -8
    assert shown["stop_limit"] < 92
    # A bigger holding's stop comes from the swing rule, which has its own limit.
    assert rows["BIG"]["stop_trigger"] == 43
    # What is saved, and what the watcher reads, does not change.
    assert [e["stop_trigger"] for e in api.store.latest()["entries"]] == [43, 43]


LIMITS = "/api/holdings-brief/alert-limits"


def _phone_limits(api):
    payload = api.get(LIMITS).get_json()
    return {k: (v["per_day"], v["saved"]) for k, v in payload["limits"].items()}


def test_phone_limits_are_the_owners_only(api, monkeypatch):
    wanted = {"sharp_rise": 9}
    assert api.get(LIMITS).status_code == 401
    assert api.patch(LIMITS, json=wanted).status_code == 401
    _sign_in(monkeypatch, owner=False)
    assert api.get(LIMITS).status_code == 403
    assert api.patch(LIMITS, json=wanted).status_code == 403
    _sign_in(monkeypatch, owner=True)
    assert _phone_limits(api) == {"sharp_rise": (3, False), "sharp_drop": (8, False)}


def test_a_saved_phone_limit_is_shown_back(api, monkeypatch):
    _sign_in(monkeypatch, owner=True)
    answer = api.patch(LIMITS, json={"sharp_rise": 5, "sharp_drop": 0})
    assert answer.status_code == 200
    assert answer.headers["Cache-Control"] == "private, no-store"
    assert answer.get_json() == {
        "limits": {
            "sharp_rise": {"per_day": 5, "saved": True, "sent_24h": 0},
            "sharp_drop": {"per_day": 0, "saved": True, "sent_24h": 0},
        },
        "most": 200,
        "unreadable": False,
    }
    assert api.get(LIMITS).get_json() == answer.get_json()


@pytest.mark.parametrize(
    "sent, words",
    [
        ({"json": {"sharp_rise": 2.5}}, "Sharp rises: use a whole number"),
        ({"json": {"sharp_rise": 2, "sharp_drop": 201}}, "Sharp drops: use a whole"),
        ({"json": {"stop_hit": 1}}, "Only sharp rises and sharp drops"),
        ({"json": {}}, "Send a number"),
        ({"data": "{broken", "content_type": "application/json"}, "Send a number"),
        # A form on another site can send only text like this, never JSON.
        ({"data": '{"sharp_rise": 2}', "content_type": "text/plain"}, "Send a number"),
    ],
)
def test_a_bad_phone_limit_is_refused_in_plain_words(api, monkeypatch, sent, words):
    _sign_in(monkeypatch, owner=True)
    answer = api.patch(LIMITS, **sent)
    assert answer.status_code == 400 and words in answer.get_json()["error"]
    assert _phone_limits(api) == {"sharp_rise": (3, False), "sharp_drop": (8, False)}


def test_a_phone_limit_that_cannot_be_saved_says_so(api, monkeypatch):
    _sign_in(monkeypatch, owner=True)
    assert api.patch(LIMITS, json={"sharp_rise": 5}).status_code == 200
    with monkeypatch.context() as patch:
        patch.setattr(api.store, "_connect", Mock(side_effect=OSError("full disk")))
        answer = api.patch(LIMITS, json={"sharp_rise": 6})
        assert answer.status_code == 503
        assert "could not be saved" in answer.get_json()["error"]
        kept = api.get(LIMITS).get_json()
        assert kept["unreadable"] and kept["limits"]["sharp_rise"]["per_day"] == 5
    assert _phone_limits(api)["sharp_rise"] == (5, True)
