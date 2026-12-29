"""When a held coin may message about its stop again.

:mod:`holding_proximity` reports each time price crosses a stop. On a coin
priced in coarse steps, one step up counts as leaving the stop and one step
down as a new breach, so chop around the line sent the same "at or below its
stop" message minutes apart. This module decides which breaches message.

The first breach always does. After that the coin stays quiet until one of:

- Deeper: price is another 2.5% or one hourly ATR below the last alert's price,
  whichever is less. Every alert moves that reference, so the next one needs
  another full move down. A single price step is chop, not a deeper drop,
  unless it is worth 2.5% by itself.
- Recovered: price got back to 1.5% above the stop, then breached again.
- Quiet time over (``MW_WATCH_STOP_COOLDOWN_SECONDS``, 45 minutes by default):
  the coin crosses again. Never replay a muted crossing on a timer.

A coin that only sits below its stop gets no reminders. An alert that did not
reach you starts no quiet time, so it never mutes the next breach.

Records live in memory and are saved to the holdings SQLite file after the
alerts go out, so a restart does not resend and a locked or full database
neither delays nor repeats an alert.
"""

from __future__ import annotations

from contextlib import closing
from typing import Any

import holdings_brief as hb

DEEPER_PCT = 2.5
RECOVERY_PCT = 1.5
# Float prices: a quote exactly on a line must count as on it.
SLACK = 1e-9

FIELDS = ("alert_ts", "alert_price", "rearmed", "deferred")
EMPTY = dict(alert_ts=None, alert_price=None, rearmed=0, deferred=0)
SCHEMA = """CREATE TABLE IF NOT EXISTS holding_breach_state (
    symbol TEXT PRIMARY KEY,
    alert_ts REAL,
    alert_price REAL,
    rearmed INTEGER NOT NULL DEFAULT 0,
    deferred INTEGER NOT NULL DEFAULT 0
)"""


def cooldown_seconds() -> int:
    return hb.env_int("MW_WATCH_STOP_COOLDOWN_SECONDS", 2700, 1800, 3600)


def deeper(reference: float, price: float, atr: float | None, step: float) -> bool:
    """Price fell a full move below ``reference``, the last alert's price."""
    drop = reference - price
    if drop >= reference * DEEPER_PCT / 100 * (1 - SLACK):
        return True
    return bool(atr) and drop >= atr * (1 - SLACK) and drop > 1.5 * step


def _price_step(value: Any) -> float:
    """The coin's smallest price move, or 0 when Coinbase did not say."""
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def advance(
    record: dict[str, Any] | None,
    price: float,
    stop: float,
    *,
    crossed: bool,
    now: float,
    atr: float | None = None,
    step: float = 0.0,
) -> tuple[dict[str, Any], str | None]:
    """One tick for one coin: its new record and why it may message, if it may."""
    rec = {**EMPTY, **(record or {})}
    if price > stop:
        if price >= stop * (1 + RECOVERY_PCT / 100) * (1 - SLACK):
            rec.update(rearmed=1, deferred=0)
        return rec, None
    # Discard pending reminders persisted by older watchers.
    rec["deferred"] = 0
    if rec["alert_price"] is None:
        # Already below its stop before this module existed: adopt it quietly.
        rec["alert_price"] = price
    quiet = (
        rec["alert_ts"] is not None and abs(now - rec["alert_ts"]) < cooldown_seconds()
    )
    if rec["rearmed"] or (crossed and not quiet):
        return rec, "breach"
    if deeper(rec["alert_price"], price, atr, step):
        return rec, "deeper"
    return rec, None


def _records(store) -> dict[str, dict[str, Any]]:
    """Saved records, read once and then kept on the store."""
    records = getattr(store, "_breach_records", None)
    if records is None:
        with closing(store._connect()) as db, db:
            db.execute(SCHEMA)
            rows = db.execute(
                "SELECT symbol, " + ", ".join(FIELDS) + " FROM holding_breach_state"
            ).fetchall()
        records = {row[0]: dict(zip(FIELDS, tuple(row)[1:])) for row in rows}
        store._breach_records, store._breach_unsaved = records, set()
    return records


def gate(store, observations, moves, now: float) -> list[dict[str, Any]]:
    """Swap this tick's stop hits for the breaches that may message.

    ``moves`` come from :func:`holding_proximity.update`; the others pass
    through. A stop hit that may message carries ``breach``, its reason.
    """
    records = _records(store)
    hits = {m["symbol"]: m for m in moves if m["kind"] == "stop_hit"}
    allowed = [m for m in moves if m["kind"] != "stop_hit"]
    for obs in observations:
        symbol, lines = obs["symbol"], obs["lines"]
        if not lines["stop"]:
            continue
        before = records.get(symbol)
        record, reason = advance(
            before,
            obs["price"],
            lines["stop"],
            crossed=symbol in hits,
            now=now,
            atr=None if lines["atr_assumed"] else lines["atr"],
            step=_price_step(obs["base"].get("price_increment")),
        )
        if record != before:
            records[symbol] = record
            store._breach_unsaved.add(symbol)
        if reason:
            hit = hits.get(symbol) or {
                "symbol": symbol,
                "from": "STOP_HIT",
                "to": "STOP_HIT",
                "kind": "stop_hit",
            }
            allowed.append({**hit, "breach": reason})
    return allowed


def settle(store, event: dict[str, Any], delivery: str, now: float) -> None:
    """Record an alert the gate allowed, once its delivery is known."""
    # Without Telegram the Portfolio page's list is where alerts reach you.
    reached = delivery in (
        "sent",
        "queued",
        "skipped:not_configured",
        "skipped:small_holding",  # the page's list is where it was meant to go
    )
    _records(store)[event["symbol"]] = dict(
        EMPTY, alert_ts=now if reached else None, alert_price=event["price"]
    )
    store._breach_unsaved.add(event["symbol"])


def save(store) -> None:
    """Write changed records. On failure they stay queued for the next tick."""
    unsaved = getattr(store, "_breach_unsaved", None)
    if not unsaved:
        return
    records = _records(store)
    with closing(store._connect()) as db, db:
        db.executemany(
            "INSERT OR REPLACE INTO holding_breach_state (symbol, "
            + ", ".join(FIELDS)
            + ") VALUES (?, ?, ?, ?, ?)",
            [(s, *(records[s][f] for f in FIELDS)) for s in unsaved],
        )
    unsaved.clear()
