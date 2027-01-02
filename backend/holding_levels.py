"""Persistent v2 comparison. Candle tuples use Exchange order (time, low, high, open, close, volume)."""

import os
import statistics
import uuid
from contextlib import closing
import holding_defense


def mode():
    value = os.getenv("SELL_LEVELS_MODE", "shadow")
    return value if value in ("v1", "v2") else "shadow"


def stats(candles, now):
    end = int(now // 3600) * 3600
    bars = {int(c[0]): c for c in candles}
    try:
        rows = [bars[t] for t in range(end - 50 * 3600, end, 3600)]
    except KeyError:
        return None
    ranges = [max(b[2], a[4]) - min(b[1], a[4]) for a, b in zip(rows[-15:], rows[-14:])]
    return (
        min(r[1] for r in rows),
        max(r[2] for r in rows),
        sum(ranges) / 14,
        statistics.median(r[5] for r in rows[-24:]),
        (end - 3600) * 1000,
        tuple(r[4] for r in rows[-2:]),
    )


def advance(db, entry, price, data, now, reset=False):
    symbol, units = entry["symbol"], entry.get("quantity")
    prior = db.execute(
        "SELECT * FROM holding_level_state WHERE symbol=?", (symbol,)
    ).fetchone()
    if (
        not units
        or not entry.get("available")
        or not price
        or not entry.get("stop_trigger")
    ):
        return entry
    if not data and prior:
        data = tuple(
            prior[k]
            for k in (
                "support_50h",
                "high_50h",
                "atr_14h",
                "median_24h_hourly_vol",
                "last_closed_candle_ms",
            )
        )
    if not data or data[2] <= 0:
        return entry
    low, high, atr, median, ts = data[:5]
    closes = data[5] if len(data) > 5 else ()
    fresh = reset or not prior or units >= prior["tracked_units"] * 1.25
    peak = price if fresh else max(price, prior["high_since_entry"])
    breakout = price >= high
    stop = max(
        0 if fresh else prior["v2_ratchet_stop"],
        min(low, peak) - atr,
        peak - (2 if breakout else 2.5) * atr,
    )
    state, at, followup, hit, rebased = (
        ("ARMED", None, 0, None, None)
        if fresh
        else (
            prior["stop_state"],
            prior["breached_at_ms"],
            prior["breach_followup_sent"],
            prior["breach_price"],
            prior["rebased_at_ms"],
        )
    )
    signal = None
    if state == "BREACHED":
        stop = prior["v2_ratchet_stop"]
        if price >= stop + 0.25 * atr:
            state, at, followup, hit = "ARMED", None, 0, None
        elif price < stop and ts > at and len(closes) == 2 and max(closes) < stop:
            # ts is the OPEN of the newest bar, hence the CLOSE of the preceding bar.
            fresh = True
            peak = price
            stop = min(low, price) - atr
            state, at, followup, hit, rebased = "ARMED", None, 0, None, int(now * 1000)
        elif not followup:
            limit = stop - min(max(atr * 0.1, stop * 0.002), stop * 0.0075)
            if price <= stop and (price <= limit < hit or price <= hit - 0.5 * atr):
                signal, followup = "continuation", 1
    elif price <= stop:
        state, at, hit, signal = "BREACHED", int(now * 1000), price, "initial"
    if stop <= 0:
        return entry
    trim = (
        max(high + 2 * atr, price + 1.5 * atr) if breakout else entry.get("first_trim")
    )
    if breakout and not fresh and prior["v2_breakout_mode"]:
        trim = prior["v2_breakout_trim"]  # keep the projected target reachable
    active = mode() == "v2"
    level = stop if active else entry["stop_trigger"]
    limit = (
        level - min(max(atr * 0.1, level * 0.002), level * 0.0075)
        if active
        else entry.get("stop_limit")
    )
    target = trim if active else entry.get("first_trim")
    db.execute(
        """INSERT OR REPLACE INTO holding_level_state
        (symbol,product_id,active_mode,tracked_units,entry_ref_price,high_since_entry,
        support_50h,high_50h,atr_14h,v1_calc_stop,v1_first_trim,v2_ratchet_stop,
        v2_breakout_trim,v2_breakout_mode,active_stop,stop_limit,active_first_trim,
        support_zone_low,support_zone_high,wide_risk,median_24h_hourly_vol,
        last_closed_candle_ms,updated_at_ms,stop_state,breached_at_ms,
        breach_followup_sent,breach_price,rebased_at_ms) VALUES
        (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            symbol,
            symbol + "-USD",
            mode(),
            units,
            price if fresh else prior["entry_ref_price"],
            peak,
            low,
            high,
            atr,
            entry["stop_trigger"],
            entry.get("first_trim"),
            stop,
            trim,
            int(breakout),
            level,
            limit or level,
            target,
            low - 0.1 * atr,
            low + 0.25 * atr,
            int(level < 0.94 * price),
            median,
            ts,
            int(now * 1000),
            state,
            at,
            followup,
            hit,
            rebased,
        ),
    )
    result = overlay(
        entry,
        db.execute(
            "SELECT * FROM holding_level_state WHERE symbol=?", (symbol,)
        ).fetchone(),
    )
    result["episode_signal"] = signal
    return result


def overlay(e, row):
    if not row or mode() == "v1":
        return e
    result = dict(
        e,
        stop_state=row["stop_state"],
        breached_at_ms=row["breached_at_ms"],
        rebased_at_ms=row["rebased_at_ms"],
        v1_calc_stop=e.get("stop_trigger"),
        v2_ratchet_stop=row["v2_ratchet_stop"],
        v2_breakout_trim=row["v2_breakout_trim"],
        atr=row["atr_14h"],
        active_mode=mode(),
    )
    if mode() == "v2" and row["active_mode"] == "v2":
        result.update(
            stop_trigger=row["active_stop"],
            stop_limit=row["stop_limit"],
            first_trim=row["active_first_trim"],
            support_low=row["support_zone_low"],
            support_high=row["support_zone_high"],
        )
    return result


def reset_floor(store, symbol):
    """Explicit local operator reset. The next fresh tick initializes the new floor."""
    with closing(store._connect()) as db, db:
        removed = db.execute(
            "DELETE FROM holding_defense_state WHERE symbol=?", (symbol.upper(),)
        ).rowcount
        return (
            db.execute(
                "DELETE FROM holding_level_state WHERE symbol=?", (symbol.upper(),)
            ).rowcount
            or removed
        )


def rows(store, entries):
    with closing(store._connect()) as db:
        states = {
            r["symbol"]: r for r in db.execute("SELECT * FROM holding_level_state")
        }
        defenses = {
            r["symbol"]: r for r in db.execute("SELECT * FROM holding_defense_state")
        }
    return [
        holding_defense.project(
            overlay(e, states.get(e["symbol"])), defenses.get(e["symbol"])
        )
        for e in entries
    ]


def record(
    db,
    event,
    now,
    reason=None,
    shadow=False,
    escalation=False,
    receipt=None,
    bundle=None,
):
    t = int(now * 1000)
    key = uuid.uuid4().hex
    symbol, kind = event["symbol"], event["kind"]
    chat, topic, message = receipt or (None, None, None)
    if bundle:
        # The group message saves its own row only after it is sent. Without one
        # this alert is refused, and every later alert waits behind it.
        db.execute(
            """INSERT OR IGNORE INTO unified_alerts
            (alert_id,stream_type,symbol,event_type,urgency,title_text,created_at_ms)
            VALUES (?,'HOLDING','PORTFOLIO','DIP_DIGEST','MINOR','Portfolio dip',?)""",
            (bundle, t),
        )
    db.execute(
        """INSERT INTO unified_alerts
        (alert_id,stream_type,symbol,event_type,position_tier,urgency,is_shadow_only,
        price_at_trigger,stop_at_trigger,pct_to_stop,title_text,severity_metric,
        suppressed_reason,created_at_ms,sent_at_ms,is_worse_reping,telegram_chat_id,
        telegram_topic_id,telegram_message_id,bundled_into_alert_id)
        VALUES (?,'HOLDING',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            key,
            symbol,
            kind.upper(),
            event["tier"].upper(),
            "URGENT" if event["urgent"] else "MINOR",
            int(shadow),
            event["price"],
            event.get("stop"),
            event.get("stop_dist"),
            symbol + " " + kind,
            event["severity"],
            reason,
            t,
            None if reason else t,
            int(escalation),
            chat,
            topic,
            message,
            bundle,
        ),
    )
    tag = (
        "v2_shadow"
        if shadow
        else "v2_active" if event.get("active_mode") == "v2" else "v1"
    )
    db.execute(
        "INSERT INTO event_price_outcomes(alert_id,symbol,formula_tag,t0_ms,p_t0) VALUES(?,?,?,?,?)",
        (key, symbol, tag, t, event["price"]),
    )
    return key


def sample(db, prices, now):
    for minutes in (1, 5, 15, 60):
        due = int((now - 60 * minutes) * 1000)
        db.executemany(
            f"""UPDATE event_price_outcomes SET p_{minutes}m=?
            WHERE symbol=? AND t0_ms BETWEEN ? AND ? AND p_{minutes}m IS NULL""",
            [(p, s, due - 30000, due) for s, p in prices.items() if p],
        )


# What happened, worded like the Telegram headline (holdings_watch._headline)
# minus the coin, from the only numbers the event store keeps.
_ALERT_WORDS = {
    "SHARP_RISE": "rose {size:.1f}% fast",
    "SHARP_DROP": "fell {size:.1f}% fast",
    "VOLUME_SPIKE": "traded {size:.1f}× the hour before",
    # "Suggested": this is the app's level, not an order set on Coinbase.
    "NEAR_STOP": "{stop_pct:.1f}% above its suggested stop",
    "STOP_HIT": "at or below its suggested stop",
    "TRIM_HIT": "reached its take-profit level",
    "NEAR_TRIM": "close to its take-profit level",
    "SUPPORT_BROKEN": "slipped below its support zone",
    "SUPPORT_HELD": "reclaimed its support zone",
    "PAIR_HALTED": "trading unavailable",
}
_FOLD_S = 3600


def _alert_words(kind, size, stop_pct):
    try:
        return _ALERT_WORDS[kind].format(size=size, stop_pct=stop_pct)
    except (KeyError, TypeError, ValueError):
        return kind.replace("_", " ").lower()


def past_alerts(store, now, days=7):
    """Alerts on held coins, newest first, with the price an hour after each.

    One coin's repeats of one alert within an hour are one line, counted, with
    the price and the hour that followed taken from the first of them. ``last_ts``
    is when the latest of them fired.
    """
    with closing(store._connect()) as db:
        found = db.execute(
            """SELECT a.symbol, a.event_type, a.created_at_ms, a.price_at_trigger,
                      a.pct_to_stop, a.severity_metric, a.suppressed_reason, o.p_60m
               FROM unified_alerts a
               LEFT JOIN event_price_outcomes o
                 ON o.alert_id = a.alert_id AND o.symbol = a.symbol
               WHERE a.stream_type = 'HOLDING' AND a.is_shadow_only = 0
                 AND a.event_type != 'DIP_DIGEST' AND a.created_at_ms >= ?
               ORDER BY a.created_at_ms""",
            (int((now - days * 86400) * 1000),),
        ).fetchall()
    lines, latest = [], {}
    for row in found:
        ts = row["created_at_ms"] // 1000
        key = (row["symbol"], row["event_type"])
        # Too small a position to message about: the page leaves these out unless asked.
        small = row["suppressed_reason"] == "skipped:small_holding"
        line = latest.get(key)
        if line and ts - line["ts"] < _FOLD_S:
            line["count"] += 1
            line["last_ts"] = ts
            line["small"] = line["small"] and small
            continue
        price, after = row["price_at_trigger"], row["p_60m"]
        line = latest[key] = {
            "ts": ts,
            "last_ts": ts,
            "symbol": row["symbol"],
            "kind": row["event_type"].lower(),
            "words": _alert_words(
                row["event_type"], row["severity_metric"], row["pct_to_stop"]
            ),
            "count": 1,
            "small": small,
            "price": price,
            "price_after": after,
            "move_pct": (
                round((after / price - 1) * 100, 2) if price and after else None
            ),
        }
        lines.append(line)
    lines.reverse()
    return lines


def compare(store, entries, prices, ratios, now, total, tape, history, sender):
    import holdings_watch as w

    active, shadow, adjusted, moves = [], [], {}, []
    with closing(store._connect()) as db, db:
        cutoff = int((now - 14 * 86400) * 1000)
        expired = "SELECT alert_id FROM unified_alerts WHERE is_shadow_only=1 AND created_at_ms<? AND why_status!='PENDING_LOOKUP' AND alert_id NOT IN (SELECT bundled_into_alert_id FROM unified_alerts WHERE bundled_into_alert_id IS NOT NULL)"
        db.execute(
            f"DELETE FROM event_price_outcomes WHERE alert_id IN ({expired})", (cutoff,)
        )
        db.execute(
            f"DELETE FROM unified_alerts WHERE alert_id IN ({expired})", (cutoff,)
        )
        held = {e["symbol"] for e in entries}
        for (s,) in db.execute("SELECT symbol FROM holding_level_state").fetchall():
            if s not in held:
                db.execute("DELETE FROM holding_level_state WHERE symbol=?", (s,))
        sample(db, {s: prices.get(s) for s in held}, now)
        for e in entries:
            s = e["symbol"]
            if e.get("product_status") not in (None, "online"):
                active.append(e)
                continue
            data, volumes = history(s, now)
            old = db.execute(
                "SELECT active_stop,active_mode FROM holding_level_state WHERE symbol=?",
                (s,),
            ).fetchone()
            legacy = (
                dict(e, stop_trigger=e["deep_structure_floor"])
                if e.get("deep_structure_floor")
                else e
            )
            row = advance(db, legacy, prices.get(s), data, now) if mode() != "v1" else e
            active.append(row)
            if volumes:
                baseline = max(volumes[1], data[3] if data else 0)
                if baseline > 0:
                    adjusted[s] = volumes[0] / baseline
            if "v2_ratchet_stop" not in row:
                continue
            if mode() == "shadow":
                shadow.append(
                    dict(
                        row,
                        active_mode="v2",
                        stop_trigger=row["v2_ratchet_stop"],
                        first_trim=row["v2_breakout_trim"],
                    )
                )
            elif (
                old
                and old[1] == "v2"
                and not e.get("deep_structure_floor")
                and prices.get(s)
                and row["stop_trigger"] > old[0]
            ):
                if (
                    w.hb.notify_stop_move(old[0], row["stop_trigger"], prices[s])
                    and not db.execute(
                        "SELECT 1 FROM holding_defense_state WHERE symbol=?", (s,)
                    ).fetchone()
                ):
                    moves.append(
                        f"{s} {w.hb.risk_text(row, prices[s], row['stop_trigger'])}"
                    )
        for event in w.evaluate(
            shadow,
            prices,
            tape=tape,
            now=now,
            total_usd=total,
            volume_ratios=adjusted,
            level_mode="legacy",  # keep the v1/v2 comparison on its original bands
        ):
            scope = "shadow:" + event["symbol"]
            args = (scope, event["kind"])
            last = db.execute(
                "SELECT cooldown_until_ms FROM alert_cooldowns WHERE scope_key=? AND event_type=?",
                args,
            ).fetchone()
            if event.get("episode_signal") or not last or last[0] <= now * 1000:
                key = record(db, event, now, "SHADOW_OBSERVATION", True)
                db.execute(
                    "INSERT OR REPLACE INTO alert_cooldowns VALUES(?,?,?,?,?,?,?,0)",
                    (
                        *args,
                        key,
                        int(now * 1000),
                        int((now + w.cooldown_seconds()) * 1000),
                        event["severity"],
                        event["price"],
                    ),
                )
    if moves:
        w.optional(
            "ratchet digest",
            lambda: sender.configured()
            and sender.send_html("STOP_RATCHET_DIGEST\n" + "\n".join(moves)),
        )
    use_new = mode() == "v2" or os.getenv("VOLUME_FEED_MODE") == "v2"
    return active, {**(ratios or {}), **adjusted} if use_new else ratios
