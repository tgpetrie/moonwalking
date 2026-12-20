"""Paper decision loop: evidence contract, guardrails, idempotent ledger, runner."""

import sqlite3
import threading
import time

import pytest

import paper_decision_loop
import paper_execution_store as store
from agents import runner
from coinbase_execution_agent import CoinbaseExecutionAgent
from paper_decision_loop import (
    LoopConfig,
    LoopConfigError,
    round_trip_cost_r,
    run_paper_decision_pass,
)
from trade_input_contract import (
    CONTRACT_VERSION,
    TIMEFRAME_SECONDS,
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
R_USD = 10.0  # one account R: $1000 equity x 1% risk per trade


@pytest.fixture(autouse=True)
def paper_db(tmp_path, monkeypatch):
    monkeypatch.setenv("MW_PAPER_EXECUTION_DB", str(tmp_path / "paper.sqlite"))
    for name in (
        "COINBASE_PAPER_LOOP_ENABLED",
        "COINBASE_PAPER_LOOP_MODE",
        "COINBASE_PAPER_LOOP_KILL_SWITCH",
        "COINBASE_PAPER_LOOP_ALLOWLIST",
        "COINBASE_PAPER_LOOP_OWNER_ID",
    ):
        monkeypatch.delenv(name, raising=False)


def _candles(cutoff, step=3600):
    # [ts, low, high, open, close, volume]; the newest bar closes at ``cutoff``.
    return [
        [cutoff - 2 * step, 98, 102, 99, 100, 1],
        [cutoff - step, 99, 103, 101, 102, 1],
    ]


def _wave(cutoff=T0, step=3600, **updates):
    wave = {
        "available": True,
        "bias": "bullish",
        "active_pattern": "abc_in_progress",
        "status": "in_c_zone",
        "higher_tf_trend": "up",
        "outcome_validated": False,
        "wave_points": [{"label": "B", "price": 110}, {"label": "C", "price": 99}],
        "confluence_factors": [{"name": "ema_reclaim", "state": "present"}],
        "chart": {"candles": _candles(cutoff, step), "granularity_seconds": step},
    }
    wave.update(updates)
    return wave


def _envelope(product="BTC-USD", as_of=AS_OF, cutoff=T0, timeframe="1h", **wave):
    step = TIMEFRAME_SECONDS[timeframe]
    return chart_read_envelope(
        {"wave_analysis": _wave(cutoff, step, **wave)},
        product_id=product,
        as_of_ts=as_of,
        timeframe=timeframe,
    )


def _config(**overrides):
    values = {"owner_id": OWNER, "mode": None}
    values.update(overrides)
    return LoopConfig(**values)


POSTURES = {"BTC": "neutral", "ETH": "neutral", "SOL": "neutral"}


def _pass(envelopes, now=NOW, mode="guardian", store_module=None, **config):
    if mode is not None:
        store.set_mode(OWNER, mode)
    return run_paper_decision_pass(
        envelopes,
        config=_config(**config),
        now=now,
        store=store_module,
        sentiment_postures=POSTURES,
    )


def _only(summary):
    assert summary["evaluated"] == 1
    return summary["decisions"][0]


def _metrics(now=NOW):
    with store._connect() as conn:
        return store._loop_risk_metrics(conn, OWNER, now, R_USD)


def _ticket(ticket_id):
    return next(t for t in store.list_tickets(OWNER) if t["id"] == ticket_id)


# ── contract ────────────────────────────────────────────────────────────────


def test_chart_read_envelope_carries_v1_contract_and_closed_bar_timestamps():
    env = _envelope()
    assert env["contract_version"] == CONTRACT_VERSION == "trade-evidence-envelope-v1"
    assert env["producer"] == "chart_reader"
    assert env["payload"]["setup_kind"] == "1h_wave_c_reclaim"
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
    assert forming["evidence_cutoff_ts"] is None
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


# ── candle closure and one-candle TTL (finding 3 and 8) ─────────────────────

# Aligned to every timeframe below, so each one's grid lines up on it.
C = int(time.time() // 14400) * 14400


@pytest.mark.parametrize("timeframe", ["15m", "1h", "4h"])
def test_candle_close_and_expiry_boundaries(timeframe):
    step = TIMEFRAME_SECONDS[timeframe]
    # One second before the newest bar closes, it is still forming.
    assert _envelope(as_of=C - 1, cutoff=C, timeframe=timeframe)["readiness"] == (
        "incomplete"
    )
    # Exactly at the close the read is ready and good for one candle.
    env = _envelope(as_of=C, cutoff=C, timeframe=timeframe)
    parsed, errors = validate_envelope(env)
    assert errors == []
    assert (parsed.evidence_cutoff_ts, parsed.expires_at_ts) == (C, C + step)
    assert parsed.payload["setup_kind"] == f"{timeframe}_wave_c_reclaim"
    assert freshness_rejection(parsed, C) is None
    assert freshness_rejection(parsed, C + step - 1) is None
    assert freshness_rejection(parsed, C + step) == "evidence_expired"
    assert _envelope(as_of=C + step, cutoff=C, timeframe=timeframe)["readiness"] == (
        "stale"
    )


@pytest.mark.parametrize("timeframe", ["15m", "1h", "4h"])
def test_validation_reconciles_timestamps_against_payload_candles(timeframe):
    step = TIMEFRAME_SECONDS[timeframe]

    def errors(mutate):
        env = _envelope(as_of=C, cutoff=C, timeframe=timeframe)
        mutate(env)
        return set(validate_envelope(env)[1])

    def longer_ttl(env):
        env["expires_at_ts"] = C + step + 1

    def early_cutoff(env):
        env["evidence_cutoff_ts"] = C - step
        env["expires_at_ts"] = C

    def misaligned(env):
        for candle in env["payload"]["wave_analysis"]["chart"]["candles"]:
            candle[0] += 1

    def wrong_granularity(env):
        env["payload"]["wave_analysis"]["chart"]["granularity_seconds"] = step * 2

    def wrong_setup(env):
        other = "4h" if timeframe != "4h" else "1h"
        env["payload"]["setup_kind"] = f"{other}_wave_c_reclaim"

    def wrong_timeframe(env):
        env["payload"]["timeframe"] = "7m"

    def forming_candle(env):
        # A bar opening at the claimed cutoff has not closed yet.
        env["payload"]["wave_analysis"]["chart"]["candles"].append(
            [C, 99, 103, 101, 102, 1]
        )

    def no_candles(env):
        env["payload"]["wave_analysis"]["chart"]["candles"] = []

    assert "ttl_exceeds_one_candle" in errors(longer_ttl)
    assert "cutoff_mismatch_with_candles" in errors(early_cutoff)
    assert "candle_not_aligned" in errors(misaligned)
    assert "granularity_mismatch" in errors(wrong_granularity)
    assert "setup_timeframe_mismatch" in errors(wrong_setup)
    assert "timeframe_not_canonical" in errors(wrong_timeframe)
    assert {"forming_candle_at_cutoff", "cutoff_mismatch_with_candles"} <= errors(
        forming_candle
    )
    assert "payload_candles_missing" in errors(no_candles)


def test_loop_rejects_an_envelope_whose_ttl_was_stretched():
    env = _envelope()
    env["expires_at_ts"] = T0 + 7200
    decision = _only(_pass([env], now=T0 + 5000))
    assert decision["reasons"] == ["invalid_envelope:ttl_exceeds_one_candle"]
    assert store.list_tickets(OWNER) == []


@pytest.mark.parametrize("timeframe", ["15m", "4h"])
def test_non_1h_reads_are_valid_but_never_build_the_1h_setup(timeframe):
    decision = _only(_pass([_envelope(as_of=C, cutoff=C, timeframe=timeframe)], C))
    assert decision["verdict"] == "no_setup"


def test_1h_setup_stages_at_the_close_and_expires_one_candle_later():
    env = _envelope(as_of=C, cutoff=C)
    assert _only(_pass([env], now=C))["verdict"] == "staged_for_approval"
    late = _envelope("ETH-USD", as_of=C, cutoff=C)
    assert _only(_pass([late], now=C + 3600))["reasons"] == ["evidence_expired"]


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


# ── concurrency (finding 8) ─────────────────────────────────────────────────


class _SlowFirstStore:
    """Delegates to the real store; the first evaluation holds its write lock.

    Every call opens its own SQLite connection, so the two threads race
    through independent connections exactly as two scheduled passes would.
    """

    def __init__(self):
        self.entered = threading.Event()
        self._first = threading.Lock()

    def __getattr__(self, name):
        return getattr(store, name)

    def evaluate_and_record_decision(self, *args, **kwargs):
        evaluator = args[3]
        hold = self._first.acquire(blocking=False)

        def slow(state):
            if hold:
                self.entered.set()
                time.sleep(0.4)  # inside BEGIN IMMEDIATE
            return evaluator(state)

        return store.evaluate_and_record_decision(*args[:3], slow, *args[4:], **kwargs)


def _race(envelope_a, envelope_b):
    racing = _SlowFirstStore()
    results = {}

    def run(name, env):
        results[name] = _only(
            run_paper_decision_pass(
                [env],
                config=_config(),
                now=NOW,
                store=racing,
                sentiment_postures=POSTURES,
            )
        )

    store.set_mode(OWNER, "guardian")
    first = threading.Thread(target=run, args=("a", envelope_a))
    first.start()
    assert racing.entered.wait(5)
    second = threading.Thread(target=run, args=("b", envelope_b))
    second.start()
    first.join(10)
    second.join(10)
    return results["a"], results["b"]


def test_two_connections_racing_the_same_key_stage_once():
    a, b = _race(_envelope(), _envelope(as_of=AS_OF + 1))
    assert a["verdict"] == "staged_for_approval"
    assert b["verdict"] == "duplicate"
    assert b["ticket_id"] == a["ticket_id"]
    assert len(store.list_tickets(OWNER)) == 1


def test_two_connections_racing_for_the_last_risk_budget():
    # 1R is already reserved; each 0.82R setup fits alone, not both.
    store.stage_ticket(
        OWNER,
        {
            "product_id": "AAA-USD",
            "side": "buy",
            "status": "approved_paper",
            "entry_price": 10.0,
            "stop_limit_price": 9.0,
            "base_size": 10.0,
            "actual_risk_usd": 10.0,
        },
    )
    a, b = _race(_envelope("BTC-USD"), _envelope("ETH-USD"))
    assert a["verdict"] == "staged_for_approval"
    assert b["verdict"] == "rejected"
    assert b["reasons"] == ["daily_loss_cap_r_exceeded"]
    assert b["risk"]["open_risk_r"] == pytest.approx(1.82, abs=0.01)
    assert len(store.list_tickets(OWNER)) == 2  # the reservation and one setup


# ── guardrails ──────────────────────────────────────────────────────────────


def _reserve(product, risk_usd=8.0, **extra):
    # Entry 10, stop 9: a base size equal to the risk gives exactly risk_usd.
    return store.stage_ticket(
        OWNER,
        {
            "product_id": product,
            "side": "buy",
            "status": "approved_paper",
            "entry_price": 10.0,
            "stop_limit_price": 9.0,
            "base_size": risk_usd,
            "actual_risk_usd": risk_usd,
            **extra,
        },
    )


def _realize(product, *, size, exit_price, closed_at, entry=10.0, stop=9.0):
    ticket = store.stage_ticket(
        OWNER,
        {
            "product_id": product,
            "side": "buy",
            "status": "approved_paper",
            "entry_price": entry,
            "stop_limit_price": stop,
            "base_size": size,
        },
    )
    store.fill_ticket(OWNER, ticket["id"], entry, now=closed_at - 60)
    return store.close_position(OWNER, ticket["id"], exit_price, now=closed_at)


def test_max_open_positions_blocks_a_new_ticket():
    for product in ("AAA-USD", "BBB-USD", "CCC-USD", "DDD-USD"):
        _reserve(product, risk_usd=0.1)
    decision = _only(_pass([_envelope()], max_daily_loss_r=100))
    assert decision["verdict"] == "rejected"
    assert decision["reasons"] == ["max_open_positions_reached"]
    assert decision["risk"]["open_positions"] == 4


def test_daily_loss_cap_uses_one_account_r_for_realized_and_open_risk():
    # $15 lost today on a trade that risked $6: -2.5R for that trade, but
    # -1.5 account R. Plus a $5 reservation (0.5R) and the new $8.20 setup.
    closed = _realize("AAA-USD", size=6.0, exit_price=7.5, closed_at=NOW - 30)
    assert closed["realized_r"] == pytest.approx(-2.5)  # per-trade, analytics only
    _reserve("BBB-USD", risk_usd=5.0)
    decision = _only(_pass([_envelope()]))
    risk = decision["risk"]
    assert decision["reasons"] == ["daily_loss_cap_r_exceeded"]
    assert risk["daily_realized_usd"] == pytest.approx(-15.0)
    assert risk["daily_realized_r"] == pytest.approx(-1.5)
    assert risk["open_risk_usd"] == pytest.approx(5.0)
    assert risk["open_risk_r"] == pytest.approx(0.5)
    assert risk["worst_case_daily_usd"] == pytest.approx(-15 - 5 - 8.2, abs=0.01)
    assert risk["worst_case_daily_r"] == pytest.approx(-2.82, abs=0.01)


def test_a_small_trade_with_a_large_r_multiple_does_not_trip_the_cap():
    # $6 lost on a $2-risk trade is -3R for that trade but only -0.6 account
    # R; with the new 0.82R setup the worst case is -1.42R, inside 2R.
    _realize("AAA-USD", size=2.0, exit_price=7.0, closed_at=NOW - 30)
    decision = _only(_pass([_envelope()]))
    assert decision["verdict"] == "staged_for_approval"
    assert decision["risk"]["daily_realized_r"] == pytest.approx(-0.6)
    assert decision["risk"]["worst_case_daily_r"] == pytest.approx(-1.42, abs=0.01)


def test_open_risk_alone_can_hit_the_daily_loss_cap():
    _reserve("AAA-USD", risk_usd=10.0)
    _reserve("BBB-USD", risk_usd=10.0)
    decision = _only(_pass([_envelope()]))
    assert decision["reasons"] == ["daily_loss_cap_r_exceeded"]


def test_realized_losses_count_from_utc_midnight():
    midnight = int(time.time() // 86400) * 86400
    # $8 = 0.8R each. Only the loss at 00:00:00 belongs to the new day.
    _realize("AAA-USD", size=8.0, exit_price=9.0, closed_at=midnight - 1)
    _realize("BBB-USD", size=8.0, exit_price=9.0, closed_at=midnight)
    assert _metrics(midnight - 1)["daily_realized_usd"] == pytest.approx(-8.0)
    assert _metrics(midnight)["daily_realized_usd"] == pytest.approx(-8.0)
    assert _metrics(midnight + 86399)["daily_realized_usd"] == pytest.approx(-8.0)
    assert _metrics(midnight + 86400)["daily_realized_usd"] == 0
    # Counting both would give -1.6 - 0.82 = -2.42R and reject the setup.
    env = _envelope(as_of=midnight + 30, cutoff=midnight)
    decision = _only(_pass([env], now=midnight + 60))
    assert decision["verdict"] == "staged_for_approval"
    assert decision["risk"]["daily_realized_r"] == pytest.approx(-0.8)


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


@pytest.mark.parametrize(
    "status", ["blocked_by_circuit_breaker", "rejected", "preview_only"]
)
def test_rejected_manual_attempts_never_start_a_cooldown(status):
    store.stage_ticket(
        OWNER, {"product_id": "BTC-USD", "side": "buy", "status": status}
    )
    assert _only(_pass([_envelope()]))["verdict"] == "staged_for_approval"


def test_new_candle_on_the_same_symbol_waits_out_the_cooldown():
    assert _only(_pass([_envelope()]))["verdict"] == "staged_for_approval"
    later = _envelope(as_of=T0 + 3660, cutoff=T0 + 3600)
    decision = _only(_pass([later], now=T0 + 3700))
    assert decision["reasons"] == ["symbol_cooldown_active"]


def test_cancelling_releases_reserved_risk_but_keeps_the_cooldown():
    staged = _only(_pass([_envelope("BTC-USD")]))
    assert _metrics()["open_positions"] == 1
    assert _metrics()["open_risk_usd"] == pytest.approx(8.2, abs=0.01)
    store.cancel_ticket(OWNER, staged["ticket_id"])
    assert _metrics()["open_positions"] == 0
    assert _metrics()["open_risk_usd"] == 0
    eth = _only(_pass([_envelope("ETH-USD")]))
    assert eth["verdict"] == "staged_for_approval"
    assert eth["risk"]["open_positions"] == 0
    # The cancelled BTC ticket was staged, so BTC still cools down.
    later = _envelope(as_of=T0 + 3660, cutoff=T0 + 3600)
    assert _only(_pass([later], now=T0 + 3700))["reasons"] == ["symbol_cooldown_active"]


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
        {
            "open_positions": 0,
            "daily_realized_usd": 0.0,
            "open_risk_usd": 0.0,
        },
        _config(max_order_usd=100),
    )
    assert reasons == ["max_order_usd_exceeded"]


# ── unrounded reward:risk (finding 5) ───────────────────────────────────────

# Entry 102, stop limit 98.6535: a 107.0064 target is 1.49601R, shown as 1.5.
_JUST_UNDER = [{"label": "B", "price": 107.0064}, {"label": "C", "price": 99}]


def test_min_rr_compares_the_unrounded_reward_risk():
    decision = _only(_pass([_envelope(wave_points=_JUST_UNDER)]))
    assert decision["reasons"] == ["minimum_reward_risk_not_met"]
    assert decision["ticket_preview"]["rr_planned"] == 1.5  # display only
    assert decision["risk"]["rr_exact"] == pytest.approx(1.49601, abs=1e-5)
    assert store.list_tickets(OWNER) == []


def test_round_trip_cost_is_recorded_and_only_capped_when_asked(monkeypatch):
    for name in ("MW_CYCLE_FEE_BPS", "MW_CYCLE_SLIPPAGE_BPS"):
        monkeypatch.delenv(name, raising=False)
    # 0.30% fee and 0.10% slippage each way on entry 102, stop limit 98.6535.
    expected = 0.008 * 102 / (102 - 98.6535)
    decision = _only(_pass([_envelope()], mode="advisory"))
    assert decision["verdict"] == "previewed"
    assert decision["risk"]["round_trip_cost_r"] == pytest.approx(expected, abs=1e-4)
    assert decision["risk"]["max_cost_r"] is None

    blocked = _only(_pass([_envelope()], max_cost_r=0.20))
    assert blocked["reasons"] == ["round_trip_cost_r_exceeded"]
    assert store.list_tickets(OWNER) == []
    allowed = _only(_pass([_envelope()], max_cost_r=0.25))
    assert allowed["verdict"] == "staged_for_approval"


def test_cost_cap_setting_is_off_by_default_and_validated():
    name = "COINBASE_PAPER_LOOP_MAX_COST_R"
    assert LoopConfig.from_env({}).max_cost_r is None
    assert LoopConfig.from_env({name: "0.2"}).max_cost_r == 0.2
    for bad in ("0", "-1", "nan", "lots"):
        with pytest.raises(LoopConfigError):
            LoopConfig.from_env({name: bad})


def test_a_four_percent_stop_is_exactly_at_the_agreed_cap(monkeypatch):
    for name in ("MW_CYCLE_FEE_BPS", "MW_CYCLE_SLIPPAGE_BPS"):
        monkeypatch.delenv(name, raising=False)
    ticket = {"entry_price": 100.0, "stop_limit_price": 96.0}
    assert round_trip_cost_r(ticket) == pytest.approx(0.20)
    assert round_trip_cost_r({"entry_price": 100.0}) is None
    assert round_trip_cost_r({"entry_price": 96.0, "stop_limit_price": 100.0}) is None


def test_execution_agent_breaker_also_uses_the_unrounded_reward_risk():
    ticket = {
        "product_id": "BTC-USD",
        "side": "buy",
        "entry_price": 102.0,
        "stop_limit_price": 98.6535,
        "target_price": 107.0064,
        "rr_planned": 1.5,  # a rounded or caller-supplied value is not trusted
        "base_size": 2.0,
    }
    observation = CoinbaseExecutionAgent().run(
        {
            "mode": "autonomous",
            "trade_intents": [ticket],
            "open_positions": 0,
            "daily_realized_r": 0,
            "sentiment_posture": "neutral",
        }
    )[0]
    result = observation.evidence["ticket"]
    assert result["status"] == "blocked_by_circuit_breaker"
    assert result["block_reasons"] == ["minimum_reward_risk_not_met"]


def test_setup_that_does_not_qualify_is_logged_as_no_setup():
    decision = _only(_pass([_envelope(status="awaiting_c_zone")]))
    assert decision["verdict"] == "no_setup"
    assert store.list_tickets(OWNER) == []


# ── reservation expiry (finding 2) ──────────────────────────────────────────


def test_expired_guardian_ticket_releases_risk_and_cannot_be_approved():
    staged = _only(_pass([_envelope("BTC-USD")]))
    ticket_id = staged["ticket_id"]
    expiry = T0 + 3600
    assert _ticket(ticket_id)["evidence_expires_at_ts"] == expiry
    with pytest.raises(ValueError, match="expired"):
        store.approve_ticket(OWNER, ticket_id, now=expiry)
    assert _metrics(expiry - 1)["open_positions"] == 1
    assert _metrics(expiry)["open_positions"] == 0  # excluded at expiry

    # The next pass transitions it inside its transaction.
    eth = _envelope("ETH-USD", as_of=expiry + 30, cutoff=expiry)
    decision = _only(_pass([eth], now=expiry + 60))
    assert decision["expired_ticket_ids"] == [ticket_id]
    assert decision["risk"]["open_positions"] == 0
    assert decision["risk"]["open_risk_usd"] == 0
    assert _ticket(ticket_id)["status"] == "expired_paper"
    with pytest.raises(ValueError):
        store.approve_ticket(OWNER, ticket_id, now=expiry + 61)


def test_expired_ticket_cannot_be_filled_even_after_approval():
    staged = _only(_pass([_envelope("BTC-USD")]))
    ticket_id = staged["ticket_id"]
    store.approve_ticket(OWNER, ticket_id, now=NOW + 1)
    with pytest.raises(ValueError, match="expired"):
        store.fill_ticket(OWNER, ticket_id, 101.0, now=T0 + 3600)
    filled = store.fill_ticket(OWNER, ticket_id, 101.0, now=T0 + 3599)
    assert filled["status"] == "filled_paper"


def test_expired_autonomous_ticket_cannot_be_filled():
    staged = _only(_pass([_envelope("BTC-USD")], mode="autonomous"))
    assert staged["verdict"] == "auto_approved_paper"
    with pytest.raises(ValueError, match="expired"):
        store.fill_ticket(OWNER, staged["ticket_id"], 101.0, now=T0 + 3600)


def test_manual_tickets_without_evidence_expiry_are_unaffected():
    manual = _reserve("AAA-USD", risk_usd=4.0)
    assert _metrics(NOW + 10**7)["open_positions"] == 1
    assert store.ticket_expired(manual, NOW + 10**7) is False


# ── mode boundaries and in-transaction mode (finding 4) ─────────────────────


def test_kill_switch_rejects_before_anything_else():
    decision = _only(_pass([_envelope()], kill_switch=True, mode="autonomous"))
    assert decision["reasons"] == ["kill_switch_engaged"]
    assert store.list_tickets(OWNER) == []


def test_stored_kill_switch_rejects():
    store.set_loop_kill_switch(OWNER, True)
    decision = _only(_pass([_envelope()], mode="autonomous"))
    assert decision["reasons"] == ["kill_switch_engaged"]
    store.set_loop_kill_switch(OWNER, False)
    assert _only(_pass([_envelope()]))["verdict"] == "staged_for_approval"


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
    store.set_mode(OWNER, "autonomous")
    summary = run_paper_decision_pass(
        [_envelope()], config=_config(), now=NOW, sentiment_postures={}
    )
    decision = _only(summary)
    assert decision["verdict"] == "rejected"
    assert decision["reasons"] == ["circuit_breaker:sentiment_posture_unavailable"]
    assert store.list_tickets(OWNER) == []


def test_unset_owner_mode_is_advisory():
    summary = run_paper_decision_pass([_envelope()], config=_config(), now=NOW)
    assert summary["mode"] == "advisory"
    assert _only(summary)["verdict"] == "previewed"


@pytest.mark.parametrize(
    "stored,ceiling,verdict",
    [
        ("autonomous", "guardian", "staged_for_approval"),
        ("guardian", "autonomous", "staged_for_approval"),
        ("advisory", "autonomous", "previewed"),
        ("autonomous", "advisory", "previewed"),
    ],
)
def test_configured_mode_is_only_a_ceiling_on_the_stored_mode(stored, ceiling, verdict):
    store.set_mode(OWNER, stored)
    summary = run_paper_decision_pass(
        [_envelope()],
        config=_config(mode=ceiling),
        now=NOW,
        sentiment_postures=POSTURES,
    )
    assert _only(summary)["verdict"] == verdict


class _SwitchAfterFirst:
    """Changes the owner's controls between two evaluations of one pass."""

    def __init__(self, switch):
        self.switch = switch
        self.calls = 0

    def __getattr__(self, name):
        return getattr(store, name)

    def evaluate_and_record_decision(self, *args, **kwargs):
        if self.calls == 1:
            self.switch()
        self.calls += 1
        return store.evaluate_and_record_decision(*args, **kwargs)


def test_switching_to_advisory_mid_pass_stops_staging_immediately():
    switching = _SwitchAfterFirst(lambda: store.set_mode(OWNER, "advisory"))
    summary = _pass(
        [_envelope("BTC-USD"), _envelope("ETH-USD")],
        mode="autonomous",
        store_module=switching,
    )
    btc, eth = summary["decisions"]
    assert btc["verdict"] == "auto_approved_paper"
    assert (eth["mode"], eth["verdict"]) == ("advisory", "previewed")
    assert len(store.list_tickets(OWNER)) == 1


def test_engaging_the_kill_switch_mid_pass_stops_staging_immediately():
    switching = _SwitchAfterFirst(lambda: store.set_loop_kill_switch(OWNER, True))
    summary = _pass(
        [_envelope("BTC-USD"), _envelope("ETH-USD")],
        mode="guardian",
        store_module=switching,
    )
    btc, eth = summary["decisions"]
    assert btc["verdict"] == "staged_for_approval"
    assert eth["reasons"] == ["kill_switch_engaged"]


# ── malformed input (finding 6) ─────────────────────────────────────────────


def test_malformed_timestamps_are_logged_and_do_not_stop_the_batch():
    bad = _envelope("ETH-USD")
    bad["evidence_cutoff_ts"] = {"not": "a timestamp"}
    bad["available_at_ts"] = float("nan")
    bad["producer"] = {"nested": True}
    bad["product_id"] = ["ETH-USD"]
    summary = _pass([bad, "not even a mapping", _envelope("BTC-USD")])
    bad_decision, garbage, good = summary["decisions"]
    assert bad_decision["verdict"] == "rejected"
    assert "invalid_envelope:evidence_cutoff_ts_invalid" in bad_decision["reasons"]
    assert bad_decision["envelope"]["evidence_cutoff_ts"] is None
    assert bad_decision["envelope"]["producer"] is None
    assert garbage["reasons"] == ["invalid_envelope:envelope_not_a_mapping"]
    assert good["verdict"] == "staged_for_approval"
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT evidence_cutoff_ts, available_at_ts, producer, product_id "
            "FROM paper_execution_decisions WHERE verdict='rejected'"
        ).fetchall()
    assert [tuple(row) for row in rows] == [(None, None, None, None)] * 2


def test_no_setup_records_the_exact_conditions_that_failed():
    decision = _only(_pass([_envelope(bias="bearish", status="awaiting_c_zone")]))
    assert decision["verdict"] == "no_setup"
    assert decision["reasons"] == [
        "setup_conditions_not_met",
        "setup:bias_not_bullish",
        "setup:not_in_c_zone",
    ]
    assert store.list_decisions(OWNER)[0]["reasons"] == decision["reasons"]


def test_every_decision_keeps_the_sentiment_reading_it_was_judged_against(
    monkeypatch,
):
    def run(posture, snapshot, envelope=None, now=NOW):
        summary = run_paper_decision_pass(
            [envelope or _envelope(bias="bearish")],
            config=_config(),
            now=now,
            sentiment_postures={"BTC-USD": posture} if posture else {},
            sentiment_snapshots={"BTC-USD": snapshot} if snapshot else None,
        )
        assert store.list_decisions(OWNER, limit=1)[0]["sentiment"] == (
            _only(summary)["sentiment"]
        )
        return _only(summary)["sentiment"]

    used = run("quiet", {"sources": {"news:a": "ok"}, "withheld_because": []})
    assert used["posture_used"] == "quiet" and used["withheld_because"] == []
    assert used["sources"] == {"news:a": "ok"}
    held = run(None, {"withheld_because": ["source:news:a:stale"]})
    assert held["posture_used"] is None
    assert held["withheld_because"] == ["source:news:a:stale"]
    # Trusted when read, lapsed by the time the ledger lock was held.
    lapsed = run({"key": "quiet", "expires_at_ts": NOW - 1}, {"withheld_because": []})
    assert lapsed["posture_used"] is None
    assert lapsed["withheld_because"] == ["expired_before_decision"]
    assert run(None, None)["withheld_because"] == ["not_supplied"]

    def explode(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(paper_decision_loop, "_build_ticket", explode)
    failed = run("quiet", {"sources": {"news:a": "ok"}})
    assert failed["sources"] == {"news:a": "ok"}
    assert failed["posture_used"] == "quiet" and failed["withheld_because"] == []


def test_a_rejected_envelope_keeps_the_reading_for_the_product_it_names():
    bad = {**_envelope(), "evidence_cutoff_ts": "not-a-time"}
    for product, sources in (("btc-usd", {"news:a": "ok"}), (None, None), (7, None)):
        decision = _only(
            run_paper_decision_pass(
                [{**bad, "product_id": product}],
                config=_config(),
                now=NOW,
                sentiment_postures={"BTC-USD": "quiet"},
                sentiment_snapshots={"BTC-USD": {"sources": {"news:a": "ok"}}},
            )
        )
        assert decision["verdict"] == "rejected" and not decision.get("ticket")
        assert decision["sentiment"].get("sources") == sources


def test_an_unusable_sentiment_reading_still_leaves_an_error_row():
    decision = _only(
        run_paper_decision_pass(
            [_envelope()],
            config=_config(),
            now=NOW,
            sentiment_postures={"BTC-USD": "quiet"},
            sentiment_snapshots={"BTC-USD": {"withheld_because": 5}},
        )
    )
    assert decision["reasons"] == ["evaluation_error:TypeError"]
    assert decision["sentiment"]["withheld_because"] == ["reading_unusable"]
    assert store.list_decisions(OWNER)[0]["reasons"] == decision["reasons"]


def test_an_evaluation_that_raises_is_logged_and_the_batch_continues(monkeypatch):
    real = paper_decision_loop._build_ticket

    def flaky(envelope, config, key):
        if envelope.product_id == "ETH-USD":
            raise RuntimeError("producer payload exploded")
        return real(envelope, config, key)

    monkeypatch.setattr(paper_decision_loop, "_build_ticket", flaky)
    summary = _pass([_envelope("ETH-USD"), _envelope("BTC-USD")])
    eth, btc = summary["decisions"]
    assert eth["reasons"] == ["evaluation_error:RuntimeError"]
    assert btc["verdict"] == "staged_for_approval"
    assert {d["verdict"] for d in store.list_decisions(OWNER)} == {
        "rejected",
        "staged_for_approval",
    }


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
    assert ticket["evidence_expires_at_ts"] == T0 + 3600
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
    store.set_mode(OWNER, "guardian")
    # The runner reads the store's clock inside the lock, so pin that clock:
    # wall time can sit before AS_OF (the first minute of a UTC hour).
    monkeypatch.setattr(store, "time", _Clock(NOW))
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


# ── delta review 1: validate the series the evaluator prices ────────────────


def _nested(env, candles=None, outer_chart=True):
    """Move/copy the wave under ``wave_analysis["1h"]``, as some reads do."""
    outer = env["payload"]["wave_analysis"]
    inner = {k: v for k, v in outer.items()}
    inner["chart"] = {
        "candles": [list(c) for c in (candles or outer["chart"]["candles"])],
        "granularity_seconds": 3600,
    }
    env["payload"]["wave_analysis"] = dict(outer, **{"1h": inner})
    if not outer_chart:
        env["payload"]["wave_analysis"].pop("chart")
    return env


def test_nested_timeframe_chart_with_a_forming_candle_is_rejected():
    # The outer chart is clean, but the evaluator would price the nested
    # 1h chart, whose newest candle opens at the cutoff and has not closed.
    forming = _candles(T0) + [[T0, 99, 130, 101, 125, 1]]
    env = _nested(_envelope(), candles=forming)
    errors = set(validate_envelope(env)[1])
    assert {"forming_candle_at_cutoff", "chart_series_conflict"} <= errors
    decision = _only(_pass([env]))
    assert decision["verdict"] == "rejected"
    assert store.list_tickets(OWNER) == []


def test_nested_chart_alone_is_the_series_validated():
    forming = _candles(T0) + [[T0, 99, 130, 101, 125, 1]]
    env = _nested(_envelope(), candles=forming, outer_chart=False)
    assert "forming_candle_at_cutoff" in validate_envelope(env)[1]


def test_nested_chart_that_differs_only_in_prices_is_a_conflict():
    repriced = [list(c) for c in _candles(T0)]
    repriced[-1][4] = 109  # a different close the evaluator would enter at
    env = _nested(_envelope(), candles=repriced)
    assert validate_envelope(env)[1] == ["chart_series_conflict"]


def test_matching_nested_chart_is_valid_and_the_evaluator_gets_one_flat_wave():
    env = _nested(_envelope())
    parsed, errors = validate_envelope(env)
    assert errors == []
    from trade_input_contract import canonical_setup_wave

    flat = canonical_setup_wave(parsed.payload)
    assert "1h" not in flat and flat["chart"]["candles"] == _candles(T0)
    decision = _only(_pass([env]))
    assert decision["verdict"] == "staged_for_approval"
    assert _ticket(decision["ticket_id"])["entry_price"] == 102


# ── delta review 2: clock sampled after BEGIN IMMEDIATE ──────────────────────


class _Clock:
    def __init__(self, t):
        self.t = t

    def time(self):
        return self.t


def _contend(clock, advance_to, action):
    """Hold the write lock on a second connection, advance the clock, release.

    ``action`` starts while the lock is held, so it must wait for it; the
    clock moves on just before the holder commits.
    """
    import os

    locked = threading.Event()

    def hold():
        conn = sqlite3.connect(
            os.environ["MW_PAPER_EXECUTION_DB"], isolation_level=None, timeout=10
        )
        conn.execute("BEGIN IMMEDIATE")
        locked.set()
        time.sleep(0.4)
        clock.t = advance_to
        conn.execute("COMMIT")
        conn.close()

    holder = threading.Thread(target=hold)
    holder.start()
    assert locked.wait(5)
    try:
        return action()
    finally:
        holder.join(10)


def test_approval_that_waited_on_the_lock_past_expiry_is_refused(monkeypatch):
    staged = _only(_pass([_envelope()]))
    expiry = T0 + 3600
    clock = _Clock(expiry - 1)
    monkeypatch.setattr(store, "time", clock)
    with pytest.raises(ValueError, match="expired"):
        _contend(
            clock, expiry, lambda: store.approve_ticket(OWNER, staged["ticket_id"])
        )
    assert _ticket(staged["ticket_id"])["status"] == "staged_for_approval"


def test_fill_that_waited_on_the_lock_past_expiry_is_refused(monkeypatch):
    staged = _only(_pass([_envelope()]))
    expiry = T0 + 3600
    clock = _Clock(expiry - 100)
    monkeypatch.setattr(store, "time", clock)
    store.approve_ticket(OWNER, staged["ticket_id"])
    clock.t = expiry - 1
    with pytest.raises(ValueError, match="expired"):
        _contend(
            clock, expiry, lambda: store.fill_ticket(OWNER, staged["ticket_id"], 101.0)
        )


def test_close_that_waited_on_the_lock_across_midnight_lands_in_the_new_day(
    monkeypatch,
):
    midnight = int(time.time() // 86400) * 86400
    clock = _Clock(midnight - 120)
    monkeypatch.setattr(store, "time", clock)
    ticket = store.stage_ticket(
        OWNER,
        {
            "product_id": "AAA-USD",
            "side": "buy",
            "status": "approved_paper",
            "entry_price": 10.0,
            "stop_limit_price": 9.0,
            "base_size": 8.0,
        },
    )
    store.fill_ticket(OWNER, ticket["id"], 10.0)
    clock.t = midnight - 1  # the call starts on the old day...
    closed = _contend(
        clock, midnight, lambda: store.close_position(OWNER, ticket["id"], 9.0)
    )
    assert closed["closed_ts"] == midnight  # ...and closes on the new one
    assert _metrics(midnight)["daily_realized_usd"] == pytest.approx(-8.0)
    assert _metrics(midnight - 1)["daily_realized_usd"] == 0


def test_loop_pass_that_waited_on_the_lock_past_expiry_rejects(monkeypatch):
    store.set_mode(OWNER, "guardian")
    clock = _Clock(T0 + 3599)
    monkeypatch.setattr(store, "time", clock)
    summary = _contend(
        clock,
        T0 + 3600,
        lambda: run_paper_decision_pass(
            [_envelope()], config=_config(), sentiment_postures=POSTURES
        ),
    )
    assert _only(summary)["reasons"] == ["evidence_expired"]
    assert store.list_tickets(OWNER) == []


# ── delta review 3: stop exposure from levels ───────────────────────────────


def test_reserved_risk_comes_from_levels_not_a_caller_figure():
    # One unit, entry 30, stop 6: $24 of real stop exposure claimed as 1 cent.
    _reserve(
        "AAA-USD",
        risk_usd=0.01,
        entry_price=30.0,
        stop_limit_price=6.0,
        base_size=1.0,
    )
    assert _metrics()["open_risk_usd"] == pytest.approx(24.0)
    decision = _only(_pass([_envelope()]))
    assert decision["reasons"] == ["daily_loss_cap_r_exceeded"]


def test_notional_sizes_a_reservation_without_a_base_size():
    store.stage_ticket(
        OWNER,
        {
            "product_id": "AAA-USD",
            "side": "buy",
            "status": "approved_paper",
            "entry_price": 30.0,
            "stop_limit_price": 6.0,
            "notional_usd": 60.0,  # 2 units
            "actual_risk_usd": 0.01,
        },
    )
    assert _metrics()["open_risk_usd"] == pytest.approx(48.0)


def test_reservation_without_levels_counts_as_a_full_r():
    store.stage_ticket(
        OWNER,
        {
            "product_id": "AAA-USD",
            "side": "buy",
            "status": "approved_paper",
            "actual_risk_usd": 0.01,
        },
    )
    assert _metrics()["open_risk_usd"] == pytest.approx(R_USD)


def test_open_position_risk_is_recomputed_from_its_ticket_stop():
    ticket = _reserve("AAA-USD", risk_usd=8.0)
    store.fill_ticket(OWNER, ticket["id"], 10.0, now=NOW - 60)
    with store._connect() as conn:
        conn.execute("UPDATE paper_execution_positions SET risk_usd=0.01")
    assert _metrics()["open_risk_usd"] == pytest.approx(8.0)


def test_execution_agent_overwrites_a_caller_supplied_actual_risk():
    base = {
        "product_id": "BTC-USD",
        "side": "buy",
        "entry_price": 30.0,
        "base_size": 1.0,
        "target_price": 80.0,
        "actual_risk_usd": 0.01,
    }

    def run(ticket):
        return (
            CoinbaseExecutionAgent()
            .run({"mode": "guardian", "trade_intents": [ticket]})[0]
            .evidence["ticket"]
        )

    assert run(dict(base, stop_limit_price=6.0))["actual_risk_usd"] == 24.0
    assert "actual_risk_usd" not in run(base)  # unverifiable without a stop


# ── delta review 4: overflowing and absurd timestamps ───────────────────────


def test_safe_timestamp_never_raises():
    from trade_input_contract import safe_timestamp

    for value in (10**400, -(10**400), 1e300, -1, float("inf"), "nan", {}, [], True):
        assert safe_timestamp(value) is None
    assert safe_timestamp(T0) == T0
    assert safe_timestamp(str(T0)) == T0


def test_a_401_digit_timestamp_is_logged_and_the_batch_continues():
    huge = _envelope("ETH-USD")
    huge["evidence_cutoff_ts"] = 10**400
    huge_candle = _envelope("SOL-USD")
    huge_candle["payload"]["wave_analysis"]["chart"]["candles"][0][0] = 10**400
    summary = _pass([huge, huge_candle, _envelope("BTC-USD")])
    first, second, good = summary["decisions"]
    assert "invalid_envelope:evidence_cutoff_ts_invalid" in first["reasons"]
    assert first["envelope"]["evidence_cutoff_ts"] is None
    assert "invalid_envelope:candle_timestamp_invalid" in second["reasons"]
    assert good["verdict"] == "staged_for_approval"


def test_error_fallback_survives_an_unconvertible_timestamp():
    decision = paper_decision_loop._record_evaluation_error(
        {"evidence_cutoff_ts": 10**400, "product_id": "BTC-USD"},
        RuntimeError("boom"),
        config=_config(),
        now=NOW,
        store=store,
    )
    assert decision["reasons"] == ["evaluation_error:RuntimeError"]
    assert decision["envelope"]["evidence_cutoff_ts"] is None
    assert store.list_decisions(OWNER)[0]["id"] == decision["id"]


def test_an_exception_while_reading_an_envelope_is_contained(monkeypatch):
    class Hostile(dict):
        def get(self, *args, **kwargs):
            raise RuntimeError("hostile mapping")

    summary = _pass([Hostile(), _envelope("BTC-USD")])
    bad, good = summary["decisions"]
    assert bad["verdict"] == "rejected"
    assert good["verdict"] == "staged_for_approval"


# ── delta review 5: decimal reward:risk ─────────────────────────────────────


def _rr_ticket(entry, stop, target):
    return {
        "product_id": "BTC-USD",
        "side": "buy",
        "entry_price": entry,
        "stop_limit_price": stop,
        "target_price": target,
        "base_size": 100.0,
    }


def test_exact_1_5_setup_passes_despite_binary_float_error():
    assert (0.13 - 0.10) / (0.10 - 0.08) < 1.5  # 1.4999999999999996 in floats
    from coinbase_execution_agent import exact_reward_risk, meets_min_rr

    ticket = _rr_ticket(0.10, 0.08, 0.13)
    assert str(exact_reward_risk(ticket)) == "1.5"
    assert meets_min_rr(exact_reward_risk(ticket), 1.5)
    result = (
        CoinbaseExecutionAgent()
        .run(
            {
                "mode": "autonomous",
                "trade_intents": [ticket],
                "open_positions": 0,
                "daily_realized_r": 0,
                "sentiment_posture": "neutral",
            }
        )[0]
        .evidence["ticket"]
    )
    assert result["status"] == "auto_approved_autonomous"
    reasons, risk = paper_decision_loop._risk_reasons(
        dict(ticket, notional_usd=10.0),
        {"open_positions": 0, "daily_realized_usd": 0.0, "open_risk_usd": 0.0},
        _config(),
    )
    assert reasons == [] and risk["rr_exact"] == 1.5


def test_decimal_reward_risk_still_rejects_1_496():
    from coinbase_execution_agent import exact_reward_risk, meets_min_rr

    rr = exact_reward_risk(_rr_ticket(102.0, 98.6535, 107.0064))
    assert not meets_min_rr(rr, 1.5)
    assert float(rr) == pytest.approx(1.49601, abs=1e-5)


# ── delta verification 1: the runner never freezes the clock ────────────────


def test_runner_ignores_a_stale_context_now_ts(monkeypatch):
    # Evidence that expired at T0 (wall time is already past it), with a
    # context timestamp from before the expiry. Using now_ts would stage it.
    monkeypatch.setenv("COINBASE_PAPER_LOOP_ENABLED", "1")
    monkeypatch.setenv("COINBASE_PAPER_LOOP_OWNER_ID", str(OWNER))
    store.set_mode(OWNER, "guardian")
    expired = _envelope(as_of=T0 - 3540, cutoff=T0 - 3600)
    assert expired["expires_at_ts"] == T0 <= time.time()
    context = {"trade_evidence": [expired], "now_ts": T0 - 10}
    result = runner.run_once(context, store=_Store(), agents=[])
    assert result["paper_decision_loop"]["verdicts"] == {"rejected": 1}
    assert store.list_decisions(OWNER)[0]["reasons"] == ["evidence_expired"]
    assert store.list_tickets(OWNER) == []


def test_runner_reads_the_clock_inside_the_lock(monkeypatch):
    monkeypatch.setenv("COINBASE_PAPER_LOOP_ENABLED", "1")
    monkeypatch.setenv("COINBASE_PAPER_LOOP_OWNER_ID", str(OWNER))
    store.set_mode(OWNER, "guardian")
    clock = _Clock(T0 + 3599)
    monkeypatch.setattr(store, "time", clock)
    context = {"trade_evidence": [_envelope()], "now_ts": NOW}
    result = _contend(
        clock, T0 + 3600, lambda: runner.run_once(context, store=_Store(), agents=[])
    )
    assert result["paper_decision_loop"]["verdicts"] == {"rejected": 1}
    assert store.list_decisions(OWNER)[0]["reasons"] == ["evidence_expired"]


# ── delta verification 2: degenerate manual stops ───────────────────────────


@pytest.mark.parametrize(
    "stop,actual",
    [(10.0, None), (10.0, 0.0), (12.0, None), (12.0, 0.01)],
    ids=["entry_eq_stop", "entry_eq_stop_zero_stated", "inverted", "inverted_stated"],
)
def test_degenerate_manual_stop_counts_as_a_full_r_and_never_breaks_the_loop(
    stop, actual
):
    ticket = {
        "product_id": "AAA-USD",
        "side": "buy",
        "status": "approved_paper",
        "entry_price": 10.0,
        "stop_limit_price": stop,
        "base_size": 1.0,
    }
    if actual is not None:
        ticket["actual_risk_usd"] = actual
    store.stage_ticket(OWNER, ticket)
    assert _metrics()["open_risk_usd"] == pytest.approx(R_USD)
    decision = _only(_pass([_envelope()]))
    assert decision["verdict"] == "staged_for_approval"  # 1R + 0.82R fits in 2R
    assert decision["risk"]["open_risk_r"] == pytest.approx(1.0)
    assert "ledger_write_failed" not in decision["reasons"]


# ── delta verification 3: strictly ascending candles ────────────────────────


def _reorder(env, candles):
    env["payload"]["wave_analysis"]["chart"]["candles"] = candles
    return env


def test_out_of_order_candles_are_rejected():
    newest, older = _candles(T0)[1], _candles(T0)[0]
    env = _reorder(_envelope(), [newest, older])  # chart[-1] is not the newest
    assert "candles_not_strictly_ascending" in validate_envelope(env)[1]
    decision = _only(_pass([env]))
    assert decision["reasons"] == ["invalid_envelope:candles_not_strictly_ascending"]
    assert store.list_tickets(OWNER) == []


def test_duplicate_candle_timestamps_are_rejected():
    older, newest = _candles(T0)
    duplicate = [older, newest, [newest[0], 99, 140, 101, 139, 1]]
    env = _reorder(_envelope(), duplicate)
    assert "candles_not_strictly_ascending" in validate_envelope(env)[1]


def test_out_of_order_nested_chart_is_rejected():
    newest, older = _candles(T0)[1], _candles(T0)[0]
    env = _nested(_envelope(), candles=[newest, older], outer_chart=False)
    assert "candles_not_strictly_ascending" in validate_envelope(env)[1]


# ── delta verification 4: NaN / Infinity ────────────────────────────────────


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_numbers_are_rejected_in_every_producer(bad):
    structure = structure_posture_envelope(
        {"posture": {"key": "reclaiming_zone"}, "reads": {"1h": {"x": 1}}},
        product_id="BTC-USD",
        as_of_ts=AS_OF,
    )
    structure["payload"]["posture"]["score"] = bad
    assert validate_envelope(structure)[1] == ["non_finite_number"]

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
        "provenance": {"outcome_validated": False, "calibration": bad},
        "payload": {"score": 0.9},
    }
    assert validate_envelope(shadow)[1] == ["non_finite_number"]

    chart = _envelope()
    chart["payload"]["wave_analysis"]["confidence"] = bad
    assert validate_envelope(chart)[1] == ["non_finite_number"]


def test_malformed_context_envelope_cannot_block_a_valid_setup():
    context = structure_posture_envelope(
        {"posture": {"key": "reclaiming_zone"}, "reads": {"1h": {"x": 1}}},
        product_id="BTC-USD",
        as_of_ts=AS_OF,
    )
    context["payload"]["posture"]["key"] = float("nan")
    shadow = dict(
        context,
        producer="instant_radar_forecast",
        payload={"score": float("inf")},
    )
    summary = _pass([context, shadow, _envelope("BTC-USD")])
    verdicts = [d["verdict"] for d in summary["decisions"]]
    assert verdicts == ["rejected", "rejected", "staged_for_approval"]
    assert summary["decisions"][0]["reasons"] == ["invalid_envelope:non_finite_number"]
    assert len(store.list_tickets(OWNER)) == 1


def test_ledger_json_never_fails_on_a_non_finite_value():
    decision = store.evaluate_and_record_decision(
        OWNER,
        "k-nan",
        "BTC-USD",
        lambda state: {
            "mode": "advisory",
            "verdict": "rejected",
            "reasons": ["test"],
            "context": [{"posture": float("nan"), "score": float("inf")}],
        },
        now=NOW,
        risk_unit_usd=R_USD,
    )
    (recorded,) = store.list_decisions(OWNER)
    assert recorded["id"] == decision["id"]
    assert recorded["context"] == [{"posture": None, "score": None}]


def test_deeply_nested_payload_is_rejected_without_recursion():
    env = _envelope()
    deep = 1.0
    for _ in range(5000):
        deep = [deep]
    env["payload"]["extra"] = deep
    assert validate_envelope(env)[1] == ["payload_too_large"]


# ── Slice 2A: strict env validation ─────────────────────────────────────────

P = "COINBASE_PAPER_LOOP_"


@pytest.mark.parametrize(
    "name, value",
    [
        (P + "MAX_DAILY_LOSS_R", "nan"),
        (P + "MAX_DAILY_LOSS_R", "inf"),
        (P + "MAX_DAILY_LOSS_R", "-inf"),
        (P + "MAX_DAILY_LOSS_R", "two"),
        (P + "MAX_DAILY_LOSS_R", "0"),
        (P + "MAX_DAILY_LOSS_R", "-1"),
        (P + "MAX_ORDER_USD", "NaN"),
        (P + "MIN_RR", "1.5x"),
        (P + "MAX_OPEN_POSITIONS", "2.5"),
        (P + "MAX_OPEN_POSITIONS", "2.0"),
        (P + "MAX_OPEN_POSITIONS", "1e3"),
        (P + "MAX_OPEN_POSITIONS", "0"),
        (P + "COOLDOWN_SECONDS", "-1"),
        (P + "COOLDOWN_SECONDS", "nan"),
        (P + "OWNER_ID", "0"),
        (P + "OWNER_ID", "-2"),
        (P + "OWNER_ID", "1.0"),
        ("COINBASE_PAPER_DECISION_RETENTION_DAYS", "-1"),
        ("COINBASE_PAPER_DECISION_RETENTION_DAYS", "1.5"),
        (P + "MAX_OPEN_RISK_R", "nan"),
        (P + "MAX_OPEN_RISK_R", "0"),
    ],
)
def test_malformed_or_out_of_range_settings_are_refused(name, value):
    with pytest.raises(paper_decision_loop.LoopConfigError, match=name):
        LoopConfig.from_env({name: value})


def test_account_r_that_overflows_is_refused():
    with pytest.raises(paper_decision_loop.LoopConfigError, match="account R"):
        LoopConfig.from_env(
            {P + "ACCOUNT_EQUITY_USD": "1e308", P + "RISK_PER_TRADE_PCT": "1e10"}
        )


def test_blank_settings_mean_default_and_valid_edges_parse():
    default = LoopConfig()
    blank = LoopConfig.from_env(
        {
            P + "MAX_DAILY_LOSS_R": "  ",
            P + "MAX_OPEN_POSITIONS": "",
            P + "MAX_OPEN_RISK_R": " ",
            "COINBASE_PAPER_DECISION_RETENTION_DAYS": "",
        }
    )
    assert blank.max_daily_loss_r == default.max_daily_loss_r
    assert blank.max_open_positions == default.max_open_positions
    assert blank.max_open_risk_r is None
    assert blank.decision_retention_days == 90
    edges = LoopConfig.from_env(
        {
            P + "COOLDOWN_SECONDS": "0",
            P + "OWNER_ID": "-1",
            P + "MAX_OPEN_POSITIONS": " 3 ",
            P + "MAX_OPEN_RISK_R": "3.5",
            "COINBASE_PAPER_DECISION_RETENTION_DAYS": "0",
        }
    )
    assert (edges.cooldown_seconds, edges.owner_id, edges.max_open_positions) == (
        0,
        -1,
        3,
    )
    assert (edges.max_open_risk_r, edges.decision_retention_days) == (3.5, 0)
    assert LoopConfig.from_env({P + "OWNER_ID": "12"}).owner_id == 12


def test_runner_refuses_a_malformed_config_before_any_ledger_write():
    env = {
        "COINBASE_PAPER_LOOP_ENABLED": "1",
        P + "OWNER_ID": str(OWNER),
        P + "MAX_DAILY_LOSS_R": "nan",
    }
    store.set_mode(OWNER, "guardian")
    result = runner.run_paper_loop_pass({"trade_evidence": [_envelope()]}, env=env)
    assert result["status"] == "error"
    assert result["reason"] == "invalid_config"
    assert "MAX_DAILY_LOSS_R" in result["error"]
    assert result["order_submitted"] is False
    assert store.list_decisions(OWNER) == []
    assert store.list_tickets(OWNER) == []
    # Disabled stays None, even with the same malformed value.
    env["COINBASE_PAPER_LOOP_ENABLED"] = "0"
    assert (
        runner.run_paper_loop_pass({"trade_evidence": [_envelope()]}, env=env) is None
    )


# ── Slice 2A: optional MAX_OPEN_RISK_R split ────────────────────────────────


def test_combined_worst_case_is_the_default():
    _reserve("AAA-USD", risk_usd=15.0)  # 1.5R reserved
    decision = _only(_pass([_envelope()]))
    assert decision["verdict"] == "rejected"
    assert decision["reasons"] == ["daily_loss_cap_r_exceeded"]
    assert decision["risk"]["max_open_risk_r"] is None


def test_split_caps_allow_exposure_within_max_open_risk_r():
    _reserve("AAA-USD", risk_usd=15.0)
    decision = _only(_pass([_envelope()], max_open_risk_r=3.0))
    assert decision["verdict"] == "staged_for_approval"
    assert decision["risk"]["open_and_candidate_risk_r"] == pytest.approx(
        2.32, abs=0.01
    )


def test_split_caps_reject_exposure_over_max_open_risk_r():
    _reserve("AAA-USD", risk_usd=15.0)
    decision = _only(_pass([_envelope()], max_open_risk_r=2.0))
    assert decision["verdict"] == "rejected"
    assert decision["reasons"] == ["max_open_risk_r_exceeded"]


def test_split_caps_still_stop_at_the_realized_daily_loss():
    _realize("AAA-USD", size=20.0, exit_price=9.0, closed_at=NOW - 60)  # -$20 = -2R
    decision = _only(_pass([_envelope()], max_open_risk_r=10.0))
    assert decision["verdict"] == "rejected"
    assert "daily_loss_cap_r_exceeded" in decision["reasons"]
    assert "max_open_risk_r_exceeded" not in decision["reasons"]


# ── Slice 2A: same-candle advisory -> guardian/autonomous upgrade ───────────


def test_advisory_preview_upgrades_to_a_guardian_stage_once():
    preview = _only(_pass([_envelope()], mode="advisory"))
    assert preview["verdict"] == "previewed"
    staged = _only(_pass([_envelope(as_of=AS_OF + 5)], mode="guardian"))
    assert staged["verdict"] == "staged_for_approval"
    assert staged["upgraded_from_decision_id"] == preview["id"]
    again = _only(_pass([_envelope()], mode="guardian"))
    assert again["verdict"] == "duplicate"
    assert again["prior_decision_id"] == staged["id"]
    assert again["ticket_id"] == staged["ticket_id"]
    verdicts = sorted(d["verdict"] for d in store.list_decisions(OWNER))
    assert verdicts == ["duplicate", "previewed", "staged_for_approval"]
    assert len(store.list_tickets(OWNER)) == 1


def test_advisory_preview_upgrades_to_an_autonomous_stage():
    preview = _only(_pass([_envelope()], mode="advisory"))
    staged = _only(_pass([_envelope()], mode="autonomous"))
    assert staged["verdict"] == "auto_approved_paper"
    assert staged["upgraded_from_decision_id"] == preview["id"]


def test_advisory_after_a_stage_is_a_duplicate():
    staged = _only(_pass([_envelope()], mode="guardian"))
    replay = _only(_pass([_envelope()], mode="advisory"))
    assert replay["verdict"] == "duplicate"
    assert replay["prior_decision_id"] == staged["id"]
    assert [d["verdict"] for d in store.list_decisions(OWNER)].count("previewed") == 0


def test_upgrade_still_honours_a_cooldown_from_another_action():
    _only(_pass([_envelope()], mode="advisory"))
    # A different action on the symbol since the preview starts a cooldown.
    store.stage_ticket(
        OWNER,
        {"product_id": "BTC-USD", "side": "buy", "status": "staged_for_approval"},
    )
    decision = _only(_pass([_envelope()], mode="guardian"))
    assert decision["verdict"] == "rejected"
    assert decision["reasons"] == ["symbol_cooldown_active"]


def test_ledger_allows_one_preview_and_one_stage_per_key():
    _only(_pass([_envelope()], mode="advisory"))
    _only(_pass([_envelope()], mode="guardian"))
    with store._connect() as conn:
        key = conn.execute(
            "SELECT idempotency_key FROM paper_execution_decisions LIMIT 1"
        ).fetchone()[0]
        for verdict in ("previewed", "staged_for_approval", "auto_approved_paper"):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO paper_execution_decisions(id, owner_id, idempotency_key, "
                    "evaluated_ts, mode, verdict, reasons_json, decision_json) "
                    "VALUES (?, ?, ?, 0, 'guardian', ?, '[]', '{}')",
                    (f"x-{verdict}", OWNER, key, verdict),
                )


def _race_configs(config_a, config_b, envelope_a, envelope_b, mode="guardian"):
    """Like ``_race`` but each pass has its own config (mode ceiling)."""
    racing = _SlowFirstStore()
    results = {}

    def run(name, env, config):
        results[name] = _only(
            run_paper_decision_pass(
                [env],
                config=config,
                now=NOW,
                store=racing,
                sentiment_postures=POSTURES,
            )
        )

    store.set_mode(OWNER, mode)
    first = threading.Thread(target=run, args=("a", envelope_a, config_a))
    first.start()
    assert racing.entered.wait(5)
    second = threading.Thread(target=run, args=("b", envelope_b, config_b))
    second.start()
    first.join(10)
    second.join(10)
    return results["a"], results["b"]


def test_two_guardian_passes_racing_an_upgrade_stage_once():
    preview = _only(_pass([_envelope()], mode="advisory"))
    a, b = _race(_envelope(), _envelope(as_of=AS_OF + 1))
    assert a["verdict"] == "staged_for_approval"
    assert a["upgraded_from_decision_id"] == preview["id"]
    assert b["verdict"] == "duplicate"
    assert b["ticket_id"] == a["ticket_id"]
    assert len(store.list_tickets(OWNER)) == 1


def test_slow_advisory_then_guardian_upgrades_on_the_second_connection():
    a, b = _race_configs(
        _config(mode="advisory"), _config(), _envelope(), _envelope(as_of=AS_OF + 1)
    )
    assert a["verdict"] == "previewed"
    assert b["verdict"] == "staged_for_approval"
    assert b["upgraded_from_decision_id"] == a["id"]
    assert len(store.list_tickets(OWNER)) == 1


def test_slow_guardian_then_advisory_is_a_duplicate():
    a, b = _race_configs(
        _config(), _config(mode="advisory"), _envelope(), _envelope(as_of=AS_OF + 1)
    )
    assert a["verdict"] == "staged_for_approval"
    assert b["verdict"] == "duplicate"
    assert b["prior_decision_id"] == a["id"]
    assert len(store.list_tickets(OWNER)) == 1


def test_legacy_single_index_is_migrated_to_the_preview_and_stage_pair():
    import os

    with store._connect():
        pass
    path = os.environ["MW_PAPER_EXECUTION_DB"]
    conn = sqlite3.connect(path, isolation_level=None)
    for name in store._DECISION_INDEXES:
        conn.execute(f"DROP INDEX {name}")
    conn.execute(
        "CREATE UNIQUE INDEX paper_execution_decisions_once "
        "ON paper_execution_decisions(idempotency_key) "
        "WHERE verdict IN ('previewed', 'staged_for_approval', 'auto_approved_paper')"
    )
    conn.close()
    preview = _only(_pass([_envelope()], mode="advisory"))
    assert preview["verdict"] == "previewed"
    with store._connect() as check:
        names = {
            row[0]
            for row in check.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND tbl_name='paper_execution_decisions'"
            )
        }
    assert "paper_execution_decisions_once" not in names
    assert set(store._DECISION_INDEXES) <= names
    # Under the legacy index this upgrade would be an IntegrityError.
    staged = _only(_pass([_envelope()], mode="guardian"))
    assert staged["verdict"] == "staged_for_approval"


# ── Slice 2A: newest evidence first within a product ────────────────────────


def _evaluated(summary):
    return [
        (
            d["envelope"]["product_id"],
            d["envelope"]["evidence_cutoff_ts"],
            d["envelope"]["available_at_ts"],
            d["verdict"],
        )
        for d in summary["decisions"]
    ]


@pytest.mark.parametrize("reverse", [False, True])
def test_same_cutoff_ties_break_newest_available_first(reverse):
    batch = [_envelope(as_of=AS_OF), _envelope(as_of=AS_OF + 30)]
    summary = _pass(batch[::-1] if reverse else batch)
    assert _evaluated(summary) == [
        ("BTC-USD", T0, AS_OF + 30, "staged_for_approval"),
        ("BTC-USD", T0, AS_OF, "duplicate"),
    ]


def test_newer_cutoff_is_evaluated_first_and_other_products_keep_their_slot():
    older = _envelope(cutoff=T0 - 3600, as_of=T0 - 3600 + 60)
    batch = [older, _envelope("ETH-USD"), _envelope()]
    summary = _pass(batch)
    assert [(p, c, v) for p, c, _, v in _evaluated(summary)] == [
        ("BTC-USD", T0, "staged_for_approval"),
        ("ETH-USD", T0, "staged_for_approval"),
        ("BTC-USD", T0 - 3600, "rejected"),
    ]
    assert summary["decisions"][2]["reasons"] == ["evidence_expired"]


def test_newest_first_ordering_is_independent_of_input_order():
    envelopes = [_envelope(as_of=AS_OF + offset) for offset in (0, 10, 20)]
    parsed = [(raw, validate_envelope(raw)[0]) for raw in envelopes]
    forward = paper_decision_loop._newest_evidence_first(parsed)
    backward = paper_decision_loop._newest_evidence_first(parsed[::-1])
    assert [e.available_at_ts for _, e in forward] == [AS_OF + 20, AS_OF + 10, AS_OF]
    assert [e.available_at_ts for _, e in backward] == [
        e.available_at_ts for _, e in forward
    ]


# ── Slice 2A: decision ledger retention ─────────────────────────────────────

DAY = 86400


def _old_decision(
    ts, *, ticket=None, verdict=None, ticket_id=None, owner=OWNER, extra=None
):
    def evaluator(state):
        decision = {
            "mode": "guardian",
            "verdict": verdict or ("staged_for_approval" if ticket else "rejected"),
            "reasons": [],
            "envelope": {},
        }
        if ticket is not None:
            decision["ticket"] = ticket
        if ticket_id is not None:
            decision["ticket_id"] = ticket_id
        decision.update(extra or {})
        return decision

    import uuid

    return store.evaluate_and_record_decision(
        owner,
        uuid.uuid4().hex,
        "BTC-USD",
        evaluator,
        now=ts,
        risk_unit_usd=R_USD,
    )


def _loop_ticket(**extra):
    return {
        "product_id": "BTC-USD",
        "side": "buy",
        "status": "auto_approved_autonomous",
        "entry_price": 10.0,
        "stop_limit_price": 9.0,
        "base_size": 1.0,
        "evidence_expires_at_ts": NOW + 3600,
        **extra,
    }


def test_retention_prunes_old_rows_but_keeps_live_ticket_links():
    old = NOW - 100 * DAY
    active = _old_decision(old, ticket=_loop_ticket())
    replay = _old_decision(old, verdict="duplicate", ticket_id=active["ticket_id"])
    held = _old_decision(old, ticket=_loop_ticket())
    store.fill_ticket(OWNER, held["ticket_id"], 10.0, now=NOW - 60)
    closed = _old_decision(old, ticket=_loop_ticket())
    store.fill_ticket(OWNER, closed["ticket_id"], 10.0, now=NOW - 60)
    store.close_position(OWNER, closed["ticket_id"], 11.0, now=NOW - 30)
    expired = _old_decision(old, ticket=_loop_ticket(evidence_expires_at_ts=old + 3600))
    rejected = _old_decision(old)
    recent = _old_decision(NOW - DAY)
    other_owner = _old_decision(old, owner=OWNER + 1)

    pruned = store.prune_decisions(OWNER, older_than_ts=NOW - 90 * DAY, now=NOW)
    assert pruned == 3
    kept = {d["id"] for d in store.list_decisions(OWNER)}
    assert kept == {active["id"], replay["id"], held["id"], recent["id"]}
    assert {closed["id"], expired["id"], rejected["id"]}.isdisjoint(kept)
    # Tickets are never deleted, and other owners are untouched.
    assert len(store.list_tickets(OWNER)) == 4
    assert [d["id"] for d in store.list_decisions(OWNER + 1)] == [other_owner["id"]]


def test_loop_pass_prunes_with_the_configured_retention():
    stale = _old_decision(NOW - 40 * DAY)
    off = _pass([_envelope()], decision_retention_days=0)
    assert off["pruned_decisions"] is None
    assert stale["id"] in {d["id"] for d in store.list_decisions(OWNER)}
    kept = _pass([_envelope()], decision_retention_days=90)
    assert kept["pruned_decisions"] == 0
    pruned = _pass([_envelope()], decision_retention_days=30)
    assert pruned["pruned_decisions"] == 1
    assert stale["id"] not in {d["id"] for d in store.list_decisions(OWNER)}


def test_pruning_failure_is_logged_and_never_breaks_the_pass(monkeypatch):
    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "prune_decisions", boom)
    summary = _pass([_envelope()])
    assert summary["status"] == "ok"
    assert summary["pruned_decisions"] is None
    assert summary["verdicts"] == {"staged_for_approval": 1}


