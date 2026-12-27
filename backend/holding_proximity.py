"""Structural proximity states for held coins, and the messages they earn.

Each held coin sits in exactly one state, ordered by price:

    STOP_HIT < NEAR_STOP < BROKE_SUPPORT < TESTING_SUPPORT < ABOVE_SUPPORT
             < NEAR_TRIM < TRIM_HIT

All lines are measured in the coin's hourly ATR (``atr_pct`` from the brief),
so a noisy coin gets proportionally wider lines than a sleepy one. When a
support zone sits above the stop, the lines are also capped by the room
between them (``gap = support_low - stop``) so the states can never overlap:

- Broke Support: price <= support_low - min(0.15 ATR, 0.25 gap)
- Near Stop:     price <= stop + min(0.5 ATR, 0.45 gap)
  (no zone above the stop: stop + 1.5 ATR for large, 1.2 ATR otherwise)
- Testing Support: price <= support_high + 0.5 ATR
- Near Trim:     price >= trim - 0.5 ATR

The broke line is always at least 0.75 gap above the stop and the near-stop
line at most 0.45 gap above it, so the order above always holds.

A message is sent only when the confirmed state changes, never because a
timer ran out or a distance shrank inside the same state. The one exception is
Stop Hit: :mod:`holding_breach` decides when a breach may message again.

- Stop Hit and Trim Hit confirm on the first tick.
- Every other state change must be seen on at least two consecutive ticks
  spanning ``MW_WATCH_STATE_HOLD_SECONDS`` (12 s by default; the watch ticks
  every 8 s, so in practice the third sample).
- Moving back toward the neutral middle (for example from Near Stop up to
  Broke Support) needs price to clear the line by 0.25 ATR, so chop on a line
  does not flap.

The confirmed state is saved in the holdings SQLite file, so a restart does
not resend an alert. A save that fails (locked or full database) is retried on
the next tick and neither loses nor repeats one. No ATR yet? A nominal 1%
hourly ATR is assumed.

The levels are BHABIT's sell-level formula and are not proven to predict
anything. Nothing here places, prepares or suggests an order.
"""

from __future__ import annotations

import math
import os
import threading
from typing import Any

import holding_feed as feed

STATES = (
    "STOP_HIT",
    "NEAR_STOP",
    "BROKE_SUPPORT",
    "TESTING_SUPPORT",
    "ABOVE_SUPPORT",
    "NEAR_TRIM",
    "TRIM_HIT",
)
RANK = {name: i for i, name in enumerate(STATES)}
NEUTRAL = RANK["ABOVE_SUPPORT"]
IMMEDIATE = {"STOP_HIT", "TRIM_HIT"}

FALLBACK_ATR_PCT = 1.0
NEAR_STOP_ATR_K = 0.5
NEAR_STOP_GAP_K = 0.45
NO_ZONE_NEAR_STOP_ATR_K = {"large": 1.5, "medium": 1.2, "small": 1.2}
BROKE_ATR_K = 0.15
BROKE_GAP_K = 0.25
TESTING_ATR_K = 0.5
NEAR_TRIM_ATR_K = 0.5
HYSTERESIS_ATR_K = 0.25
MIN_HOLD_TICKS = 2

# Which transitions message which position size.
ROUTES = {
    "large": {
        "stop_hit",
        "near_stop",
        "support_broken",
        "support_held",
        "near_trim",
        "trim_hit",
    },
    "medium": {"stop_hit", "support_broken", "near_trim", "trim_hit"},
    "small": {"stop_hit", "trim_hit"},
}

LABELS = {
    "STOP_HIT": "Stop hit",
    "NEAR_STOP": "Near stop",
    "BROKE_SUPPORT": "Broke support",
    "TESTING_SUPPORT": "Testing support",
    "ABOVE_SUPPORT": "Above support",
    "NEAR_TRIM": "Near trim",
    "TRIM_HIT": "Trim hit",
}


def _env_float(name: str, default: float, low: float, high: float) -> float:
    try:
        value = float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value):
        return default
    return min(max(value, low), high)


def mode() -> str:
    """``state`` (default) or ``legacy`` (flat % bands and timer repeats)."""
    value = (os.getenv("MW_WATCH_PROXIMITY_MODE") or "state").strip().lower()
    return "legacy" if value == "legacy" else "state"


def hold_seconds() -> float:
    return _env_float("MW_WATCH_STATE_HOLD_SECONDS", 12.0, 0.0, 600.0)


def _num(value: Any) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) and n > 0 else None


