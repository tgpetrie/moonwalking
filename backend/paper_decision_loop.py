"""Guarded paper decision loop: evidence envelopes in, paper tickets out.

Every evaluation is recorded in ``paper_execution_decisions``. A ticket is
staged only after every pre-ticket guardrail passes, and only as a local paper
record. Nothing here authenticates with Coinbase or submits, edits or cancels
an order: every decision and ticket carries ``order_submitted: False``.

Guardrails, in order (the first failure is the verdict's leading reason):

1. kill switch and mode gate
2. envelope contract validation
3. producer role (context and shadow producers never stage)
4. evidence readiness, availability and expiry
5. symbol allowlist
6. idempotency (one acted decision per owner, producer, product and cutoff)
7. per-symbol cooldown
8. setup conditions (``evaluate_1h_reclaim_ticket``)
9. max open positions, daily realized + open risk cap in account R
10. max notional and minimum reward:risk (unrounded)
11. in autonomous mode, the execution agent's own circuit breakers

Modes: ``advisory`` records a preview only, ``guardian`` stages a ticket
pending approval, ``autonomous`` stages an auto-approved paper ticket. The
mode and kill switch are read inside each evaluation's write transaction.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import hashlib
import os
from typing import Any
import uuid

from coinbase_execution_agent import (
    DEFAULT_ACCOUNT_EQUITY_USD,
    DEFAULT_MAX_DAILY_LOSS_R,
    DEFAULT_MAX_OPEN_POSITIONS,
    DEFAULT_MAX_ORDER_USD,
    DEFAULT_MIN_RR,
    DEFAULT_RISK_PER_TRADE_PCT,
    VALID_MODES,
    CoinbaseExecutionAgent,
    evaluate_1h_reclaim_ticket,
    exact_reward_risk,
    meets_min_rr,
)
from trade_input_contract import (
    PRODUCER_CHART_READER,
    SETUP_1H_WAVE_C_RECLAIM,
    TradeEvidenceEnvelope,
    canonical_setup_wave,
    freshness_rejection,
    safe_timestamp,
    validate_envelope,
)

LOOP_VERSION = "paper-decision-loop-v1"
DEFAULT_ALLOWLIST = ("BTC-USD", "ETH-USD", "SOL-USD")
DEFAULT_COOLDOWN_SECONDS = 4 * 3600
LOCAL_DESK_OWNER_ID = -1  # matches app._LOCAL_DESK_OWNER_ID

_TRUE = {"1", "true", "yes", "on"}
_STAGE_STATUS_VERDICTS = {
    "staged_for_approval": "staged_for_approval",
    "auto_approved_autonomous": "auto_approved_paper",
}


def _env_flag(env: Mapping[str, str], name: str) -> bool:
    return str(env.get(name) or "").strip().lower() in _TRUE


def _env_number(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name)
    if raw is None or not str(raw).strip():
        return default
    return float(raw)


def loop_enabled(env: Mapping[str, str] | None = None) -> bool:
    return _env_flag(os.environ if env is None else env, "COINBASE_PAPER_LOOP_ENABLED")


@dataclass(frozen=True)
class LoopConfig:
    # Ceiling on the owner's stored mode (None: the stored mode as is).
    mode: str | None = None
    kill_switch: bool = False
    allowlist: tuple[str, ...] = DEFAULT_ALLOWLIST
    cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS
    max_open_positions: int = DEFAULT_MAX_OPEN_POSITIONS
    max_daily_loss_r: float = DEFAULT_MAX_DAILY_LOSS_R
    max_order_usd: float = DEFAULT_MAX_ORDER_USD
    min_rr: float = DEFAULT_MIN_RR
    account_equity_usd: float = DEFAULT_ACCOUNT_EQUITY_USD
    risk_per_trade_pct: float = DEFAULT_RISK_PER_TRADE_PCT
    owner_id: int = LOCAL_DESK_OWNER_ID

    @property
    def risk_unit_usd(self) -> float:
        return self.account_equity_usd * self.risk_per_trade_pct / 100.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "LoopConfig":
        env = os.environ if env is None else env
        allow = env.get("COINBASE_PAPER_LOOP_ALLOWLIST")
        allowlist = (
            tuple(p.strip().upper() for p in allow.split(",") if p.strip())
            if allow is not None
            else DEFAULT_ALLOWLIST
        )
        mode = (env.get("COINBASE_PAPER_LOOP_MODE") or "").strip().lower() or None
        return cls(
            mode=mode,
            kill_switch=_env_flag(env, "COINBASE_PAPER_LOOP_KILL_SWITCH"),
            allowlist=allowlist,
            cooldown_seconds=_env_number(
                env, "COINBASE_PAPER_LOOP_COOLDOWN_SECONDS", DEFAULT_COOLDOWN_SECONDS
            ),
            max_open_positions=int(
                _env_number(
                    env,
                    "COINBASE_PAPER_LOOP_MAX_OPEN_POSITIONS",
                    DEFAULT_MAX_OPEN_POSITIONS,
                )
            ),
            max_daily_loss_r=_env_number(
                env, "COINBASE_PAPER_LOOP_MAX_DAILY_LOSS_R", DEFAULT_MAX_DAILY_LOSS_R
            ),
            max_order_usd=_env_number(
                env, "COINBASE_PAPER_LOOP_MAX_ORDER_USD", DEFAULT_MAX_ORDER_USD
            ),
            min_rr=_env_number(env, "COINBASE_PAPER_LOOP_MIN_RR", DEFAULT_MIN_RR),
            account_equity_usd=_env_number(
                env,
                "COINBASE_PAPER_LOOP_ACCOUNT_EQUITY_USD",
                DEFAULT_ACCOUNT_EQUITY_USD,
            ),
            risk_per_trade_pct=_env_number(
                env,
                "COINBASE_PAPER_LOOP_RISK_PER_TRADE_PCT",
                DEFAULT_RISK_PER_TRADE_PCT,
            ),
            owner_id=int(
                _env_number(env, "COINBASE_PAPER_LOOP_OWNER_ID", LOCAL_DESK_OWNER_ID)
            ),
        )


def idempotency_key(owner_id: int, envelope: TradeEvidenceEnvelope) -> str:
    """Same owner, producer, setup, product and candle cutoff: same key."""
    parts = (
        str(owner_id),
        envelope.contract_version,
        envelope.producer,
        envelope.producer_version,
        str(envelope.payload.get("setup_kind") or ""),
        envelope.product_id,
        repr(envelope.evidence_cutoff_ts),
    )
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def _raw_idempotency_key(owner_id: int, raw: Any, tag: str = "invalid") -> str:
    """Key for an envelope that failed validation, so its rejection is logged."""
    data = raw if isinstance(raw, Mapping) else {}
    parts = (
        str(owner_id),
        tag,
        _safe_text(data.get("producer")) or "",
        _safe_text(data.get("product_id")) or "",
        repr(_safe_ts(data.get("evidence_cutoff_ts"))),
    )
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def _safe_ts(value: Any) -> float | None:
    """A plausible epoch number, or ``None`` (dicts, NaN, 400-digit integers)."""
    return safe_timestamp(value)


def _safe_text(value: Any) -> str | None:
    return value[:200] if isinstance(value, str) else None


_MODE_RANK = {mode: rank for rank, mode in enumerate(VALID_MODES)}


def effective_mode(stored_mode: Any, ceiling: str | None) -> str:
    """The owner's stored mode, never more permissive than the configured one.

    The stored mode is read inside the write transaction, so switching the
    owner to ``advisory`` stops staging on the very next evaluation.
    """
    stored = stored_mode if stored_mode in _MODE_RANK else "advisory"
    if ceiling is None:
        return stored
    if ceiling not in _MODE_RANK:
        return "invalid"
    return min(stored, ceiling, key=_MODE_RANK.__getitem__)


def _envelope_summary(
    envelope: TradeEvidenceEnvelope | None, raw: Any = None
) -> dict[str, Any]:
    if envelope is None:
        # Invalid input: keep only primitive values so the rejection row can
        # always be written, whatever shape the caller sent.
        data = raw if isinstance(raw, Mapping) else {}
        summary: dict[str, Any] = {
            key: _safe_text(data.get(key))
            for key in (
                "contract_version",
                "product_id",
                "producer",
                "producer_version",
                "readiness",
                "failure_reason",
            )
        }
        for key in ("evidence_cutoff_ts", "available_at_ts", "expires_at_ts"):
            summary[key] = _safe_ts(data.get(key))
        return summary
    summary = envelope.to_dict()
    summary.pop("payload", None)
    summary["setup_kind"] = envelope.payload.get("setup_kind")
    summary["role"] = envelope.role
    return summary


def _decision(
    mode: str, verdict: str, reasons: list[str], envelope_summary: dict, **extra: Any
) -> dict[str, Any]:
    return {
        "loop_version": LOOP_VERSION,
        "mode": mode,
        "verdict": verdict,
        "reasons": reasons,
        "envelope": envelope_summary,
        "order_submitted": False,
        **extra,
    }


def _context_summaries(
    envelopes: Iterable[TradeEvidenceEnvelope], now: float
) -> list[dict[str, Any]]:
    """Context producers ride along with a decision; they never gate or stage."""
    out = []
    for env in envelopes:
        out.append(
            {
                "producer": _safe_text(env.producer),
                "readiness": _safe_text(env.readiness),
                "fresh": freshness_rejection(env, now) is None,
                "outcome_validated": env.provenance.get("outcome_validated") is True,
                # Only strings and plausible timestamps are recorded, so a
                # context envelope can never break the decision's ledger row.
                "posture": (
                    _safe_text((env.payload.get("posture") or {}).get("key"))
                    if isinstance(env.payload.get("posture"), Mapping)
                    else None
                ),
                "evidence_cutoff_ts": _safe_ts(env.evidence_cutoff_ts),
            }
        )
    return out


def _build_ticket(
    envelope: TradeEvidenceEnvelope, config: LoopConfig, key: str
) -> dict[str, Any] | None:
    if envelope.payload.get("setup_kind") != SETUP_1H_WAVE_C_RECLAIM:
        return None
    ticket = evaluate_1h_reclaim_ticket(
        {
            "product_id": envelope.product_id,
            "symbol": envelope.product_id.split("-")[0],
            # Exactly the series validation checked, flattened so a nested
            # timeframe read cannot substitute unvalidated candles.
            "wave_analysis": canonical_setup_wave(envelope.payload),
            "account_equity_usd": config.account_equity_usd,
            "risk_per_trade_pct": config.risk_per_trade_pct,
            "max_order_usd": config.max_order_usd,
        }
    )
    if not ticket:
        return None
    # A deterministic client order id: a replay of the same setup previews the
    # same order rather than a fresh-looking one.
    ticket["client_order_id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, f"mw-paper/{key}"))
    ticket.pop("payload_preview", None)
    return ticket


def _ticket_stop_risk_usd(ticket: Mapping[str, Any]) -> float:
    """The larger of the stated risk and size x |entry - stop|."""
    stated = _safe_ts(ticket.get("actual_risk_usd")) or 0.0
    entry = _safe_ts(ticket.get("entry_price"))
    stop = _safe_ts(ticket.get("stop_limit_price"))
    size = _safe_ts(ticket.get("base_size")) or _safe_ts(ticket.get("size"))
    computed = size * abs(entry - stop) if None not in (entry, stop, size) else 0.0
    return max(stated, computed)


def _risk_reasons(
    ticket: Mapping[str, Any], metrics: Mapping[str, Any], config: LoopConfig
) -> tuple[list[str], dict[str, Any]]:
    """Account-level limits. Every R here is one ``config.risk_unit_usd``."""
    reasons: list[str] = []
    candidate_usd = _ticket_stop_risk_usd(ticket)
    candidate_r = candidate_usd / config.risk_unit_usd
    worst_case_usd = (
        metrics["daily_realized_usd"] - metrics["open_risk_usd"] - candidate_usd
    )
    worst_case_r = worst_case_usd / config.risk_unit_usd
    if metrics["open_positions"] >= config.max_open_positions:
        reasons.append("max_open_positions_reached")
    if worst_case_r < -config.max_daily_loss_r - 1e-9:
        reasons.append("daily_loss_cap_r_exceeded")
    notional = ticket.get("notional_usd")
    if not isinstance(notional, (int, float)) or notional <= 0:
        reasons.append("order_notional_unavailable")
    elif notional > config.max_order_usd + 1e-9:
        reasons.append("max_order_usd_exceeded")
    # Unrounded and decimal: 1.496 fails, an exact 1.5 passes.
    rr = exact_reward_risk(ticket)
    if rr is None:
        reasons.append("planned_reward_risk_unavailable")
    elif not meets_min_rr(rr, config.min_rr):
        reasons.append("minimum_reward_risk_not_met")
    detail = {
        **metrics,
        "candidate_risk_usd": round(candidate_usd, 8),
        "candidate_risk_r": round(candidate_r, 4),
        "worst_case_daily_usd": round(worst_case_usd, 8),
        "worst_case_daily_r": round(worst_case_r, 4),
        "rr_exact": float(rr) if rr is not None else None,
    }
    return reasons, detail


def evaluate_envelope(
    raw_envelope: Any,
    *,
    config: LoopConfig,
    now: float | None,
    store: Any,
    context: Iterable[TradeEvidenceEnvelope] = (),
    sentiment_posture: Any = None,
) -> dict[str, Any]:
    """Evaluate one envelope, record the decision, and stage at most one ticket."""
    envelope, errors = validate_envelope(raw_envelope)
    owner_id = config.owner_id
    product_id = envelope.product_id if envelope else None
    key = (
        idempotency_key(owner_id, envelope)
        if envelope
        else _raw_idempotency_key(owner_id, raw_envelope)
    )
    summary = _envelope_summary(envelope, raw_envelope)
    context = list(context)

    def evaluator(state: Mapping[str, Any]) -> dict[str, Any]:
        # Runs inside the store's write transaction: the mode and kill switch
        # are as stored right now, not as they were when the pass started.
        mode = effective_mode(state.get("stored_mode"), config.mode)
        # The store reads the clock after taking the write lock (unless the
        # caller fixed ``now``), so expiry and cooldown are judged as of now.
        now = state["now"]
        context_rows = _context_summaries(context, now)

        def reject(*reasons: str, **extra: Any) -> dict[str, Any]:
            return _decision(
                mode, "rejected", list(reasons), summary, context=context_rows, **extra
            )

        if (
            config.kill_switch
            or state.get("kill_switch")
            or _env_flag(os.environ, "COINBASE_PAPER_LOOP_KILL_SWITCH")
        ):
            return reject("kill_switch_engaged")
        if mode not in VALID_MODES:
            return reject("invalid_mode")
        if not config.risk_unit_usd > 0:
            return reject("invalid_risk_unit")
        if envelope is None:
            return reject(*(f"invalid_envelope:{e}" for e in errors))
        if envelope.role == "shadow":
            return _decision(mode, "shadow_only", ["shadow_producer"], summary)
        if envelope.role != "actionable" or envelope.producer != PRODUCER_CHART_READER:
            return reject("producer_not_actionable")
        stale = freshness_rejection(envelope, now)
        if stale:
            return reject(stale)
        if product_id not in config.allowlist:
            return reject("symbol_not_allowlisted")
        prior = state.get("prior")
        if prior:
            return _decision(
                mode,
                "duplicate",
                ["idempotent_replay"],
                summary,
                prior_decision_id=prior.get("id"),
                prior_verdict=prior.get("verdict"),
                ticket_id=prior.get("ticket_id"),
            )
        last = state.get("last_action_ts")
        if (
            config.cooldown_seconds > 0
            and last is not None
            and now - last < config.cooldown_seconds
        ):
            return reject(
                "symbol_cooldown_active",
                cooldown_remaining_s=int(config.cooldown_seconds - (now - last)),
            )

        ticket = _build_ticket(envelope, config, key)
        if ticket is None:
            return _decision(
                mode,
                "no_setup",
                ["setup_conditions_not_met"],
                summary,
                context=context_rows,
            )
        reasons, risk = _risk_reasons(ticket, state["metrics"], config)
        if reasons:
            return reject(*reasons, risk=risk, ticket_preview=ticket)

        agent_context = {
            "mode": mode,
            "trade_intents": [ticket],
            "open_positions": state["metrics"]["open_positions"],
            # Account R, the same unit as the loop's own daily loss cap.
            "daily_realized_r": state["metrics"]["daily_realized_r"],
            "sentiment_posture": sentiment_posture,
            "max_open_positions": config.max_open_positions,
            "max_daily_loss_r": config.max_daily_loss_r,
            "max_order_usd": config.max_order_usd,
            "min_rr": config.min_rr,
            "account_equity_usd": config.account_equity_usd,
            "risk_per_trade_pct": config.risk_per_trade_pct,
        }
        classified = dict(
            CoinbaseExecutionAgent().run(agent_context)[0].evidence["ticket"]
        )
        classified["order_submitted"] = False
        classified["evidence_cutoff_ts"] = envelope.evidence_cutoff_ts
        classified["evidence_expires_at_ts"] = envelope.expires_at_ts
        classified["evidence_producer"] = envelope.producer
        classified["outcome_validated"] = (
            envelope.provenance.get("outcome_validated") is True
        )
        status = classified.get("status")
        if status == "blocked_by_circuit_breaker":
            return reject(
                *(
                    f"circuit_breaker:{r}"
                    for r in classified.get("block_reasons") or []
                ),
                risk=risk,
                ticket_preview=classified,
            )
        if mode == "advisory":
            classified["status"] = "preview_only"
            return _decision(
                mode,
                "previewed",
                [],
                summary,
                context=context_rows,
                risk=risk,
                ticket_preview=classified,
            )
        verdict = _STAGE_STATUS_VERDICTS.get(status)
        if verdict is None or (mode == "guardian" and verdict != "staged_for_approval"):
            return reject("unexpected_ticket_status", ticket_preview=classified)
        return _decision(
            mode,
            verdict,
            [],
            summary,
            context=context_rows,
            risk=risk,
            ticket=classified,
        )

    return store.evaluate_and_record_decision(
        owner_id,
        key,
        product_id,
        evaluator,
        now=now,
        risk_unit_usd=config.risk_unit_usd,
    )


def _record_evaluation_error(
    raw: Any, exc: Exception, *, config: LoopConfig, now: float | None, store: Any
) -> dict[str, Any]:
    """Log an evaluation that raised, so the rest of the batch still runs."""
    reason = f"evaluation_error:{type(exc).__name__}"
    summary: dict[str, Any] = {}
    try:
        summary = _envelope_summary(None, raw)
        return store.evaluate_and_record_decision(
            config.owner_id,
            _raw_idempotency_key(config.owner_id, raw, tag="error"),
            None,
            lambda state: _decision(
                effective_mode(state.get("stored_mode"), config.mode),
                "rejected",
                [reason],
                summary,
            ),
            now=now,
            risk_unit_usd=config.risk_unit_usd,
        )
    except Exception:
        return _decision(
            config.mode or "unknown",
            "rejected",
            [reason, "ledger_write_failed"],
            summary,
            recorded=False,
        )


def run_paper_decision_pass(
    envelopes: Iterable[Any],
    *,
    config: LoopConfig | None = None,
    now: float | None = None,
    store: Any = None,
    sentiment_postures: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate a batch of envelopes once. Safe to call on every scheduled tick.

    ``config.mode`` is a ceiling: each evaluation uses the owner's stored mode
    as read inside its write transaction, never anything more permissive.
    One malformed or failing envelope is logged and does not stop the batch.
    """
    if store is None:
        import paper_execution_store as store
    config = config or LoopConfig.from_env()
    # ``now`` fixes the clock (tests, replays). Left as None, each evaluation
    # reads the wall clock once it holds the ledger's write lock.
    now = None if now is None else float(now)

    parsed: list[tuple[Any, TradeEvidenceEnvelope | None]] = []
    context_by_product: dict[str, list[TradeEvidenceEnvelope]] = {}
    for raw in envelopes or []:
        try:
            envelope, _ = validate_envelope(raw)
        except Exception:
            envelope = None
        if envelope is not None and envelope.role == "context":
            context_by_product.setdefault(envelope.product_id, []).append(envelope)
        else:
            parsed.append((raw, envelope))

    postures = sentiment_postures if isinstance(sentiment_postures, Mapping) else {}
    decisions = []
    for raw, envelope in parsed:
        try:
            product = envelope.product_id if envelope else None
            symbol = product.split("-")[0] if product else None
            decision = evaluate_envelope(
                raw,
                config=config,
                now=now,
                store=store,
                context=context_by_product.get(product, ()) if product else (),
                sentiment_posture=postures.get(product) or postures.get(symbol),
            )
        except Exception as exc:
            decision = _record_evaluation_error(
                raw, exc, config=config, now=now, store=store
            )
        decisions.append(decision)
    counts: dict[str, int] = {}
    for decision in decisions:
        counts[decision["verdict"]] = counts.get(decision["verdict"], 0) + 1
    return {
        "status": "ok",
        "loop_version": LOOP_VERSION,
        "mode": decisions[-1]["mode"] if decisions else None,
        "mode_ceiling": config.mode,
        "owner_id": config.owner_id,
        "evaluated": len(decisions),
        "verdicts": counts,
        "staged_ticket_ids": [
            d["ticket_id"] for d in decisions if d.get("ticket") and d.get("ticket_id")
        ],
        "context_envelopes": sum(len(v) for v in context_by_product.values()),
        "decisions": decisions,
        "order_submitted": False,
        "paper": True,
    }


__all__ = [
    "DEFAULT_ALLOWLIST",
    "LOOP_VERSION",
    "LoopConfig",
    "evaluate_envelope",
    "idempotency_key",
    "loop_enabled",
    "run_paper_decision_pass",
]
