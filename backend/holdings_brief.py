"""Half-hourly holdings brief: sell levels for watchlist coins the owner holds.

The brief is the intersection of the owner's watchlists and the owner's live
Coinbase holdings. Every cycle records one snapshot of the published sell plan
for each of those coins (stop trigger and limit, first trim, support zone) and
compares it with the previous snapshot. Only *transitions* count as changes —
a level that moved, or price that has just come close to (or through) a stop or
trim level — so a coin sitting near its stop does not re-alert every cycle.

The levels come from :mod:`sell_side_intelligence` unchanged. They are
descriptive and not outcome-validated; this module only selects, records and
compares them. It never places an order.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "holdings_brief.sqlite"
DEFAULT_INTERVAL_SECONDS = 1800
DEFAULT_NEAR_PCT = 2.0
DEFAULT_MOVE_PCT = 1.0
DEFAULT_MAX_PER_DAY = 6
MESSAGE_PARAM_MAX_CHARS = 700

# Order in which changes are listed in a message: most urgent first.
CHANGE_PRIORITY = (
    "stop_breached",
    "trim_reached",
    "near_stop",
    "near_trim",
    "stop_moved",
    "trim_moved",
    "added",
    "removed",
)


def _number(value: Any) -> float | None:
    try:
        if value is None or isinstance(value, bool):
            return None
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _env_float(name: str, default: float, minimum: float, maximum: float) -> float:
    value = _number(os.getenv(name))
    if value is None:
        return default
    return max(minimum, min(value, maximum))


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(str(os.getenv(name, "")).strip())
    except ValueError:
        return default
    return max(minimum, min(value, maximum))


def near_pct() -> float:
    return _env_float("MW_HOLDINGS_BRIEF_NEAR_PCT", DEFAULT_NEAR_PCT, 0.1, 20.0)


def move_pct() -> float:
    return _env_float("MW_HOLDINGS_BRIEF_MOVE_PCT", DEFAULT_MOVE_PCT, 0.1, 50.0)


def max_per_day() -> int:
    return _env_int("MW_HOLDINGS_BRIEF_MAX_PER_DAY", DEFAULT_MAX_PER_DAY, 0, 48)


# Changes that go to WhatsApp by default. Trim moves and coins joining or
# leaving the brief are shown on the page only, so a large brief does not use
# up the daily cap on minor news.
DEFAULT_NOTIFY_KINDS = ("stop_breached", "trim_reached", "near_stop", "near_trim", "stop_moved")


def notify_kinds() -> set[str]:
    raw = os.getenv("MW_HOLDINGS_BRIEF_NOTIFY_KINDS")
    if raw is None or not raw.strip():
        return set(DEFAULT_NOTIFY_KINDS)
    return {k.strip() for k in raw.split(",") if k.strip() in CHANGE_PRIORITY}


def interval_seconds() -> int:
    return _env_int(
        "MW_HOLDINGS_BRIEF_INTERVAL_SECONDS", DEFAULT_INTERVAL_SECONDS, 300, 86_400
    )


def next_run_ts(now: float, interval: int) -> int:
    """Next wall-clock boundary (e.g. :00 and :30 for a 30-minute interval)."""
    return int((math.floor(now / interval) + 1) * interval)


def _symbol(value: Any) -> str:
    return str(value or "").upper().split("-")[0]


def select_symbols(held: Iterable[str], watchlist: Iterable[str]) -> list[str]:
    """Watchlist coins the owner holds, sorted. Both sides normalised."""
    held_set = {_symbol(s) for s in held if _symbol(s)}
    watch_set = {_symbol(s) for s in watchlist if _symbol(s)}
    return sorted(
        s for s in held_set & watch_set if re.fullmatch(r"[A-Z0-9]{1,20}", s)
    )


def _pct_from(price: float | None, level: float | None) -> float | None:
    if price is None or level is None or price <= 0:
        return None
    return round((level - price) / price * 100.0, 2)


def entries_from_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compact, JSON-safe brief entries from risk-board rows."""
    entries = []
    for row in rows or []:
        symbol = _symbol(row.get("symbol") or row.get("product_id"))
        if not symbol:
            continue
        plan = row.get("plan") or {}
        price = _number(row.get("price_usd")) or _number(plan.get("current_price"))
        available = bool(plan.get("available"))
        stop = plan.get("stop") or {}
        profit = plan.get("profit") or {}
        zone = plan.get("support_zone") or {}
        stop_trigger = _number(stop.get("trigger_price")) if available else None
        first_trim = _number(profit.get("first_trim_price")) if available else None
        entries.append(
            {
                "symbol": symbol,
                "available": available and stop_trigger is not None,
                "reason": None if available else plan.get("reason"),
                "price": price,
                "quantity": _number(row.get("quantity")),
                "market_value_usd": _number(row.get("market_value_usd")),
                "stop_trigger": stop_trigger,
                "stop_limit": _number(stop.get("limit_price")) if available else None,
                "stop_distance_pct": _pct_from(price, stop_trigger),
                "first_trim": first_trim,
                "trim_distance_pct": _pct_from(price, first_trim),
                "support_low": _number(zone.get("low")) if available else None,
                "support_high": _number(zone.get("high")) if available else None,
                "status": row.get("status"),
            }
        )
    entries.sort(key=lambda e: e["symbol"])
    return entries


