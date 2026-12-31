"""Combine existing sell plans with real holdings; never change the level math."""

import math
import re
from datetime import datetime

from entry_signal_intelligence import build_entry_read
from sell_side_intelligence import build_sell_plan


def number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def timestamp(value):
    numeric = number(value)
    if numeric is not None:
        return numeric
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return 0


def normalize_holdings(holdings, *, positions):
    """Group multiple accounts for one asset without double-counting cards."""
    grouped = {}
    for holding in holdings:
        if holding.get("is_cash"):
            continue
        symbol = (
            str(holding.get("symbol") or holding.get("product_id") or "")
            .upper()
            .split("-")[0]
        )
        if not re.fullmatch(r"[A-Z0-9]{1,20}", symbol):
            continue
        qty = number(holding.get("quantity")) if positions else None
        if qty is not None and qty <= 0:
            continue
        price = number(holding.get("price_usd"))
        if symbol in grouped:
            prior = grouped[symbol]
            prior["quantity"] = (
                prior["quantity"] + qty
                if prior["quantity"] is not None and qty is not None
                else None
            )
        else:
            grouped[symbol] = {
                "product_id": f"{symbol}-USD",
                "symbol": symbol,
                "quantity": qty,
                "price_usd": price if price and price > 0 else None,
                "price_as_of": number(holding.get("price_as_of")),
            }
    return list(grouped.values())


def quote_time(holding, board_time, now):
    """``(ts, current)``: when this coin's price was quoted, and whether levels
    may be worked out at it, which takes a price under two minutes old. Only a
    coin that came without a time of its own takes the board's."""
    own = holding.get("price_as_of")
    ts = board_time if own is None else own
    return ts, 0 < ts <= now + 30 and now - ts <= 120


def build_risk_board(
    holdings, levels, contexts, *, source, quote_as_of, now, max_distance=None
):
    rows = []
    counts = {"high": 0, "watch": 0, "clear": 0, "unavailable": 0}
    entry_counts = {
        "breakout": 0,
        "entry_watch": 0,
        "pullback": 0,
        "extended": 0,
        "invalidated": 0,
        "clear": 0,
        "unavailable": 0,
    }
    amounts = []
    excluded = []
    breached = []
    for holding in holdings:
        symbol = holding["symbol"]
        price = holding["price_usd"]
        priced_at, fresh = quote_time(holding, quote_as_of, now)
        structure = levels.get(symbol)
        plan = build_sell_plan(
            product_id=holding["product_id"],
            current_price=price if fresh else None,
            levels=structure,
            signal_context=contexts.get(symbol),
            max_distance=max_distance,
        )
        if not fresh:
            plan["reason"] = (
                "A fresh quote is unavailable. Refresh when the price feed is current."
            )
        elif not plan["available"] and price:
            plan["reason"] = (
                "Not enough completed candle history yet, or history is still loading."
            )
        plan.update(generated_at=int(now), price_as_of=int(priced_at))
        if plan["available"] and structure and structure.get("chart"):
            plan["chart"] = {**structure["chart"], "product_id": holding["product_id"]}
        # The entry read uses the same quote, the same measured levels and the
        # same structural support the protection plan just published, so the two
        # reads on one card can never name different levels.
        entry = build_entry_read(
            product_id=holding["product_id"],
            current_price=price if fresh else None,
            levels=structure,
            signal_context=contexts.get(symbol),
            sell_plan=plan,
        )
        if not entry["available"] and not fresh:
            entry["reason"] = plan["reason"]
            entry["entry_signal"]["reasons"] = [plan["reason"]]
        entry.update(generated_at=int(now), price_as_of=int(priced_at))
        entry_status = entry["entry_signal"]["status"]
        entry_status = entry_status if entry_status in entry_counts else "unavailable"
        entry_counts[entry_status] += 1
        qty = holding["quantity"]
        amount = None
        distance = None
        resistance_distance = None
        is_breached = False
        if plan["available"]:
            stop = plan["stop"]["trigger_price"]
            distance = (price - stop) / price * 100
            resistance = plan["market_structure"].get("resistance")
            resistance_distance = (
                (resistance - price) / price * 100 if resistance else None
            )
            is_breached = price <= stop
            if source == "portfolio" and qty is not None and qty > 0:
                amount = qty * max(price - stop, 0)
                amounts.append(amount)
            if is_breached:
                breached.append(symbol)
        if amount is None and source == "portfolio":
            excluded.append(symbol)
        status = (
            plan.get("top_signal", {}).get("status")
            if plan["available"]
            else "unavailable"
        )
        status = status if status in counts else "unavailable"
        counts[status] += 1
        rows.append(
            {
                **holding,
                "price_as_of": int(priced_at),
                "plan": plan,
                "entry": entry,
                "status": status,
                "entry_status": entry_status,
                "market_value_usd": (
                    qty * price if qty is not None and price is not None else None
                ),
                "distance_to_stop_pct": distance,
                "distance_to_resistance_pct": resistance_distance,
                "capital_to_stop_usd": amount,
                "trigger_breached": is_breached,
            }
        )
    order = {"high": 0, "watch": 1, "clear": 2, "unavailable": 3}
    rows.sort(key=lambda row: (order[row["status"]], row["symbol"]))
    return {
        "status": "partial" if counts["unavailable"] else "live",
        "source": source,
        "updated_at": int(now),
        "quote_as_of": int(quote_as_of),
        "rows": rows,
        "summary": {
            "counts": counts,
            "entry_counts": entry_counts,
            "total": len(rows),
            "capital_to_stop_usd": sum(amounts) if amounts else None,
            "sized_plan_count": len(amounts),
            "excluded_symbols": excluded,
            "breached_symbols": breached,
        },
    }


