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
:mod:`holding_breach` decides when a stop hit may message again. The flat bands
and repeats described here apply to ``MW_WATCH_PROXIMITY_MODE=legacy`` and, for
sharp moves and volume, always. Three or more coins slipping inside 15 minutes
fold into one digest message (:mod:`holding_digest`).

Not spammy: one alert per coin and event, then a cooldown (30 minutes by
default). Inside the cooldown a second message goes out only if the event got
materially worse (severity up 50%: deeper below the stop, a bigger move, more
volume, much closer to the stop). Urgent alerts bypass the daily cap for minor
ones but have their own hourly ceiling as a safety net. Minor sharp rises and
sharp drops each have a daily limit of their own, apart from the rest.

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
import holding_defense
import holding_feed as feed
import holding_proximity as proximity
import holding_breach as breach
import holding_digest as digest
import holding_limits as limits
import holding_alert_context as alert_context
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


# Each sharp move has a daily limit of its own: sharing one with the other minor
# messages, they nearly always came after it was used up. The owner sets them.
MOVE_LIMITS = limits.SETTINGS


def max_urgent_per_hour() -> int:
    return hb.env_int("MW_WATCH_MAX_URGENT_PER_HOUR", 12, 1, 120)


STOP_KINDS = ("near_stop", "stop_hit", "support_broken", "sharp_drop")


def makes_a_sound(kind: str, tier: str) -> bool:
    """A large holding at its stop, or a coin that cannot be sold."""
    return kind == "pair_halted" or (kind == "stop_hit" and tier == "large")


