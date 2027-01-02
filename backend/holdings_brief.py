"""Half-hourly holdings brief: sell levels for every coin the owner holds.

Every cycle records one snapshot of the published sell plan for each held coin
(stop trigger and limit, first trim, support zone, volatility), with the
position's size, its share of the portfolio and whether it is on one of the
owner's watchlists. The snapshot is the page's source of truth and the level
map the real-time watcher (:mod:`holdings_watch`) checks live prices against.

Each snapshot is compared with the previous one. Only *transitions* count as
changes, so a coin sitting near its stop is not reported every cycle. From this
half-hourly comparison only stop moves on medium and large positions go to
Telegram by default; touches of a stop or trim are the watcher's job, in real
time.

The levels come from :mod:`sell_side_intelligence` unchanged. They describe
recent price structure, are not outcome-validated, and are never placed as
orders.
"""

from __future__ import annotations

import html
import json
import math
import os
import re
import sqlite3
from collections import deque
import threading
import time
from contextlib import closing
from decimal import Decimal
import holding_defense
from pathlib import Path
from typing import Any, Iterable

from macro_industry_scanner import STABLECOINS

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "holdings_brief.sqlite"
DEFAULT_INTERVAL_SECONDS = 1800
DEFAULT_NEAR_PCT = 2.0
DEFAULT_MOVE_PCT = 1.0
DISTANT_STOP_PCT = 12.0
DISTANT_RATCHET_MIN_MOVE_PCT = 2.0
DEFAULT_MAX_PER_DAY = 6
DEFAULT_CARRY_MAX_SECONDS = 7200
MESSAGE_MAX_CHARS = 3500

# Position tiers. A position is "large" if either its USD value or its share of
# the portfolio reaches the large threshold, "medium" likewise, else "small".
DEFAULT_LARGE_USD = 5000.0
DEFAULT_LARGE_SHARE_PCT = 10.0
DEFAULT_MEDIUM_USD = 500.0
DEFAULT_MEDIUM_SHARE_PCT = 2.0
TIERS = ("large", "medium", "small")

# Order in which changes are listed: most urgent first.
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
DEFAULT_NOTIFY_KINDS = ("stop_moved",)
NOTIFY_TIERS = ("large", "medium")

# Alerts and changes about a stop, trim or support line. A stablecoin has no
# such lines; its sharp moves and halted pairs still alert.
LEVEL_ALERT_KINDS = (
    "stop_hit",
    "near_stop",
    "support_broken",
    "support_held",
    "trim_hit",
    "near_trim",
)
STABLECOIN_REASON = "Stablecoin: no stop or trim levels."


def _number(value: Any) -> float | None:
    try:
        if value is None or isinstance(value, bool):
            return None
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def env_float(name: str, default: float, minimum: float, maximum: float) -> float:
    value = _number(os.getenv(name))
    if value is None:
        return default
    return max(minimum, min(value, maximum))


def env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(str(os.getenv(name, "")).strip())
    except ValueError:
        return default
    return max(minimum, min(value, maximum))


def near_pct() -> float:
    return env_float("MW_HOLDINGS_BRIEF_NEAR_PCT", DEFAULT_NEAR_PCT, 0.1, 20.0)


def move_pct() -> float:
    return env_float("MW_HOLDINGS_BRIEF_MOVE_PCT", DEFAULT_MOVE_PCT, 0.1, 50.0)


def max_per_day() -> int:
    return env_int("MW_HOLDINGS_BRIEF_MAX_PER_DAY", DEFAULT_MAX_PER_DAY, 0, 48)


def cap_since(since_ts: float) -> float:
    """Start of a cap's counting window. ``MW_ALERT_CAP_RESET_TS`` (epoch
    seconds) restarts every Telegram cap from that moment without deleting
    sent rows; the caps themselves stay on, and the setting stops mattering
    once the window has moved past it."""
    try:
        floor = float(os.environ.get("MW_ALERT_CAP_RESET_TS") or 0)
    except ValueError:
        floor = 0.0
    return max(float(since_ts), floor)