def lines(
    entry: dict[str, Any], price: float, tier: str, sensitivity: float = 1.0
) -> dict[str, Any] | None:
    """Price lines that separate the states, or None without levels."""
    if not entry.get("available"):
        return None
    stop = _num(entry.get("stop_trigger"))
    trim = _num(entry.get("first_trim"))
    if not stop and not trim:
        return None
    atr_pct = _num(entry.get("atr_pct"))
    atr = price * (atr_pct or FALLBACK_ATR_PCT) / 100.0
    sens = sensitivity if sensitivity and sensitivity > 0 else 1.0
    low = _num(entry.get("support_low"))
    high = _num(entry.get("support_high")) or low
    if low and high and high < low:
        low, high = high, low
    zone = bool(low and (not stop or low > stop))
    gap = low - stop if zone and stop else None

    near_stop = broke = testing = None
    if stop:
        if gap:
            width = min(NEAR_STOP_ATR_K * atr * sens, NEAR_STOP_GAP_K * gap)
        else:
            width = NO_ZONE_NEAR_STOP_ATR_K.get(tier, 1.2) * atr * sens
        near_stop = stop + width
    if zone:
        broke = low - (
            min(BROKE_ATR_K * atr, BROKE_GAP_K * gap) if gap else BROKE_ATR_K * atr
        )
        testing = high + TESTING_ATR_K * atr * sens
    near_trim = trim - NEAR_TRIM_ATR_K * atr * sens if trim else None
    return {
        "stop": stop,
        "near_stop": near_stop,
        "trailing_defense": bool(entry.get("deep_structure_floor")),
        "support_low": low if zone else None,
        "support_high": high if zone else None,
        "broke": broke,
        "testing": testing,
        "near_trim": near_trim,
        "trim": trim,
        "atr": atr,
        "atr_assumed": atr_pct is None,
        "margin": HYSTERESIS_ATR_K * atr,
    }


def classify(price: float, g: dict[str, Any]) -> str:
    if g["stop"] and price <= g["stop"]:
        return "STOP_HIT"
    if g["trim"] and price >= g["trim"]:
        return "TRIM_HIT"
    if g["near_stop"] and price <= g["near_stop"]:
        return "NEAR_STOP"
    if g["broke"] and price <= g["broke"]:
        return "BROKE_SUPPORT"
    if g["near_trim"] and price >= g["near_trim"]:
        return "NEAR_TRIM"
    if g["testing"] and price <= g["testing"]:
        return "TESTING_SUPPORT"
    return "ABOVE_SUPPORT"


def candidate(current: str, price: float, g: dict[str, Any]) -> str:
    """The state price points to, with hysteresis toward the neutral middle."""
    raw = classify(price, g)
    c, r = RANK[current], RANK[raw]
    if r == c:
        return current
    if raw in IMMEDIATE:
        # A hit is a hit from any state: never soften it with hysteresis, even
        # when price crosses the neutral middle in one tick (near trim -> stop).
        return raw
    away = (c <= NEUTRAL and r < c) or (c >= NEUTRAL and r > c)
    if away:
        return STATES[r]
    up = r > c
    shifted = RANK[classify(price - g["margin"] if up else price + g["margin"], g)]
    if (up and shifted > c) or (not up and shifted < c):
        return STATES[shifted]
    return current


def transition_kind(prev: str, new: str, worst: str | None) -> str | None:
    """The message a confirmed move earns, or None."""
    p, n = RANK[prev], RANK[new]
    if new == "STOP_HIT":
        return "stop_hit"
    if new == "TRIM_HIT":
        return "trim_hit"
    if n < p:  # worse on the downside
        return {"NEAR_STOP": "near_stop", "BROKE_SUPPORT": "support_broken"}.get(new)
    if n > p:
        if new == "NEAR_TRIM" and p < n:
            return "near_trim"
        if (
            n >= RANK["TESTING_SUPPORT"]
            and worst
            and RANK[worst] <= RANK["BROKE_SUPPORT"]
        ):
            return "support_held"
    return None


