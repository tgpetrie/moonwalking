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
9. max open positions, daily realized + open risk cap in R
10. max notional and minimum reward:risk
11. in autonomous mode, the execution agent's own circuit breakers

Modes: ``advisory`` records a preview only, ``guardian`` stages a ticket
pending approval, ``autonomous`` stages an auto-approved paper ticket.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
import hashlib
import os
import time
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
)
from trade_input_contract import (
    PRODUCER_CHART_READER,
    SETUP_1H_WAVE_C_RECLAIM,
    TradeEvidenceEnvelope,
    freshness_rejection,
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
    mode: str | None = None  # None: read the owner's mode from the paper store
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


def _raw_idempotency_key(owner_id: int, raw: Any) -> str:
    """Key for an envelope that failed validation, so its rejection is logged."""
    data = raw if isinstance(raw, Mapping) else {}
    parts = (
        str(owner_id),
        "invalid",
        str(data.get("producer") or ""),
        str(data.get("product_id") or ""),
        repr(data.get("evidence_cutoff_ts")),
    )
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def _envelope_summary(
    envelope: TradeEvidenceEnvelope | None, raw: Any = None
) -> dict[str, Any]:
    if envelope is None:
        data = raw if isinstance(raw, Mapping) else {}
        return {
            key: data.get(key)
            for key in (
                "contract_version",
                "product_id",
                "producer",
                "producer_version",
                "evidence_cutoff_ts",
                "available_at_ts",
                "expires_at_ts",
                "readiness",
                "failure_reason",
            )
        }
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
                "producer": env.producer,
                "readiness": env.readiness,
                "fresh": freshness_rejection(env, now) is None,
                "outcome_validated": env.provenance.get("outcome_validated") is True,
                "posture": (
                    (env.payload.get("posture") or {}).get("key")
                    if isinstance(env.payload.get("posture"), Mapping)
                    else None
                ),
                "evidence_cutoff_ts": env.evidence_cutoff_ts,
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
            "wave_analysis": envelope.payload.get("wave_analysis") or {},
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


def _risk_reasons(
    ticket: Mapping[str, Any], metrics: Mapping[str, Any], config: LoopConfig
) -> tuple[list[str], dict[str, Any]]:
    reasons: list[str] = []
    candidate_r = float(ticket.get("actual_risk_usd") or 0.0) / config.risk_unit_usd
    worst_case_r = metrics["daily_realized_r"] - metrics["open_risk_r"] - candidate_r
    if metrics["open_positions"] >= config.max_open_positions:
        reasons.append("max_open_positions_reached")
    if worst_case_r < -config.max_daily_loss_r - 1e-9:
        reasons.append("daily_loss_cap_r_exceeded")
    notional = ticket.get("notional_usd")
    if not isinstance(notional, (int, float)) or notional <= 0:
        reasons.append("order_notional_unavailable")
    elif notional > config.max_order_usd + 1e-9:
        reasons.append("max_order_usd_exceeded")
    rr = ticket.get("rr_planned")
    if not isinstance(rr, (int, float)):
        reasons.append("planned_reward_risk_unavailable")
    elif rr < config.min_rr:
        reasons.append("minimum_reward_risk_not_met")
    detail = {
        **metrics,
        "candidate_risk_r": round(candidate_r, 4),
        "worst_case_daily_r": round(worst_case_r, 4),
    }
    return reasons, detail


def evaluate_envelope(
    raw_envelope: Any,
    *,
    config: LoopConfig,
    mode: str,
    now: float,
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
    context_rows = _context_summaries(context, now)

    def evaluator(state: Mapping[str, Any]) -> dict[str, Any]:
        def reject(*reasons: str, **extra: Any) -> dict[str, Any]:
            return _decision(
                mode, "rejected", list(reasons), summary, context=context_rows, **extra
            )

        if config.kill_switch:
            return reject("kill_switch_engaged")
        if mode not in VALID_MODES:
            return reject("invalid_mode")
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


def run_paper_decision_pass(
    envelopes: Iterable[Any],
    *,
    config: LoopConfig | None = None,
    now: float | None = None,
    store: Any = None,
    sentiment_postures: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate a batch of envelopes once. Safe to call on every scheduled tick."""
    if store is None:
        import paper_execution_store as store
    config = config or LoopConfig.from_env()
    now = time.time() if now is None else float(now)
    mode = config.mode or store.get_mode(config.owner_id)
    if config.mode is None:
        config = replace(config, mode=mode)

    parsed: list[tuple[Any, TradeEvidenceEnvelope | None]] = []
    context_by_product: dict[str, list[TradeEvidenceEnvelope]] = {}
    for raw in envelopes or []:
        envelope, _ = validate_envelope(raw)
        if envelope is not None and envelope.role == "context":
            context_by_product.setdefault(envelope.product_id, []).append(envelope)
        else:
            parsed.append((raw, envelope))

    postures = sentiment_postures or {}
    decisions = []
    for raw, envelope in parsed:
        product = envelope.product_id if envelope else None
        symbol = product.split("-")[0] if product else None
        decisions.append(
            evaluate_envelope(
                raw,
                config=config,
                mode=mode,
                now=now,
                store=store,
                context=context_by_product.get(product, ()) if product else (),
                sentiment_posture=postures.get(product) or postures.get(symbol),
            )
        )
    counts: dict[str, int] = {}
    for decision in decisions:
        counts[decision["verdict"]] = counts.get(decision["verdict"], 0) + 1
    return {
        "status": "ok",
        "loop_version": LOOP_VERSION,
        "mode": mode,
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