# ── review of ce67702f: [P1] posture freshness at the in-lock clock ─────────


def _autonomous(envelopes, postures, *, now=NOW):
    store.set_mode(OWNER, "autonomous")
    return run_paper_decision_pass(
        envelopes, config=_config(), now=now, sentiment_postures=postures
    )


def test_bounded_posture_is_used_until_it_expires():
    fresh = {"BTC-USD": {"key": "neutral", "expires_at_ts": NOW + 1}}
    assert _only(_autonomous([_envelope()], fresh))["verdict"] == "auto_approved_paper"


@pytest.mark.parametrize("expires", [NOW, NOW - 1, None, "soon", float("nan")])
def test_expired_or_unbounded_posture_is_withheld(expires):
    postures = {"BTC-USD": {"key": "neutral", "expires_at_ts": expires}}
    decision = _only(_autonomous([_envelope()], postures))
    assert decision["verdict"] == "rejected"
    assert "circuit_breaker:sentiment_posture_unavailable" in decision["reasons"]
    assert store.list_tickets(OWNER) == []


def test_posture_that_expired_while_waiting_on_the_lock_is_withheld(monkeypatch):
    # The inputs were gathered at T0+100 with a posture good until T0+200; the
    # pass then waits on another writer until T0+300.
    store.set_mode(OWNER, "autonomous")
    clock = _Clock(T0 + 100)
    monkeypatch.setattr(store, "time", clock)
    postures = {"BTC-USD": {"key": "neutral", "expires_at_ts": T0 + 200}}
    summary = _contend(
        clock,
        T0 + 300,
        lambda: run_paper_decision_pass(
            [_envelope()], config=_config(), sentiment_postures=postures
        ),
    )
    decision = _only(summary)
    assert decision["verdict"] == "rejected"
    assert "circuit_breaker:sentiment_posture_unavailable" in decision["reasons"]
    assert store.list_tickets(OWNER) == []


