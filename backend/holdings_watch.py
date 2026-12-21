"""Real-time watch of held coins: alert immediately when something big happens.

Every backend price cycle (about 8 seconds) each held coin's live price is
checked against the latest half-hourly level map from :mod:`holdings_brief`.
An alert fires on:

- ``stop_hit``     price at or below the stop trigger
- ``near_stop``    price inside the near-stop band above the stop
- ``trim_hit``     price at or above the first trim
- ``near_trim``    price inside the near-trim band below the first trim
- ``sharp_drop`` / ``sharp_rise``  a move over 5 or 15 minutes beyond the
  coin's own alert line, scaled from its hourly ATR (normal volatility)
- ``volume_spike`` last hour's volume a multiple of the hour before

Position size decides how sensitive the watch is and how loud the message is:

=========  ===============================  ======================================
tier       when                              behaviour
=========  ===============================  ======================================
large      >= $5,000 or >= 10% of portfolio  widest bands, lowest move/volume lines,
                                             "LOOK NOW"; stop, near-stop, trim and
                                             sharp drops are urgent
medium     >= $500 or >= 2% of portfolio     narrower bands, higher lines, "Heads up";
                                             only a stop hit is urgent
small      anything smaller                  page only, except a stop hit (urgent)
=========  ===============================  ======================================

Stop and trim alerts default to structural states from
:mod:`holding_proximity`: one message per state change, never on a timer.
The flat bands and repeats described here apply to ``MW_WATCH_PROXIMITY_MODE=
legacy`` and, for sharp moves and volume, always. Three or more coins slipping
inside 15 minutes fold into one digest message (:mod:`holding_digest`).

Not spammy: one alert per coin and event, then a cooldown (30 minutes by
default). Inside the cooldown a second message goes out only if the event got
materially worse (severity up 50%: deeper below the stop, a bigger move, more
volume, much closer to the stop). Urgent alerts bypass the daily cap for minor
ones but have their own hourly ceiling as a safety net.

The stop and trim levels are BHABIT's sell-level formula; they are not proven
to predict anything. Alerts are messages only: nothing here places, prepares or
suggests an order.
"""

from __future__ import annotations

import html
import math
import threading
from collections import deque
from typing import Any, Iterable

import holdings_brief as hb
import holding_levels as levels
import holding_feed as feed
import holding_proximity as proximity
import holding_digest as digest
import context_enrichment as context
from contextlib import closing

WINDOWS_SECONDS = (300, 900)
SAMPLE_TOLERANCE_SECONDS = 45
TAPE_KEEP_SECONDS = 1200
MAX_PRICE_AGE_SECONDS = 60
ESCALATION_FACTOR = 1.5

TIER_RULES: dict[str, dict[str, float] | None] = {
    "large": {
        "near_stop_pct": 3.0,
        "near_trim_pct": 2.0,
        "move_atr_k": 2.0,
        "move_floor_300": 1.5,
        "move_floor_900": 2.5,
        "volume_x": 3.0,
    },
    "medium": {
        "near_stop_pct": 1.5,
        "near_trim_pct": 1.0,
        "move_atr_k": 3.0,
        "move_floor_300": 2.5,
        "move_floor_900": 4.0,
        "volume_x": 5.0,
    },
    "small": None,
}

KIND_ORDER = (
    "stop_hit",
    "near_stop",
    "support_broken",
    "sharp_drop",
    "trim_hit",
    "near_trim",
    "sharp_rise",
    "volume_spike",
    "support_held",
)


def sensitivity() -> float:
    return hb.env_float("MW_WATCH_SENSITIVITY", 1.0, 0.25, 4.0)


def cooldown_seconds() -> int:
    return hb.env_int("MW_WATCH_COOLDOWN_SECONDS", 1800, 60, 86_400)


def max_minor_per_day() -> int:
    return hb.env_int("MW_WATCH_MAX_MINOR_PER_DAY", 10, 0, 200)


