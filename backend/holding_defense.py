"""The held position's published trigger, shared by the brief, watch and portfolio."""

from contextlib import closing
from decimal import Context, Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP


MAX_DISTANCE = 0.08
MAX_LARGE_RISK_USD = 120.0
LARGE_DEFENSE_VALUE_USD = 1000.0

# How far the sell limit rests under the stop trigger, so a fast candle can
# still fill it. The less a coin trades, the more room it needs.
# frontend/src/mvp/stopLimit.js applies the same rule.
LIMIT_BUFFER = 0.004
MID_LIMIT_BUFFER = 0.010
THIN_LIMIT_BUFFER = 0.015
MID_VOLUME_USD = 1_000_000.0
THIN_VOLUME_USD = 250_000.0

# How far from the price the owner wants a stop. Normal is the published one. The
# outer two are shares of the room Normal starts with: 2.5x hourly ATR, so 4x and
# 1x. Aggressive sits halfway between Normal and very aggressive. No width is
# proven to earn more: docs/PORTFOLIO_MODE.md has how often each one was hit.
STOP_TIERS = ("conservative", "normal", "aggressive", "very_aggressive")
WIDE_SHARE = Decimal("1.6")
CLOSE_SHARE = Decimal("0.4")
LADDER_STEPS = 40

# As the page reads it (frontend/src/mvp/orderProtection.js): lot rounding leaves
# crumbs, and 0.6% stands in until the account's own fee is known.
FULL_COVER_PCT = 95
DEFAULT_SELL_FEE = 0.006


def limit_buffer(volume_24h_usd=None):
    """Share of the stop left for the fill. Unknown volume counts as liquid."""
    if volume_24h_usd is not None:
        if volume_24h_usd < THIN_VOLUME_USD:
            return THIN_LIMIT_BUFFER
        if volume_24h_usd < MID_VOLUME_USD:
            return MID_LIMIT_BUFFER
    return LIMIT_BUFFER