def _structure_context(cutoff=T0):
    return structure_posture_envelope(
        {
            "posture": {"key": "reclaiming_zone"},
            "trend_4h": "up",
            "reads": {"1h": {"active_pattern": "abc_in_progress"}},
            "outcome_validated": False,
        },
        product_id="BTC-USD",
        as_of_ts=AS_OF,
        evidence_cutoff_ts=cutoff,
    )


def test_stale_structure_context_withholds_a_plain_string_posture():
    decision = _only(
        _autonomous([_structure_context(), _envelope()], POSTURES, now=T0 + 901)
    )
    assert decision["context"][0]["fresh"] is False
    assert decision["verdict"] == "rejected"
    assert "circuit_breaker:sentiment_posture_unavailable" in decision["reasons"]


def test_plain_string_posture_without_structure_context_still_works():
    decision = _only(_autonomous([_envelope()], {"BTC": "neutral"}, now=T0 + 901))
    assert decision["verdict"] == "auto_approved_paper"


def test_posture_at_rules():
    stale_ctx = validate_envelope(_structure_context())[0]
    assert paper_decision_loop.posture_at("quiet", [], NOW) == "quiet"
    assert paper_decision_loop.posture_at("quiet", [stale_ctx], T0 + 900) is None
    assert paper_decision_loop.posture_at("quiet", [stale_ctx], T0 + 899) == "quiet"
    assert (
        paper_decision_loop.posture_at({"key": "quiet", "expires_at_ts": 5}, [], 4)
        == "quiet"
    )
    assert (
        paper_decision_loop.posture_at({"key": "quiet", "expires_at_ts": 5}, [], 5)
        is None
    )
    assert (
        paper_decision_loop.posture_at({"key": " ", "expires_at_ts": 9}, [], 4) is None
    )
    assert paper_decision_loop.posture_at(None, [], 4) is None


