import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as backend_app
import holdings_brief
import portfolio_mode
import watchlist
import whatsapp_delivery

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
    monkeypatch.setattr(watchlist, "get_authenticated_user", lambda: None)
    for name in ("MW_WHATSAPP_ENABLED", "MW_WHATSAPP_ACCESS_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    client = backend_app.app.test_client()
    client.store = store
    return client


def _sign_in(monkeypatch, *, owner):
    monkeypatch.setattr(watchlist, "get_authenticated_user", lambda: {"id": 7})
    monkeypatch.setattr(portfolio_mode, "_is_portfolio_owner", lambda user_id: owner)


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
    assert "MW_WHATSAPP_ACCESS_TOKEN" in payload["delivery"]["missing"]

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
        {"kind": "removed", "symbol": "ETH", "text": "ETH no longer in the brief"}
    ]
    assert payload["methodology"]["outcome_validated"] is False
    assert payload["freshness"]["brief_stale"] is False


def test_freshness_flags_a_stale_brief_and_feed(api, monkeypatch):
    _sign_in(monkeypatch, owner=True)
    now = time.time()
    monkeypatch.setattr(
        backend_app, "last_current_prices", {"timestamp": now - 600, "data": {}}
    )
    api.store.record([{"symbol": "SOL", "available": True}], [], now=now - 3 * 3600)
    fresh = api.get("/api/holdings-brief").get_json()["freshness"]
    assert fresh["brief_stale"] is True and fresh["price_feed_stale"] is True
    assert fresh["stale"] is True
    assert 590 <= fresh["price_feed_age_seconds"] <= 620

    monkeypatch.setattr(backend_app, "last_current_prices", {"timestamp": now, "data": {}})
    api.store.record([{"symbol": "SOL", "available": True}], [], now=now - 60)
    fresh = api.get("/api/holdings-brief").get_json()["freshness"]
    assert fresh == {**fresh, "brief_stale": False, "price_feed_stale": False, "stale": False}


def test_test_send_gates(api, monkeypatch):
    _sign_in(monkeypatch, owner=True)
    assert api.post("/api/holdings-brief/test", data="x").status_code == 400
    assert api.post("/api/holdings-brief/test", json={}).get_json()["detail"] == "not_configured"

    fake = Mock()
    fake.configured.return_value = True
    fake.send_test.return_value = (True, "sent")
    monkeypatch.setattr(whatsapp_delivery, "sender", fake)
    monkeypatch.setenv("MW_HOLDINGS_BRIEF_MAX_PER_DAY", "1")
    first = api.post("/api/holdings-brief/test", json={})
    assert first.status_code == 200 and first.get_json()["ok"] is True
    second = api.post("/api/holdings-brief/test", json={})
    assert second.status_code == 429
    assert fake.send_test.call_count == 1


def test_rows_cover_only_held_watchlist_coins(monkeypatch):
    monkeypatch.setattr(backend_app, "_holdings_brief_owner_user_id", lambda: 7)
    service = Mock()
    service.snapshot.return_value = {
        "status": "live",
        "holdings": [
            {"symbol": "SOL", "quantity": 3, "price_usd": 90},
            {"symbol": "DOGE", "quantity": 100, "price_usd": 0.1},
            {"symbol": "USD", "quantity": 50, "is_cash": True},
        ],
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

    rows, skipped = backend_app._holdings_brief_rows()
    assert skipped is None
    assert [row["symbol"] for row in rows] == ["SOL"]
    assert rows[0]["price_usd"] == 100
    assert rows[0]["plan"]["available"] is True
    gather.assert_called_once_with({"SOL"}, {"SOL": 100}, include_chart=False)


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