def max_urgent_per_hour() -> int:
    return hb.env_int("MW_WATCH_MAX_URGENT_PER_HOUR", 12, 1, 120)


def is_urgent(kind: str, tier: str) -> bool:
    if kind in ("stop_hit", "pair_halted"):
        return True
    return tier == "large" and kind in {
        "near_stop",
        "support_broken",
        "trim_hit",
        "sharp_drop",
    }


class PriceTape:
    """Recent (ts, price) samples per symbol, for short-window moves."""

    def __init__(self, keep_seconds: int = TAPE_KEEP_SECONDS):
        self.keep_seconds = keep_seconds
        self._data: dict[str, deque[tuple[float, float]]] = {}
        self._lock = threading.Lock()

    def add(self, symbol: str, ts: float, price: float) -> None:
        if not price or price <= 0 or not math.isfinite(price):
            return
        with self._lock:
            series = self._data.setdefault(symbol, deque())
            if series and ts <= series[-1][0]:
                return  # same quote seen again
            series.append((ts, price))
            while series and series[0][0] < ts - self.keep_seconds:
                series.popleft()

    def change_pct(self, symbol: str, window: int, now: float) -> float | None:
        """Percent change from about ``window`` seconds ago to the latest sample."""
        with self._lock:
            series = list(self._data.get(symbol) or ())
        if len(series) < 2:
            return None
        latest_ts, latest = series[-1]
        if now - latest_ts > MAX_PRICE_AGE_SECONDS:
            return None
        target = latest_ts - window
        then = None
        for ts, price in series:
            if ts <= target + SAMPLE_TOLERANCE_SECONDS:
                then = (ts, price)
            else:
                break
        if then is None or then[0] < target - 4 * SAMPLE_TOLERANCE_SECONDS:
            return None
        return (latest / then[1] - 1.0) * 100.0


def move_threshold(
    rule: dict[str, float], atr_pct: float | None, window: int, sens: float
) -> float:
    """The coin's alert line for a move over ``window`` seconds, in percent.

    Hourly ATR scaled by sqrt(time) gives the coin's normal move over the
    window; the line is a multiple of that, never below a fixed floor, so a
    sleepy coin does not alert on ordinary noise.
    """
    floor = rule[f"move_floor_{window}"]
    if atr_pct and atr_pct > 0:
        line = max(floor, rule["move_atr_k"] * atr_pct * math.sqrt(window / 3600.0))
    else:
        line = floor * 1.5
    return line / sens


def position(entry, price, ts, now, total, level_mode=None):
    from alert_state import evaluate_position_state

    tiers = [
        (
            name.lower(),
            hb.env_float(f"MW_WATCH_{name}_USD", usd, 0, 1e9),
            hb.env_float(f"MW_WATCH_{name}_SHARE_PCT", share, 0, 100),
        )
        for name, usd, share in (("LARGE", 5000, 10), ("MEDIUM", 500, 2))
    ]
    quote = dict(
        price=price, ts_ms=(ts or 0) * 1000, product_status=entry.get("product_status")
    )
    return evaluate_position_state(
        entry,
        quote,
        {},
        dict(
            tiers=tiers,
            rules=TIER_RULES,
            sensitivity=sensitivity(),
            level_mode=level_mode or proximity.mode(),
        ),
        now * 1000,
        dict(total_usd=total),
    )