# ── review of ce67702f: [P2] upgraded_from ancestors survive retention ──────


def test_retention_keeps_the_preview_an_upgrade_points_to():
    old = NOW - 100 * DAY
    # A live staged ticket upgraded from an old preview.
    live_preview = _old_decision(old, verdict="previewed")
    live = _old_decision(
        old,
        ticket=_loop_ticket(),
        extra={"upgraded_from_decision_id": live_preview["id"]},
    )
    # A recent decision whose ancestry runs through two old rows.
    root = _old_decision(old, verdict="previewed")
    middle = _old_decision(
        old, verdict="previewed", extra={"upgraded_from_decision_id": root["id"]}
    )
    recent = _old_decision(NOW - DAY, extra={"upgraded_from_decision_id": middle["id"]})
    orphan = _old_decision(old, verdict="previewed")

    assert store.prune_decisions(OWNER, older_than_ts=NOW - 90 * DAY, now=NOW) == 1
    survivors = {d["id"]: d for d in store.list_decisions(OWNER)}
    assert set(survivors) == {
        live_preview["id"],
        live["id"],
        root["id"],
        middle["id"],
        recent["id"],
    }
    assert orphan["id"] not in survivors
    for decision in survivors.values():
        parent = decision.get("upgraded_from_decision_id")
        assert parent is None or parent in survivors


