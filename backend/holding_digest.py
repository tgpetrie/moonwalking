"""Correlated-dip digest: when several holdings slip together, send one message.

A sell-off used to mean one Telegram message per coin. Now the watch counts
the holdings that entered a downside warning (``support_broken``,
``near_stop``, ``sharp_drop`` or ``stop_hit``) inside a rolling window, 15
minutes by default. Once that reaches three different coins:

- one digest message goes out listing every coin in the window, with BTC and
  ETH over 15 minutes and 1 hour so it is clear whether the market is falling
  or only these coins;
- further downside warnings in the window are folded into the digest by
  editing that same message (an edit does not ping the phone), and each
  coin's own message is held back;
- a ``sharp_drop`` under the owner's daily limit (``holding_limits``) neither
  opens nor joins a digest once that limit is used up. Every new message that
  brings one to the phone takes one of the limit, an edit takes none;
- a large holding's ``sharp_drop`` sends the digest again instead of editing
  it, because an edit shows nothing new on the phone: once for each coin, then
  at most once per half hour for all of them together;
- a ``stop_hit`` always goes out on its own as well, immediately: a stop is
  never delayed or hidden inside a digest.

The first two coins are sent on their own as usual, because nothing can know
a third is coming without delaying them. The digest says which coins already
had their own message. It closes once the window passes with no new dip.

Bundled coins are recorded with ``DIGEST_BUNDLED`` and keep their normal
cooldowns, so the same coin does not re-alert on its own right after.

The digest lives in memory on the store: a restart mid-sell-off starts a new
count. Alerts are messages only; nothing here places or suggests an order.
"""

from __future__ import annotations

import html
import uuid
from contextlib import closing
from datetime import datetime, timezone
from typing import Any

import holding_limits as limits
import holdings_brief as hb

DIP_KINDS = ("stop_hit", "support_broken", "near_stop", "sharp_drop")
PASS_THROUGH = ("stop_hit", "pair_halted")
MARKET_SYMBOLS = ("BTC", "ETH")
# BTC 15 min / 1 h moves that make a dip "market-wide" rather than ours.
MARKET_FALL_15M = -0.8
MARKET_FALL_1H = -1.5
MARKET_FLAT = 0.4

LABELS = {
    "stop_hit": "stop hit",
    "near_stop": "near stop",
    "support_broken": "broke support",
    "sharp_drop": "sharp drop",
}


def window_seconds() -> int:
    return hb.env_int("MW_WATCH_DIGEST_WINDOW_SECONDS", 900, 60, 7200)


def min_coins() -> int:
    return hb.env_int("MW_WATCH_DIGEST_MIN_COINS", 3, 2, 50)


def enabled() -> bool:
    return hb.env_int("MW_WATCH_DIGEST_ENABLED", 1, 0, 1) == 1


def _state(store) -> dict[str, Any]:
    state = getattr(store, "_dip_digest", None)
    if state is None:
        state = dict(log={}, active=None)
        store._dip_digest = state
    return state


def _prune(state, now) -> None:
    horizon = now - window_seconds()
    log = state["log"]
    for symbol in [s for s, item in log.items() if item["ts"] < horizon]:
        if not state["active"] or symbol not in state["active"]["members"]:
            del log[symbol]
    active = state["active"]
    if active and active["last_ts"] < horizon:
        state["active"] = None
        for symbol in [s for s, item in log.items() if item["ts"] < horizon]:
            del log[symbol]


def _member(event, now, alone, prior=None) -> dict[str, Any]:
    return dict(
        dropped=limits.always_sent(event) or bool(prior and prior["dropped"]),
        symbol=event["symbol"],
        kind=event["kind"],
        ts=now,
        tier=event["tier"],
        urgent=bool(event.get("urgent")),
        price=event.get("price"),
        stop_dist=event.get("stop_dist"),
        move_15m=event.get("move_15m"),
        value_usd=event.get("value_usd"),
        alone=alone,
    )


