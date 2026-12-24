import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as backend_app
import paper_execution_store as store
import watchlist

BASE = 1_699_992_000  # 2023-11-14 20:00 UTC, when a 15-minute candle opens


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
    # Staged at :59:59. On the real clock a quarter hour could pass first, and the
    # candle below would then have opened before its ticket.
    monkeypatch.setattr(store, "time", SimpleNamespace(time=lambda: BASE - 1))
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


# ── review fixes ────────────────────────────────────────────────────────────


@pytest.fixture
def loop(monkeypatch, tmp_path):
    """The loop switched on, with fixed evidence and a scriptable pass."""
    import paper_broker

    monkeypatch.setenv("MW_PAPER_EXECUTION_DB", str(tmp_path / "paper.sqlite"))
    monkeypatch.setenv("COINBASE_PAPER_LOOP_ENABLED", "1")
    monkeypatch.setattr(backend_app, "_PAPER_LOOP_LAST_EVIDENCE", None)
    monkeypatch.setattr(
        backend_app,
        "_PAPER_LOOP_ATTEMPTS",
        {"evidence": None, "deferred": 0, "failed": 0},
    )

    def inputs(_user, context):
        context["trade_evidence"] = [
            {"product_id": "BTC-USD", "producer": "x", "evidence_cutoff_ts": 900}
        ]

    state = {"order": [], "broker": {}, "outcomes": [{"status": "ok"}]}

    def broker(*_a, **_k):
        state["order"].append("broker")
        return state["broker"]

    def decide(_context, env=None):
        state["order"].append("decide")
        outcomes = state["outcomes"]
        return outcomes.pop(0) if len(outcomes) > 1 else outcomes[0]

    monkeypatch.setattr(backend_app, "_paper_loop_inputs", inputs)
    monkeypatch.setattr(paper_broker, "run_broker_pass", broker)
    monkeypatch.setattr("agents.runner.run_paper_loop_pass", decide)
    return state


def statuses(count):
    return [backend_app._paper_loop_tick()["decisions"]["status"] for _ in range(count)]


def test_fills_and_exits_run_before_new_decisions(loop):
    statuses(1)
    assert loop["order"] == ["broker", "decide"]


@pytest.mark.parametrize(
    "bad", [{"status": "error"}, {"status": "ok", "evaluation_errors": 1}]
)
def test_a_failed_decision_is_retried_on_the_same_evidence(loop, bad):
    loop["outcomes"] = [bad, {"status": "ok"}]
    assert statuses(3) == [bad["status"], "ok", "unchanged"]
    assert loop["order"].count("decide") == 2


def test_retries_are_bounded(loop):
    loop["outcomes"] = [{"status": "error"}]
    assert statuses(5) == ["error"] * 3 + ["unchanged"] * 2


def test_decisions_wait_for_the_broker_but_not_forever(loop):
    loop["broker"] = {"no_candles": ["BTC-USD"]}
    assert statuses(5) == ["deferred"] * 3 + ["ok", "unchanged"]


def test_the_timer_starts_even_when_the_feed_cannot(monkeypatch):
    started = []
    monkeypatch.setattr(backend_app, "_PAPER_LOOP_FEED", None)
    monkeypatch.setattr(backend_app, "_is_test_runtime", lambda: False)

    def boom():
        raise RuntimeError("feed")

    monkeypatch.setattr(backend_app, "_start_paper_loop_feed", boom)
    monkeypatch.setattr(
        backend_app, "_maybe_start_paper_loop_ticker", lambda: started.append(1)
    )
    backend_app._maybe_start_paper_loop_feed()
    assert started == [1]


def test_summary_shows_the_signed_in_owner_the_local_loops_ledger(client, monkeypatch):
    monkeypatch.setenv("COINBASE_PAPER_LOOP_ENABLED", "1")
    monkeypatch.delenv("COINBASE_PAPER_LOOP_OWNER_ID", raising=False)
    store.set_mode(-1, "autonomous")
    assert client.get("/api/paper-loop/summary").get_json()["mode"] == "autonomous"
    # Another account's ledger is never substituted.
    store.set_mode(99, "guardian")
    monkeypatch.setenv("COINBASE_PAPER_LOOP_OWNER_ID", "99")
    assert client.get("/api/paper-loop/summary").get_json()["mode"] == "advisory"


