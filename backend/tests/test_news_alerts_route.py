import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as backend_app
import holdings_brief
import news_watch
import portfolio_mode
import watchlist


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setattr(backend_app, "_mw_ensure_background_started", lambda: None)
    store = news_watch.NewsAlertStore(tmp_path / "news.sqlite")
    monkeypatch.setattr(news_watch, "get_store", lambda: store)
    brief = holdings_brief.HoldingsBriefStore(tmp_path / "brief.sqlite")
    monkeypatch.setattr(holdings_brief, "get_store", lambda: brief)
    monkeypatch.setattr(watchlist, "get_authenticated_user", lambda: None)
    for name in (
        "MW_TELEGRAM_BOT_TOKEN",
        "MW_TELEGRAM_CHAT_ID",
        "MW_NEWS_TELEGRAM_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)
    client = backend_app.app.test_client()
    client.store = store
    client.brief = brief
    return client


def _sign_in(monkeypatch, *, owner):
    monkeypatch.setattr(watchlist, "get_authenticated_user", lambda: {"id": 7})
    monkeypatch.setattr(portfolio_mode, "_is_portfolio_owner", lambda user_id: owner)


def test_only_the_owner_can_see_or_test(api, monkeypatch):
    assert api.get("/api/news-alerts").status_code == 401
    assert api.post("/api/news-alerts/test", json={}).status_code == 401
    _sign_in(monkeypatch, owner=False)
    assert api.get("/api/news-alerts").status_code == 403
    assert api.post("/api/news-alerts/test", json={}).status_code == 403


def test_owner_sees_sources_caps_and_recent_alerts(api, monkeypatch):
    _sign_in(monkeypatch, owner=True)
    api.store.record(
        now=1_800_000_000,
        kind="news",
        category="fed",
        urgent=True,
        score=4.8,
        title="Federal Reserve issues FOMC statement",
        outlets=["Federal Reserve"],
        url="https://example.com",
        delivery="sent",
    )
    payload = api.get("/api/news-alerts").get_json()
    assert payload["delivery"]["configured"] is False
    assert (
        payload["recent_alerts"][0]["title"] == "Federal Reserve issues FOMC statement"
    )
    assert {s["key"] for s in payload["watch"]["sources"]} >= {
        "fed",
        "watcherguru",
        "fear_greed",
    }
    assert payload["watch"]["settings"]["max_per_day"] == news_watch.max_minor_per_day()


def test_test_message_needs_configuration(api, monkeypatch):
    _sign_in(monkeypatch, owner=True)
    response = api.post("/api/news-alerts/test", json={})
    assert response.status_code == 409


def test_held_symbols_come_from_the_latest_brief(api):
    api.brief.record(
        [{"symbol": "SOL", "available": True}, {"symbol": "BTC-USD"}],
        [],
        now=1_800_000_000,
    )
    assert sorted(backend_app._news_watch_held_symbols()) == ["BTC", "SOL"]