def advance(
    record: dict[str, Any] | None, price: float, g: dict[str, Any], now: float
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """One tick for one coin. Returns the new record and a confirmed move."""
    rec = dict(record or {})
    current = rec.get("state") if rec.get("state") in RANK else "ABOVE_SUPPORT"
    rec.setdefault("since_ts", now)
    rec["state"] = current
    cand = candidate(current, price, g)
    if cand == current:
        rec.update(pending=None, pending_since=None, pending_count=0)
        return rec, None
    if cand not in IMMEDIATE and not (
        cand == "NEAR_STOP" and g.get("trailing_defense")
    ):
        pending = rec.get("pending")
        same_way = pending in RANK and (
            (RANK[pending] > RANK[current]) == (RANK[cand] > RANK[current])
        )
        if same_way:
            rec["pending_count"] = int(rec.get("pending_count") or 0) + 1
        else:
            rec.update(pending_since=now, pending_count=1)
        rec["pending"] = cand
        since = rec.get("pending_since")
        held = now - float(now if since is None else since)
        if rec["pending_count"] < MIN_HOLD_TICKS or held < hold_seconds():
            return rec, None
    worst = rec.get("worst")
    kind = transition_kind(current, cand, worst)
    rec.update(
        state=cand, since_ts=now, pending=None, pending_since=None, pending_count=0
    )
    if RANK[cand] < RANK["TESTING_SUPPORT"]:
        if not worst or RANK[cand] < RANK[worst]:
            rec["worst"] = cand
    elif kind == "support_held" or RANK[cand] >= NEUTRAL:
        rec["worst"] = None
    return rec, {"from": current, "to": cand, "kind": kind}


# --- persistence --------------------------------------------------------

SCHEMA = """CREATE TABLE IF NOT EXISTS holding_proximity_state (
    symbol TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    since_ts REAL NOT NULL,
    pending TEXT,
    pending_since REAL,
    pending_count INTEGER NOT NULL DEFAULT 0,
    worst TEXT,
    updated_ts REAL NOT NULL
)"""
FIELDS = ("state", "since_ts", "pending", "pending_since", "pending_count", "worst")
_lock = threading.Lock()


def load(store) -> dict[str, dict[str, Any]]:
    """Saved records, cached on the store after the first read."""
    cache = getattr(store, "_proximity_cache", None)
    if cache is not None:
        return cache
    with _lock:
        conn = store._connect()
        try:
            conn.execute(SCHEMA)
            rows = conn.execute(
                "SELECT symbol, " + ", ".join(FIELDS) + " FROM holding_proximity_state"
            ).fetchall()
            conn.commit()
        finally:
            conn.close()
    cache = {row[0]: dict(zip(FIELDS, tuple(row)[1:])) for row in rows}
    store._proximity_cache = cache
    return cache


def save(store, changed: dict[str, dict[str, Any]], now: float) -> None:
    if not changed:
        return
    with _lock:
        conn = store._connect()
        try:
            conn.execute(SCHEMA)
            conn.executemany(
                "INSERT OR REPLACE INTO holding_proximity_state "
                "(symbol, " + ", ".join(FIELDS) + ", updated_ts) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (symbol, *(rec.get(f) for f in FIELDS), now)
                    for symbol, rec in changed.items()
                ],
            )
            conn.commit()
        finally:
            conn.close()
    load(store).update(changed)


def update(store, observations, now: float) -> list[dict[str, Any]]:
    """Advance every observed coin. ``observations`` holds dicts with
    ``symbol``, ``price``, ``lines`` and ``tier``. Returns confirmed moves
    that the coin's size routes to a message, as dicts with ``symbol``,
    ``kind``, ``from`` and ``to``."""
    saved = load(store)
    changed: dict[str, dict[str, Any]] = {}
    moves: list[dict[str, Any]] = []
    for obs in observations:
        symbol, g = obs["symbol"], obs["lines"]
        before = saved.get(symbol)
        if before is None:
            # First sight (a new holding, or the first run after deploy):
            # adopt the current state quietly instead of announcing every coin
            # that already sits near its stop. Only a stop already hit is sent.
            state = classify(obs["price"], g)
            rec = dict(
                state=state,
                since_ts=now,
                pending=None,
                pending_since=None,
                pending_count=0,
                worst=state if RANK[state] < RANK["TESTING_SUPPORT"] else None,
            )
            move = (
                {"from": "ABOVE_SUPPORT", "to": state, "kind": state.lower()}
                if state == "STOP_HIT"
                or (state == "NEAR_STOP" and g.get("trailing_defense"))
                else None
            )
        else:
            rec, move = advance(before, obs["price"], g, now)
        if before is None or any(rec.get(f) != before.get(f) for f in FIELDS):
            changed[symbol] = rec
        if move and (
            move["kind"] in ROUTES.get(obs["tier"], ())
            or (g.get("trailing_defense") and move["kind"] == "near_stop")
        ):
            moves.append({"symbol": symbol, **move})
    saved.update(changed)
    unsaved = store.__dict__.setdefault("_proximity_unsaved", {})
    unsaved.update(changed)
    try:
        save(store, unsaved, now)
        unsaved.clear()
    except Exception as exc:
        feed.warn("proximity save", exc)
    return moves