def _near_stop(entry: dict[str, Any], near: float) -> bool:
    d = entry.get("stop_distance_pct")
    return entry.get("available") and d is not None and -near <= d < 0


def _breached(entry: dict[str, Any]) -> bool:
    d = entry.get("stop_distance_pct")
    return bool(entry.get("available")) and d is not None and d >= 0


def _near_trim(entry: dict[str, Any], near: float) -> bool:
    d = entry.get("trim_distance_pct")
    return bool(entry.get("available")) and d is not None and 0 < d <= near


def _trim_reached(entry: dict[str, Any]) -> bool:
    d = entry.get("trim_distance_pct")
    return bool(entry.get("available")) and d is not None and d <= 0


def _moved(old: float | None, new: float | None, threshold: float) -> float | None:
    if old is None or new is None or old <= 0:
        return None
    change = (new - old) / old * 100.0
    return round(change, 2) if abs(change) >= threshold else None


def detect_changes(
    previous: list[dict[str, Any]] | None,
    current: list[dict[str, Any]],
    *,
    near: float | None = None,
    move: float | None = None,
) -> list[dict[str, Any]]:
    """Transitions between two snapshots. The first snapshot has none."""
    if previous is None:
        return []
    near = near_pct() if near is None else near
    move = move_pct() if move is None else move
    before = {e["symbol"]: e for e in previous}
    after = {e["symbol"]: e for e in current}
    changes: list[dict[str, Any]] = []

    for symbol, entry in after.items():
        prior = before.get(symbol)
        if prior is None:
            changes.append({"kind": "added", "symbol": symbol, "entry": entry})
            continue
        if not entry.get("available"):
            continue
        # A cycle whose plan was unavailable gives no baseline: compare levels
        # only when both sides published them.
        both = bool(prior.get("available"))
        if _breached(entry) and not (both and _breached(prior)):
            changes.append({"kind": "stop_breached", "symbol": symbol, "entry": entry})
        elif _near_stop(entry, near) and not (
            both and (_near_stop(prior, near) or _breached(prior))
        ):
            changes.append({"kind": "near_stop", "symbol": symbol, "entry": entry})
        if _trim_reached(entry) and not (both and _trim_reached(prior)):
            changes.append({"kind": "trim_reached", "symbol": symbol, "entry": entry})
        elif _near_trim(entry, near) and not (
            both and (_near_trim(prior, near) or _trim_reached(prior))
        ):
            changes.append({"kind": "near_trim", "symbol": symbol, "entry": entry})
        if both:
            stop_change = _moved(prior.get("stop_trigger"), entry.get("stop_trigger"), move)
            if stop_change is not None:
                changes.append(
                    {
                        "kind": "stop_moved",
                        "symbol": symbol,
                        "entry": entry,
                        "from": prior.get("stop_trigger"),
                        "change_pct": stop_change,
                    }
                )
            trim_change = _moved(prior.get("first_trim"), entry.get("first_trim"), move)
            if trim_change is not None:
                changes.append(
                    {
                        "kind": "trim_moved",
                        "symbol": symbol,
                        "entry": entry,
                        "from": prior.get("first_trim"),
                        "change_pct": trim_change,
                    }
                )

    for symbol in before.keys() - after.keys():
        changes.append({"kind": "removed", "symbol": symbol})

    rank = {kind: index for index, kind in enumerate(CHANGE_PRIORITY)}
    changes.sort(key=lambda c: (rank.get(c["kind"], 99), c["symbol"]))
    return changes