def test_loop_upgrade_keeps_its_preview_through_retention():
    preview = _only(_pass([_envelope()], mode="advisory"))
    staged = _only(_pass([_envelope()], mode="guardian"))
    assert staged["upgraded_from_decision_id"] == preview["id"]
    # Retention as if the preview were ancient: the live stage still holds it.
    with store._connect() as conn:
        conn.execute(
            "UPDATE paper_execution_decisions SET evaluated_ts=? WHERE id=?",
            (NOW - 400 * DAY, preview["id"]),
        )
    assert store.prune_decisions(OWNER, older_than_ts=NOW - 90 * DAY, now=NOW) == 0
    assert preview["id"] in {d["id"] for d in store.list_decisions(OWNER)}


# ── review of ce67702f: [P2] an unknown loop mode is a config error ─────────


@pytest.mark.parametrize("value", ["turbo", "live", "autonomous!", "1"])
def test_unknown_loop_mode_is_refused(value):
    with pytest.raises(paper_decision_loop.LoopConfigError, match="LOOP_MODE"):
        LoopConfig.from_env({P + "MODE": value})


def test_blank_or_cased_loop_mode_parses():
    assert LoopConfig.from_env({P + "MODE": "  "}).mode is None
    assert LoopConfig.from_env({}).mode is None
    assert LoopConfig.from_env({P + "MODE": " Guardian "}).mode == "guardian"