def evaluate(
    entries: Iterable[dict[str, Any]],
    prices: dict[str, float],
    *,
    tape: PriceTape,
    now: float,
    total_usd: float | None = None,
    volume_ratios: dict[str, float] | None = None,
    observations: list[dict[str, Any]] | None = None,
    level_mode: str | None = None,
) -> list[dict[str, Any]]:
    """Events for this tick, most serious first. Pure apart from reading the tape.

    In ``state`` level mode (the default, see :mod:`holding_proximity`) stop and
    trim events are not emitted here: each coin's price and lines are appended
    to ``observations`` and the state tracker decides what changed. ``legacy``
    keeps the flat % bands; the v2 shadow comparison still uses it.
    """
    sens = sensitivity()
    level_mode = level_mode or proximity.mode()
    state_mode = level_mode == "state"
    volume_ratios = volume_ratios or {}
    events: list[dict[str, Any]] = []
    for entry in entries:
        symbol = entry.get("symbol")
        price = prices.get(symbol)
        if not price and entry.get("product_status") not in (None, "online"):
            events.append(
                dict(
                    symbol=symbol,
                    kind="pair_halted",
                    price=None,
                    tier=entry.get("tier") or "small",
                    value_usd=entry.get("value_usd"),
                    severity=1,
                    urgent=True,
                )
            )
            continue
        if not symbol or not price or price <= 0:
            continue
        entry = position(entry, price, now, now, total_usd, level_mode)
        value, share, tier = entry["value_usd"], entry["share_pct"], entry["tier"]
        rule = TIER_RULES.get(tier)
        stop = entry.get("stop_trigger") if entry.get("available") else None
        trim = entry.get("first_trim") if entry.get("available") else None
        stop_dist = (price - stop) / price * 100.0 if stop else None  # % above stop
        trim_dist = (trim - price) / price * 100.0 if trim else None  # % below trim
        base = {
            "symbol": symbol,
            "tier": tier,
            "price": price,
            "value_usd": value,
            "share_pct": share,
            "move_15m": tape.change_pct(symbol, 900, now),
            "active_mode": entry.get("active_mode") if entry.get("atr") else "v1",
            "stop_limit": entry.get("stop_limit"),
            "atr": entry.get("atr"),
            "stop": stop,
            "trim": trim,
            "stop_dist": stop_dist,
            "trim_dist": trim_dist,
            "atr_pct": entry.get("atr_pct"),
            "support_low": entry.get("support_low"),
            "support_high": entry.get("support_high"),
        }

        def add(kind: str, severity: float, **detail: Any) -> None:
            events.append(
                {
                    **base,
                    **detail,
                    "kind": kind,
                    "severity": round(severity, 4),
                    "urgent": is_urgent(kind, tier),
                }
            )

        if entry["feed_state"] == "PAIR_HALTED":
            add("pair_halted", 1)
            continue
        if state_mode:
            lines = entry.get("proximity_lines")
            if observations is not None and lines:
                observations.append(
                    dict(symbol=symbol, price=price, lines=lines, tier=tier, base=base)
                )
            # A v2 breach follow-up is its own structural event.
            if (
                stop
                and price <= stop
                and entry.get("active_mode") == "v2"
                and entry.get("episode_signal") == "continuation"
            ):
                add(
                    "stop_hit",
                    2.0 + (stop - price) / stop * 100.0,
                    episode_signal="continuation",
                )
        elif stop and price <= stop:
            signal = (
                entry.get("episode_signal")
                if entry.get("active_mode") == "v2"
                else None
            )
            if (
                entry.get("active_mode") != "v2"
                or entry.get("stop_state") != "BREACHED"
                or signal
            ):
                add(
                    "stop_hit",
                    2.0 + (stop - price) / stop * 100.0,
                    episode_signal=signal,
                )
        elif entry["near_stop"]:
            add("near_stop", (rule["near_stop_pct"] * sens) / max(stop_dist, 0.05))
        if not rule:
            continue  # small positions: stop hit only
        if state_mode:
            pass
        elif trim and price >= trim:
            add("trim_hit", 2.0 + (price - trim) / trim * 100.0)
        elif entry["near_trim"]:
            add("near_trim", (rule["near_trim_pct"] * sens) / max(trim_dist, 0.05))

        best = None
        for window in WINDOWS_SECONDS:
            change = tape.change_pct(symbol, window, now)
            if change is None:
                continue
            line = move_threshold(rule, entry.get("atr_pct"), window, sens)
            ratio = abs(change) / line
            if ratio >= 1.0 and (best is None or ratio > best[0]):
                best = (ratio, window, change, line)
        if best:
            _, window, change, line = best
            add(
                "sharp_drop" if change < 0 else "sharp_rise",
                abs(change),
                move_pct=round(change, 2),
                window_minutes=window // 60,
                line_pct=round(line, 2),
                move_k=rule["move_atr_k"],
                move_floor=rule[f"move_floor_{window}"] / sens,
            )

        ratio = volume_ratios.get(symbol)
        if ratio is not None and ratio >= rule["volume_x"] / sens:
            add(
                "volume_spike",
                ratio,
                volume_ratio=round(ratio, 2),
                volume_line=round(rule["volume_x"] / sens, 2),
            )

    return sort_events(events)