def carry_forward(
    previous: list[dict[str, Any]] | None, current: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Keep the last published levels when this cycle could not compute them.

    A candle or quote outage would otherwise blank a coin's levels and, when
    they came back, replay "near stop" as if it were new. The kept entry is
    marked ``stale`` and keeps its original ``as_of``, so the page can say the
    levels are from an earlier cycle.
    """
    if not previous:
        return current
    before = {e["symbol"]: e for e in previous}
    kept = []
    for entry in current:
        prior = before.get(entry["symbol"])
        if not entry.get("available") and prior and prior.get("available"):
            kept.append(
                {
                    **prior,
                    "stale": True,
                    "reason": entry.get("reason"),
                }
            )
        else:
            kept.append(entry)
    return kept


def fmt_price(value: float | None) -> str:
    if value is None:
        return "n/a"
    if value >= 1000:
        return f"{value:,.0f}"
    if value >= 1:
        return f"{value:,.2f}"
    if value >= 0.01:
        return f"{value:.4f}"
    return f"{value:.8f}".rstrip("0")


def describe_change(change: dict[str, Any]) -> str:
    kind = change["kind"]
    symbol = change["symbol"]
    entry = change.get("entry") or {}
    price = fmt_price(entry.get("price"))
    stop = fmt_price(entry.get("stop_trigger"))
    trim = fmt_price(entry.get("first_trim"))
    if kind == "stop_breached":
        return f"{symbol} {price} is at or below its stop {stop}"
    if kind == "near_stop":
        return f"{symbol} {price} is {abs(entry['stop_distance_pct']):.1f}% above its stop {stop}"
    if kind == "trim_reached":
        return f"{symbol} {price} reached its first trim {trim}"
    if kind == "near_trim":
        return f"{symbol} {price} is {entry['trim_distance_pct']:.1f}% below its first trim {trim}"
    if kind == "stop_moved":
        direction = "up" if change["change_pct"] > 0 else "down"
        return f"{symbol} stop {direction} {fmt_price(change.get('from'))} to {stop}"
    if kind == "trim_moved":
        direction = "up" if change["change_pct"] > 0 else "down"
        return f"{symbol} first trim {direction} {fmt_price(change.get('from'))} to {trim}"
    if kind == "added":
        if entry.get("available"):
            return f"{symbol} added: stop {stop}, first trim {trim}"
        return f"{symbol} added"
    if kind == "removed":
        return f"{symbol} no longer in the brief"
    return f"{symbol} changed"


def sanitize_param(text: str, limit: int = MESSAGE_PARAM_MAX_CHARS) -> str:
    """WhatsApp template text: no newlines or tabs, no 4+ space runs, capped."""
    flat = re.sub(r"[\r\n\t]+", " ", str(text or ""))
    flat = re.sub(r" {2,}", " ", flat).strip()
    if len(flat) > limit:
        flat = flat[: limit - 1].rstrip(" ;,") + "…"
    return flat


def message_summary(changes: list[dict[str, Any]], limit: int = MESSAGE_PARAM_MAX_CHARS) -> str:
    """One line for the template's single parameter, most urgent first.

    Whole items only; what does not fit is counted as "+N more on the page".
    """
    parts = [sanitize_param(describe_change(c), limit) for c in changes]
    kept: list[str] = []
    for index, part in enumerate(parts):
        remaining = len(parts) - index - 1
        tail = f" (+{remaining} more on the page)" if remaining else ""
        candidate = "; ".join([*kept, part])
        if len(candidate) + len(tail) > limit:
            break
        kept.append(part)
    if not kept and parts:
        return sanitize_param(parts[0], limit)
    dropped = len(parts) - len(kept)
    text = "; ".join(kept)
    if dropped:
        text += f" (+{dropped} more on the page)"
    return text


class HoldingsBriefStore:
    """One row per cycle: the entries, the changes, and what delivery did."""

    def __init__(self, db_path: str | Path | None = None):
        configured = os.getenv("MW_HOLDINGS_BRIEF_DB")
        self.db_path = Path(db_path or configured or DEFAULT_DB_PATH)
        self._lock = threading.Lock()
        self._ready = False

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        if not self._ready:
            with self._lock:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS holdings_brief_snapshots (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_ts INTEGER NOT NULL,
                        entries_json TEXT NOT NULL,
                        changes_json TEXT NOT NULL,
                        delivery TEXT NOT NULL DEFAULT 'none',
                        delivered_ts INTEGER
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_holdings_brief_created "
                    "ON holdings_brief_snapshots (created_ts)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_holdings_brief_delivered "
                    "ON holdings_brief_snapshots (delivered_ts)"
                )
                conn.commit()
                self._ready = True
        return conn

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "created_ts": row["created_ts"],
            "entries": json.loads(row["entries_json"]),
            "changes": json.loads(row["changes_json"]),
            "delivery": row["delivery"],
            "delivered_ts": row["delivered_ts"],
        }

    def latest(self) -> dict[str, Any] | None:
        """The latest real snapshot; test-send rows are skipped."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM holdings_brief_snapshots "
                "WHERE delivery NOT LIKE 'test:%' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        finally:
            conn.close()
        return self._row(row) if row else None

    def recent_changes(self, limit: int = 20) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM holdings_brief_snapshots WHERE changes_json != '[]' "
                "ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit), 200)),),
            ).fetchall()
        finally:
            conn.close()
        return [self._row(row) for row in rows]

    def record(
        self,
        entries: list[dict[str, Any]],
        changes: list[dict[str, Any]],
        *,
        now: float,
    ) -> int:
        conn = self._connect()
        try:
            cur = conn.execute(
                "INSERT INTO holdings_brief_snapshots "
                "(created_ts, entries_json, changes_json) VALUES (?, ?, ?)",
                (int(now), json.dumps(entries), json.dumps(changes)),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()

    def set_delivery(self, snapshot_id: int, delivery: str, *, now: float | None) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE holdings_brief_snapshots SET delivery = ?, delivered_ts = ? "
                "WHERE id = ?",
                (delivery[:200], int(now) if now is not None else None, snapshot_id),
            )
            conn.commit()
        finally:
            conn.close()

    def record_test_send(self, *, now: float) -> None:
        """A test message counts against the daily cap like a real one."""
        snapshot_id = self.record([], [], now=now)
        self.set_delivery(snapshot_id, "test:sent", now=now)

    def sent_since(self, since_ts: float) -> int:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM holdings_brief_snapshots "
                "WHERE delivered_ts IS NOT NULL AND delivered_ts >= ?",
                (int(since_ts),),
            ).fetchone()
        finally:
            conn.close()
        return int(row[0] if row else 0)


