"""Paper broker: fills and closes paper tickets from closed 15m candles.

Paper only. It reads public candles through the callable it is given and writes
the local paper ledger. It never contacts an account or order endpoint, and no
ticket it touches can record a submitted order.

Rules, all deliberately pessimistic so paper results are not flattered:

* A buy limit fills on the first closed 15m candle that opens after the ticket
  was approved and trades at or below the limit. It fills at the lower of the
  limit and that candle's open, plus slippage, never above the limit.
* A candle that opens at or below the stop does not fill the buy.
* On the fill candle only the stop is checked: the order of events inside a
  candle is unknown, so a target hit there is ignored.
* After that, a candle that reaches both the stop and the target counts as a
  stop. A stop exits at the lower of the stop and the candle's open, less
  slippage. A target exits at the higher of the target and the open.
* Fees apply to both sides at the configured basis points.
* Candles are checked without gaps. Each open position remembers the last
  candle checked, and after downtime the missing candles are fetched first. If
  they cannot be fetched, the product is left untouched and reported under
  ``history_gaps`` instead of being closed at a later, wrong price.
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
    count = FETCH_COUNT
    if need_from is not None:
        count = max(count, math.ceil((now - need_from) / STEP) + 2)
    try:
        raw = fetch(product, STEP, min(count, MAX_FETCH_COUNT))
    except Exception:
        return None
    if not raw:
        return None
    return clean_closed_candles(raw, STEP, now, closed_filter=closed_filter)


def _fill_price(bar, limit, stop, slippage):
    opened, low = bar[3], bar[1]
    # Judged on the open itself: slippage must not lift a fill above the stop.
    if low > limit or opened <= stop:
        return None
    base = min(limit, opened)
    price = min(limit, base * (1 + slippage))
    return price if price > stop else None


def _exit_for(bar, stop, target, slippage, *, fill_bar):
    """(price, reason) when this candle ends the position, else None."""
    low, high, opened = bar[1], bar[2], bar[3]
    if low <= stop:
        return min(stop, opened) * (1 - slippage), "stop"
    if not fill_bar and target is not None and high >= target:
        return max(target, opened), "target"
    return None


def _exit_start(ticket):
    """First candle still to be checked for an open position's exit."""
    checked = _num(ticket.get("broker_checked_bar_ts"))
    return checked + STEP if checked is not None else _num(ticket.get("fill_bar_ts"))


def run_broker_pass(
    owner_id: int,
    fetch_candles: FetchCandles,
    *,
    closed_filter=None,
    now: float | None = None,
    cost: dict | None = None,
) -> dict:
    """Fill pending buys and close open positions. Returns what changed."""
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

    pending, need_from = [], {}

    def need(product, ts):
        need_from[product] = min(ts, need_from.get(product, ts))

    for ticket, is_open in tickets:
        product = ticket["product_id"]
        if is_open:
            if ticket.get("fill_price_source") == BROKER_SOURCE:
                start = _exit_start(ticket)
                if start is not None:
                    need(product, start)
            continue
        if ticket.get("side") != "buy" or ticket.get("status") not in FILLABLE_STATUSES:
            continue
        approved = _num(ticket.get("approved_ts"))
        if ticket["status"] == "approved_paper" and approved is None:
            summary["skipped"].append(
                {"ticket_id": ticket["id"], "reason": "approval_time_unknown"}
            )
            continue
        pending.append(ticket)
        need(
            product, _next_open(max(_num(ticket.get("created_ts")) or 0, approved or 0))
        )

    bars_by_product = {}
    for product in sorted(need_from):
        bars = _bars(fetch_candles, product, now, closed_filter, need_from[product])
        if not bars:
            summary["no_candles"].append(product)
        elif bars[0][0] > need_from[product]:
            summary["history_gaps"].append(product)
        else:
            bars_by_product[product] = bars

    for ticket in pending:
        bars = bars_by_product.get(ticket["product_id"])
        limit, stop = _num(ticket.get("entry_price")), _num(
            ticket.get("stop_limit_price")
        )
        size = _num(ticket.get("base_size") or ticket.get("size"))
        if bars is None or None in (limit, stop, size) or size <= 0:
            continue
        start = max(
            _num(ticket.get("created_ts")) or 0, _num(ticket.get("approved_ts")) or 0
        )
        expires = _num(ticket.get("evidence_expires_at_ts"))
        for bar in bars:
            closes = bar[0] + STEP
            if bar[0] < start:
                continue
            if expires is not None and closes >= expires:
                break
            price = _fill_price(bar, limit, stop, slippage)
            if price is None:
                continue
            try:
                store.fill_ticket(
                    owner_id,
                    ticket["id"],
                    price,
                    now=closes,
                    fee_usd=price * size * fee_rate,
                    price_source=BROKER_SOURCE,
                    details={"fill_bar_ts": bar[0]},
                )
            except (ValueError, LookupError) as exc:
                summary["errors"].append(
                    {"ticket_id": ticket["id"], "error": str(exc)[:200]}
                )
            else:
                summary["filled"].append(ticket["id"])
            break

    for ticket, is_open in store.list_broker_tickets(owner_id):
        # Only positions this broker filled are managed here; a manual fill
        # keeps its manual close.
        if not is_open or ticket.get("fill_price_source") != BROKER_SOURCE:
            continue
        ticket_id = ticket["id"]
        bars = bars_by_product.get(ticket["product_id"])
        stop = _num(ticket.get("stop_limit_price"))
        target = _num(ticket.get("target_price"))
        size = _num(ticket.get("base_size") or ticket.get("size"))
        filled_bar = _num(ticket.get("fill_bar_ts"))
        start = _exit_start(ticket)
        if None in (bars, stop, size, filled_bar, start):
            continue
        checked = None
        for bar in bars:
            if bar[0] < start:
                continue
            checked = bar[0]
            result = _exit_for(
                bar, stop, target, slippage, fill_bar=bar[0] == filled_bar
            )
            if result is None:
                continue
            price, reason = result
            try:
                store.close_position(
                    owner_id,
                    ticket_id,
                    price,
                    now=bar[0] + STEP,
                    fee_usd=price * size * fee_rate,
                    price_source=BROKER_SOURCE,
                    details={"exit_reason": reason, "exit_bar_ts": bar[0]},
                )
            except (ValueError, LookupError) as exc:
                summary["errors"].append(
                    {"ticket_id": ticket_id, "error": str(exc)[:200]}
                )
            else:
                summary["closed"].append({"ticket_id": ticket_id, "reason": reason})
            break
        else:
            # Nothing ended the position: resume after this candle next time.
            if checked is not None:
                store.mark_broker_checked(owner_id, ticket_id, checked)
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
