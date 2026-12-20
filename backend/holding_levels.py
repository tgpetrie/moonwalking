"""Persistent v2 comparison. Candle tuples use Exchange order (time, low, high, open, close, volume)."""
import os
import statistics
import uuid
from contextlib import closing


def mode():
    value = os.getenv("SELL_LEVELS_MODE", "shadow")
    return value if value in ("v1", "v2") else "shadow"


def stats(candles, now):
    end = int(now // 3600)*3600
    bars = {int(c[0]): c for c in candles}
    try:
        rows = [bars[t] for t in range(end-50*3600, end, 3600)]
    except KeyError:
        return None
    ranges = [max(b[2], a[4])-min(b[1], a[4]) for a,b in zip(rows[-15:], rows[-14:])]
    return (min(r[1] for r in rows), max(r[2] for r in rows), sum(ranges)/14,
            statistics.median(r[5] for r in rows[-24:]), (end-3600)*1000)


def advance(db, entry, price, data, now, reset=False):
    symbol, units = entry["symbol"], entry.get("quantity")
    prior = db.execute("SELECT * FROM holding_level_state WHERE symbol=?", (symbol,)).fetchone()
    if not units or not entry.get("available") or not price or not entry.get("stop_trigger"):
        return entry
    if not data and prior:
        data = tuple(prior[k] for k in ("support_50h","high_50h","atr_14h","median_24h_hourly_vol","last_closed_candle_ms"))
    if not data or data[2] <= 0:
        return entry
    low, high, atr, median, ts = data
    fresh = reset or not prior or units >= prior["tracked_units"]*1.25
    peak = price if fresh else max(price, prior["high_since_entry"])
    breakout = price >= high
    stop = max(0 if fresh else prior["v2_ratchet_stop"], min(low,peak)-atr,
               peak-(2 if breakout else 2.5)*atr)
    if stop <= 0:
        return entry
    trim = max(high+2*atr, price+1.5*atr) if breakout else entry.get("first_trim")
    if breakout and not fresh and prior["v2_breakout_mode"]:
        trim = prior["v2_breakout_trim"]  # keep the projected target reachable
    active = mode()=="v2"
    level = stop if active else entry["stop_trigger"]
    limit = level-min(max(atr*.1,level*.002),level*.0075) if active else entry.get("stop_limit")
    target = trim if active else entry.get("first_trim")
    db.execute("""INSERT OR REPLACE INTO holding_level_state VALUES
        (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (symbol,symbol+"-USD",mode(),units,price if fresh else prior["entry_ref_price"],peak,
         low,high,atr,entry["stop_trigger"],entry.get("first_trim"),stop,trim,int(breakout),
         level,limit or level,target,low-.1*atr,low+.25*atr,int(level < .94*price),median,ts,int(now*1000)))
    return overlay(entry, db.execute("SELECT * FROM holding_level_state WHERE symbol=?", (symbol,)).fetchone())


def overlay(e, row):
    if not row or mode()=="v1":
        return e
    result = dict(e,v1_calc_stop=e.get("stop_trigger"),v2_ratchet_stop=row["v2_ratchet_stop"],
                  v2_breakout_trim=row["v2_breakout_trim"],atr=row["atr_14h"],active_mode=mode())
    if mode()=="v2" and row["active_mode"]=="v2":
        result.update(stop_trigger=row["active_stop"],stop_limit=row["stop_limit"],
                      first_trim=row["active_first_trim"],support_low=row["support_zone_low"],
                      support_high=row["support_zone_high"])
    return result


def reset_floor(store, symbol):
    """Explicit local operator reset. The next fresh tick initializes the new floor."""
    with closing(store._connect()) as db, db:
        return db.execute("DELETE FROM holding_level_state WHERE symbol=?", (symbol.upper(),)).rowcount


def rows(store, entries):
    with closing(store._connect()) as db:
        states = {r["symbol"]:r for r in db.execute("SELECT * FROM holding_level_state")}
    return [overlay(e,states.get(e["symbol"])) for e in entries]


def record(db, event, now, reason=None, shadow=False, escalation=False, receipt=None, bundle=None):
    t = int(now*1000)
    key = uuid.uuid4().hex
    symbol, kind = event["symbol"],event["kind"]
    chat, topic, message = receipt or (None,None,None)
    db.execute("""INSERT INTO unified_alerts
        (alert_id,stream_type,symbol,event_type,position_tier,urgency,is_shadow_only,
        price_at_trigger,stop_at_trigger,pct_to_stop,title_text,severity_metric,
        suppressed_reason,created_at_ms,sent_at_ms,is_worse_reping,telegram_chat_id,
        telegram_topic_id,telegram_message_id,bundled_into_alert_id)
        VALUES (?,'HOLDING',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (key,symbol,kind.upper(),event["tier"].upper(),"URGENT" if event["urgent"] else "MINOR",
         int(shadow),event["price"],event.get("stop"),event.get("stop_dist"),symbol+" "+kind,
         event["severity"],reason,t,None if reason else t,int(escalation),chat,topic,message,bundle))
    tag = "v2_shadow" if shadow else "v2_active" if event.get("active_mode")=="v2" else "v1"
    db.execute("INSERT INTO event_price_outcomes(alert_id,symbol,formula_tag,t0_ms,p_t0) VALUES(?,?,?,?,?)",
               (key,symbol,tag,t,event["price"]))
    return key


def sample(db, prices, now):
    for minutes in (1,5,15,60):
        due = int((now-60*minutes)*1000)
        db.executemany(f"""UPDATE event_price_outcomes SET p_{minutes}m=?
            WHERE symbol=? AND t0_ms BETWEEN ? AND ? AND p_{minutes}m IS NULL""",
            [(p,s,due-30000,due) for s,p in prices.items() if p])


def compare(store, entries, prices, ratios, now, total, tape, history, sender):
    import holdings_watch as w
    active, shadow, adjusted, moves = [], [], dict(ratios or {}), []
    with closing(store._connect()) as db, db:
        held = {e["symbol"] for e in entries}
        for s, in db.execute("SELECT symbol FROM holding_level_state").fetchall():
            if s not in held:
                db.execute("DELETE FROM holding_level_state WHERE symbol=?", (s,))
        sample(db, {s:prices.get(s) for s in held}, now)
        for e in entries:
            s = e["symbol"]
            data, volumes = history(s,now)
            old = db.execute("SELECT active_stop,active_mode FROM holding_level_state WHERE symbol=?", (s,)).fetchone()
            row = advance(db,e,prices.get(s),data,now) if mode()!="v1" else e
            active.append(row)
            if "v2_ratchet_stop" not in row:
                continue
            if volumes and data and max(volumes[1],data[3]) > 0:
                adjusted[s] = volumes[0]/max(volumes[1],data[3])
            if mode()=="shadow":
                shadow.append(dict(row,stop_trigger=row["v2_ratchet_stop"],first_trim=row["v2_breakout_trim"]))
            elif old and old[1]=="v2" and row["stop_trigger"] >= old[0]*1.01:
                moves.append(f"{s} {row['stop_trigger']:.8g}")
        for event in w.evaluate(shadow,prices,tape=tape,now=now,total_usd=total,volume_ratios=adjusted):
            scope = "shadow:"+event["symbol"]
            args = (scope,event["kind"])
            last = db.execute("SELECT cooldown_until_ms FROM alert_cooldowns WHERE scope_key=? AND event_type=?",args).fetchone()
            if not last or last[0] <= now*1000:
                key = record(db,event,now,"SHADOW_OBSERVATION",True)
                db.execute("INSERT OR REPLACE INTO alert_cooldowns VALUES(?,?,?,?,?,?,?,0)",
                           (*args,key,int(now*1000),int((now+w.cooldown_seconds())*1000),event["severity"],event["price"]))
    if moves and sender.configured():
        sender.send_html("STOP_RATCHET_DIGEST\n"+"\n".join(moves))
    return active, adjusted if mode()=="v2" else ratios