_STORE: HoldingsBriefStore | None = None
_STORE_LOCK = threading.Lock()


def get_store() -> HoldingsBriefStore:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = HoldingsBriefStore()
        return _STORE


def run_cycle(
    *,
    store: HoldingsBriefStore,
    rows: list[dict[str, Any]],
    sender: Any,
    now: float | None = None,
) -> dict[str, Any]:
    """Record one snapshot from risk-board rows and deliver its changes."""
    now = float(now if now is not None else time.time())
    entries = entries_from_rows(rows)
    for entry in entries:
        entry["as_of"] = int(now)
    latest = store.latest()
    previous = latest["entries"] if latest else None
    entries = carry_forward(previous, entries)
    changes = detect_changes(previous, entries)
    snapshot_id = store.record(entries, changes, now=now)
    delivery = "none"
    delivered_ts = None
    kinds = notify_kinds()
    to_send = [c for c in changes if c["kind"] in kinds]
    if changes and not to_send:
        delivery = "page_only"
        store.set_delivery(snapshot_id, delivery, now=None)
    elif to_send:
        cap = max_per_day()
        if not sender.configured():
            delivery = "skipped:not_configured"
        elif store.sent_since(now - 86_400) >= cap:
            delivery = "skipped:daily_cap"
        else:
            ok, detail = sender.send_text(message_summary(to_send))
            delivery = "sent" if ok else f"failed:{detail}"
            delivered_ts = now if ok else None
        store.set_delivery(snapshot_id, delivery, now=delivered_ts)
    return {
        "snapshot_id": snapshot_id,
        "entries": len(entries),
        "changes": len(changes),
        "delivery": delivery,
    }

