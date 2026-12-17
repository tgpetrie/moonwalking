"""Paper broker: fills and closes paper tickets from closed 15m candles.

Paper only. It reads public candles through the callable it is given and writes
the local paper ledger. It never contacts an account or order endpoint, and no
ticket it touches can record a submitted order.

Rules, all deliberately pessimistic so paper results are not flattered:

* A buy limit fills on the first closed 15m candle that opens after the ticket
  was approved and trades at or below the limit. It fills at the lower of the
  limit and that candle's open, plus slippage, never above the limit.
* A candle that opens at or below the stop trigger does not fill the buy.
* On the fill candle only the stop is checked: the order of events inside a
  candle is unknown, so a target hit there is ignored.
* A stop fires at the ticket's stop trigger, as a real stop-limit would, and
  exits at the lower of the stop limit and the candle's open, less slippage.
* After the fill candle, one that reaches both the stop trigger and the target
  counts as a stop. A target exits at the higher of the target and the open.
* A candle is used only once it has been closed for ``SETTLE_SECONDS``, because
  Coinbase can still revise it just after the close.
* While a kill switch is on nothing fills; open positions are still managed.
  Candles seen meanwhile are passed over, so releasing it fills nothing late.
* Fees apply to both sides at the configured basis points.
* Candles are checked without gaps. Every ticket remembers the last candle
  checked, and after downtime the missing candles are fetched first. If they
  cannot be fetched, that ticket is left untouched and its product reported
  under ``history_gaps`` instead of being closed at a later, wrong price.
* An approved ticket with no recorded approval time is never filled, because
  any candle chosen for it could predate the approval.
"""

from __future__ import annotations

import math
import time
from typing import Any, Callable

import paper_execution_store as store
from agents.trading_costs import configured_cost_model
from paper_loop_feed import clean_closed_candles

STEP = 900
FETCH_COUNT = 300
MAX_FETCH_COUNT = FETCH_COUNT * 40  # about four months of 15m candles
SETTLE_SECONDS = 30
FILLABLE_STATUSES = ("approved_paper", "auto_approved_autonomous")
BROKER_SOURCE = "paper_broker_candle_v1"

FetchCandles = Callable[[str, int, int], Any]


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _next_open(ts):
    """Open time of the first candle that opens at or after ``ts``."""
    return math.ceil(ts / STEP) * STEP


def _bars(fetch, product, now, closed_filter, need_from):
    """Closed candles reaching back to ``need_from`` where the fetch allows."""
    count = max(FETCH_COUNT, math.ceil((now - need_from) / STEP) + 2)
    try:
        raw = fetch(product, STEP, min(count, MAX_FETCH_COUNT))
    except Exception:
        return None
    if not raw:
        return None
    return clean_closed_candles(
        raw, STEP, now - SETTLE_SECONDS, closed_filter=closed_filter
    )


def _stop_levels(ticket):
    """(trigger, limit) of the ticket's stop. A missing or inconsistent trigger
    falls back to the limit."""
    limit = _num(ticket.get("stop_limit_price"))
    trigger = _num(ticket.get("stop_trigger_price"))
    entry = _num(ticket.get("entry_price"))
    if limit is None:
        return None, None
    if trigger is None or trigger < limit or (entry is not None and trigger >= entry):
        trigger = limit
    return trigger, limit


def _fill_price(bar, limit, trigger, slippage):
    opened, low = bar[3], bar[1]
    # Judged on the open itself: slippage must not lift a fill above the stop.
    if low > limit or opened <= trigger:
        return None
    base = min(limit, opened)
    price = min(limit, base * (1 + slippage))
    return price if price > trigger else None


def _exit_for(bar, trigger, stop, target, slippage, *, fill_bar):
    """(price, reason) when this candle ends the position, else None."""
    low, high, opened = bar[1], bar[2], bar[3]
    if low <= trigger:
        return min(stop, opened) * (1 - slippage), "stop"
    if not fill_bar and target is not None and high >= target:
        return max(target, opened), "target"
    return None


