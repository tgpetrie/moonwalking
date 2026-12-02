"""The manual paper ticket route recomputes stop risk from price levels."""

import pytest

import app as backend_app
import watchlist


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("MW_PAPER_EXECUTION_DB", str(tmp_path / "paper.sqlite"))
    monkeypatch.setenv("COINBASE_PORTFOLIO_OWNER_EMAIL", "owner@example.test")
    monkeypatch.setattr(
        watchlist,
        "get_authenticated_user",
        lambda: {"id": 1, "email": "owner@example.test"},
    )
    monkeypatch.setattr(backend_app, "_mw_ensure_background_started", lambda: None)
    monkeypatch.setattr(backend_app, "_trusted_execution_sentiment", lambda s: None)
    monkeypatch.setitem(backend_app.app.config, "TESTING", True)
    return backend_app.app.test_client()


def test_staging_recomputes_stop_risk_instead_of_trusting_the_caller(client):
    # $6 of real stop exposure (1 unit x 100 - 94) declared as one cent.
    ticket = {
        "product_id": "BTC-USD",
        "side": "buy",
        "intent_type": "entry",
        "entry_price": 100,
        "stop_trigger_price": 95,
        "stop_limit_price": 94,
        "target_price": 115,
        "base_size": 1,
        "actual_risk_usd": 0.01,
    }
    staged = client.post(
        "/api/execution-agent/tickets", json={"action": "stage", "ticket": ticket}
    ).json["ticket"]
    assert staged["actual_risk_usd"] == 6


@pytest.mark.parametrize("stop", [100, 101], ids=["entry_eq_stop", "inverted"])
def test_staging_refuses_a_stop_at_or_above_entry(client, stop):
    ticket = {
        "product_id": "BTC-USD",
        "side": "buy",
        "intent_type": "entry",
        "entry_price": 100,
        "stop_trigger_price": 101,
        "stop_limit_price": stop,
        "target_price": 115,
        "base_size": 1,
    }
    for action in ("stage", "preview"):
        response = client.post(
            "/api/execution-agent/tickets", json={"action": action, "ticket": ticket}
        )
        assert response.status_code == 400
        assert "stop_limit_price" in response.json["error"]
    assert client.get("/api/execution-agent/tickets").json["tickets"] == []