# Coinbase stops covering this much of a position leave nothing for the page's own.
FULL_COVER_PCT = 95


def apply_held_stops(payload, entries, *, total_usd, open_orders, now):
    """Give each held coin the stop the Portfolio page and Set stops give it.

    ``entries`` are the published levels by symbol and ``open_orders`` Coinbase's
    open orders by symbol. A level the price has passed is replaced by a new one
    under the price, and Coinbase's own stops count for the share they cover, as
    on the Portfolio page. The candle plan is left alone: it feeds the holdings
    brief and the outcome history.
    """
    import holding_defense

    amounts, excluded, breached = [], [], []
    for row in payload["rows"]:
        symbol, price, qty = row["symbol"], row.get("price_usd"), row.get("quantity")
        current = bool(price) and quote_time(row, payload["quote_as_of"], now)[1]
        plan = row.get("plan") or {}
        stop = limit = None
        source, passed = "plan", False
        if plan.get("available"):
            stop = plan["stop"]["trigger_price"]
            limit = plan["stop"]["limit_price"]
        entry = entries.get(symbol) or {}
        if current and qty and entry.get("available") and entry.get("stop_trigger"):
            share = qty * price / total_usd * 100 if total_usd else None
            tiers = holding_defense.tier_stops(
                holding_defense.resize(entry, qty, share, price), price
            )
            saved = number(entry.get("active_stop") or entry["stop_trigger"])
            source, passed = "holding", saved >= price
            stop, limit = tiers["normal"] if tiers else (None, None)
        if stop is not None and (not current or stop >= price):
            stop = limit = None  # a sell stop only exists under the live price
        protecting = [
            order
            for order in open_orders.get(symbol, [])
            if current
            and order.get("protects_downside")
            and 0 < (number(order.get("stop_price")) or 0) < price
        ]
        covered = min(
            100,
            sum(number(o.get("covered_pct_of_holding")) or 0 for o in protecting),
        )
        uncovered = 0 if covered >= FULL_COVER_PCT else 100 - covered
        if protecting and not uncovered:
            # Nothing left to protect: the stop to show is the one on Coinbase.
            held = max(protecting, key=lambda o: number(o["stop_price"]))
            stop, limit = number(held["stop_price"]), number(held.get("limit_price"))
            source, passed = "coinbase", False
        amount = None
        if current and qty and (not uncovered or stop is not None):
            amount = sum(
                (price - number(o["stop_price"]))
                * qty
                * (number(o.get("covered_pct_of_holding")) or 0)
                / 100
                for o in protecting
            )
            if uncovered:
                amount += (price - stop) * qty * uncovered / 100
        row.update(
            stop_price=stop,
            stop_limit_price=limit,
            stop_source=source,
            stop_passed=passed,
            coinbase_covered_pct=covered,
            distance_to_stop_pct=(
                (price - stop) / price * 100 if stop is not None else None
            ),
            capital_to_stop_usd=amount,
            trigger_breached=False,
        )
        if amount is None:
            excluded.append(symbol)
        else:
            amounts.append(amount)
        if passed:
            breached.append(symbol)
    payload["summary"].update(
        capital_to_stop_usd=sum(amounts) if amounts else None,
        sized_plan_count=len(amounts),
        excluded_symbols=excluded,
        breached_symbols=breached,
    )
    return payload