def route(
    store, events, now, quiet=1800, drops_full=False
) -> tuple[set[int], str | None]:
    """Decide which of this tick's events fold into the digest.

    ``events`` are the ones that passed their cooldown and would otherwise be
    sent. ``drops_full`` says the owner's limit on sharp drops is used up.
    Returns the indexes to hold back and the digest id, or an empty set when
    everything goes out on its own.
    """
    if not enabled():
        return set(), None
    state = _state(store)
    _prune(state, now)
    log = state["log"]
    dips = [
        (i, e)
        for i, e in enumerate(events)
        if e["kind"] in DIP_KINDS
        and e["symbol"]
        and not (drops_full and limits.falls_under(e))
    ]
    if not dips:
        return set(), None
    coins = set(log) | {e["symbol"] for _, e in dips}
    active = state["active"]
    if not active and len(coins) < min_coins():
        for _, event in dips:
            prior = log.get(event["symbol"])
            log[event["symbol"]] = _member(event, now, True, prior)
        return set(), None
    if not active:
        active = state["active"] = dict(
            id="digest-" + uuid.uuid4().hex,
            opened_ts=now,
            last_ts=now,
            members=list(log),
            receipt=None,
            sent_ts=None,
            holds=False,
            drop=False,  # one under the owner's limit, not on the phone yet
            changed=True,
        )
    held: set[int] = set()
    for i, event in dips:
        symbol = event["symbol"]
        alone = event["kind"] in PASS_THROUGH or (
            event["kind"] == "near_stop" and bool(event.get("deep_structure_floor"))
        )
        if not alone:
            held.add(i)
            active["holds"] = True
        if limits.falls_under(event):
            active["drop"] = True
        prior = log.get(symbol)
        if limits.always_sent(event) and not (
            prior
            and prior["dropped"]
            and active["sent_ts"] is not None
            and now - active["sent_ts"] < quiet
        ):
            active["send_again"] = True
        alone = alone or bool(prior and prior["alone"])
        log[symbol] = _member(event, now, alone, prior)
        if symbol not in active["members"]:
            active["members"].append(symbol)
        active["last_ts"] = now
        active["changed"] = True
    return held, active["id"]


def market_context(tape, now) -> dict[str, dict[str, float | None]]:
    """BTC and ETH change over 15 min and 1 h from the watch's market tape."""
    if tape is None:
        return {}
    out = {}
    for symbol in MARKET_SYMBOLS:
        out[symbol] = {
            "15m": tape.change_pct(symbol, 900, now),
            "1h": tape.change_pct(symbol, 3600, now),
        }
    return out


def _pct(value) -> str:
    return "n/a" if value is None else f"{value:+.1f}%"


def market_line(market) -> list[str]:
    if not market:
        return ["BTC/ETH: no recent prices"]
    rows = [
        f"{s} {_pct(m.get('15m'))} 15m · {_pct(m.get('1h'))} 1h"
        for s, m in market.items()
    ]
    return rows


def market_read(market, members) -> str:
    btc = (market or {}).get("BTC") or {}
    m15, m1h = btc.get("15m"), btc.get("1h")
    if m15 is None and m1h is None:
        return "No BTC read, so it is unclear whether this is the whole market."
    if (m15 is not None and m15 <= MARKET_FALL_15M) or (
        m1h is not None and m1h <= MARKET_FALL_1H
    ):
        return "Market-wide: BTC is falling with your coins."
    moves = [m["move_15m"] for m in members if m.get("move_15m") is not None]
    if abs(m15 or 0) <= MARKET_FLAT and abs(m1h or 0) <= 2 * MARKET_FLAT:
        if moves and min(moves) < 0:
            return "BTC is flat: this is your coins, not the market."
        return "BTC is flat."
    return "BTC is soft but not falling hard."


def format_digest(store, now, market) -> str:
    state = _state(store)
    active = state["active"]
    members = [state["log"][s] for s in active["members"] if s in state["log"]]
    urgent = any(m["urgent"] for m in members)
    minutes = max(1, round(window_seconds() / 60))
    lead = f"{'🔴' if urgent else '🟠'} PORTFOLIO DIP · {len(members)} holdings in {minutes} min"
    order = {k: i for i, k in enumerate(DIP_KINDS)}
    members.sort(key=lambda m: (order.get(m["kind"], 9), -(m["value_usd"] or 0)))
    width = max(len(m["symbol"]) for m in members)
    rows = []
    for m in members:
        bits = [f"{m['symbol']:<{width}}", f"{LABELS.get(m['kind'], m['kind']):<13}"]
        if m.get("move_15m") is not None:
            bits.append(f"{m['move_15m']:+.1f}% 15m")
        if m.get("stop_dist") is not None:
            bits.append(f"{m['stop_dist']:.1f}% above stop")
        rows.append("  ".join(bits).rstrip())
    alone = [m["symbol"] for m in members if m["alone"]]
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%H:%M UTC")
    lines = [
        f"<b>{html.escape(lead)}</b>",
        "",
        "\n".join(html.escape(x) for x in market_line(market)),
        f"<i>{html.escape(market_read(market, members))}</i>",
        "",
        f"<pre>{html.escape(chr(10).join(rows))}</pre>",
    ]
    if alone:
        lines.append(html.escape("Already sent on its own: " + ", ".join(alone)))
    lines += [
        html.escape(
            f"Updated {stamp}. More dips in the next {minutes} min update this message; "
            "a stop hit is always sent on its own too."
        ),
        "",
        f'<a href="{html.escape(hb.app_url())}">Open the Portfolio page →</a>',
        "<i>Alert only: no orders placed.</i>",
    ]
    return "\n".join(lines)