def test_runner_reports_an_unknown_mode_before_any_ledger_write():
    env = {
        "COINBASE_PAPER_LOOP_ENABLED": "1",
        P + "OWNER_ID": str(OWNER),
        P + "MODE": "turbo",
    }
    store.set_mode(OWNER, "autonomous")
    result = runner.run_paper_loop_pass({"trade_evidence": [_envelope()]}, env=env)
    assert (result["status"], result["reason"]) == ("error", "invalid_config")
    assert "LOOP_MODE" in result["error"]
    assert store.list_decisions(OWNER) == []
    assert store.list_tickets(OWNER) == []


def test_direct_config_with_an_unknown_mode_is_still_rejected_at_runtime():
    store.set_mode(OWNER, "autonomous")
    decision = _only(
        run_paper_decision_pass(
            [_envelope()],
            config=_config(mode="turbo"),
            now=NOW,
            sentiment_postures=POSTURES,
        )
    )
    assert decision["reasons"] == ["invalid_mode"]


# ── review of ce67702f: [P2] tickets never claim a submitted order ──────────


def test_execution_agent_forces_order_submitted_false():
    for mode in ("advisory", "guardian", "autonomous"):
        (obs,) = CoinbaseExecutionAgent().run(
            {
                "mode": mode,
                "trade_intents": [
                    {
                        "product_id": "BTC-USD",
                        "side": "buy",
                        "entry_price": 100,
                        "stop_limit_price": 94,
                        "target_price": 115,
                        "base_size": 1,
                        "order_submitted": True,
                    }
                ],
                "sentiment_posture": "neutral",
            }
        )
        assert obs.evidence["ticket"]["order_submitted"] is False


def test_store_forces_order_submitted_false_on_manual_tickets():
    staged = store.stage_ticket(
        OWNER, {"product_id": "BTC-USD", "side": "buy", "order_submitted": True}
    )
    evaluated = store.stage_evaluated_ticket(
        OWNER,
        lambda risk, mode: {
            "product_id": "BTC-USD",
            "side": "buy",
            "status": "staged_for_approval",
            "order_submitted": True,
        },
    )
    assert staged["order_submitted"] is False
    assert evaluated["order_submitted"] is False
    assert [t["order_submitted"] for t in store.list_tickets(OWNER)] == [False, False]
