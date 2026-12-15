import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as backend_app
import paper_execution_store as store
import watchlist

BASE = (int(time.time()) // 900) * 900 + 900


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
    monkeypatch.setitem(backend_app.app.config, "TESTING", True)
    return backend_app.app.test_client()


def test_tick_does_nothing_while_the_loop_is_off(monkeypatch):
    monkeypatch.delenv("COINBASE_PAPER_LOOP_ENABLED", raising=False)
    assert backend_app._paper_loop_tick() is None


def test_tick_reports_a_missing_feed_and_still_fills_pending_tickets(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("MW_PAPER_EXECUTION_DB", str(tmp_path / "paper.sqlite"))
    monkeypatch.setenv("COINBASE_PAPER_LOOP_ENABLED", "1")
    monkeypatch.setattr(backend_app, "_PAPER_LOOP_FEED", None)
    ticket = store.stage_ticket(
        -1,
        {
            "product_id": "BTC-USD",
            "side": "buy",
            "status": "auto_approved_autonomous",
            "entry_price": 100.0,
            "stop_limit_price": 94.0,
            "target_price": 115.0,
            "base_size": 1.0,
            "evidence_expires_at_ts": BASE + 100000,
        },
    )
    candles = [[BASE, 99.0, 101.0, 100.0, 100.0, 1.0]]
    monkeypatch.setattr(
        backend_app, "_paper_loop_fetch_candles", lambda *_: list(candles)
    )
    result = backend_app._paper_loop_tick(now=BASE + 9000)
    assert result["inputs"] == {"status": "feed_not_running"}
    assert result["decisions"]["status"] == "idle"
    assert result["broker"]["filled"] == [ticket["id"]]
    assert result["order_submitted"] is False


def test_tick_contains_a_failing_broker(monkeypatch, tmp_path):
    monkeypatch.setenv("MW_PAPER_EXECUTION_DB", str(tmp_path / "paper.sqlite"))
    monkeypatch.setenv("COINBASE_PAPER_LOOP_ENABLED", "1")
    monkeypatch.setattr(backend_app, "_PAPER_LOOP_FEED", None)
    import paper_broker

    def boom(*_a, **_k):
        raise RuntimeError("down")

    monkeypatch.setattr(paper_broker, "run_broker_pass", boom)
    assert backend_app._paper_loop_tick()["broker"] == {"status": "error"}


def test_summary_route_is_owner_only_and_read_only(client, monkeypatch):
    monkeypatch.setattr(watchlist, "get_authenticated_user", lambda: None)
    assert client.get("/api/paper-loop/summary").status_code == 401
    monkeypatch.setattr(
        watchlist,
        "get_authenticated_user",
        lambda: {"id": 1, "email": "owner@example.test"},
    )
    body = client.get("/api/paper-loop/summary").get_json()
    assert body["paper"] is True and body["order_submitted"] is False
    assert body["enabled"] is False
    assert body["performance"]["closed_trades"] == 0
    assert body["positions"] == [] and body["decisions"] == []
    assert client.post("/api/paper-loop/summary").status_code == 405


def test_tick_does_not_decide_twice_on_unchanged_evidence(monkeypatch, tmp_path):
    monkeypatch.setenv("MW_PAPER_EXECUTION_DB", str(tmp_path / "paper.sqlite"))
    monkeypatch.setenv("COINBASE_PAPER_LOOP_ENABLED", "1")
    monkeypatch.setattr(backend_app, "_PAPER_LOOP_LAST_EVIDENCE", None)
    envelope = {
        "product_id": "BTC-USD",
        "producer": "chart_reader",
        "evidence_cutoff_ts": 900,
    }

    def inputs(user, context):
        context["trade_evidence"] = [dict(envelope)]
        return {"status": "ok"}

    calls = []
    monkeypatch.setattr(backend_app, "_paper_loop_inputs", inputs)
    monkeypatch.setattr(
        "agents.runner.run_paper_loop_pass",
        lambda context, env=None: calls.append(1) or {"status": "ok"},
    )
    assert backend_app._paper_loop_tick(now=BASE)["decisions"] == {"status": "ok"}
    assert backend_app._paper_loop_tick(now=BASE)["decisions"]["status"] == "unchanged"
    envelope["evidence_cutoff_ts"] = 1800
    assert backend_app._paper_loop_tick(now=BASE)["decisions"] == {"status": "ok"}
    assert len(calls) == 2