def stop_limit(stop, volume_24h_usd=None, step=None):
    """Sell limit for a stop, always below it."""
    # In decimals, like the app: a float product can fall just under a price step.
    limit = Decimal(str(stop)) * (1 - Decimal(str(limit_buffer(volume_24h_usd))))
    tick = Decimal(str(step)) if step else Decimal(0)
    if tick > 0:
        snapped = (limit / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
        if snapped > 0:
            return float(snapped)
    return float(limit)


def risk_to_stops(entry, spot, stop=None):
    """What selling at each stop's limit leaves short of ``spot``, after fees.

    The Portfolio page's own count: the part a resting Coinbase stop covers at
    that order's limit, the rest at the limit under ``stop``. None when the size
    is unknown, or an open part has no level to count to.
    """
    quantity = entry.get("quantity")
    if quantity is None or not spot or spot <= 0:
        return None
    fee = entry.get("fee_rate")
    fee = DEFAULT_SELL_FEE if fee is None else fee

    def short(sale):
        return max(0.0, spot - sale * (1 - fee))

    risk = covered = 0.0
    for order in entry.get("stop_orders") or []:
        trigger = order.get("stop_price") or 0
        if order.get("stop_triggered") or not 0 < trigger < spot:
            continue
        limit = order.get("limit_price") or 0
        # A bracket's limit_price is its take-profit, so its trigger stands in.
        if order.get("order_type") == "bracket" or limit <= 0:
            limit = trigger
        share = order.get("covered_pct_of_holding") or 0
        risk += short(min(limit, trigger)) * quantity * share / 100
        covered += share
    if covered < FULL_COVER_PCT:
        if not stop:
            return None
        limit = stop_limit(
            stop, entry.get("volume_24h_usd"), entry.get("price_increment")
        )
        risk += short(limit) * quantity * (100 - covered) / 100
    return risk


def uses_dollar_cap(value, tier):
    """The protection cap uses position value as well as the alert tier."""
    return tier == "large" or value >= LARGE_DEFENSE_VALUE_USD


def loss_ceiling(spot, qty, tier):
    """Furthest the stop may sit below spot, per coin."""
    room = spot * MAX_DISTANCE
    return (
        min(room, MAX_LARGE_RISK_USD / qty)
        if uses_dollar_cap(qty * spot, tier)
        else room
    )


def risk_capped(entry, spot):
    """The loss ceiling is tighter than two hourly ATR, so normal noise can hit it."""
    from holdings_brief import position_tier

    qty, atr = entry.get("quantity"), entry.get("hourly_atr")
    if not (entry.get("deep_structure_floor") and spot and qty and atr):
        return False
    tier = position_tier(qty * spot, entry.get("share_pct"))
    return tier != "small" and loss_ceiling(spot, qty, tier) < 2 * atr


def _swing_room(entry):
    """How far under its peak a new swing stop starts. 0 without an ATR."""
    fast = Decimal(str(entry.get("hourly_atr") or entry.get("atr") or 0))
    slow = Decimal(str(entry.get("atr_48h") or 0))
    if fast <= 0:
        return Decimal(0)
    return max(2 * fast, slow * Decimal("2.5")) if slow > 0 else 3 * fast


def _loss_room(entry, price):
    """The loss cap per coin, from the size and tier in ``entry``."""
    from holdings_brief import position_tier

    qty = entry.get("quantity") or 0
    tier = entry.get("tier") or position_tier(
        qty * float(price), entry.get("share_pct")
    )
    cap = price * Decimal(str(MAX_DISTANCE))
    units = Decimal(str(qty))
    if units > 0 and uses_dollar_cap(price * units, tier):
        cap = min(cap, Decimal(str(MAX_LARGE_RISK_USD)) / units)
    return cap


def _tick(entry):
    step = entry.get("price_increment")
    return Decimal(str(step)) if step else Decimal(0)


def _step_down(level, tick):
    if tick > 0:
        return (level / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
    return Context(prec=6, rounding=ROUND_FLOOR).plus(level)


def closest_gap(price, tick):
    """No stop starts closer to the price than this."""
    return max(tick, price * Decimal(str(LIMIT_BUFFER)))


def next_stop(entry, spot):
    """(trigger, limit) under spot once price has passed the saved stop, else None.

    The saved stop never moves down, and Coinbase refuses a sell stop at or above
    the price, so a passed level cannot be placed. This is the stop a position
    opened at spot would get. frontend/src/mvp/stopGuard.js applies the same rule.
    """
    # Without this key the entry is too old, or too thin, to match the app's level.
    if "atr_48h" not in entry or not spot or spot <= 0:
        return None
    price, tick = Decimal(str(spot)), _tick(entry)
    fast = Decimal(str(entry.get("hourly_atr") or entry.get("atr") or 0))
    floor = Decimal(str(entry.get("deep_structure_floor") or 0))
    anchors = []
    if fast > 0:
        anchors.append(price - _swing_room(entry))
    # An ordinary hour would hit a floor closer than one hourly ATR.
    if 0 < floor < price and price - fast >= floor:
        anchors.append(floor)
    if not anchors:
        return None
    level = max(*anchors, price - _loss_room(entry, price))
    trigger = _step_down(min(level, price - closest_gap(price, tick)), tick)
    if trigger <= 0:
        return None
    limit = stop_limit(
        trigger, entry.get("volume_24h_usd"), entry.get("price_increment")
    )
    return float(trigger), limit


def resize(entry, quantity, share_pct, spot):
    """``entry`` for the size held now, which may have changed since its brief.

    Does what the next brief and tick would do about it: a coin that is no longer
    small starts a swing stop, and the loss cap follows a bigger position up.
    """
    from holdings_brief import position_tier

    grown = quantity > (entry.get("quantity") or 0) * 1.01
    row = {k: v for k, v in entry.items() if k != "tier"}
    row.update(quantity=quantity, share_pct=share_pct)
    if not (entry.get("available") and entry.get("stop_trigger") and spot):
        return row
    price = Decimal(str(spot))
    if not entry.get("deep_structure_floor"):
        if position_tier(quantity * float(spot), share_pct) == "small":
            return row
        row["deep_structure_floor"] = entry["stop_trigger"]
        started = next_stop(row, spot)
        return dict(row, active_stop=started[0]) if started else row
    saved = Decimal(str(entry.get("active_stop") or entry["stop_trigger"]))
    if grown and saved < price:
        capped = _step_down(price - _loss_room(row, price), _tick(row))
        row["active_stop"] = float(max(saved, capped))
    return row


def loss_limit_stop(entry, price):
    """Where a small holding's stop goes when its level is further under price
    than the loss limit, else None.

    A bigger holding's swing stop is inside the limit already. A small one takes
    the level under support, which after a crash can be less than half the price.
    """
    from holdings_brief import position_tier

    saved = entry.get("active_stop") or entry.get("stop_trigger")
    spot = Decimal(str(price))
    tier = entry.get("tier") or position_tier(
        (entry.get("quantity") or 0) * float(spot), entry.get("share_pct")
    )
    if not saved or tier != "small":
        return None
    limit = spot * (1 - Decimal(str(MAX_DISTANCE)))
    tick = _tick(entry)
    if tick > 0:  # up to the next price step, so never past the limit
        limit = (limit / tick).to_integral_value(rounding=ROUND_CEILING) * tick
    return limit if Decimal(str(saved)) < limit < spot else None


def within_loss_limit(row):
    """``row`` as a page shows it: no stop further under its price than the limit.

    Only the row a page is sent. The saved level, and the watcher that alerts
    when the price reaches it, are left alone.
    """
    price = row.get("price")
    if not (row.get("available") and price and price > 0):
        return row
    stop = loss_limit_stop(row, price)
    if stop is None:
        return row
    level = float(stop)
    return dict(
        row,
        active_stop=level,
        stop_trigger=level,
        stop_limit=stop_limit(
            level, row.get("volume_24h_usd"), row.get("price_increment")
        ),
        stop_distance_pct=round((level - price) / price * 100, 2),
    )


def _normal_stop(entry, price):
    """The published stop on a price step, or a new one once price has passed it."""
    saved = Decimal(str(entry.get("active_stop") or entry.get("stop_trigger") or 0))
    if saved <= 0:
        return None
    if saved >= price:
        found = next_stop(entry, float(price))
        return Decimal(str(found[0])) if found else None
    limited = loss_limit_stop(entry, price)
    if limited is not None:
        return limited
    tick = _tick(entry)
    # The published defense already sits on a price step.
    if tick > 0 and not entry.get("deep_structure_floor"):
        near = (saved / tick).to_integral_value(rounding=ROUND_HALF_UP) * tick
        saved = near if near < price else _step_down(saved, tick)
    return saved if saved > 0 else None


def tier_stops(entry, spot):
    """``{tier: (trigger, limit)}`` under spot, or {} without a level to start from.

    Conservative is never closer than Normal and the aggressive two are never
    further, so a tier with nowhere to go equals Normal. Conservative also widens
    the loss caps by its own share, or it would do nothing on a large position.
    frontend/src/mvp/stopGuard.js applies the same rule.
    """
    if not spot or spot <= 0:
        return {}
    price, tick = Decimal(str(spot)), _tick(entry)
    normal = _normal_stop(entry, price)
    if normal is None:
        return {}
    levels = dict.fromkeys(STOP_TIERS, normal)
    room = _swing_room(entry)
    if room > 0:
        furthest = min(room, _loss_room(entry, price)) * WIDE_SHARE
        closest = max(room * CLOSE_SHARE, closest_gap(price, tick))
        near = max(normal, price - closest)
        wide = _step_down(price - furthest, tick)
        if 0 < wide < normal:
            levels["conservative"] = wide
        levels["very_aggressive"] = max(normal, _step_down(near, tick))
        levels["aggressive"] = max(normal, _step_down((normal + near) / 2, tick))
    volume, step = entry.get("volume_24h_usd"), entry.get("price_increment")
    return {
        tier: (float(level), stop_limit(level, volume, step))
        for tier, level in levels.items()
    }


def stop_ladder(entry, spot, tiers):
    """Every stop the slider offers, furthest first: even steps from the widest tier
    to the closest a stop may start, and each of the ``tiers`` themselves."""
    price, tick = Decimal(str(spot)), _tick(entry)
    levels = {Decimal(str(trigger)) for trigger, _ in tiers.values()}
    first, last = min(levels), price - closest_gap(price, tick)
    for number in range(1, LADDER_STEPS + 1):
        level = _step_down(first + (last - first) * number / LADDER_STEPS, tick)
        if level > first:
            levels.add(level)
    volume, step = entry.get("volume_24h_usd"), entry.get("price_increment")
    return [(float(level), stop_limit(level, volume, step)) for level in sorted(levels)]


def project(entry, state):
    """Project the persisted defense over either version of the structural plan."""
    if not entry.get("available"):
        return entry
    stop = state["stop"] if state else entry.get("stop_trigger")
    limit = stop and stop_limit(
        stop, entry.get("volume_24h_usd"), entry.get("price_increment")
    )
    if state is None:
        return dict(entry, active_stop=stop, stop_limit=limit)
    floor = (
        entry.get("deep_structure_floor")
        or entry.get("v1_calc_stop")
        or entry["stop_trigger"]
    )
    spot = entry.get("price")
    row = dict(
        entry,
        active_stop=stop,
        stop_trigger=stop,
        stop_limit=limit,
        deep_structure_floor=floor,
        defense_peak=state["peak"],
        stop_distance_pct=round((stop - spot) / spot * 100, 2) if spot else None,
    )
    return dict(row, risk_capped=risk_capped(row, spot))


def advance(db, entry, spot):
    symbol = entry["symbol"]
    prior = db.execute(
        "SELECT peak,stop FROM holding_defense_state WHERE symbol=?", (symbol,)
    ).fetchone()
    qty = entry.get("quantity")
    floor = (
        entry.get("deep_structure_floor")
        or entry.get("v1_calc_stop")
        or entry.get("stop_trigger")
    )
    # A snapshot from before this rule has no atr_48h key. Wait for the next brief:
    # a stop seeded from the short fallback could never be widened again.
    if "atr_48h" not in entry:
        return project(entry, prior)
    if not (
        entry.get("available") and floor and spot and spot > 0 and qty and qty > 0
    ) or entry.get("stale"):
        return project(entry, prior)
    from holdings_brief import position_tier

    tier = position_tier(qty * spot, entry.get("share_pct"))
    ceiling = loss_ceiling(spot, qty, tier)
    if not prior and tier == "small":
        return project(entry, None)
    fast = entry.get("hourly_atr") or spot * (entry.get("atr_pct") or 0) / 100
    if fast <= 0:
        return project(entry, prior)
    slow = entry.get("atr_48h")
    # Without 48 clean hours, seed from the short average but do not trail on it.
    room = max(2 * fast, 2.5 * slow) if slow else spot if prior else 3 * fast
    peak = max(prior["peak"], spot) if prior else spot
    stop = max(
        floor,
        (peak if slow or not prior else spot) - room,
        spot - ceiling,
        prior["stop"] if prior else 0,
    )
    step = entry.get("price_increment")
    if step and Decimal(str(step)) > 0:
        tick = Decimal(str(step))
        stop = float(
            (Decimal(str(stop)) / tick).to_integral_value(rounding=ROUND_CEILING) * tick
        )
    if not prior or peak != prior["peak"] or stop != prior["stop"]:
        db.execute(
            "INSERT OR REPLACE INTO holding_defense_state VALUES(?,?,?)",
            (symbol, peak, stop),
        )
    return project(entry, {"stop": stop, "peak": peak})


def watch_rows(store, snapshot_id, entries, prices):
    # A tick racing a sale/re-entry must never resurrect the old position.
    with closing(store._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if (
            db.execute("SELECT MAX(id) FROM holdings_brief_snapshots").fetchone()[0]
            != snapshot_id
        ):
            return []
        rows = [
            advance(
                db,
                e,
                (
                    prices.get(e["symbol"])
                    if e.get("product_status") in (None, "online")
                    else None
                ),
            )
            for e in entries
        ]
        stops = db.execute("SELECT * FROM holding_defense_state").fetchall()
    store._defense_stops = {r["symbol"]: r for r in stops}
    return rows


def remembered_rows(store, entries):
    """:func:`watch_rows` from the last good tick's stops, for a tick that cannot
    use the database. A coin without one keeps the stop its brief saved."""
    stops = getattr(store, "_defense_stops", {})
    return [project(e, stops.get(e["symbol"])) for e in entries]