def _check_from(ticket, is_open):
    """Open time of the first candle this ticket still needs checked, or None."""
    checked = _num(ticket.get("broker_checked_bar_ts"))
    if is_open:
        filled = _num(ticket.get("fill_bar_ts"))
        if filled is None:
            return None
        # A marker older than the fill belongs to the time before it filled.
        return filled if checked is None else max(filled, checked + STEP)
    start = _next_open(
        max(_num(ticket.get("created_ts")) or 0, _num(ticket.get("approved_ts")) or 0)
    )
    return start if checked is None else max(start, checked + STEP)


def run_broker_pass(
    owner_id: int,
    fetch_candles: FetchCandles,
    *,
    closed_filter=None,
    now: float | None = None,
    cost: dict | None = None,
    allow_fills: bool = True,
) -> dict:
    """Fill pending buys and close open positions. Returns what changed.

    ``allow_fills=False`` (a configured kill switch) manages exits only. The
    owner's stored kill switch always applies, and is read again inside each
    fill's write lock.
    """
    now = time.time() if now is None else now
    cost = cost or configured_cost_model()
    fee_rate = cost["fee_bps"] / 10000.0
    slippage = cost["slippage_bps"] / 10000.0
    tickets = store.list_broker_tickets(owner_id)
    summary = {
        "filled": [],
        "closed": [],
        "no_candles": [],
        "history_gaps": [],
        "skipped": [],
        "errors": [],
    }

    allow_fills = allow_fills and not store.get_loop_kill_switch(owner_id)
    work, need_from = [], {}
    for ticket, is_open in tickets:
        if is_open:
            # Only positions this broker filled are managed here; a manual
            # fill keeps its manual close.
            if ticket.get("fill_price_source") != BROKER_SOURCE:
                continue
        elif (
            ticket.get("side") != "buy" or ticket.get("status") not in FILLABLE_STATUSES
        ):
            continue
        elif (
            ticket["status"] == "approved_paper"
            and _num(ticket.get("approved_ts")) is None
        ):
            summary["skipped"].append(
                {"ticket_id": ticket["id"], "reason": "approval_time_unknown"}
            )
            continue
        start = _check_from(ticket, is_open)
        if start is None:
            continue
        expires = _num(ticket.get("evidence_expires_at_ts"))
        if not is_open and expires is not None and start + STEP >= expires:
            continue  # no candle left that could still fill it
        product = ticket["product_id"]
        if now - start > MAX_FETCH_COUNT * STEP:
            # Too old to ever fetch: it must not hold up other tickets.
            summary["history_gaps"].append(product)
            continue
        work.append((ticket, is_open, start))
        need_from[product] = min(start, need_from.get(product, start))

    bars_by_product = {}
    for product in sorted(need_from):
        bars = _bars(fetch_candles, product, now, closed_filter, need_from[product])
        if bars:
            bars_by_product[product] = bars
        else:
            summary["no_candles"].append(product)

    def covered(ticket, start):
        bars = bars_by_product.get(ticket["product_id"])
        if bars is not None and bars[0][0] > start:
            summary["history_gaps"].append(ticket["product_id"])
            return None
        return bars

    def failed(ticket, exc):
        summary["errors"].append({"ticket_id": ticket["id"], "error": str(exc)[:200]})

    def manage(ticket, start, bars):
        """Close the position at the first candle that ends it."""
        trigger, stop = _stop_levels(ticket)
        target = _num(ticket.get("target_price"))
        size = _num(ticket.get("base_size") or ticket.get("size"))
        filled_bar = _num(ticket.get("fill_bar_ts"))
        if None in (stop, size, filled_bar):
            return
        checked = None
        for bar in bars:
            if bar[0] < start:
                continue
            checked = bar[0]
            result = _exit_for(
                bar, trigger, stop, target, slippage, fill_bar=bar[0] == filled_bar
            )
            if result is None:
                continue
            price, reason = result
            try:
                store.close_position(
                    owner_id,
                    ticket["id"],
                    price,
                    now=bar[0] + STEP,
                    fee_usd=price * size * fee_rate,
                    price_source=BROKER_SOURCE,
                    details={"exit_reason": reason, "exit_bar_ts": bar[0]},
                )
            except (ValueError, LookupError) as exc:
                failed(ticket, exc)
            else:
                summary["closed"].append({"ticket_id": ticket["id"], "reason": reason})
            return
        # Nothing ended the position: resume after this candle next time.
        if checked is not None:
            store.mark_broker_checked(owner_id, ticket["id"], checked)

    for ticket, is_open, start in work:
        bars = covered(ticket, start)
        if bars is None:
            continue
        if is_open:
            manage(ticket, start, bars)
            continue
        limit = _num(ticket.get("entry_price"))
        trigger, stop = _stop_levels(ticket)
        size = _num(ticket.get("base_size") or ticket.get("size"))
        if None in (limit, stop, size) or size <= 0:
            continue
        expires = _num(ticket.get("evidence_expires_at_ts"))
        checked = None
        for bar in bars:
            closes = bar[0] + STEP
            if bar[0] < start:
                continue
            if expires is not None and closes >= expires:
                break
            checked = bar[0]
            if not allow_fills:
                continue
            price = _fill_price(bar, limit, trigger, slippage)
            if price is None:
                continue
            try:
                filled = store.fill_ticket(
                    owner_id,
                    ticket["id"],
                    price,
                    now=closes,
                    fee_usd=price * size * fee_rate,
                    price_source=BROKER_SOURCE,
                    details={"fill_bar_ts": bar[0]},
                    respect_kill_switch=True,
                )
            except (ValueError, LookupError) as exc:
                failed(ticket, exc)
            else:
                summary["filled"].append(ticket["id"])
                manage(filled, bar[0], bars)
            checked = None
            break
        if not allow_fills:
            summary["skipped"].append(
                {"ticket_id": ticket["id"], "reason": "kill_switch"}
            )
        if checked is not None:
            store.mark_broker_checked(owner_id, ticket["id"], checked)
    summary["history_gaps"] = sorted(set(summary["history_gaps"]))
    return {**summary, "order_submitted": False}


