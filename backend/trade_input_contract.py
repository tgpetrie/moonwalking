"""Versioned evidence envelope that the paper decision loop accepts.

``trade-evidence-envelope-v1`` wraps one producer's read of one product with
the timestamps the loop needs to judge freshness:

* ``evidence_cutoff_ts``: close time of the newest bar the producer used.
* ``available_at_ts``: when the read was computed (never before the cutoff).
* ``expires_at_ts``: after this the read must not drive a ticket.

``readiness`` is ``ready``, ``stale``, ``warming`` or ``incomplete``; anything
but ``ready`` carries a ``failure_reason``. ``provenance`` always says whether
the producer's signal has been outcome-validated.

Producers are typed. ``chart_reader`` is the only actionable producer in this
slice. ``chart_structure`` is context: it is recorded beside a decision but
never creates one. ``instant_radar_forecast`` is a reserved shadow slot so a
future Radar score can be logged without being able to stage a ticket.

This module does no network I/O and never contacts Coinbase.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
import math
from typing import Any

CONTRACT_VERSION = "trade-evidence-envelope-v1"
READINESS_STATES = ("ready", "stale", "warming", "incomplete")

PRODUCER_CHART_READER = "chart_reader"
PRODUCER_CHART_STRUCTURE = "chart_structure"
PRODUCER_INSTANT_RADAR = "instant_radar_forecast"

PRODUCER_ROLES = {
    PRODUCER_CHART_READER: "actionable",
    PRODUCER_CHART_STRUCTURE: "context",
    PRODUCER_INSTANT_RADAR: "shadow",
}

CHART_READER_VERSION = "chart-read-wave-v1"
CHART_STRUCTURE_VERSION = "radar-structure-v1"

# Setup kinds are "<timeframe>_<setup>"; the timeframe prefix must match the
# payload's timeframe and the candles' canonical duration.
SETUP_WAVE_C_RECLAIM = "wave_c_reclaim"
SETUP_1H_WAVE_C_RECLAIM = "1h_wave_c_reclaim"

TIMEFRAME_SECONDS = {"15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
_GRANULARITY_SECONDS = TIMEFRAME_SECONDS
_WARMING_REASONS = {"insufficient_history"}
# A structure posture reads closed 15m bars, so it is good for one more bar.
STRUCTURE_POSTURE_TTL_SECONDS = 900


# Epoch seconds outside [0, 9999-12-31] are not timestamps, however they parse.
MAX_EPOCH_SECONDS = 253_402_300_799


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        # OverflowError: a 400-digit JSON integer does not fit in a float.
        return None
    return result if math.isfinite(result) else None


def safe_timestamp(value: Any) -> float | None:
    """An epoch-seconds number, or ``None``. Never raises, whatever the input."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        result = _number(value)
    except Exception:
        return None
    if result is None or not 0 <= result <= MAX_EPOCH_SECONDS:
        return None
    return result


def _product_id(value: Any) -> str:
    product = str(value or "").strip().upper()
    if product and "-" not in product:
        product = f"{product}-USD"
    return product


@dataclass(frozen=True)
class TradeEvidenceEnvelope:
    product_id: str
    producer: str
    producer_version: str
    evidence_cutoff_ts: float | None
    available_at_ts: float | None
    expires_at_ts: float | None
    readiness: str
    failure_reason: str | None = None
    provenance: dict[str, Any] = field(default_factory=dict)
    payload: dict[str, Any] = field(default_factory=dict)
    contract_version: str = CONTRACT_VERSION

    @property
    def role(self) -> str:
        return PRODUCER_ROLES.get(self.producer, "unknown")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_MAX_SCAN_DEPTH = 64
_MAX_SCAN_NODES = 200_000


def _non_finite_error(value: Any) -> str | None:
    """Scan a whole envelope for NaN/Infinity, which JSON cannot carry.

    Iterative, with depth and size limits, so a hostile payload cannot blow
    the stack or stall the pass. Applies to every producer, including
    context and shadow envelopes.
    """
    stack = [(value, 0)]
    seen = 0
    while stack:
        item, depth = stack.pop()
        seen += 1
        if seen > _MAX_SCAN_NODES or depth > _MAX_SCAN_DEPTH:
            return "payload_too_large"
        if isinstance(item, float):
            if not math.isfinite(item):
                return "non_finite_number"
        elif isinstance(item, Mapping):
            stack.extend((v, depth + 1) for v in item.values())
        elif isinstance(item, (list, tuple)):
            stack.extend((v, depth + 1) for v in item)
    return None