def test_long_history_requests_are_paged(monkeypatch):
    calls = []
    monkeypatch.setattr(
        backend_app,
        "_fetch_coinbase_candle_history",
        lambda product, step, pages: calls.append((product, step, pages)) or [],
    )
    backend_app._paper_loop_fetch_candles("BTC-USD", 900, 601)
    assert calls == [("BTC-USD", 900, 3)]


def test_the_configured_kill_switch_reaches_the_broker(monkeypatch, tmp_path):
    import paper_broker

    seen = []
    monkeypatch.setenv("MW_PAPER_EXECUTION_DB", str(tmp_path / "paper.sqlite"))
    monkeypatch.setenv("COINBASE_PAPER_LOOP_ENABLED", "1")
    monkeypatch.setattr(backend_app, "_PAPER_LOOP_FEED", None)
    monkeypatch.setattr(
        paper_broker,
        "run_broker_pass",
        lambda *_a, **kw: seen.append(kw["allow_fills"]) or {},
    )
    backend_app._paper_loop_tick()
    monkeypatch.setenv("COINBASE_PAPER_LOOP_KILL_SWITCH", "1")
    backend_app._paper_loop_tick()
    assert seen == [True, False]


def test_the_mode_switch_controls_the_loop_the_panel_shows(client, monkeypatch):
    monkeypatch.setenv("COINBASE_PAPER_LOOP_ENABLED", "1")
    monkeypatch.delenv("COINBASE_PAPER_LOOP_OWNER_ID", raising=False)
    store.set_mode(-1, "autonomous")
    client.post("/api/execution-agent/mode", json={"mode": "advisory"})
    assert store.get_mode(-1) == "advisory"
    assert client.get("/api/paper-loop/summary").get_json()["mode"] == "advisory"

    ticket = store.stage_ticket(
        -1, {"product_id": "BTC-USD", "side": "buy", "status": "staged_for_approval"}
    )
    listed = client.get("/api/execution-agent/tickets").get_json()["tickets"]
    assert [t["id"] for t in listed] == [ticket["id"]]
    cancelled = client.post(
        "/api/execution-agent/tickets",
        json={"action": "cancel", "ticket_id": ticket["id"]},
    )
    assert cancelled.status_code == 200


def test_the_mode_switch_stays_on_the_owners_ledger_without_the_loop(
    client, monkeypatch
):
    monkeypatch.delenv("COINBASE_PAPER_LOOP_ENABLED", raising=False)
    client.post("/api/execution-agent/mode", json={"mode": "guardian"})
    assert store.get_mode(1) == "guardian" and store.get_mode(-1) == "advisory"


def test_the_panel_reports_the_limits_the_loop_applies(client, monkeypatch):
    monkeypatch.setenv("COINBASE_PAPER_LOOP_ENABLED", "1")
    store.set_mode(-1, "autonomous")
    monkeypatch.setenv("COINBASE_PAPER_LOOP_MODE", "advisory")
    monkeypatch.setenv("COINBASE_PAPER_LOOP_KILL_SWITCH", "1")
    body = client.get("/api/paper-loop/summary").get_json()
    assert body["mode"] == "advisory" and body["kill_switch"] is True


def test_pausing_the_loop_keeps_its_history_visible(client, monkeypatch):
    monkeypatch.delenv("COINBASE_PAPER_LOOP_ENABLED", raising=False)
    store.evaluate_and_record_decision(
        -1,
        "k",
        "BTC-USD",
        lambda _state: {"mode": "advisory", "verdict": "no_setup", "reasons": ["x"]},
        risk_unit_usd=10.0,
    )
    body = client.get("/api/paper-loop/summary").get_json()
    assert body["enabled"] is False and len(body["decisions"]) == 1