def performance_summary(owner_id: int, *, last_prices: dict | None = None) -> dict:
    """Net results of the paper trades, in R and dollars, fees included."""
    positions = store.list_positions(owner_id, limit=None)
    closed = [p for p in positions if p["closed_ts"] is not None]
    open_ = [p for p in positions if p["closed_ts"] is None]
    wins = [p for p in closed if (p["realized_r"] or 0) > 0]
    net_usd = sum(
        (p["exit_price"] - p["entry_price"]) * p["quantity"] - (p["fees_usd"] or 0)
        for p in closed
    )
    net_r = sum(p["realized_r"] or 0 for p in closed)
    open_marked = None
    if last_prices is not None:
        marks = [
            (last_prices[p["product_id"]] - p["entry_price"]) * p["quantity"]
            - (p["fees_usd"] or 0)
            for p in open_
            if p["product_id"] in last_prices
        ]
        open_marked = sum(marks) if len(marks) == len(open_) else None
    return {
        "closed_trades": len(closed),
        "open_positions": len(open_),
        "wins": len(wins),
        "win_rate": (len(wins) / len(closed)) if closed else None,
        "net_r": net_r,
        "average_r": (net_r / len(closed)) if closed else None,
        "net_usd_after_fees": net_usd,
        # Entry fees of open positions are already paid, so they count here.
        "fees_usd": sum(p["fees_usd"] or 0 for p in positions),
        "open_marked_usd": open_marked,
        "paper": True,
        "order_submitted": False,
    }