def validate_envelope(data: Any) -> tuple[TradeEvidenceEnvelope | None, list[str]]:
    """Parse an envelope dict. Returns ``(envelope, [])`` or ``(None, errors)``."""
    if isinstance(data, TradeEvidenceEnvelope):
        data = data.to_dict()
    if not isinstance(data, Mapping):
        return None, ["envelope_not_a_mapping"]
    errors: list[str] = []
    scan = _non_finite_error(data)
    if scan:
        errors.append(scan)
    if data.get("contract_version") != CONTRACT_VERSION:
        errors.append("unsupported_contract_version")
    product_id = _product_id(data.get("product_id"))
    if not product_id:
        errors.append("product_id_missing")
    producer = str(data.get("producer") or "")
    if producer not in PRODUCER_ROLES:
        errors.append("unknown_producer")
    producer_version = str(data.get("producer_version") or "")
    if not producer_version:
        errors.append("producer_version_missing")
    readiness = data.get("readiness")
    if readiness not in READINESS_STATES:
        errors.append("invalid_readiness")
    failure_reason = data.get("failure_reason")
    if readiness in READINESS_STATES and readiness != "ready" and not failure_reason:
        errors.append("failure_reason_missing")

    stamps = {}
    for name in ("evidence_cutoff_ts", "available_at_ts", "expires_at_ts"):
        raw = data.get(name)
        stamps[name] = safe_timestamp(raw)
        if raw is not None and stamps[name] is None:
            errors.append(f"{name}_invalid")
    if readiness == "ready":
        for name, value in stamps.items():
            if value is None:
                errors.append(f"{name}_missing")
    cutoff, available, expires = (
        stamps["evidence_cutoff_ts"],
        stamps["available_at_ts"],
        stamps["expires_at_ts"],
    )
    if cutoff is not None and available is not None and available < cutoff:
        errors.append("available_before_cutoff")
    if cutoff is not None and expires is not None and expires <= cutoff:
        errors.append("expires_before_cutoff")

    provenance = data.get("provenance")
    if not isinstance(provenance, Mapping):
        errors.append("provenance_missing")
        provenance = {}
    elif not isinstance(provenance.get("outcome_validated"), bool):
        errors.append("outcome_validated_missing")
    payload = data.get("payload")
    if not isinstance(payload, Mapping):
        errors.append("payload_missing")
        payload = {}
    if not errors and readiness == "ready":
        if producer == PRODUCER_CHART_READER:
            errors.extend(_candle_errors(payload, cutoff, available, expires))
        elif producer == PRODUCER_CHART_STRUCTURE:
            errors.extend(
                _window_errors(cutoff, expires, STRUCTURE_POSTURE_TTL_SECONDS)
            )
    if errors:
        return None, errors
    return (
        TradeEvidenceEnvelope(
            product_id=product_id,
            producer=producer,
            producer_version=producer_version,
            evidence_cutoff_ts=cutoff,
            available_at_ts=available,
            expires_at_ts=expires,
            readiness=str(readiness),
            failure_reason=str(failure_reason) if failure_reason else None,
            provenance=dict(provenance),
            payload=dict(payload),
        ),
        [],
    )


def _window_errors(cutoff: float, expires: float, step: float) -> list[str]:
    errors = []
    if cutoff % step:
        errors.append("cutoff_not_on_candle_boundary")
    if expires - cutoff > step:
        errors.append("ttl_exceeds_one_candle")
    return errors


def _chart_series(chart: Any) -> list[list[Any]] | None:
    """Candles as plain lists, or ``None`` when the chart has none."""
    if not isinstance(chart, Mapping):
        return None
    candles = chart.get("candles")
    if not isinstance(candles, (list, tuple)):
        return None
    return [list(c) if isinstance(c, (list, tuple)) else c for c in candles]