def sort_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rank = {k: i for i, k in enumerate(KIND_ORDER)}
    tier_rank = {t: i for i, t in enumerate(hb.TIERS)}
    return sorted(
        events,
        key=lambda e: (
            not e["urgent"],
            tier_rank[e["tier"]],
            rank.get(e["kind"], -1),
            -(e["value_usd"] or 0),
        ),
    )


def transition_events(
    moves: list[dict[str, Any]], observations: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Alert events for confirmed state changes from :mod:`holding_proximity`."""
    bases = {o["symbol"]: o for o in observations}
    out = []
    for move in moves:
        obs = bases.get(move["symbol"])
        if not obs:
            continue
        base, kind = obs["base"], move["kind"]
        stop, price = base.get("stop"), base["price"]
        severity = (
            2.0 + (stop - price) / stop * 100.0 if kind == "stop_hit" and stop else 1.0
        )
        lines = obs["lines"]
        out.append(
            {
                **base,
                "support_low": lines.get("support_low") or base.get("support_low"),
                "support_high": lines.get("support_high") or base.get("support_high"),
                "lines": lines,
                "kind": kind,
                "severity": round(severity, 4),
                "urgent": is_urgent(kind, base["tier"]),
                "transition": True,
                "state_from": move["from"],
                "state_to": move["to"],
            }
        )
    return out


def _headline(event: dict[str, Any]) -> str:
    s = event["symbol"]
    kind = event["kind"]
    if kind == "pair_halted":
        return event["symbol"] + " · Trading unavailable"
    if kind == "stop_hit":
        return f"{s} is at or below its stop"
    if kind == "near_stop":
        return f"{s} is {event['stop_dist']:.1f}% above its stop"
    if kind == "trim_hit":
        return f"{s} reached its first trim"
    if kind == "near_trim":
        return f"{s} is {event['trim_dist']:.1f}% below its first trim"
    if kind == "support_broken":
        return f"{s} slipped below its support zone ({hb.fmt_price(event.get('support_low'))})"
    if kind == "support_held":
        return f"{s} reclaimed its support zone after breaking it"
    if kind in {"sharp_drop", "sharp_rise"}:
        verb = "fell" if kind == "sharp_drop" else "rose"
        return (
            f"{s} {verb} {abs(event['move_pct']):.1f}% in {event['window_minutes']} min "
            f"(its alert line is {event['line_pct']:.1f}%)"
        )
    if kind == "volume_spike":
        return f"{s} traded {event['volume_ratio']:.1f}× the previous hour's volume"
    return f"{s} alert"


def _tier_rule_text(tier: str) -> str:
    if tier == "large":
        usd = hb.env_float("MW_WATCH_LARGE_USD", hb.DEFAULT_LARGE_USD, 0, 1e9)
        share = hb.env_float(
            "MW_WATCH_LARGE_SHARE_PCT", hb.DEFAULT_LARGE_SHARE_PCT, 0, 100
        )
        return f"Large means at least {hb.fmt_usd(usd)} or {share:.0f}% of the portfolio, so it gets the widest warning bands."
    if tier == "medium":
        usd = hb.env_float("MW_WATCH_MEDIUM_USD", hb.DEFAULT_MEDIUM_USD, 0, 1e9)
        share = hb.env_float(
            "MW_WATCH_MEDIUM_SHARE_PCT", hb.DEFAULT_MEDIUM_SHARE_PCT, 0, 100
        )
        return (
            f"Medium means at least {hb.fmt_usd(usd)} or {share:.0f}% of the portfolio."
        )
    return "Small positions only alert when the stop is hit."


def explain(event: dict[str, Any]) -> list[str]:
    """Plain-text reasons for an alert: which rule fired, why that line, where
    the levels come from. Shown folded under the alert."""
    tier = event["tier"]
    rule = TIER_RULES.get(tier) or {}
    sens = sensitivity()
    kind = event["kind"]
    s = event["symbol"]
    out: list[str] = []
    if kind == "stop_hit":
        out.append(
            f"Price {hb.fmt_price(event['price'])} is at or below the stop trigger {hb.fmt_price(event['stop'])}."
        )
    elif kind == "near_stop" and event.get("transition"):
        out.append(
            f"Price {hb.fmt_price(event['price'])} is {event['stop_dist']:.1f}% above the stop "
            f"{hb.fmt_price(event['stop'])}, inside its near-stop line "
            f"{hb.fmt_price(event['lines']['near_stop'])}."
        )
    elif kind == "near_stop":
        out.append(
            f"Price is {event['stop_dist']:.1f}% above the stop. {tier.capitalize()} positions "
            f"warn inside {rule['near_stop_pct'] * sens:.1f}% of it."
        )
    elif kind == "support_broken":
        out.append(
            f"Price {hb.fmt_price(event['price'])} is below the support zone "
            f"{hb.fmt_price(event.get('support_low'))}–{hb.fmt_price(event.get('support_high'))} "
            f"and still above the stop {hb.fmt_price(event.get('stop'))}."
        )
    elif kind == "support_held":
        out.append(
            f"After breaking support, price {hb.fmt_price(event['price'])} is back at or above "
            f"{hb.fmt_price(event.get('support_low'))}."
        )
    elif kind == "near_trim" and event.get("transition"):
        out.append(
            f"Price {hb.fmt_price(event['price'])} is {event['trim_dist']:.1f}% below the first trim "
            f"{hb.fmt_price(event['trim'])}, inside its near-trim line "
            f"{hb.fmt_price(event['lines']['near_trim'])}."
        )
    elif kind == "trim_hit":
        out.append(
            f"Price {hb.fmt_price(event['price'])} is at or above the first trim {hb.fmt_price(event['trim'])}."
        )
    elif kind == "near_trim":
        out.append(
            f"Price is {event['trim_dist']:.1f}% below the first trim. {tier.capitalize()} positions "
            f"warn inside {rule['near_trim_pct'] * sens:.1f}% of it."
        )
    elif kind in {"sharp_drop", "sharp_rise"}:
        minutes = event["window_minutes"]
        moved = f"{s} moved {event['move_pct']:+.1f}% in {minutes} min; its alert line is {event['line_pct']:.1f}%."
        out.append(moved)
        atr = event.get("atr_pct")
        if atr:
            normal = atr * math.sqrt(minutes / 60.0)
            out.append(
                f"A normal {minutes}-min swing for {s} is about {normal:.1f}% (hourly ATR {atr:.1f}%). "
                f"The line is {event['move_k']:g}× that, never below {event['move_floor']:.1f}%."
            )
        else:
            out.append("No volatility history yet, so it uses a fixed line.")
    elif kind == "volume_spike":
        out.append(
            f"Last hour's volume was {event['volume_ratio']:.1f}× the hour before. "
            f"{tier.capitalize()} positions alert at {event['volume_line']:g}×."
        )
    size = hb.fmt_usd(event.get("value_usd"))
    share = event.get("share_pct")
    out.append(
        f"Position: {size}"
        + (f", {share:.0f}% of the portfolio. " if share is not None else ". ")
        + _tier_rule_text(tier)
    )
    if event.get("stop") or event.get("trim"):
        lo, hi = event.get("support_low"), event.get("support_high")
        zone = (
            f" Support zone {hb.fmt_price(lo)}–{hb.fmt_price(hi)}." if lo and hi else ""
        )
        atr = event.get("atr_pct")
        vol = (
            f" Hourly ATR {atr:.1f}%."
            if atr and kind not in {"sharp_drop", "sharp_rise"}
            else ""
        )
        out.append(
            "Stop and trim come from BHABIT's sell-level formula, built from recent price "
            f"structure and volatility.{zone}{vol}"
        )
    if kind == "stop_hit" and event.get("active_mode") == "v2":
        out.append(
            "During cooldown, the first limit breach or another half ATR decline can trigger a repeat."
        )
        return out
    if event.get("transition"):
        out.append(
            f"{s} sends again only when its state changes; re-entering the same state "
            f"within {cooldown_seconds() // 60} min stays quiet."
        )
        return out
    out.append(
        f"The same alert for {s} stays quiet for {cooldown_seconds() // 60} min unless it gets 50% worse."
    )
    return out


def format_message(event: dict[str, Any], *, escalation: bool = False) -> str:
    """Telegram HTML, laid out to scan: alert level, what happened, the
    position, an aligned block of levels, then the link and the caveat."""
    tier = event["tier"]
    if event["kind"] == "pair_halted":
        return "🔴 " + _headline(event)
    if tier == "large":
        lead = "🔴 LOOK NOW" if event["urgent"] else "🟠 LOOK NOW"
    elif tier == "medium":
        lead = "🔴 Heads up" if event["urgent"] else "🟡 Heads up"
    else:
        lead = "🔴 Stop hit · small position"
    size = f"{tier.capitalize()} position · {hb.fmt_usd(event['value_usd'])}"
    if event.get("share_pct") is not None:
        size += f" · {event['share_pct']:.0f}% of portfolio"

    rows = [("Price", hb.fmt_price(event["price"]), "")]
    if event.get("stop"):
        rows.append(
            ("Stop", hb.fmt_price(event["stop"]), f"{-event['stop_dist']:+.1f}%")
        )
    if event.get("trim"):
        rows.append(
            ("Trim", hb.fmt_price(event["trim"]), f"{event['trim_dist']:+.1f}%")
        )
    width = max(len(price) for _, price, _ in rows)
    table = "\n".join(
        f"{label:<6}{price:>{width}}  {dist}".rstrip() for label, price, dist in rows
    )

    lines = [f"<b>{html.escape(lead)}</b>"]
    if escalation:
        lines.append("<i>⚠️ worse than the last alert</i>")
    lines += [
        "",
        f"<b>{html.escape(_headline(event))}</b>",
        html.escape(size),
        "",
        f"<pre>{html.escape(table)}</pre>",
        "",
        "<blockquote expandable><b>Why this alert</b>\n"
        + "\n".join("• " + html.escape(reason) for reason in explain(event))
        + "</blockquote>",
        "",
        f'<a href="{html.escape(hb.app_url())}">Open the Portfolio page →</a>',
        "<i>Sell-level formula, not proven to predict. Alert only: no orders placed.</i>",
    ]
    return "\n".join(lines)


def optional(scope, action, default=None):
    try:
        return action()
    except Exception as exc:
        feed.warn(scope, exc)
        return default


def flush(store, sender):
    """Retry persistence only. Neither dispatch nor enrichment is replayed on rollback."""
    while store.pending_alerts:
        item = store.pending_alerts[0]
        event, now, delivery, receipt, bundle, escalation, text = item
        sent = delivery in ("sent", "queued")
        try:
            with closing(store._connect()) as db, db:
                key = levels.record(
                    db,
                    event,
                    now,
                    None if sent else delivery,
                    escalation=escalation,
                    receipt=receipt,
                    bundle=bundle,
                )
                if sent:
                    db.execute(
                        "INSERT OR REPLACE INTO alert_cooldowns VALUES(?,?,?,?,?,?,?,?)",
                        (
                            event["symbol"],
                            event["kind"],
                            key,
                            int(now * 1000),
                            int((now + cooldown_seconds()) * 1000),
                            event["severity"],
                            event["price"],
                            int(
                                bool(
                                    event["price"]
                                    and event["price"] <= (event.get("stop_limit") or 0)
                                )
                            ),
                        ),
                    )
                store.record_alert(
                    now=now,
                    symbol=event["symbol"],
                    kind=event["kind"],
                    tier=event["tier"],
                    urgent=event["urgent"],
                    severity=event["severity"],
                    text=_headline(event) + (" (worse)" if escalation else ""),
                    delivery=delivery,
                    transaction=db,
                )
        except Exception as exc:
            feed.warn("alert persistence", exc)
            return False
        store.pending_alerts.popleft()
        if receipt:
            optional(
                "context submit",
                lambda: context.background.submit(
                    optional,
                    "enrichment",
                    lambda ev=event, t=now, k=key, msg=text, r=receipt: context.enrich(
                        store, sender, ev, t, k, msg, r
                    ),
                ),
            )
    return True


def at_cap(store, urgent, now):
    since = now - (3600 if urgent else 86400)

    def count(rows):
        return sum(
            1
            for e, t, d, *_ in rows
            if t >= since and e["urgent"] == urgent and d in ("sent", "queued")
        )

    saved = optional("cap read", lambda: store.alerts_sent_since(since, urgent=urgent))
    used = (
        count(store.recent_dispatches)
        if saved is None
        else max(count(store.recent_dispatches), saved + count(store.pending_alerts))
    )
    if urgent:
        used += optional("external cap", lambda: context.external_urgent(store, now), 0)
    return used >= (max_urgent_per_hour() if urgent else max_minor_per_day())


def deliver(events, *, store, sender, now, market=None):
    results = []
    with store.delivery_lock:
        writable = flush(store, sender)
        recent = store.recent_dispatches
        while recent and recent[0][1] < now - 86400:
            recent.popleft()
        queue = []
        for event in events:
            symbol, kind = event["symbol"], event["kind"]
            signal = event.get("episode_signal")
            escalation = signal == "continuation"
            last = optional("cooldown read", lambda: store.last_alert(symbol, kind))
            for prior, t, *_ in reversed(recent):
                if prior["symbol"] == symbol and prior["kind"] == kind:
                    if not last or t >= last["ts"]:
                        last = dict(ts=t, severity=prior["severity"])
                    break
            if not signal and last and now - last["ts"] < cooldown_seconds():
                # A state change re-entering the same state soon after is chop.
                if (
                    event.get("transition")
                    or event["severity"] < last["severity"] * ESCALATION_FACTOR
                ):
                    continue
                escalation = True
            queue.append((event, escalation))
        held, digest_id = optional(
            "dip digest",
            lambda: digest.route(store, [e for e, _ in queue], now),
            (set(), None),
        )
        for index, (event, escalation) in enumerate(queue):
            symbol, kind = event["symbol"], event["kind"]
            text = format_message(event, escalation=escalation)
            receipt = None
            bundle = (
                digest_id
                if index in held
                else optional(
                    "shock grouping", lambda: context.bundle(store, sender, event, now)
                )
            )
            if index in held:
                delivery = "DIGEST_BUNDLED"
            elif bundle:
                delivery = "SHOCK_BUNDLED"
            elif not sender.configured():
                delivery = "skipped:not_configured"
            elif at_cap(store, event["urgent"], now):
                delivery = (
                    "skipped:urgent_hourly_cap"
                    if event["urgent"]
                    else "skipped:daily_cap"
                )
            else:
                # Reserve before the network call. Hold the gate through receipt capture.
                reservation = (event, now, "queued", None, None, escalation, text)
                recent.append(reservation)
                try:
                    if hasattr(sender, "dispatch"):
                        topic = (
                            "STOPS"
                            if kind
                            in (
                                "pair_halted",
                                "stop_hit",
                                "near_stop",
                                "support_broken",
                                "sharp_drop",
                            )
                            else "TRIMS"
                        )
                        ok, detail = sender.dispatch(text, topic)
                        receipt = sender.local.receipt
                    else:
                        ok, detail = sender.send_html(text)
                    delivery = (
                        ("queued" if detail == "queued" else "sent")
                        if ok
                        else f"failed:{detail}"
                    )
                except Exception as exc:
                    feed.warn("telegram", exc)
                    delivery = "failed:transport"
                recent.pop()
            item = (event, now, delivery, receipt, bundle, escalation, text)
            recent.append(item)
            store.pending_alerts.append(item)
            if writable:
                writable = flush(store, sender)
            results.append(dict(symbol=symbol, kind=kind, delivery=delivery))
        sent = optional(
            "dip digest send", lambda: digest.publish(store, sender, now, market)
        )
        if sent:
            results.append(dict(symbol="PORTFOLIO", kind="dip_digest", delivery=sent))
    return results


class HoldingsWatcher:
    """Keeps the price tape between ticks."""

    def __init__(self) -> None:
        self.tape = PriceTape()
        # BTC and ETH for the dip digest's market read; an hour plus slack.
        self.market = PriceTape(keep_seconds=3900)

    def tick(
        self,
        *,
        store: hb.HoldingsBriefStore,
        sender: Any,
        prices: dict[str, float],
        prices_ts: float,
        now: float,
        volume_ratios: dict[str, float] | None = None,
    ) -> dict[str, Any]:

        raw_prices = dict(prices or {})
        latest = store.latest()
        if not latest or not latest["entries"]:
            return {
                "skipped": (
                    "no_brief_yet"
                    if prices_ts and now - prices_ts <= 60
                    else "prices_stale"
                )
            }
        entries, prices = feed.merge(
            hb.expire_carried(latest["entries"], now), prices, prices_ts, now
        )
        if not prices and not any(
            e.get("product_status") not in (None, "online") for e in entries
        ):
            return {"skipped": "prices_stale"}
        volume_ratios = dict(volume_ratios or {})
        for symbol in digest.MARKET_SYMBOLS:
            if raw_prices.get(symbol):
                self.market.add(symbol, prices_ts or now, raw_prices[symbol])
        for entry in entries:
            price = prices.get(entry["symbol"])
            if price:
                self.tape.add(entry["symbol"], entry["quote_ts"], price)
        entries, volume_ratios = optional(
            "levels comparison",
            lambda: levels.compare(
                store,
                entries,
                prices,
                volume_ratios,
                now,
                (latest.get("meta") or {}).get("portfolio_total_usd"),
                self.tape,
                feed.history,
                sender,
            ),
            (entries, volume_ratios),
        )
        observations: list[dict[str, Any]] = []
        events = evaluate(
            entries,
            prices,
            tape=self.tape,
            now=now,
            total_usd=(latest.get("meta") or {}).get("portfolio_total_usd"),
            volume_ratios=volume_ratios,
            observations=observations,
        )
        if observations:
            moves = optional(
                "proximity state",
                lambda: proximity.update(store, observations, now),
                [],
            )
            events = sort_events(events + transition_events(moves, observations))
        sent = deliver(
            events,
            store=store,
            sender=sender,
            now=now,
            market=digest.market_context(self.market, now),
        )
        return {"events": len(events), "recorded": sent}


watcher = HoldingsWatcher()
