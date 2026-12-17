"""Guarded paper decision loop: evidence envelopes in, paper tickets out.

Every evaluation is recorded in ``paper_execution_decisions`` with the exact
condition that stopped it and the sentiment reading it was judged against, so a
quiet loop can be told apart from a blocked one. A ticket is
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
10. max notional, minimum reward:risk (unrounded) and, when a cap is set,
    round-trip trading cost in trade R
11. in autonomous mode, the execution agent's own circuit breakers

Modes: ``advisory`` records a preview only, ``guardian`` stages a ticket
pending approval, ``autonomous`` stages an auto-approved paper ticket. The
mode and kill switch are read inside each evaluation's write transaction.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import hashlib
import json
import logging
import math
import os
import re
import time
from typing import Any
import uuid

from agents.trading_costs import configured_cost_model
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
    reclaim_1h_failures,
)
from trade_input_contract import (
    PRODUCER_CHART_READER,
    PRODUCER_CHART_STRUCTURE,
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
DEFAULT_DECISION_RETENTION_DAYS = 90
LOCAL_DESK_OWNER_ID = -1  # matches app._LOCAL_DESK_OWNER_ID

_TRUE = {"1", "true", "yes", "on"}
_STAGE_STATUS_VERDICTS = {
    "staged_for_approval": "staged_for_approval",
    "auto_approved_autonomous": "auto_approved_paper",
}


def _env_flag(env: Mapping[str, str], name: str) -> bool:
    return str(env.get(name) or "").strip().lower() in _TRUE


class LoopConfigError(ValueError):
    """A paper loop setting in the environment is malformed or out of range."""


def _env_raw(env: Mapping[str, str], name: str) -> str | None:
    """The stripped value, or ``None`` when the variable is unset or blank."""
    raw = env.get(name)
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def _parse_float(name: str, text: str) -> float:
    try:
        value = float(text)
    except (TypeError, ValueError, OverflowError):
        raise LoopConfigError(f"{name} must be a number, got {text[:40]!r}") from None
    if not math.isfinite(value):
        raise LoopConfigError(f"{name} must be finite, got {text[:40]!r}")
    return value


def _parse_int(name: str, text: str) -> int:
    # Exact integers only: "2.5", "2.0", "1e3" and "0x2" are all refused.
    if not re.fullmatch(r"[+-]?[0-9]{1,18}", text):
        raise LoopConfigError(f"{name} must be a whole number, got {text[:40]!r}")
    return int(text)


def _env_positive_float(env: Mapping[str, str], name: str, default: float) -> float:
    text = _env_raw(env, name)
    if text is None:
        return default
    value = _parse_float(name, text)
    if value <= 0:
        raise LoopConfigError(f"{name} must be greater than 0, got {text[:40]!r}")
    return value


def _env_optional_positive_float(env: Mapping[str, str], name: str) -> float | None:
    text = _env_raw(env, name)
    if text is None:
        return None
    return _env_positive_float(env, name, 0.0)


def _env_non_negative_float(env: Mapping[str, str], name: str, default: float) -> float:
    text = _env_raw(env, name)
    if text is None:
        return default
    value = _parse_float(name, text)
    if value < 0:
        raise LoopConfigError(f"{name} must be 0 or more, got {text[:40]!r}")
    return value


def _env_int(env: Mapping[str, str], name: str, default: int, *, minimum: int) -> int:
    text = _env_raw(env, name)
    if text is None:
        return default
    value = _parse_int(name, text)
    if value < minimum:
        raise LoopConfigError(f"{name} must be at least {minimum}, got {text[:40]!r}")
    return value


def _env_owner_id(env: Mapping[str, str], name: str) -> int:
    text = _env_raw(env, name)
    if text is None:
        return LOCAL_DESK_OWNER_ID
    value = _parse_int(name, text)
    if value != LOCAL_DESK_OWNER_ID and value <= 0:
        raise LoopConfigError(
            f"{name} must be {LOCAL_DESK_OWNER_ID} (local paper desk) or a "
            f"positive account id, got {text[:40]!r}"
        )
    return value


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
    # None keeps one combined worst-case cap: today's realized loss plus all
    # open and reserved stop risk plus the candidate within max_daily_loss_r.
    # When set, realized loss is capped by max_daily_loss_r and concurrent
    # open + reserved + candidate stop risk by this, separately.
    max_open_risk_r: float | None = None
    # Largest round-trip fee and slippage a ticket may carry, in R of its own
    # entry-to-stop distance. None records the cost without rejecting: at the
    # agreed 0.20 the 1h rule never trades, since its stops are 0.6-3% and
    # 0.20R needs about 4% even at Advanced 2 fees.
    max_cost_r: float | None = None
    # Ledger rows older than this are pruned (0 keeps everything).
    decision_retention_days: int = DEFAULT_DECISION_RETENTION_DAYS

    @property
    def risk_unit_usd(self) -> float:
        return self.account_equity_usd * self.risk_per_trade_pct / 100.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "LoopConfig":
        """Settings from ``COINBASE_PAPER_LOOP_*``; unset or blank means default.

        Raises ``LoopConfigError`` for a malformed, non-finite or out-of-range
        value, before any config is built, so a typo can never loosen a cap.
        """
        env = os.environ if env is None else env
        allow = env.get("COINBASE_PAPER_LOOP_ALLOWLIST")
        allowlist = (
            tuple(p.strip().upper() for p in allow.split(",") if p.strip())
            if allow is not None
            else DEFAULT_ALLOWLIST
        )
        mode = (env.get("COINBASE_PAPER_LOOP_MODE") or "").strip().lower() or None
        if mode is not None and mode not in VALID_MODES:
            # Refused here, before any ledger write; evaluate_envelope still
            # rejects an invalid ceiling for configs built directly.
            raise LoopConfigError(
                f"COINBASE_PAPER_LOOP_MODE must be one of {', '.join(VALID_MODES)}, "
                f"got {mode[:40]!r}"
            )
        prefix = "COINBASE_PAPER_LOOP_"
        values = {
            "cooldown_seconds": _env_non_negative_float(
                env, prefix + "COOLDOWN_SECONDS", DEFAULT_COOLDOWN_SECONDS
            ),
            "max_open_positions": _env_int(
                env,
                prefix + "MAX_OPEN_POSITIONS",
                DEFAULT_MAX_OPEN_POSITIONS,
                minimum=1,
            ),
            "max_daily_loss_r": _env_positive_float(
                env, prefix + "MAX_DAILY_LOSS_R", DEFAULT_MAX_DAILY_LOSS_R
            ),
            "max_order_usd": _env_positive_float(
                env, prefix + "MAX_ORDER_USD", DEFAULT_MAX_ORDER_USD
            ),
            "min_rr": _env_positive_float(env, prefix + "MIN_RR", DEFAULT_MIN_RR),
            "account_equity_usd": _env_positive_float(
                env, prefix + "ACCOUNT_EQUITY_USD", DEFAULT_ACCOUNT_EQUITY_USD
            ),
            "risk_per_trade_pct": _env_positive_float(
                env, prefix + "RISK_PER_TRADE_PCT", DEFAULT_RISK_PER_TRADE_PCT
            ),
            "owner_id": _env_owner_id(env, prefix + "OWNER_ID"),
            "max_open_risk_r": _env_optional_positive_float(
                env, prefix + "MAX_OPEN_RISK_R"
            ),
            "max_cost_r": _env_optional_positive_float(env, prefix + "MAX_COST_R"),
            "decision_retention_days": _env_int(
                env,
                "COINBASE_PAPER_DECISION_RETENTION_DAYS",
                DEFAULT_DECISION_RETENTION_DAYS,
                minimum=0,
            ),
        }
        account_r = values["account_equity_usd"] * values["risk_per_trade_pct"] / 100.0
        if not (math.isfinite(account_r) and account_r > 0):
            raise LoopConfigError(
                "COINBASE_PAPER_LOOP_ACCOUNT_EQUITY_USD x RISK_PER_TRADE_PCT / 100 "
                "must give a positive finite account R"
            )
        return cls(
            mode=mode,
            kill_switch=_env_flag(env, prefix + "KILL_SWITCH"),
            allowlist=allowlist,
            **values,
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


def _setup_inputs(
    envelope: TradeEvidenceEnvelope, config: LoopConfig
) -> dict[str, Any]:
    return {
        "product_id": envelope.product_id,
        "symbol": envelope.product_id.split("-")[0],
        # Exactly the series validation checked, flattened so a nested
        # timeframe read cannot substitute unvalidated candles.
        "wave_analysis": canonical_setup_wave(envelope.payload),
        "account_equity_usd": config.account_equity_usd,
        "risk_per_trade_pct": config.risk_per_trade_pct,
        "max_order_usd": config.max_order_usd,
    }


def _setup_failures(envelope: TradeEvidenceEnvelope, config: LoopConfig) -> list[str]:
    """Which setup conditions failed, judged by the rule that builds the ticket."""
    if envelope.payload.get("setup_kind") != SETUP_1H_WAVE_C_RECLAIM:
        return ["setup:kind_not_supported"]
    return [f"setup:{r}" for r in reclaim_1h_failures(_setup_inputs(envelope, config))]


def _build_ticket(
    envelope: TradeEvidenceEnvelope, config: LoopConfig, key: str
) -> dict[str, Any] | None:
    if envelope.payload.get("setup_kind") != SETUP_1H_WAVE_C_RECLAIM:
        return None
    ticket = evaluate_1h_reclaim_ticket(_setup_inputs(envelope, config))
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


def account_risk_reasons(
    ticket: Mapping[str, Any], metrics: Mapping[str, Any], config: LoopConfig
) -> tuple[list[str], dict[str, Any]]:
    """Loss and exposure caps for a new buy, in one account R.

    ``metrics`` is ``paper_execution_store.account_risk_snapshot`` (or the
    same figures read inside the caller's write transaction). By default a
    single worst case applies: today's realized P&L minus every open and
    reserved stop risk minus the candidate's stop risk must stay within
    ``max_daily_loss_r``. With ``max_open_risk_r`` set, the realized loss and
    the concurrent stop risk are capped separately.
    """
    unit = config.risk_unit_usd
    candidate_usd = _ticket_stop_risk_usd(ticket)
    candidate_r = candidate_usd / unit
    realized_r = metrics["daily_realized_usd"] / unit
    exposure_usd = metrics["open_risk_usd"] + candidate_usd
    exposure_r = exposure_usd / unit
    worst_case_usd = metrics["daily_realized_usd"] - exposure_usd
    worst_case_r = worst_case_usd / unit
    reasons: list[str] = []
    if config.max_open_risk_r is None:
        if worst_case_r < -config.max_daily_loss_r - 1e-9:
            reasons.append("daily_loss_cap_r_exceeded")
    else:
        if realized_r <= -config.max_daily_loss_r + 1e-9:
            reasons.append("daily_loss_cap_r_exceeded")
        if exposure_r > config.max_open_risk_r + 1e-9:
            reasons.append("max_open_risk_r_exceeded")
    detail = {
        "candidate_risk_usd": round(candidate_usd, 8),
        "candidate_risk_r": round(candidate_r, 4),
        "open_and_candidate_risk_r": round(exposure_r, 4),
        "worst_case_daily_usd": round(worst_case_usd, 8),
        "worst_case_daily_r": round(worst_case_r, 4),
        "max_daily_loss_r": config.max_daily_loss_r,
        "max_open_risk_r": config.max_open_risk_r,
    }
    return reasons, detail


def round_trip_cost_r(ticket: Mapping[str, Any]) -> float | None:
    """Fees and slippage to buy and sell at the entry price, in trade R."""
    entry = _safe_ts(ticket.get("entry_price"))
    stop = _safe_ts(ticket.get("stop_limit_price"))
    if entry is None or stop is None or not 0 < stop < entry:
        return None
    cost = configured_cost_model()
    rate = 2 * (cost["fee_bps"] + cost["slippage_bps"]) / 10000.0
    return rate * entry / (entry - stop)


def _risk_reasons(
    ticket: Mapping[str, Any], metrics: Mapping[str, Any], config: LoopConfig
) -> tuple[list[str], dict[str, Any]]:
    """Account-level limits. Every R here is one ``config.risk_unit_usd``."""
    reasons: list[str] = []
    if metrics["open_positions"] >= config.max_open_positions:
        reasons.append("max_open_positions_reached")
    account_reasons, account_detail = account_risk_reasons(ticket, metrics, config)
    reasons.extend(account_reasons)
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
    cost_r = round_trip_cost_r(ticket)
    if config.max_cost_r is not None:
        if cost_r is None:
            reasons.append("round_trip_cost_unavailable")
        elif cost_r > config.max_cost_r + 1e-9:
            reasons.append("round_trip_cost_r_exceeded")
    detail = {
        **metrics,
        **account_detail,
        "rr_exact": float(rr) if rr is not None else None,
        "round_trip_cost_r": round(cost_r, 4) if cost_r is not None else None,
        "max_cost_r": config.max_cost_r,
    }
    return reasons, detail


def posture_at(
    sentiment_posture: Any,
    context: Iterable[TradeEvidenceEnvelope],
    now: float,
) -> str | None:
    """The sentiment posture key still usable at ``now``, or ``None``.

    ``now`` is the clock read inside the ledger's write lock. A posture given
    as ``{"key": ..., "expires_at_ts": ...}`` is withheld once that bound has
    passed (or when the bound is missing or malformed). Any posture, plain
    string included, is withheld while the symbol's ``chart_structure``
    context is no longer fresh at ``now``: the posture was judged against
    that structure. ``None`` makes autonomous mode fail closed
    (``circuit_breaker:sentiment_posture_unavailable``).
    """
    if isinstance(sentiment_posture, Mapping):
        key = sentiment_posture.get("key")
        expires = _safe_ts(sentiment_posture.get("expires_at_ts"))
        if expires is None or expires <= now:
            return None
    else:
        key = sentiment_posture
    if not isinstance(key, str) or not key.strip():
        return None
    for env in context:
        if (
            env.producer == PRODUCER_CHART_STRUCTURE
            and freshness_rejection(env, now) is not None
        ):
            return None
    return key


def _sentiment_record(
    snapshot: Any,
    sentiment_posture: Any,
    context: Iterable[TradeEvidenceEnvelope],
    now: float,
) -> dict[str, Any]:
    """The sentiment reading to store with a decision.

    ``posture_used`` is what autonomous mode was given at ``now``; when it is
    ``None``, ``withheld_because`` says why. ``snapshot`` is the reading the
    posture came from (feed states, severe headlines), when the caller has it.
    """
    record = dict(snapshot) if isinstance(snapshot, Mapping) else {}
    used = posture_at(sentiment_posture, context, now)
    why = [str(r) for r in record.get("withheld_because") or []]
    if used is not None:
        why = []
    elif not why:
        # A posture was trusted when read but had lapsed by decision time.
        why = ["expired_before_decision" if sentiment_posture else "not_supplied"]
    record.update(posture_used=used, withheld_because=why)
    return record


def evaluate_envelope(
    raw_envelope: Any,
    *,
    config: LoopConfig,
    now: float | None,
    store: Any,
    context: Iterable[TradeEvidenceEnvelope] = (),
    sentiment_posture: Any = None,
    sentiment_snapshot: Any = None,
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
        decision = decide(state)
        decision["sentiment"] = _sentiment_record(
            sentiment_snapshot, sentiment_posture, context, state["now"]
        )
        return decision

    def decide(state: Mapping[str, Any]) -> dict[str, Any]:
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
        # A staged decision always ends this key. An advisory preview ends it
        # for advisory replays only: guardian or autonomous re-runs every
        # current gate on the fresh evidence and stages at most once, and the
        # preview stays in the ledger as the audit trail.
        prior = state.get("prior_staged")
        preview = state.get("prior_preview")
        if prior is None and preview is not None and mode == "advisory":
            prior = preview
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
        upgrade = {"upgraded_from_decision_id": preview.get("id")} if preview else {}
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
                ["setup_conditions_not_met", *_setup_failures(envelope, config)],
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
            # Judged against the in-lock clock, not the one the inputs were
            # gathered with.
            "sentiment_posture": posture_at(sentiment_posture, context, now),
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
            **upgrade,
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
    raw: Any,
    exc: Exception,
    *,
    config: LoopConfig,
    now: float | None,
    store: Any,
    context: Iterable[TradeEvidenceEnvelope] = (),
    sentiment_posture: Any = None,
    sentiment_snapshot: Any = None,
) -> dict[str, Any]:
    """Log an evaluation that raised, so the rest of the batch still runs."""
    reason = f"evaluation_error:{type(exc).__name__}"
    summary: dict[str, Any] = {}

    def sentiment_at(state: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return _sentiment_record(
                sentiment_snapshot, sentiment_posture, context, state["now"]
            )
        except Exception:  # the sentiment reading may be what raised
            return {"posture_used": None, "withheld_because": ["reading_unusable"]}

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
                sentiment=sentiment_at(state),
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


def _audit_product(raw: Any, envelope: TradeEvidenceEnvelope | None) -> str | None:
    """The product whose sentiment reading belongs on this decision's record.

    A rejected envelope can still name its product. That name only finds the
    reading to store: an envelope that failed validation is never traded.
    """
    if envelope is not None:
        return envelope.product_id
    try:
        value = raw.get("product_id") if isinstance(raw, Mapping) else None
    except Exception:  # a hostile mapping must not stop the batch
        return None
    return (value.strip().upper() or None) if isinstance(value, str) else None


def _envelope_fingerprint(envelope: TradeEvidenceEnvelope) -> str:
    try:
        text = json.dumps(envelope.to_dict(), sort_keys=True, default=str)
    except (TypeError, ValueError, RecursionError):
        text = repr((envelope.producer, envelope.product_id))
    return hashlib.sha256(text.encode()).hexdigest()


def _newest_evidence_first(
    parsed: list[tuple[Any, TradeEvidenceEnvelope | None]],
) -> list[tuple[Any, TradeEvidenceEnvelope | None]]:
    """Order each product's actionable envelopes newest ``evidence_cutoff_ts`` first.

    Older evidence listed earlier in a batch must not stage first and then
    hold fresher evidence back through the cooldown. Envelopes for other
    products, and invalid or non-actionable ones, keep their positions. Ties
    break on availability, expiry, then a content hash, so the order never
    depends on how the caller happened to list them.
    """

    def rank(item):
        envelope = item[1]

        def newest(value):
            return -value if value is not None else math.inf

        return (
            newest(envelope.evidence_cutoff_ts),
            newest(envelope.available_at_ts),
            newest(envelope.expires_at_ts),
            _envelope_fingerprint(envelope),
        )

    slots: dict[str, list[int]] = {}
    for index, (_, envelope) in enumerate(parsed):
        if envelope is not None and envelope.role == "actionable":
            slots.setdefault(envelope.product_id, []).append(index)
    ordered = list(parsed)
    for indexes in slots.values():
        if len(indexes) > 1:
            items = sorted((parsed[i] for i in indexes), key=rank)
            for index, item in zip(indexes, items):
                ordered[index] = item
    return ordered


def _prune_ledger(config: LoopConfig, now: float | None, store: Any) -> int | None:
    """Drop ledger rows older than the retention window; never raises."""
    days = config.decision_retention_days
    prune = getattr(store, "prune_decisions", None)
    if not days or prune is None:
        return None
    try:
        clock = time.time() if now is None else now
        return prune(config.owner_id, older_than_ts=clock - days * 86400, now=now)
    except Exception:
        logging.getLogger(__name__).warning(
            "[PaperLoop] decision ledger pruning failed", exc_info=True
        )
        return None


def run_paper_decision_pass(
    envelopes: Iterable[Any],
    *,
    config: LoopConfig | None = None,
    now: float | None = None,
    store: Any = None,
    sentiment_postures: Mapping[str, Any] | None = None,
    sentiment_snapshots: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate a batch of envelopes once. Safe to call on every scheduled tick.

    ``config.mode`` is a ceiling: each evaluation uses the owner's stored mode
    as read inside its write transaction, never anything more permissive.
    One malformed or failing envelope is logged and does not stop the batch.
    ``sentiment_snapshots`` (by product) is only recorded, never judged.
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
    snapshots = sentiment_snapshots if isinstance(sentiment_snapshots, Mapping) else {}
    decisions = []
    for raw, envelope in _newest_evidence_first(parsed):
        product = _audit_product(raw, envelope)
        symbol = product.split("-")[0] if product else None
        reading = {
            "context": context_by_product.get(product, ()) if product else (),
            "sentiment_posture": postures.get(product) or postures.get(symbol),
            "sentiment_snapshot": snapshots.get(product),
        }
        try:
            decision = evaluate_envelope(
                raw,
                config=config,
                now=now,
                store=store,
                **reading,
            )
        except Exception as exc:
            decision = _record_evaluation_error(
                raw,
                exc,
                config=config,
                now=now,
                store=store,
                **reading,
            )
        decisions.append(decision)
    pruned = _prune_ledger(config, now, store)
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
        "pruned_decisions": pruned,
        # Evaluations that raised: the caller may retry the same evidence.
        "evaluation_errors": sum(
            any(str(r).startswith("evaluation_error:") for r in d["reasons"])
            for d in decisions
        ),
        "decisions": decisions,
        "order_submitted": False,
        "paper": True,
    }


__all__ = [
    "DEFAULT_ALLOWLIST",
    "DEFAULT_DECISION_RETENTION_DAYS",
    "LOOP_VERSION",
    "LoopConfig",
    "LoopConfigError",
    "account_risk_reasons",
    "evaluate_envelope",
    "idempotency_key",
    "loop_enabled",
    "run_paper_decision_pass",
]