def _save(store, active, members, now, delivery, receipt, takes_one) -> None:
    chat, topic, message = receipt or (None, None, None)
    sent = delivery in ("sent", "queued", "edited")
    t = int(now * 1000)
    with closing(store._connect()) as db, db:
        db.execute(
            """INSERT INTO unified_alerts
            (alert_id,stream_type,symbol,event_type,urgency,title_text,severity_metric,
            suppressed_reason,created_at_ms,sent_at_ms,telegram_chat_id,telegram_topic_id,
            telegram_message_id)
            VALUES (?,'HOLDING','PORTFOLIO','DIP_DIGEST',?,?,?,?,?,?,?,?,?)
            ON CONFLICT(alert_id) DO UPDATE SET title_text=excluded.title_text,
            urgency=excluded.urgency,
            severity_metric=excluded.severity_metric,
            suppressed_reason=excluded.suppressed_reason,
            sent_at_ms=COALESCE(unified_alerts.sent_at_ms, excluded.sent_at_ms),
            edited_at_ms=?,
            telegram_chat_id=COALESCE(excluded.telegram_chat_id, unified_alerts.telegram_chat_id),
            telegram_topic_id=COALESCE(excluded.telegram_topic_id, unified_alerts.telegram_topic_id),
            telegram_message_id=COALESCE(excluded.telegram_message_id, unified_alerts.telegram_message_id)
            """,
            (
                active["id"],
                "URGENT" if any(m["urgent"] for m in members) else "MINOR",
                "Portfolio dip: " + ", ".join(m["symbol"] for m in members),
                float(len(members)),
                None if sent else delivery[:200],
                int(active["opened_ts"] * 1000),
                t if sent else None,
                chat,
                topic,
                message,
                t,
            ),
        )
        if takes_one:
            limits.count_group(db, now)


def publish(store, sender, now, market=None) -> str | None:
    """Send or update the digest message if this tick changed it."""
    state = _state(store)
    active = state["active"]
    if not active or not active.get("changed"):
        return None
    members = [state["log"][s] for s in active["members"] if s in state["log"]]
    if not active["holds"]:
        # Only stop hits so far, each sent on its own: a digest would only add
        # one more. Wait until it holds a warning back.
        return None
    again = active.pop("send_again", False)
    active["changed"] = False
    text = format_digest(store, now, market)
    receipt = None if again else active.get("receipt")
    if not sender.configured():
        delivery = "skipped:not_configured"
    elif hasattr(sender, "dispatch"):
        ok, detail = sender.dispatch(text, "STOPS", receipt) if receipt else (False, "")
        if receipt and ok:
            delivery = "edited"
        else:
            # First message, or an edit Telegram refused: send a fresh one.
            ok, detail = sender.dispatch(text, "STOPS")
            delivery = (
                ("queued" if detail == "queued" else "sent")
                if ok
                else f"failed:{detail}"
            )
            active["receipt"] = getattr(sender.local, "receipt", None) if ok else None
    else:
        ok, detail = sender.send_html(text)
        delivery = "sent" if ok else f"failed:{detail}"
    takes_one = False
    if delivery in ("sent", "queued"):
        # Sent again for a large holding, it takes none: the rest needed only an edit.
        takes_one = active["drop"] and not (again and active["sent_ts"] is not None)
        active["sent_ts"] = now
    if takes_one:
        # Remembered like any other message, for when the file can't tell.
        event = dict(symbol="PORTFOLIO", kind="sharp_drop", urgent=False)
        store.recent_dispatches.append((event, now, delivery))
    if delivery in ("sent", "queued", "edited"):
        active["drop"] = False
    _save(store, active, members, now, delivery, active.get("receipt"), takes_one)
    active.setdefault("deliveries", []).append(delivery)
    return delivery


def snapshot(store) -> dict[str, Any] | None:
    """The open digest, for the owner page and tests."""
    state = getattr(store, "_dip_digest", None)
    active = state and state["active"]
    if not active:
        return None
    return dict(
        id=active["id"],
        opened_ts=active["opened_ts"],
        last_ts=active["last_ts"],
        members=list(active["members"]),
        deliveries=list(active.get("deliveries", [])),
    )