def carry_max_seconds() -> int:
    """How long a coin may keep its last published levels (default 2 h)."""
    return env_int(
        "MW_HOLDINGS_BRIEF_CARRY_MAX_SECONDS", DEFAULT_CARRY_MAX_SECONDS, 0, 86_400
    )


def interval_seconds() -> int:
    return env_int(
        "MW_HOLDINGS_BRIEF_INTERVAL_SECONDS", DEFAULT_INTERVAL_SECONDS, 300, 86_400
    )


def notify_kinds() -> set[str]:
    raw = os.getenv("MW_HOLDINGS_BRIEF_NOTIFY_KINDS")
    if raw is None or not raw.strip():
        return set(DEFAULT_NOTIFY_KINDS)
    return {k.strip() for k in raw.split(",") if k.strip() in CHANGE_PRIORITY}


def app_url() -> str:
    base = str(os.getenv("MW_APP_BASE_URL") or "https://bhabit.net").strip().rstrip("/")
    return f"{base}/app/portfolio"


def position_tier(value_usd: float | None, share_pct: float | None) -> str:
    value = value_usd or 0.0
    share = share_pct or 0.0
    if value >= env_float(
        "MW_WATCH_LARGE_USD", DEFAULT_LARGE_USD, 0, 1e9
    ) or share >= env_float(
        "MW_WATCH_LARGE_SHARE_PCT", DEFAULT_LARGE_SHARE_PCT, 0, 100
    ):
        return "large"
    if value >= env_float(
        "MW_WATCH_MEDIUM_USD", DEFAULT_MEDIUM_USD, 0, 1e9
    ) or share >= env_float(
        "MW_WATCH_MEDIUM_SHARE_PCT", DEFAULT_MEDIUM_SHARE_PCT, 0, 100
    ):
        return "medium"
    return "small"


def next_run_ts(now: float, interval: int) -> int:
    """Next wall-clock boundary (e.g. :00 and :30 for a 30-minute interval)."""
    return int((math.floor(now / interval) + 1) * interval)


def is_stale(created_ts: float, now: float) -> bool:
    """A brief this old has missed two runs in a row."""
    return now - created_ts > 2 * interval_seconds() + 300


def _symbol(value: Any) -> str:
    return str(value or "").upper().split("-")[0]


def normalize_symbols(values: Iterable[str]) -> set[str]:
    return {
        s for s in (_symbol(v) for v in values) if re.fullmatch(r"[A-Z0-9]{1,20}", s)
    }


def _pct_from(price: float | None, level: float | None) -> float | None:
    if price is None or level is None or price <= 0:
        return None
    return round((level - price) / price * 100.0, 2)