def quiet_small(event: dict[str, Any]) -> bool:
    """Small holdings stay on the Portfolio page and send no message."""
    return (
        event.get("tier") == "small"
        and event.get("kind") != "pair_halted"
        and not hb.env_int("MW_WATCH_SMALL_TELEGRAM", 0, 0, 1)
    )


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
        for name, usd, share in (
            ("LARGE", hb.DEFAULT_LARGE_USD, hb.DEFAULT_LARGE_SHARE_PCT),
            ("MEDIUM", hb.DEFAULT_MEDIUM_USD, hb.DEFAULT_MEDIUM_SHARE_PCT),
        )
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
            "quantity": entry.get("quantity"),
            "deep_structure_floor": entry.get("deep_structure_floor"),
            "defense_peak": entry.get("defense_peak"),
            "hourly_atr": entry.get("hourly_atr"),
            "price_increment": entry.get("price_increment"),
            "orders_known": entry.get("orders_known"),
            "stop_orders": entry.get("stop_orders"),
            "orders_as_of": entry.get("orders_as_of"),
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
                    dict(
                        symbol=symbol,
                        price=price,
                        lines=lines,
                        tier=tier,
                        base=base,
                    )
                )
        elif stop and price <= stop:
            signal = (
                entry.get("episode_signal")
                if entry.get("active_mode") == "v2"
                else None
            )
            if (
                entry.get("deep_structure_floor")
                or entry.get("active_mode") != "v2"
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
                "breach": move.get("breach"),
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
        return f"{s} reached its take-profit level"
    if kind == "near_trim":
        return f"{s} is {event['trim_dist']:.1f}% below its take-profit level"
    if kind == "support_broken":
        return f"{s} slipped below its support zone ({hb.fmt_price(event.get('support_low'))})"
    if kind == "support_held":
        return f"{s} reclaimed its support zone after breaking it"
    if kind in {"sharp_drop", "sharp_rise"}:
        verb = "fell" if kind == "sharp_drop" else "rose"
        return (
            f"{s} {verb} {abs(event['move_pct']):.1f}% in {event['window_minutes']} min"
        )
    if kind == "volume_spike":
        return f"{s} is trading {event['volume_ratio']:.1f}× more than the hour before"
    return f"{s} alert"


def format_message(event: dict[str, Any], *, escalation: bool = False) -> str:
    """Telegram HTML that reads at a glance: what happened, then the price, the
    level it is about and what is held. The headline opens the coin's row."""
    if event["kind"] == "pair_halted":
        return "🔴 " + html.escape(_headline(event))
    kind = event["kind"]
    dot = {"stop_hit": "🔴", "sharp_rise": "🟢", "trim_hit": "🟢"}.get(kind, "🟡")
    facts = [f"{short_price(event['price'])} now"]
    if event.get("stop") and kind in STOP_KINDS:
        facts.append(f"stop {short_price(event['stop'])}")
    if event.get("trim") and kind in ("trim_hit", "near_trim"):
        facts.append(f"take profit {short_price(event['trim'])}")
    facts.append(f"you hold {hb.fmt_usd(event['value_usd'])}")
    url = html.escape(alert_context.focus_url(event["symbol"]))
    lines = [
        f'{dot} <a href="{url}"><b>{html.escape(_headline(event))}</b></a>',
        html.escape(" · ".join(facts)),
    ]
    if kind in STOP_KINDS and event.get("stop"):
        lines.append(html.escape(coinbase_line(event)))
    if escalation:
        lines.append("Worse than the last alert.")
    return "\n".join(lines)


def short_price(value: float) -> str:
    """Four figures are enough to read on a phone: $0.001234, $97.00, $1,234.56."""
    places = max(2, 3 - math.floor(math.log10(value))) if value > 0 else 2
    return f"${value:,.{places}f}"


def coinbase_line(event: dict[str, Any]) -> str:
    """Whether a real order stands behind the level: the one thing to act on."""
    orders = [o for o in event.get("stop_orders") or [] if o.get("stop_price")]
    armed = [
        o
        for o in orders
        if not o.get("stop_triggered") and o["stop_price"] < event["price"]
    ]
    if armed:
        levels = ", ".join(short_price(o["stop_price"]) for o in armed)
        return f"Your Coinbase stop is at {levels}."
    if orders:
        return "Your Coinbase stop was reached. Check that it sold."
    if event.get("orders_known") is True:
        return "No Coinbase stop on this coin."
    return "Coinbase stop order status unknown."


def plain_message(event: dict[str, Any]) -> str:
    """The alert alone, for when bad data breaks :func:`format_message`."""
    return html.escape(f"{_headline(event)} · ${hb.fmt_price(event['price'])}")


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


def at_cap(store, urgent, now, kind=None):
    """Whether the limit this message falls under is used up."""
    since = hb.cap_since(now - (3600 if urgent else 86400))
    # Urgent messages share one ceiling. Of the rest, each sharp move has its
    # own limit and everything else shares one.
    own = kind if not urgent and kind in MOVE_LIMITS else None
    without = () if urgent or own else tuple(MOVE_LIMITS)

    def count(rows):
        return sum(
            1
            for e, t, d, *_ in rows
            if t >= since
            and e["urgent"] == urgent
            and d in ("sent", "queued")
            and (own is None or e["kind"] == own)
            and e["kind"] not in without
        )

    saved = optional(
        "cap read",
        lambda: (
            limits.used(store, own, since)
            if own
            else store.alerts_sent_since(since, urgent=urgent, without=without)
        ),
    )
    used = (
        count(store.recent_dispatches)
        if saved is None
        else max(count(store.recent_dispatches), saved + count(store.pending_alerts))
    )
    if urgent:
        used += optional("external cap", lambda: context.external_urgent(store, now), 0)
        return used >= max_urgent_per_hour()
    most = limits.per_day(store, own) if own else max_minor_per_day()
    return most is None or used >= most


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
            escalation = signal == "continuation" or event.get("breach") == "deeper"
            last = optional("cooldown read", lambda: store.last_alert(symbol, kind))
            for prior, t, *_ in reversed(recent):
                if prior["symbol"] == symbol and prior["kind"] == kind:
                    if not last or t >= last["ts"]:
                        last = dict(ts=t, severity=prior["severity"])
                    break
            defense_crossing = (
                event.get("deep_structure_floor")
                and kind in ("near_stop", "stop_hit")
                and event.get("transition")
            )
            if (
                not event.get("breach")  # holding_breach has already decided
                and not defense_crossing
                and not signal
                and last
                and now - last["ts"] < cooldown_seconds()
            ):
                # A state change re-entering the same state soon after is chop.
                if (
                    event.get("transition")
                    or event["severity"] < last["severity"] * ESCALATION_FACTOR
                ):
                    continue
                escalation = True
            if kind not in alert_context.NEVER_SNOOZED and optional(
                "snooze read", lambda: alert_context.snoozed_until(store, symbol, now)
            ):
                item = (event, now, "SNOOZED", None, None, escalation, "")
                recent.append(item)
                store.pending_alerts.append(item)
                results.append(dict(symbol=symbol, kind=kind, delivery="SNOOZED"))
                continue
            if quiet_small(event):
                delivery = "skipped:small_holding"
                if event.get("breach"):
                    breach.settle(store, event, delivery, now)
                text = optional(
                    "message layout", lambda: format_message(event)
                ) or plain_message(event)
                item = (event, now, delivery, None, None, escalation, text)
                recent.append(item)
                store.pending_alerts.append(item)
                results.append(dict(symbol=symbol, kind=kind, delivery=delivery))
                continue
            queue.append((event, escalation))
        drops_full = any(limits.falls_under(e) for e, _ in queue) and at_cap(
            store, False, now, "sharp_drop"
        )
        held, digest_id = optional(
            "dip digest",
            lambda: digest.route(
                store, [e for e, _ in queue], now, cooldown_seconds(), drops_full
            ),
            (set(), None),
        )
        for index, (event, escalation) in enumerate(queue):
            symbol, kind = event["symbol"], event["kind"]
            held_back = index in held
            text = optional(
                "message layout",
                lambda: format_message(event, escalation=escalation),
            ) or plain_message(event)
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
            elif (
                not limits.always_sent(event)
                and not (
                    event.get("deep_structure_floor")
                    and kind in ("near_stop", "stop_hit")
                    and event.get("breach") != "deeper"  # a slide can send many
                )
                and at_cap(store, event["urgent"], now, kind)
            ):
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
                        sound = makes_a_sound(kind, event["tier"])
                        ok, detail = sender.dispatch(
                            text,
                            topic,
                            markup=alert_context.buttons(event),
                            **({"loud": True} if sound else {}),
                        )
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
            if event.get("breach"):
                breach.settle(store, event, delivery, now)
            item = (event, now, delivery, receipt, bundle, escalation, text)
            recent.append(item)
            store.pending_alerts.append(item)
            if writable:
                writable = flush(store, sender)
            results.append(dict(symbol=symbol, kind=kind, delivery=delivery))
        if writable and store.pending_alerts:
            flush(store, sender)  # snoozed alerts recorded above
        sent = optional(
            "dip digest send", lambda: digest.publish(store, sender, now, market)
        )
        if sent:
            results.append(dict(symbol="PORTFOLIO", kind="dip_digest", delivery=sent))
    return results


class HoldingsWatcher:
    """Keeps the price tape between ticks, and the last levels read: a locked or
    full database must not end the watch."""

    def __init__(self) -> None:
        self.latest: dict[str, Any] | None = None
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
        order_context: dict | None = None,
    ) -> dict[str, Any]:

        raw_prices = dict(prices or {})
        latest = self.latest = optional("snapshot read", store.latest, self.latest)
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
        if order_context is not None:
            for e in entries:
                e.update(
                    order_context.get(
                        e["symbol"],
                        {"orders_known": None, "orders_as_of": None, "stop_orders": []},
                    )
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
        rows = optional(
            "protective stops",
            lambda: holding_defense.watch_rows(store, latest["id"], entries, prices),
        )
        if rows is None:
            rows = holding_defense.remembered_rows(store, entries)
        observations: list[dict[str, Any]] = []
        events = evaluate(
            rows,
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
            # If the gate fails, its input still alerts under the older rules.
            moves = optional(
                "stop breach gate",
                lambda: breach.gate(store, observations, moves, now),
                moves,
            )
            events = sort_events(events + transition_events(moves, observations))
        sent = deliver(
            events,
            store=store,
            sender=sender,
            now=now,
            market=digest.market_context(self.market, now),
        )
        optional("stop breach state", lambda: breach.save(store))
        return {"events": len(events), "recorded": sent}


watcher = HoldingsWatcher()
