"""Paper decision loop: evidence contract, guardrails, idempotent ledger, runner."""

import sqlite3
import time

import pytest

import paper_decision_loop
import paper_execution_store as store
from agents import runner
from paper_decision_loop import LoopConfig, run_paper_decision_pass
from trade_input_contract import (
    CONTRACT_VERSION,
    chart_read_envelope,
    freshness_rejection,
    structure_posture_envelope,
    validate_envelope,
)

# The current UTC hour, so ledger rows written with time.time() share a day.
T0 = int(time.time() // 3600) * 3600
AS_OF = T0 + 60
NOW = T0 + 120
OWNER = 7


@pytest.fixture(autouse=True)
def paper_db(tmp_path, monkeypatch):
    monkeypatch.setenv("MW_PAPER_EXECUTION_DB", str(tmp_path / "paper.sqlite"))
    for name in (
        "COINBASE_PAPER_LOOP_ENABLED",
        "COINBASE_PAPER_LOOP_MODE",
        "COINBASE_PAPER_LOOP_KILL_SWITCH",
        "COINBASE_PAPER_LOOP_ALLOWLIST",
    ):
        monkeypatch.delenv(name, raising=False)


def _wave(**updates):
    wave = {
        "available": True,
        "bias": "bullish",
        "active_pattern": "abc_in_progress",
        "status": "in_c_zone",
        "higher_tf_trend": "up",
        "outcome_validated": False,
        "wave_points": [{"label": "B", "price": 110}, {"label": "C", "price": 99}],
        "confluence_factors": [{"name": "ema_reclaim", "state": "present"}],
        # [ts, low, high, open, close, volume]; the last bar closes at T0.
        "chart": {
            "candles": [
                [T0 - 7200, 98, 102, 99, 100, 1],
                [T0 - 3600, 99, 103, 101, 102, 1],
            ],
            "granularity_seconds": 3600,
        },
    }
    wave.update(updates)
    return wave


def _envelope(product="BTC-USD", as_of=AS_OF, **wave_updates):
    return chart_read_envelope(
        {"wave_analysis": _wave(**wave_updates)}, product_id=product, as_of_ts=as_of
    )


def _config(**overrides):
    values = {"owner_id": OWNER, "mode": "guardian"}
    values.update(overrides)
    return LoopConfig(**values)


def _pass(envelopes, now=NOW, **config):
    return run_paper_decision_pass(
        envelopes,
        config=_config(**config),
        now=now,
        sentiment_postures={"BTC": "neutral", "ETH": "neutral", "SOL": "neutral"},
    )


def _only(summary):
    assert summary["evaluated"] == 1
    return summary["decisions"][0]


# ── contract ────────────────────────────────────────────────────────────────


def test_chart_read_envelope_carries_v1_contract_and_closed_bar_timestamps():
    env = _envelope()
    assert env["contract_version"] == CONTRACT_VERSION == "trade-evidence-envelope-v1"
    assert env["producer"] == "chart_reader"
    assert env["readiness"] == "ready" and env["failure_reason"] is None
    assert env["evidence_cutoff_ts"] == T0
    assert env["available_at_ts"] == AS_OF
    assert env["expires_at_ts"] == T0 + 3600
    assert env["provenance"]["outcome_validated"] is False
    parsed, errors = validate_envelope(env)
    assert errors == [] and parsed.role == "actionable"


def test_chart_read_envelope_flags_forming_warming_and_stale_reads():
    forming = _envelope(as_of=T0 - 10)
    assert (forming["readiness"], forming["failure_reason"]) == (
        "incomplete",
        "forming_bar_in_read",
    )
    warming = chart_read_envelope(
        {"wave_analysis": {"available": False, "reason": "insufficient_history"}},
        product_id="BTC-USD",
        as_of_ts=AS_OF,
    )
    assert warming["readiness"] == "warming"
    stale = _envelope(as_of=T0 + 3600)
    assert (stale["readiness"], stale["failure_reason"]) == (
        "stale",
        "read_older_than_ttl",
    )


def test_validate_envelope_rejects_broken_contracts():
    env = _envelope()
    env["contract_version"] = "trade-evidence-envelope-v0"
    del env["provenance"]["outcome_validated"]
    env["available_at_ts"] = T0 - 1
    _, errors = validate_envelope(env)
    assert {
        "unsupported_contract_version",
        "outcome_validated_missing",
        "available_before_cutoff",
    } <= set(errors)


def test_freshness_rejection_covers_readiness_availability_and_expiry():
    parsed, _ = validate_envelope(_envelope())
    assert freshness_rejection(parsed, NOW) is None
    assert freshness_rejection(parsed, AS_OF - 1) == "evidence_not_yet_available"
    assert freshness_rejection(parsed, T0 + 3600) == "evidence_expired"


# ── freshness gate ──────────────────────────────────────────────────────────


def test_expired_evidence_is_rejected_and_logged_without_a_ticket():
    decision = _only(_pass([_envelope()], now=T0 + 3600))
    assert decision["verdict"] == "rejected"
    assert decision["reasons"] == ["evidence_expired"]
    assert store.list_tickets(OWNER) == []
    assert store.list_decisions(OWNER)[0]["id"] == decision["id"]


def test_stale_and_incomplete_evidence_never_reaches_ticket_building():
    stale = _only(_pass([_envelope(as_of=T0 + 3600)], now=T0 + 3601))
    forming = _only(_pass([_envelope(as_of=T0 - 10)], now=T0 - 5))
    assert stale["reasons"] == ["evidence_not_ready:stale"]
    assert forming["reasons"] == ["evidence_not_ready:incomplete"]
    assert store.list_tickets(OWNER) == []


# ── idempotency ─────────────────────────────────────────────────────────────


def test_repeated_ticks_on_the_same_cutoff_stage_one_ticket():
    first = _only(_pass([_envelope()]))
    second = _only(_pass([_envelope(as_of=AS_OF + 30)], now=NOW + 60))
    third = _only(_pass([_envelope()], now=NOW + 120))
    assert first["verdict"] == "staged_for_approval"
    assert [second["verdict"], third["verdict"]] == ["duplicate", "duplicate"]
    assert second["reasons"] == ["idempotent_replay"]
    assert second["ticket_id"] == first["ticket_id"]
    assert len(store.list_tickets(OWNER)) == 1
    assert len(store.list_decisions(OWNER)) == 3  # every evaluation is logged


def test_advisory_previews_are_also_deduplicated():
    first = _only(_pass([_envelope()], mode="advisory"))
    again = _only(_pass([_envelope()], mode="advisory"))
    assert (first["verdict"], again["verdict"]) == ("previewed", "duplicate")
    assert store.list_tickets(OWNER) == []


def test_ledger_refuses_a_second_acted_decision_for_one_key():
    _pass([_envelope()])
    with store._connect() as conn, pytest.raises(sqlite3.IntegrityError):
        row = conn.execute("SELECT * FROM paper_execution_decisions").fetchone()
        conn.execute(
            "INSERT INTO paper_execution_decisions(id, owner_id, idempotency_key, evaluated_ts, "
            "mode, verdict, reasons_json, decision_json) VALUES ('x', ?, ?, 0, 'guardian', "
            "'staged_for_approval', '[]', '{}')",
            (OWNER, row["idempotency_key"]),
        )


def test_ledger_can_never_record_a_submitted_order():
    _pass([_envelope()])
    with store._connect() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE paper_execution_decisions SET order_submitted=1")


# ── guardrails ──────────────────────────────────────────────────────────────


def _reserve(product, risk_usd=8.0):
    return store.stage_ticket(
        OWNER,
        {
            "product_id": product,
            "side": "buy",
            "status": "approved_paper",
            "actual_risk_usd": risk_usd,
        },
    )


def test_max_open_positions_blocks_a_new_ticket():
    for product in ("AAA-USD", "BBB-USD", "CCC-USD", "DDD-USD"):
        _reserve(product, risk_usd=0.1)
    decision = _only(_pass([_envelope()], max_daily_loss_r=100))
    assert decision["verdict"] == "rejected"
    assert decision["reasons"] == ["max_open_positions_reached"]
    assert decision["risk"]["open_positions"] == 4


def test_daily_loss_cap_counts_realized_losses_and_open_risk():
    # A -1.5R stop-out today, then one open reservation worth 0.5R: the new
    # 0.82R ticket would take the worst case past -2R.
    loser = store.stage_ticket(
        OWNER,
        {
            "product_id": "AAA-USD",
            "side": "buy",
            "status": "approved_paper",
            "entry_price": 10.0,
            "stop_limit_price": 9.0,
            "base_size": 1.0,
        },
    )
    store.fill_ticket(OWNER, loser["id"], 10.0)
    store.close_position(OWNER, loser["id"], 8.5)
    _reserve("BBB-USD", risk_usd=5.0)
    decision = _only(_pass([_envelope()], cooldown_seconds=0))
    assert decision["reasons"] == ["daily_loss_cap_r_exceeded"]
    assert decision["risk"]["daily_realized_r"] == pytest.approx(-1.5)
    assert decision["risk"]["open_risk_r"] == pytest.approx(0.5)
    assert decision["risk"]["worst_case_daily_r"] < -2


def test_open_risk_alone_can_hit_the_daily_loss_cap():
    _reserve("AAA-USD", risk_usd=10.0)
    _reserve("BBB-USD", risk_usd=10.0)
    decision = _only(_pass([_envelope()]))
    assert decision["reasons"] == ["daily_loss_cap_r_exceeded"]


def test_symbol_cooldown_blocks_a_new_setup_on_a_recently_traded_symbol():
    store.stage_ticket(
        OWNER, {"product_id": "BTC-USD", "side": "buy", "status": "cancelled_paper"}
    )
    decision = _only(_pass([_envelope()]))
    assert decision["reasons"] == ["symbol_cooldown_active"]
    assert (
        _only(_pass([_envelope()], cooldown_seconds=0))["verdict"]
        == "staged_for_approval"
    )


def test_new_candle_on_the_same_symbol_waits_out_the_cooldown():
    assert _only(_pass([_envelope()]))["verdict"] == "staged_for_approval"
    later = chart_read_envelope(
        {
            "wave_analysis": _wave(
                chart={
                    "candles": [
                        [T0 - 3600, 98, 102, 99, 100, 1],
                        [T0, 99, 103, 101, 102, 1],
                    ],
                    "granularity_seconds": 3600,
                }
            )
        },
        product_id="BTC-USD",
        as_of_ts=T0 + 3660,
    )
    decision = _only(_pass([later], now=T0 + 3700))
    assert decision["reasons"] == ["symbol_cooldown_active"]


def test_symbol_allowlist_max_notional_and_min_rr():
    assert _only(_pass([_envelope("DOGE-USD")]))["reasons"] == [
        "symbol_not_allowlisted"
    ]
    assert _only(_pass([_envelope("ETH-USD")], min_rr=5))["reasons"] == [
        "minimum_reward_risk_not_met"
    ]
    # Sizing caps notional at max_order_usd, so lower the cap below the ticket.
    config = _config(max_order_usd=250)
    ticket = paper_decision_loop._build_ticket(
        validate_envelope(_envelope())[0], config, "k"
    )
    reasons, _ = paper_decision_loop._risk_reasons(
        ticket,
        {"open_positions": 0, "daily_realized_r": 0.0, "open_risk_r": 0.0},
        _config(max_order_usd=100),
    )
    assert reasons == ["max_order_usd_exceeded"]


def test_setup_that_does_not_qualify_is_logged_as_no_setup():
    decision = _only(_pass([_envelope(status="awaiting_c_zone")]))
    assert decision["verdict"] == "no_setup"
    assert store.list_tickets(OWNER) == []


# ── mode boundaries ─────────────────────────────────────────────────────────


def test_kill_switch_rejects_before_anything_else():
    decision = _only(_pass([_envelope()], kill_switch=True, mode="autonomous"))
    assert decision["reasons"] == ["kill_switch_engaged"]
    assert store.list_tickets(OWNER) == []


def test_advisory_mode_previews_only():
    decision = _only(_pass([_envelope()], mode="advisory"))
    assert decision["verdict"] == "previewed"
    assert decision["ticket_preview"]["status"] == "preview_only"
    assert "ticket_id" not in decision
    assert store.list_tickets(OWNER) == []


def test_guardian_mode_stages_pending_approval():
    decision = _only(_pass([_envelope()], mode="guardian"))
    (ticket,) = store.list_tickets(OWNER)
    assert decision["verdict"] == "staged_for_approval"
    assert ticket["status"] == "staged_for_approval"
    assert ticket["id"] == decision["ticket_id"]


def test_autonomous_mode_auto_approves_within_limits():
    decision = _only(_pass([_envelope()], mode="autonomous"))
    (ticket,) = store.list_tickets(OWNER)
    assert decision["verdict"] == "auto_approved_paper"
    assert ticket["status"] == "auto_approved_autonomous"


def test_autonomous_mode_still_honours_the_execution_agent_circuit_breaker():
    summary = run_paper_decision_pass(
        [_envelope()],
        config=_config(mode="autonomous"),
        now=NOW,
        sentiment_postures={},
    )
    decision = _only(summary)
    assert decision["verdict"] == "rejected"
    assert decision["reasons"] == ["circuit_breaker:sentiment_posture_unavailable"]
    assert store.list_tickets(OWNER) == []


def test_mode_defaults_to_the_owners_stored_mode():
    store.set_mode(OWNER, "advisory")
    summary = run_paper_decision_pass([_envelope()], config=_config(mode=None), now=NOW)
    assert summary["mode"] == "advisory"
    assert _only(summary)["verdict"] == "previewed"


# ── producers ───────────────────────────────────────────────────────────────


def test_shadow_radar_slot_is_logged_but_never_staged():
    shadow = {
        "contract_version": CONTRACT_VERSION,
        "product_id": "BTC-USD",
        "producer": "instant_radar_forecast",
        "producer_version": "radar-shadow-0",
        "evidence_cutoff_ts": T0,
        "available_at_ts": AS_OF,
        "expires_at_ts": T0 + 900,
        "readiness": "ready",
        "failure_reason": None,
        "provenance": {"outcome_validated": False},
        "payload": {"score": 0.9},
    }
    decision = _only(_pass([shadow], mode="autonomous"))
    assert decision["verdict"] == "shadow_only"
    assert store.list_tickets(OWNER) == []


def test_structure_posture_rides_along_as_context_only():
    structure = {
        "posture": {"key": "reclaiming_zone"},
        "trend_4h": "up",
        "reads": {"1h": {"active_pattern": "abc_in_progress"}},
        "outcome_validated": False,
    }
    context = structure_posture_envelope(
        structure, product_id="BTC-USD", as_of_ts=AS_OF
    )
    assert context["readiness"] == "ready"
    summary = _pass([context, _envelope()])
    decision = _only(summary)
    assert summary["context_envelopes"] == 1
    assert decision["context"][0]["posture"] == "reclaiming_zone"
    assert decision["context"][0]["fresh"] is True


# ── clean staging ───────────────────────────────────────────────────────────


def test_valid_chart_read_setup_stages_a_clean_paper_ticket():
    summary = _pass([_envelope()])
    decision = _only(summary)
    (ticket,) = store.list_tickets(OWNER)
    assert summary["order_submitted"] is False and summary["paper"] is True
    assert summary["staged_ticket_ids"] == [ticket["id"]]
    assert decision["order_submitted"] is False
    assert ticket["order_submitted"] is False and ticket["paper"] is True
    assert ticket["source"] == "paper_decision_loop"
    assert ticket["decision_id"] == decision["id"]
    assert ticket["evidence_cutoff_ts"] == T0
    assert ticket["outcome_validated"] is False
    assert (
        ticket["entry_price"],
        ticket["stop_limit_price"],
        ticket["target_price"],
    ) == (102, 98.6535, 110)
    assert ticket["notional_usd"] <= 250
    assert ticket["rr_planned"] >= 1.5
    assert ticket["payload_preview"]["dry_run"] is True
    assert (
        ticket["payload_preview"]["payload"]["client_order_id"]
        == ticket["client_order_id"]
    )
    assert decision["risk"]["candidate_risk_r"] == pytest.approx(0.82, abs=0.01)


def test_client_order_id_is_deterministic_per_setup():
    parsed = validate_envelope(_envelope())[0]
    key = paper_decision_loop.idempotency_key(OWNER, parsed)
    assert key == paper_decision_loop.idempotency_key(
        OWNER, validate_envelope(_envelope(as_of=AS_OF + 5))[0]
    )
    a = paper_decision_loop._build_ticket(parsed, _config(), key)
    b = paper_decision_loop._build_ticket(parsed, _config(), key)
    assert a["client_order_id"] == b["client_order_id"]


# ── runner ──────────────────────────────────────────────────────────────────


class _Store:
    def begin_run(self, *args, **kwargs):
        return 1

    def record_observations(self, run_id, observations):
        return len(observations)

    def finish_run(self, *args, **kwargs):
        pass


def test_runner_leaves_the_paper_loop_off_by_default():
    result = runner.run_once(
        {"trade_evidence": [_envelope()], "now_ts": NOW}, store=_Store(), agents=[]
    )
    assert "paper_decision_loop" not in result
    assert store.list_decisions(OWNER) == []


def test_runner_runs_the_paper_loop_when_enabled(monkeypatch):
    monkeypatch.setenv("COINBASE_PAPER_LOOP_ENABLED", "1")
    monkeypatch.setenv("COINBASE_PAPER_LOOP_OWNER_ID", str(OWNER))
    monkeypatch.setenv("COINBASE_PAPER_LOOP_MODE", "guardian")
    context = {"trade_evidence": [_envelope()], "now_ts": NOW}
    first = runner.run_once(context, store=_Store(), agents=[])["paper_decision_loop"]
    second = runner.run_once(context, store=_Store(), agents=[])["paper_decision_loop"]
    assert first["verdicts"] == {"staged_for_approval": 1}
    assert second["verdicts"] == {"duplicate": 1}
    assert first["order_submitted"] is False
    assert "decisions" not in first
    assert len(store.list_tickets(OWNER)) == 1


def test_runner_reports_idle_and_errors_without_raising(monkeypatch):
    monkeypatch.setenv("COINBASE_PAPER_LOOP_ENABLED", "true")
    idle = runner.run_once({}, store=_Store(), agents=[])["paper_decision_loop"]
    assert idle["status"] == "idle"

    def boom(*args, **kwargs):
        raise RuntimeError("ledger offline")

    monkeypatch.setattr(paper_decision_loop, "run_paper_decision_pass", boom)
    failed = runner.run_once(
        {"trade_evidence": [_envelope()]}, store=_Store(), agents=[]
    )
    assert failed["paper_decision_loop"]["status"] == "error"
    assert failed["status"] == "ok"