def entries_from_rows(
    rows: Iterable[dict[str, Any]],
    *,
    total_usd: float | None = None,
    watchlist: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Compact, JSON-safe brief entries from risk-board rows, biggest first."""
    watched = normalize_symbols(watchlist)
    total = _number(total_usd)
    entries = []
    for row in rows or []:
        symbol = _symbol(row.get("symbol") or row.get("product_id"))
        if not symbol:
            continue
        plan = row.get("plan") or {}
        price = _number(row.get("price_usd")) or _number(plan.get("current_price"))
        stablecoin = symbol in STABLECOINS
        available = bool(plan.get("available")) and not stablecoin
        stop = plan.get("stop") or {}
        profit = plan.get("profit") or {}
        zone = plan.get("support_zone") or {}
        structure = plan.get("market_structure") or {}
        stop_trigger = _number(stop.get("trigger_price")) if available else None
        first_trim = _number(profit.get("first_trim_price")) if available else None
        quantity = _number(row.get("quantity"))
        value = _number(row.get("market_value_usd"))
        if value is None and quantity is not None and price is not None:
            value = quantity * price
        share = round(value / total * 100.0, 2) if value is not None and total else None
        entries.append(
            {
                "symbol": symbol,
                "available": available and stop_trigger is not None,
                "reason": (
                    STABLECOIN_REASON
                    if stablecoin
                    else None if available else plan.get("reason")
                ),
                "price": price,
                "quantity": quantity,
                "value_usd": round(value, 2) if value is not None else None,
                "share_pct": share,
                "tier": position_tier(value, share),
                "on_watchlist": symbol in watched,
                "stop_trigger": stop_trigger,
                "hourly_atr": _number(structure.get("atr")),
                "atr_48h": _number(structure.get("atr_48h")),
                "price_increment": row.get("price_increment"),
                "volume_24h_usd": _number(row.get("volume_24h_usd")),
                "orders_known": row.get("orders_known"),
                "stop_orders": row.get("stop_orders") or [],
                "orders_as_of": row.get("orders_as_of"),
                "fee_rate": _number(row.get("fee_rate")),
                "stop_limit": _number(stop.get("limit_price")) if available else None,
                "stop_distance_pct": _pct_from(price, stop_trigger),
                "first_trim": first_trim,
                "trim_distance_pct": _pct_from(price, first_trim),
                "support_low": _number(zone.get("low")) if available else None,
                "support_high": _number(zone.get("high")) if available else None,
                "atr_pct": _number(structure.get("atr_pct")) if available else None,
                "status": row.get("status"),
            }
        )
    entries.sort(key=lambda e: (-(e["value_usd"] or 0.0), e["symbol"]))
    return entries


def _near_stop(entry: dict[str, Any], near: float) -> bool:
    d = entry.get("stop_distance_pct")
    return bool(entry.get("available")) and d is not None and -near <= d < 0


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
    from holdings_watch import position

    def within(e, side):
        if near is not None or not e.get("price"):
            return (_near_stop if side == "stop" else _near_trim)(
                e, near if near is not None else near_pct()
            )
        return position(e, e["price"], 1, 1, None)["near_" + side]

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
        elif within(entry, "stop") and not (
            both and (within(prior, "stop") or _breached(prior))
        ):
            changes.append({"kind": "near_stop", "symbol": symbol, "entry": entry})
        if _trim_reached(entry) and not (both and _trim_reached(prior)):
            changes.append({"kind": "trim_reached", "symbol": symbol, "entry": entry})
        elif within(entry, "trim") and not (
            both and (within(prior, "trim") or _trim_reached(prior))
        ):
            changes.append({"kind": "near_trim", "symbol": symbol, "entry": entry})
        if both:
            for kind, key in (
                ("stop_moved", "stop_trigger"),
                ("trim_moved", "first_trim"),
            ):
                change = _moved(prior.get(key), entry.get(key), move)
                if change is not None:
                    changes.append(
                        {
                            "kind": kind,
                            "symbol": symbol,
                            "entry": entry,
                            "from": prior.get(key),
                            "change_pct": change,
                        }
                    )

    for symbol in before.keys() - after.keys():
        changes.append({"kind": "removed", "symbol": symbol})

    rank = {kind: index for index, kind in enumerate(CHANGE_PRIORITY)}
    changes.sort(key=lambda c: (rank.get(c["kind"], 99), c["symbol"]))
    return changes


def carry_forward(
    previous: list[dict[str, Any]] | None,
    current: list[dict[str, Any]],
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Keep the last published levels when this cycle could not compute them.

    A candle or quote outage would otherwise blank a coin's levels and, when
    they came back, replay "near stop" as if it were new. The kept entry is
    marked ``stale``, keeps its original ``as_of`` and its levels, and takes
    this cycle's position size and price (distances are recomputed from it).
    Levels older than ``carry_max_seconds()`` are dropped instead, so the
    watch never alerts on stops computed hours ago.
    """
    if not previous:
        return current
    before = {e["symbol"]: e for e in previous}
    oldest = None if now is None else now - carry_max_seconds()
    kept = []
    for entry in current:
        prior = before.get(entry["symbol"])
        if (
            not entry.get("available")
            and entry["symbol"] not in STABLECOINS
            and prior
            and prior.get("available")
            and (oldest is None or (_number(prior.get("as_of")) or 0) >= oldest)
        ):
            price = _number(entry.get("price")) or _number(prior.get("price"))
            kept.append(
                {
                    **prior,
                    "stale": True,
                    "price": price,
                    "stop_distance_pct": _pct_from(price, prior.get("stop_trigger")),
                    "trim_distance_pct": _pct_from(price, prior.get("first_trim")),
                    "reason": entry.get("reason"),
                    "quantity": entry.get("quantity"),
                    "value_usd": entry.get("value_usd"),
                    "share_pct": entry.get("share_pct"),
                    "tier": entry.get("tier"),
                    "orders_known": entry.get("orders_known"),
                    "stop_orders": entry.get("stop_orders") or [],
                    "orders_as_of": entry.get("orders_as_of"),
                    "fee_rate": (
                        prior.get("fee_rate")
                        if entry.get("fee_rate") is None
                        else entry["fee_rate"]
                    ),
                    "on_watchlist": entry.get("on_watchlist"),
                }
            )
        else:
            kept.append(entry)
    return kept


LEVEL_FIELDS = (
    "stop_trigger",
    "active_stop",
    "deep_structure_floor",
    "stop_limit",
    "stop_distance_pct",
    "first_trim",
    "trim_distance_pct",
    "support_low",
    "support_high",
)


def without_levels(entry: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        **entry,
        **dict.fromkeys(LEVEL_FIELDS),
        "available": False,
        "stale": False,
        "reason": reason,
    }


def expire_carried(entries: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """Carried levels past ``carry_max_seconds()`` lose their levels.

    The watch reads the latest snapshot between briefs, and briefs can keep
    skipping (for example while the portfolio is unavailable), so the age
    limit is enforced here too. Size, price and ATR stay, so move and volume
    alerts keep working. Stablecoin levels saved by older snapshots go too.
    """
    oldest = now - carry_max_seconds()
    kept = []
    for entry in entries:
        if entry.get("available") and entry["symbol"] in STABLECOINS:
            entry = without_levels(entry, STABLECOIN_REASON)
        elif (
            entry.get("stale")
            and entry.get("available")
            and (_number(entry.get("as_of")) or 0) < oldest
        ):
            entry = without_levels(entry, "Carried levels expired.")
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


def level_price(value: float) -> str:
    """A level with enough digits to place it, and to tell a stop from its limit."""
    return fmt_price(value) if value >= 100 else f"{Decimal(f'{value:.5g}'):f}"


def fmt_usd(value: float | None) -> str:
    if value is None:
        return "$?"
    return f"${value:,.0f}"


def risk_text(entry, spot, stop):
    passed = spot <= stop
    fresh = holding_defense.next_stop(entry, spot) if passed else None
    # Counted as the Portfolio page counts it. A passed level holds nothing, so
    # the open part counts to the new one under the price.
    level = (fresh[0] if fresh else None) if passed else stop
    dollars = holding_defense.risk_to_stops(entry, spot, level)
    risk = (
        f"~{fmt_usd(dollars)} at risk after fees"
        if dollars is not None
        else "position risk unavailable"
    )
    if passed:
        # Never print a passed level as a stop to place: Coinbase would refuse it.
        text = (
            f"Spot ${level_price(spot)} · Stop already breached (${level_price(stop)} passed)"
            " · remaining position exposed"
        )
        if fresh:
            text += "\nNew stop under spot ${} / limit ${}".format(
                *map(level_price, fresh)
            )
        text += f" · {risk}"
    else:
        text = f"Spot ${fmt_price(spot)} · Protect Stop ${fmt_price(stop)} ({(stop - spot) / spot:+.2%} · {risk})"
    if holding_defense.risk_capped(entry, spot):
        text += "\nRisk ceiling inside 2 hourly ATR"
    orders = [o for o in entry.get("stop_orders") or [] if o.get("stop_price")]
    armed = [
        o for o in orders if not o.get("stop_triggered") and o["stop_price"] < spot
    ]
    if armed:
        status = "Coinbase open stop armed: " + ", ".join(
            f"${fmt_price(o['stop_price'])} ({o.get('covered_pct_of_holding') or 0:.0f}% coverage)"
            for o in armed
        )
    elif orders:
        status = "Coinbase stop trigger reached · check fill"
    elif entry.get("orders_known") is True:
        status = "UNPROTECTED — no Coinbase stop order"
    else:
        status = "Coinbase stop order status unknown"
    from portfolio_risk import timestamp

    stamp = timestamp(entry.get("orders_as_of"))
    if stamp:
        status += time.strftime(" (checked %H:%M UTC)", time.gmtime(stamp))
    return text + "\n" + status


def notify_stop_move(prior, stop, spot):
    move = abs(stop - prior) / prior * 100
    return stop >= spot * (1 - DISTANT_STOP_PCT / 100) and (
        move >= DISTANT_RATCHET_MIN_MOVE_PCT
        or math.isclose(move, DISTANT_RATCHET_MIN_MOVE_PCT)
    )


def describe_change(change: dict[str, Any]) -> str:
    """Plain text, for the page."""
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
        return (
            f"{symbol} first trim {direction} {fmt_price(change.get('from'))} to {trim}"
        )
    if kind == "added":
        if entry.get("available"):
            return f"{symbol} added: stop {stop}, first trim {trim}"
        return f"{symbol} added"
    if kind == "removed":
        return f"{symbol} no longer held"
    return f"{symbol} changed"


def brief_message(changes: list[dict[str, Any]], limit: int = MESSAGE_MAX_CHARS) -> str:
    """Telegram HTML for the half-hourly level changes, most urgent first."""
    header = "<b>📋 BHABIT · sell levels moved</b>\n"
    footer = (
        f'\n\n<a href="{html.escape(app_url())}">Open the Portfolio page →</a>'
        "\n<i>Sell-level formula, not proven to predict. No orders are placed.</i>"
    )
    lines: list[str] = []
    for index, change in enumerate(changes):
        entry = change.get("entry") or {}
        size = ""
        if entry.get("value_usd") is not None:
            size = f"\n   {str(entry.get('tier') or '').capitalize()} position · {fmt_usd(entry.get('value_usd'))}"
        spot = change.get("spot")
        stop = entry.get("stop_trigger")
        context = "\n   " + risk_text(entry, spot, stop) if spot and stop else ""
        line = "• " + html.escape(describe_change(change) + context + size)
        remaining = len(changes) - index - 1
        more = f"\n…and {remaining} more on the page" if remaining else ""
        if (
            len(header)
            + sum(len(x) + 1 for x in lines)
            + len(line)
            + len(more)
            + len(footer)
            > limit
        ):
            lines.append(f"…and {len(changes) - index} more on the page")
            break
        lines.append(line)
    return "\n".join([header, *lines]) + footer


class HoldingsBriefStore:
    """Brief snapshots and real-time alerts, in one SQLite file."""

    def __init__(self, db_path: str | Path | None = None):
        configured = os.getenv("MW_HOLDINGS_BRIEF_DB")
        self.db_path = Path(db_path or configured or DEFAULT_DB_PATH)
        self._lock = threading.Lock()
        self._ready = False
        self.delivery_lock = threading.RLock()
        self.pending_alerts = deque()
        self.recent_dispatches = deque()
        self.saved_limits = None  # holding_limits: None until they were read once

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        if not self._ready:
            with self._lock:
                import alert_state

                alert_state.migrate(conn)
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS holdings_brief_snapshots (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_ts INTEGER NOT NULL,
                        entries_json TEXT NOT NULL,
                        changes_json TEXT NOT NULL,
                        meta_json TEXT NOT NULL DEFAULT '{}',
                        delivery TEXT NOT NULL DEFAULT 'none',
                        delivered_ts INTEGER
                    );
                    CREATE INDEX IF NOT EXISTS idx_holdings_brief_created
                        ON holdings_brief_snapshots (created_ts);
                    CREATE INDEX IF NOT EXISTS idx_holdings_brief_delivered
                        ON holdings_brief_snapshots (delivered_ts);
                    CREATE TABLE IF NOT EXISTS holdings_watch_alerts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts INTEGER NOT NULL,
                        symbol TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        tier TEXT NOT NULL,
                        urgent INTEGER NOT NULL,
                        severity REAL NOT NULL,
                        text TEXT NOT NULL,
                        delivery TEXT NOT NULL,
                        delivered INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS idx_holdings_watch_key
                        ON holdings_watch_alerts (symbol, kind, ts);
                    CREATE INDEX IF NOT EXISTS idx_holdings_watch_ts
                        ON holdings_watch_alerts (ts);
                    """
                )
                columns = {
                    row[1]
                    for row in conn.execute(
                        "PRAGMA table_info(holdings_brief_snapshots)"
                    )
                }
                if "meta_json" not in columns:  # databases from the first build
                    conn.execute(
                        "ALTER TABLE holdings_brief_snapshots "
                        "ADD COLUMN meta_json TEXT NOT NULL DEFAULT '{}'"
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
            "meta": json.loads(row["meta_json"] or "{}"),
            "delivery": row["delivery"],
            "delivered_ts": row["delivered_ts"],
        }

    def latest(self) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM holdings_brief_snapshots ORDER BY id DESC LIMIT 1"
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
        meta: dict[str, Any] | None = None,
        transaction=None,
    ) -> int:
        conn = transaction or self._connect()
        try:
            cur = conn.execute(
                "INSERT INTO holdings_brief_snapshots "
                "(created_ts, entries_json, changes_json, meta_json) VALUES (?, ?, ?, ?)",
                (
                    int(now),
                    json.dumps(entries),
                    json.dumps(changes),
                    json.dumps(meta or {}),
                ),
            )
            if transaction is None:
                conn.commit()
            return int(cur.lastrowid)
        finally:
            if transaction is None:
                conn.close()

    def set_delivery(
        self, snapshot_id: int, delivery: str, *, now: float | None
    ) -> None:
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

    def brief_sent_since(self, since_ts: float) -> int:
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

    # --- real-time alerts -------------------------------------------------

    def record_alert(
        self,
        *,
        now: float,
        symbol: str,
        kind: str,
        tier: str,
        urgent: bool,
        severity: float,
        text: str,
        delivery: str,
        transaction=None,
    ) -> int:
        conn = transaction or self._connect()
        try:
            cur = conn.execute(
                "INSERT INTO holdings_watch_alerts "
                "(ts, symbol, kind, tier, urgent, severity, text, delivery, delivered) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(now),
                    symbol,
                    kind,
                    tier,
                    1 if urgent else 0,
                    float(severity),
                    text,
                    delivery[:200],
                    1 if delivery in ("sent", "queued") else 0,
                ),
            )
            if transaction is None:
                conn.commit()
            return int(cur.lastrowid)
        finally:
            if transaction is None:
                conn.close()

    def last_alert(self, symbol: str, kind: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM holdings_watch_alerts WHERE symbol = ? AND kind = ? "
                "ORDER BY id DESC LIMIT 1",
                (symbol, kind),
            ).fetchone()
        finally:
            conn.close()
        return dict(row) if row else None

    def alerts_sent_since(
        self,
        since_ts: float,
        *,
        urgent: bool,
        kind: str | None = None,
        without: tuple[str, ...] = (),
    ) -> int:
        """Messages delivered since then: of one ``kind`` if given, and never
        of the kinds in ``without`` (those have limits of their own)."""
        sql = (
            "SELECT COUNT(*) FROM holdings_watch_alerts "
            "WHERE delivered = 1 AND urgent = ? AND ts >= ?"
        )
        values: list[Any] = [1 if urgent else 0, int(since_ts)]
        if kind:
            sql += " AND kind = ?"
            values.append(kind)
        if without:
            sql += f" AND kind NOT IN ({','.join('?' * len(without))})"
            values.extend(without)
        conn = self._connect()
        try:
            row = conn.execute(sql, values).fetchone()
        finally:
            conn.close()
        return int(row[0] if row else 0)

    def recent_alerts(self, limit: int = 20) -> list[dict[str, Any]]:
        """Newest first, without level alerts older builds sent for stablecoins."""
        coins, kinds = sorted(STABLECOINS), LEVEL_ALERT_KINDS
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT ts, symbol, kind, tier, urgent, text, delivery "
                "FROM holdings_watch_alerts WHERE kind != 'test' "
                f"AND NOT (symbol IN ({','.join('?' * len(coins))}) "
                f"AND kind IN ({','.join('?' * len(kinds))})) "
                "ORDER BY id DESC LIMIT ?",
                (*coins, *kinds, max(1, min(int(limit), 200))),
            ).fetchall()
        finally:
            conn.close()
        return [{**dict(row), "urgent": bool(row["urgent"])} for row in rows]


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
    total_usd: float | None = None,
    watchlist: Iterable[str] = (),
    live_prices: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Record one snapshot from risk-board rows and deliver its level moves."""
    now = float(now if now is not None else time.time())
    entries = entries_from_rows(rows, total_usd=total_usd, watchlist=watchlist)
    for entry in entries:
        entry["as_of"] = int(now)
    with closing(store._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        latest = db.execute(
            "SELECT created_ts,entries_json FROM holdings_brief_snapshots ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if latest and latest["created_ts"] > now:
            return {"skipped": "superseded"}
        previous = json.loads(latest["entries_json"]) if latest else None
        entries = carry_forward(previous, entries, now=now)
        held = {e["symbol"] for e in entries}
        for (s,) in db.execute("SELECT symbol FROM holding_defense_state").fetchall():
            if s not in held:
                db.execute("DELETE FROM holding_defense_state WHERE symbol=?", (s,))
        entries = [
            holding_defense.advance(
                db,
                e,
                live_prices.get(e["symbol"]) if live_prices is not None else e["price"],
            )
            for e in entries
        ]
        changes = detect_changes(previous, entries)
        snapshot_id = store.record(
            entries,
            changes,
            now=now,
            meta={"portfolio_total_usd": _number(total_usd)},
            transaction=db,
        )
    delivery = "none"
    delivered_ts = None
    kinds = notify_kinds()
    to_send = []
    for change in changes:
        entry = change.get("entry") or {}
        if change["kind"] not in kinds or entry.get("tier") not in NOTIFY_TIERS:
            continue
        spot = _number(
            live_prices.get(change["symbol"])
            if live_prices is not None
            else entry.get("price")
        )
        stop = entry.get("stop_trigger")
        if not spot or spot <= 0:
            continue
        if change["kind"] == "stop_moved":
            if os.getenv("SELL_LEVELS_MODE") == "v2" and not entry.get(
                "deep_structure_floor"
            ):
                continue
            if not notify_stop_move(change["from"], stop, spot):
                continue
        to_send.append({**change, "spot": spot})
    if changes and not to_send:
        delivery = "page_only"
        store.set_delivery(snapshot_id, delivery, now=None)
    elif to_send:
        if not sender.configured():
            delivery = "skipped:not_configured"
        elif store.brief_sent_since(cap_since(now - 86_400)) >= max_per_day():
            delivery = "skipped:daily_cap"
        else:
            ok, detail = sender.send_html(brief_message(to_send))
            delivery = "sent" if ok else f"failed:{detail}"
            delivered_ts = now if ok else None
        store.set_delivery(snapshot_id, delivery, now=delivered_ts)
    return {
        "snapshot_id": snapshot_id,
        "entries": len(entries),
        "changes": len(changes),
        "delivery": delivery,
    }