def setup_wave(payload: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The wave the setup evaluator reads for this payload's timeframe.

    ``coinbase_execution_agent`` prefers ``wave_analysis[timeframe]`` when it
    is a mapping, and otherwise reads ``wave_analysis`` itself. Validation and
    the decision loop both use this, so the candles that get validated are the
    candles that get priced.
    """
    wave = payload.get("wave_analysis")
    if not isinstance(wave, Mapping):
        return None
    timeframe = payload.get("timeframe")
    nested = wave.get(timeframe) if isinstance(timeframe, str) else None
    return nested if isinstance(nested, Mapping) else wave


def canonical_setup_wave(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The validated wave, flattened so no nested timeframe read can shadow it."""
    wave = setup_wave(payload) or {}
    return {k: v for k, v in wave.items() if k not in TIMEFRAME_SECONDS}


def _chart_errors(
    chart: Any, step: float, cutoff: float, available: float
) -> list[str]:
    if not isinstance(chart, Mapping):
        return ["payload_candles_missing"]
    errors = []
    granularity = chart.get("granularity_seconds")
    if granularity is not None and _number(granularity) != step:
        errors.append("granularity_mismatch")
    candles = chart.get("candles")
    stamps = []
    if isinstance(candles, (list, tuple)):
        for candle in candles:
            ts = (
                safe_timestamp(candle[0])
                if isinstance(candle, (list, tuple)) and candle
                else None
            )
            if ts is None:
                return errors + ["candle_timestamp_invalid"]
            stamps.append(ts)
    if not stamps:
        return errors + ["payload_candles_missing"]
    # The evaluator prices candles[-1] as the newest bar, so the series must
    # be strictly ascending: no duplicates and nothing out of order.
    if any(a >= b for a, b in zip(stamps, stamps[1:])):
        errors.append("candles_not_strictly_ascending")
    if any(ts % step for ts in stamps):
        errors.append("candle_not_aligned")
    closed_at = max(stamps) + step
    if cutoff != closed_at:
        errors.append("cutoff_mismatch_with_candles")
    if closed_at > available:
        errors.append("forming_candle_at_cutoff")
    return errors


def _candle_errors(
    payload: Mapping[str, Any], cutoff: float, available: float, expires: float
) -> list[str]:
    """Reconcile a ready Chart Read's timestamps with the candles it carries.

    The series checked is the one the evaluator will price (``setup_wave``).
    When the payload also carries an outer chart beside a nested timeframe
    read, that chart is checked too and must hold the same candles. In each
    series the cutoff must be the newest candle's close at the canonical
    timeframe duration, every candle must sit on that timeframe's grid, the
    newest candle must have closed by ``available_at_ts``, and the setup may
    live for at most one more candle.
    """
    timeframe = payload.get("timeframe")
    step = TIMEFRAME_SECONDS.get(timeframe) if isinstance(timeframe, str) else None
    if step is None:
        return ["timeframe_not_canonical"]
    errors = []
    setup = payload.get("setup_kind")
    if not isinstance(setup, str) or setup.split("_", 1)[0] != timeframe:
        errors.append("setup_timeframe_mismatch")
    outer = payload.get("wave_analysis")
    wave = setup_wave(payload)
    if wave is None:
        return errors + ["payload_candles_missing"]
    errors.extend(_chart_errors(wave.get("chart"), step, cutoff, available))
    if wave is not outer and isinstance(outer, Mapping) and "chart" in outer:
        for error in _chart_errors(outer.get("chart"), step, cutoff, available):
            if error not in errors:
                errors.append(error)
        if _chart_series(outer.get("chart")) != _chart_series(wave.get("chart")):
            errors.append("chart_series_conflict")
    errors.extend(_window_errors(cutoff, expires, step))
    return errors


def freshness_rejection(envelope: TradeEvidenceEnvelope, now: float) -> str | None:
    """Why this envelope must not drive a ticket at ``now``, or ``None``."""
    if envelope.readiness != "ready":
        return f"evidence_not_ready:{envelope.readiness}"
    if envelope.available_at_ts is None or now < envelope.available_at_ts:
        return "evidence_not_yet_available"
    if envelope.expires_at_ts is None or now >= envelope.expires_at_ts:
        return "evidence_expired"
    return None


def _last_closed_candle_ts(candles: Any) -> float | None:
    if not isinstance(candles, (list, tuple)) or not candles:
        return None
    stamps = []
    for candle in candles:
        if isinstance(candle, (list, tuple)) and candle:
            ts = _number(candle[0])
            if ts is not None:
                stamps.append(ts)
    return max(stamps) if stamps else None


def chart_read_envelope(
    read: Mapping[str, Any] | None,
    *,
    product_id: str,
    as_of_ts: float,
    timeframe: str = "1h",
    structure: Mapping[str, Any] | None = None,
    ttl_seconds: float | None = None,
) -> dict[str, Any]:
    """Wrap a Chart Read (``chart_reader.analyze_candles``) as an actionable envelope.

    ``read`` may be the full chart read or its ``wave_analysis``. The wave must
    have been built from closed bars only: a read whose newest bar closes after
    ``as_of_ts`` is marked ``incomplete``. The setup expires one bar after its
    cutoff unless ``ttl_seconds`` says otherwise. ``structure`` is an optional
    ``chart_structure.radar_structure`` result recorded in provenance.
    """
    step = _GRANULARITY_SECONDS.get(timeframe)
    ttl = float(ttl_seconds) if ttl_seconds is not None else float(step or 3600)
    read = read if isinstance(read, Mapping) else {}
    wave = read.get("wave_analysis") if "wave_analysis" in read else read
    wave = wave if isinstance(wave, Mapping) else {}
    # The cutoff comes from the series the evaluator will price.
    priced = setup_wave({"wave_analysis": wave, "timeframe": timeframe}) or {}
    chart = priced.get("chart") if isinstance(priced.get("chart"), Mapping) else {}
    candles = chart.get("candles") or []
    last_open = _last_closed_candle_ts(candles)
    granularity = _number(chart.get("granularity_seconds")) or step

    readiness, failure = "ready", None
    cutoff = None
    if not wave:
        readiness, failure = "incomplete", "wave_analysis_missing"
    elif not priced.get("available"):
        reason = str(priced.get("reason") or "wave_unavailable")
        readiness = "warming" if reason in _WARMING_REASONS else "incomplete"
        failure = reason
    elif last_open is None or not granularity:
        readiness, failure = "incomplete", "no_closed_candles"
    else:
        cutoff = last_open + granularity
        if cutoff > as_of_ts:
            # The read includes a bar that had not closed: no honest cutoff.
            readiness, failure, cutoff = "incomplete", "forming_bar_in_read", None
        elif as_of_ts >= cutoff + ttl:
            readiness, failure = "stale", "read_older_than_ttl"

    structure_posture = None
    structure_validated = False
    if isinstance(structure, Mapping):
        posture = structure.get("posture")
        if isinstance(posture, Mapping):
            structure_posture = posture.get("key")
        structure_validated = structure.get("outcome_validated") is True

    envelope = TradeEvidenceEnvelope(
        product_id=_product_id(product_id),
        producer=PRODUCER_CHART_READER,
        producer_version=CHART_READER_VERSION,
        evidence_cutoff_ts=cutoff,
        available_at_ts=float(as_of_ts),
        expires_at_ts=(cutoff + ttl) if cutoff is not None else None,
        readiness=readiness,
        failure_reason=failure,
        provenance={
            "source": "chart_reader.build_wave_analysis",
            "timeframe": timeframe,
            "candle_count": len(candles) if isinstance(candles, list) else 0,
            # Chart Read setups have not been outcome-validated, and a
            # structure posture never upgrades them.
            "outcome_validated": bool(priced.get("outcome_validated") is True),
            "structure_posture": structure_posture,
            "structure_outcome_validated": structure_validated,
        },
        payload={
            "setup_kind": f"{timeframe}_{SETUP_WAVE_C_RECLAIM}",
            "timeframe": timeframe,
            "wave_analysis": dict(wave),
        },
    )
    return envelope.to_dict()


def structure_posture_envelope(
    structure: Mapping[str, Any] | None,
    *,
    product_id: str,
    as_of_ts: float,
    evidence_cutoff_ts: float | None = None,
    ttl_seconds: float = STRUCTURE_POSTURE_TTL_SECONDS,
) -> dict[str, Any]:
    """Wrap ``chart_structure.radar_structure`` as a context-only envelope.

    ``radar_structure`` drops unclosed bars, so by default the cutoff is the
    last 15-minute boundary at or before ``as_of_ts``.
    """
    structure = structure if isinstance(structure, Mapping) else {}
    cutoff = (
        float(evidence_cutoff_ts)
        if evidence_cutoff_ts is not None
        else math.floor(as_of_ts / 900) * 900.0
    )
    reads = (
        structure.get("reads") if isinstance(structure.get("reads"), Mapping) else {}
    )
    readiness, failure = "ready", None
    if not reads:
        readiness, failure = "incomplete", "no_structure_reads"
    elif as_of_ts >= cutoff + ttl_seconds:
        readiness, failure = "stale", "read_older_than_ttl"
    posture = structure.get("posture")
    envelope = TradeEvidenceEnvelope(
        product_id=_product_id(product_id),
        producer=PRODUCER_CHART_STRUCTURE,
        producer_version=CHART_STRUCTURE_VERSION,
        evidence_cutoff_ts=cutoff,
        available_at_ts=float(max(as_of_ts, cutoff)),
        expires_at_ts=cutoff + ttl_seconds,
        readiness=readiness,
        failure_reason=failure,
        provenance={
            "source": "chart_structure.radar_structure",
            "outcome_validated": structure.get("outcome_validated") is True,
        },
        payload={
            "posture": dict(posture) if isinstance(posture, Mapping) else None,
            "trend_4h": structure.get("trend_4h"),
            "reads": dict(reads),
        },
    )
    return envelope.to_dict()


__all__ = [
    "CONTRACT_VERSION",
    "PRODUCER_CHART_READER",
    "PRODUCER_CHART_STRUCTURE",
    "PRODUCER_INSTANT_RADAR",
    "PRODUCER_ROLES",
    "READINESS_STATES",
    "SETUP_1H_WAVE_C_RECLAIM",
    "TradeEvidenceEnvelope",
    "canonical_setup_wave",
    "chart_read_envelope",
    "freshness_rejection",
    "safe_timestamp",
    "setup_wave",
    "structure_posture_envelope",
    "validate_envelope",
]
