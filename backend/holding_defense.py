"""The held position's published trigger, shared by the brief, watch and portfolio."""

from contextlib import closing
from decimal import Decimal, ROUND_CEILING


def project(entry, state):
    """Project the persisted defense over either version of the structural plan."""
    if not entry.get("available"):
        return entry
    if state is None:
        return dict(entry, active_stop=entry.get("stop_trigger"))
    stop = state["stop"]
    floor = entry.get("deep_structure_floor") or entry.get("v1_calc_stop") or entry["stop_trigger"]
    atr = entry.get("hourly_atr") or stop * 0.01
    limit_gap = min(max(atr * 0.1, stop * 0.002), stop * 0.0075)
    spot = entry.get("price")
    return dict(entry, active_stop=stop, stop_trigger=stop, stop_limit=stop-limit_gap,
                deep_structure_floor=floor, defense_peak=state["peak"],
                stop_distance_pct=round((stop-spot)/spot*100, 2) if spot else None)


def advance(db, entry, spot):
    symbol = entry["symbol"]
    prior = db.execute("SELECT peak,stop FROM holding_defense_state WHERE symbol=?", (symbol,)).fetchone()
    qty = entry.get("quantity")
    floor = entry.get("deep_structure_floor") or entry.get("v1_calc_stop") or entry.get("stop_trigger")
    if not (entry.get("available") and floor and spot and spot > 0 and qty and qty > 0) or entry.get("stale"):
        return project(entry, prior)
    from holdings_brief import position_tier

    tier = position_tier(qty * spot, entry.get("share_pct"))
    large = tier == "large"
    ceiling = min(spot * 0.08, 120 / qty) if large else spot * 0.12
    if not prior and (tier == "small" or spot - floor <= ceiling):
        return project(entry, None)
    fast = entry.get("hourly_atr") or spot * (entry.get("atr_pct") or 0) / 100
    if fast <= 0:
        return project(entry, prior)
    slow = entry.get("atr_48h")
    room = max(2 * fast, 2.5 * slow if slow else 3 * fast)
    peak = max(prior["peak"], spot) if prior else spot
    stop = max(floor, peak - room, spot - ceiling, prior["stop"] if prior else 0)
    step = entry.get("price_increment")
    if step and Decimal(str(step)) > 0:
        tick = Decimal(str(step))
        stop = float((Decimal(str(stop)) / tick).to_integral_value(rounding=ROUND_CEILING) * tick)
    if not prior or peak != prior["peak"] or stop != prior["stop"]:
        db.execute("INSERT OR REPLACE INTO holding_defense_state VALUES(?,?,?)", (symbol, peak, stop))
    return project(entry, {"stop": stop, "peak": peak})


def watch_rows(store, snapshot_id, entries, prices):
    # A tick racing a sale/re-entry must never resurrect the old position.
    with closing(store._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT MAX(id) FROM holdings_brief_snapshots").fetchone()[0] != snapshot_id:
            return []
        return [advance(db, e, prices.get(e["symbol"]) if e.get("product_status") in (None, "online") else None)
                for e in entries]
