"""Stops on every coin that needs one, in one go.

In two steps, like a single order. A *plan* reads the account and works out a
stop for each coin at every tier; nothing is sent. A *run* then places exactly
the numbers of a plan the owner has just looked at, one coin after the other,
each through ``coinbase_orders.preview`` and ``submit`` with all their checks.

A run is a thread of this server, so a locked phone does not end it. Plans and
runs live in memory. After a restart the next plan starts from the stops that
really rest on Coinbase, so no coin gets a second one.

Only the owner's own request starts a run. Orders that already rest on Coinbase
are never changed or cancelled.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import logging
import secrets
import threading
import time
from typing import Any, Callable

from flask import Blueprint

try:
    import coinbase_orders as orders
    import holding_defense
    import portfolio_mode as portfolio
    from holdings_brief import STABLECOINS
except ImportError:  # package-style imports used by pytest from the repo root
    from backend import coinbase_orders as orders
    from backend import holding_defense
    from backend import portfolio_mode as portfolio
    from backend.holdings_brief import STABLECOINS


stops_bp = Blueprint("stop_sweep", __name__)
log = logging.getLogger(__name__)

PLAN_TTL_SECONDS = 180.0
# Anything not placed by then waits for a new plan.
RUN_LIMIT_SECONDS = 900.0
# From here a coin counts as protected, as in frontend/src/mvp/orderProtection.js.
FULL_COVER_PCT = 95
# A stop this close to the price may sell within moments.
TOO_CLOSE_PCT = 0.4
RETRY_WAIT_SECONDS = 2.0
# The next coins would fail in the same way, so the run ends.
FATAL = frozenset(
    {
        "live_orders_disabled",
        "orders_owner_only",
        "trade_permission_missing",
        "unsafe_coinbase_permissions",
        "coinbase_key_error",
        "coinbase_not_configured",
        "coinbase_auth_dependency_missing",
    }
)
# Worth one more try: nothing was sent.
PASSING = frozenset({"coinbase_unavailable", "holding_unavailable", "stale_price"})
# This many coins in a row, and Coinbase is the problem rather than the coin.
MAX_STRIKES = 3
STRIKES = frozenset(
    {"coinbase_unavailable", "coinbase_rejected", orders.UNKNOWN_OUTCOME}
)


# --- hooks the app provides -------------------------------------------------
# app.py owns the levels on the Portfolio page. This gets [{symbol, quantity,
# price_usd}] and returns {"entries": {symbol: brief entry}, "total_usd",
# "stale": whether the brief behind them is overdue}.

_levels: Callable[[list[dict[str, Any]]], dict[str, Any]] | None = None


def configure(*, levels) -> None:
    global _levels
    _levels = levels


# --- the plan ---------------------------------------------------------------


@dataclass
class Plan:
    user_id: Any
    plan_id: str
    expires_at: float
    # symbol -> tier -> the order it stands for, biggest holding first
    tickets: dict[str, dict[str, orders.Ticket]]


def _read_client():
    """GET only: this client has no way to send an order."""
    return portfolio.CoinbaseAdvancedTradeClient.from_environment()


def _placing(user: dict[str, Any], client) -> dict[str, Any]:
    """Whether a run could start now, and if not, what is missing."""
    try:
        orders.require_order_access(user)
        orders.require_trade_key(client)
    except orders.OrderError as error:
        return {"allowed": False, "code": error.code, "error": str(error)}
    return {"allowed": True}


def _skip(code: str, message: str) -> dict[str, str]:
    return {"code": code, "error": message}


def _nothing_free(position: orders.Position) -> dict[str, str] | None:
    """Why the coins cannot take a stop as they are, or None when some can."""
    symbol, balance = position.symbol, position.balance
    armed, stranded = balance.loss_stops(position.bid)
    covered = sum((s["remaining"] for s in armed), Decimal("0"))
    if covered * 100 >= balance.total * FULL_COVER_PCT:
        return _skip("already_covered", "Already has a stop on Coinbase.")
    if balance.free > 0:
        return None
    if stranded:
        return _skip(
            "stop_stranded",
            f"Price reached the {symbol} stop but the coins have not sold. Check that "
            "order on Coinbase.",
        )
    if not balance.orders_known:
        return _skip(
            "orders_unknown",
            f"All {symbol} is locked, and Coinbase's open orders could not be read.",
        )
    return _skip("balance_locked", orders.locked_sentence(symbol, balance))


def _stops(
    position: orders.Position, entry: dict[str, Any], total_usd: float | None
) -> dict[str, tuple[float, float]]:
    """Each tier's stop and limit, from the published levels and the size, price
    step and volume of right now."""
    if not entry or not position.price_tick:
        return {}
    share = float(position.value) / total_usd * 100 if total_usd else None
    entry = {
        **entry,
        "price_increment": str(position.price_tick),
        "volume_24h_usd": position.volume_24h_usd,
    }
    quantity, spot = float(position.balance.total), float(position.price)
    return holding_defense.tier_stops(
        holding_defense.resize(entry, quantity, share, spot), spot
    )


def _tickets(
    position: orders.Position, entry: dict[str, Any], total_usd: float | None
) -> tuple[dict[str, orders.Ticket], dict[str, str] | None]:
    """The stop-limit of each tier, or why there is none."""
    stops = _stops(position, entry, total_usd)
    if not stops:
        reason = entry.get("reason") or "No stop level can be worked out yet."
        return {}, _skip("no_level", reason)
    found, refusal = {}, None
    for tier, (stop, limit) in stops.items():
        try:
            found[tier] = orders.shape_stop(
                position, Decimal(str(stop)), Decimal(str(limit))
            )
        except orders.OrderError as error:
            refusal = error
    if found:
        return found, None
    if refusal.code == "size_too_small" and position.balance.locked > 0:
        # What is free is dust: the rest sits in other orders.
        text = orders.locked_sentence(position.symbol, position.balance)
        return {}, _skip("balance_locked", text)
    return {}, _skip(refusal.code, str(refusal))


def _tier_json(ticket: orders.Ticket, price: Decimal) -> dict[str, Any]:
    distance = float((price - ticket.stop_price) / price * 100)
    return {
        "stop_price": format(ticket.stop_price, "f"),
        "limit_price": format(ticket.limit_price, "f"),
        "distance_pct": round(distance, 2),
        # As in the table: what the coins lose from here to the stop.
        "risk_usd": round(float((price - ticket.stop_price) * ticket.base_size), 2),
        "too_close": distance < TOO_CLOSE_PCT,
    }


def _coin_json(
    position: orders.Position,
    tickets: dict[str, orders.Ticket],
    skip: dict[str, str] | None,
) -> dict[str, Any]:
    balance, price = position.balance, position.price
    armed, _stranded = balance.loss_stops(position.bid)
    covered = sum((s["remaining"] for s in armed), Decimal("0"))
    size = next(iter(tickets.values())).base_size if tickets else None
    return {
        "symbol": position.symbol,
        "product_id": position.product_id,
        "price": price and format(price, "f"),
        "value_usd": round(float(position.value), 2) if price else None,
        "total": format(balance.total.normalize(), "f"),
        "base_size": size and format(size, "f"),
        "protects_pct": size and round(float(size / balance.total * 100), 1),
        "covered_pct": round(float(min(100, covered / balance.total * 100)), 1),
        "resting_stop": (
            format(max(s["stop_price"] for s in armed), "f") if armed else None
        ),
        "tiers": {tier: _tier_json(t, price) for tier, t in tickets.items()},
        "skip": skip,
    }


def _read_levels(positions: list[orders.Position]) -> dict[str, Any]:
    if not positions:
        return {"entries": {}}
    try:
        return _levels(
            [
                {
                    "symbol": p.symbol,
                    "quantity": float(p.balance.total),
                    "price_usd": float(p.price),
                }
                for p in positions
            ]
        )
    except Exception as exc:
        log.exception("[Sweep] levels unavailable")
        raise orders.OrderError(
            "levels_unavailable", "BHABIT's stop levels could not be read.", 503
        ) from exc


def _make_plan(user: dict[str, Any]) -> tuple[dict[str, Any], int]:
    client = _read_client()
    portfolio.PortfolioService.checked_permissions(client)
    positions = sorted(orders.survey(client), key=lambda p: p.value, reverse=True)

    skips: dict[str, dict[str, str] | None] = {}
    for position in positions:
        if position.symbol in STABLECOINS:
            skip = _skip("stablecoin", "A stablecoin needs no stop.")
        elif position.price and position.value < position.minimum_usd:
            # First, because a coin this small needs no other reason.
            skip = _skip(
                "size_too_small",
                f"Worth less than Coinbase's ${position.minimum_usd:f} minimum order.",
            )
        elif position.problem is not None:
            skip = _skip(position.problem.code, str(position.problem))
        else:
            skip = _nothing_free(position)
        skips[position.symbol] = skip
    levels = _read_levels([p for p in positions if skips[p.symbol] is None])

    coins, tickets = [], {}
    for position in positions:
        symbol, skip, found = position.symbol, skips[position.symbol], {}
        if skip is None:
            entry = levels["entries"].get(symbol) or {}
            found, skip = _tickets(position, entry, levels.get("total_usd"))
        if found:
            tickets[symbol] = found
        coins.append(_coin_json(position, found, skip))

    plan = Plan(
        user_id=user["id"],
        plan_id=secrets.token_urlsafe(24),
        expires_at=time.monotonic() + PLAN_TTL_SECONDS,
        tickets=tickets,
    )
    global _PLAN
    with _LOCK:
        _PLAN = plan
    return {
        "status": "planned",
        "plan_id": plan.plan_id,
        "expires_in_seconds": int(PLAN_TTL_SECONDS),
        "placing": _placing(user, client),
        "levels_stale": bool(levels.get("stale")),
        "coins": coins,
    }, 200


# --- the run ----------------------------------------------------------------


@dataclass
class Item:
    symbol: str
    tier: str
    ticket: orders.Ticket
    # waiting -> placing -> placed, failed, unknown or not_sent
    status: str = "waiting"
    code: str | None = None
    error: str | None = None
    order_id: Any = None
    # What Coinbase's preview remarked on, such as a wide spread.
    warnings: list[str] = field(default_factory=list)
    # What it takes to look the order up when its answer was lost.
    sent: tuple[str, str] | None = None
    sent_at: float = 0.0

    def as_json(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "tier": self.tier,
            "product_id": self.ticket.product_id,
            "base_size": format(self.ticket.base_size, "f"),
            "stop_price": format(self.ticket.stop_price, "f"),
            "limit_price": format(self.ticket.limit_price, "f"),
            "status": self.status,
            "code": self.code,
            "error": self.error,
            "order_id": self.order_id,
            "warnings": self.warnings,
        }


@dataclass
class Run:
    user: dict[str, Any]
    plan_id: str
    items: list[Item]
    run_id: str = field(default_factory=lambda: secrets.token_urlsafe(12))
    # running -> checking (looking up lost answers) -> done
    state: str = "running"
    halted: bool = False
    reason: dict[str, str] | None = None
    began: float = field(default_factory=time.monotonic)
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    def as_json(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "plan_id": self.plan_id,
            "state": self.state,
            "halted": self.halted,
            "reason": self.reason,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "coins": [item.as_json() for item in self.items],
        }


# Guards both names and every change to a run, so a status is never half-written.
_LOCK = threading.Lock()
_PLAN: Plan | None = None
_RUN: Run | None = None


def _update(item: Item, status: str, answer: dict[str, Any] | None = None) -> None:
    answer = answer or {}
    with _LOCK:
        item.status = status
        item.code, item.error = answer.get("code"), answer.get("error")
        item.order_id = answer.get("order_id")


def _twice(step: Callable[[], tuple[dict[str, Any], int]]) -> tuple[dict, int]:
    answer, status = step()
    if answer.get("code") in PASSING:
        time.sleep(RETRY_WAIT_SECONDS)
        answer, status = step()
    return answer, status


def _place(user: dict[str, Any], item: Item) -> None:
    ticket = item.ticket
    ready, status = _twice(lambda: orders.preview(user, ticket))
    if status != 200:
        return _update(item, "failed", ready)
    agreed = (ticket.base_size, ticket.stop_price, ticket.limit_price)
    if agreed != tuple(
        Decimal(ready[k]) for k in ("base_size", "stop_price", "limit_price")
    ):
        # The owner agreed to these numbers and no others.
        text = "Coinbase's price steps changed, so nothing was sent."
        return _update(item, "failed", _skip("numbers_changed", text))
    item.warnings = ready["warnings"]
    ids = ready["preview_id"], ready["client_order_id"]
    answer, status = _twice(lambda: orders.submit(user, *ids))
    if answer.get("code") == orders.UNKNOWN_OUTCOME:
        item.sent, item.sent_at = ids, time.monotonic()
        return _update(item, "unknown", answer)
    _update(item, "placed" if status == 200 else "failed", answer)


def _ends(run: Run, item: Item, strikes: int) -> dict[str, str] | None:
    """Why the run should not go on after this coin."""
    if item.code in FATAL:
        return _skip(item.code, item.error)
    if strikes >= MAX_STRIKES:
        return _skip("coinbase_unavailable", "Coinbase is not answering properly.")
    if time.monotonic() - run.began > RUN_LIMIT_SECONDS:
        return _skip("too_slow", "This took too long, so prices may have moved.")
    return None


def _place_all(run: Run) -> None:
    strikes = 0
    for item in run.items:
        if run.halted:
            return
        _update(item, "placing")
        _place(run.user, item)
        strikes = strikes + 1 if item.code in STRIKES else 0
        reason = _ends(run, item, strikes)
        if reason is not None:
            run.reason = reason
            return


def _look_up_lost(run: Run) -> None:
    """Settle orders whose answer was lost, once Coinbase has to know them."""
    for item in run.items:
        if item.status != "unknown":
            continue
        run.state = "checking"
        due = item.sent_at + orders.RECONCILE_GRACE_SECONDS + 1
        time.sleep(max(0.0, due - time.monotonic()))
        answer, status = orders.look_up(run.user, *item.sent)
        if status == 200:
            _update(item, "placed", answer)
        elif answer.get("code") in ("order_not_placed", "venue_rejected"):
            _update(item, "failed", answer)


def _work(run: Run) -> None:
    try:
        _place_all(run)
        _look_up_lost(run)
    except Exception:
        log.exception("[Sweep] failed")
        run.reason = _skip("sweep_failed", "Something went wrong on the server.")
    finally:
        with _LOCK:
            for item in run.items:
                if item.status == "waiting":
                    item.status = "not_sent"
                elif item.status == "placing":
                    # Only a crash leaves one here, and it may have been sent.
                    item.status, item.code = "unknown", orders.UNKNOWN_OUTCOME
                    item.error = "Check your open orders on Coinbase."
            run.state, run.finished_at = "done", time.time()
        counts = {i.status: 0 for i in run.items}
        for item in run.items:
            counts[item.status] += 1
        log.info("[Sweep] done %s reason=%s", counts, run.reason)


def _chosen(plan: Plan, picks: Any) -> list[Item]:
    """The coins asked for, in the plan's order, with the plan's own numbers."""
    bad = orders.OrderError("invalid_request", "Choose coins from this plan.", 400)
    if not isinstance(picks, list) or not picks:
        raise bad
    tiers: dict[str, str] = {}
    for pick in picks:
        pair = isinstance(pick, dict) and (pick.get("symbol"), pick.get("tier"))
        if not pair or not all(isinstance(name, str) for name in pair):
            raise bad
        symbol, tier = pair
        if symbol in tiers or tier not in plan.tickets.get(symbol, {}):
            raise bad
        tiers[symbol] = tier
    return [
        Item(symbol, tiers[symbol], tickets[tiers[symbol]])
        for symbol, tickets in plan.tickets.items()
        if symbol in tiers
    ]


def _start(user: dict[str, Any], data: dict[str, Any]) -> tuple[dict[str, Any], int]:
    global _RUN
    orders.require_order_access(user)
    plan_id = str(data.get("plan_id") or "")
    with _LOCK:
        run, plan = _RUN, _PLAN
        if run is not None and run.plan_id == plan_id and run.user["id"] == user["id"]:
            # A second tap. One plan is placed once.
            return {"status": "started", "run": run.as_json()}, 200
        if run is not None and run.state != "done":
            raise orders.OrderError(
                "sweep_running", "Stops are already being placed.", 409
            )
        if plan is None or plan.plan_id != plan_id or plan.user_id != user["id"]:
            raise orders.OrderError(
                "plan_not_found", "Check the prices again, then place the stops.", 404
            )
        if time.monotonic() >= plan.expires_at:
            raise orders.OrderError(
                "plan_expired", "These prices are too old. Check them again.", 410
            )
        items = _chosen(plan, data.get("coins"))
        run = Run(user=dict(user), plan_id=plan_id, items=items)
        # Started first: a server that cannot is then not left with a stuck run.
        threading.Thread(
            target=_work, args=(run,), name="stop-sweep", daemon=True
        ).start()
        _RUN = run
        log.info("[Sweep] started coins=%d", len(run.items))
        return {"status": "started", "run": run.as_json()}, 202


def _current(user: dict[str, Any]) -> Run | None:
    return _RUN if _RUN is not None and _RUN.user["id"] == user["id"] else None


def _status(user: dict[str, Any]) -> tuple[dict[str, Any], int]:
    with _LOCK:
        run = _current(user)
        return {"status": "ok", "run": run and run.as_json()}, 200


def _halt(user: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Send nothing more. The order going out now still finishes."""
    with _LOCK:
        run = _current(user)
        if run is not None and run.state == "running":
            run.halted = True
        return {"status": "ok", "run": run and run.as_json()}, 200


# --- routes -----------------------------------------------------------------


def _for_owner(step, *, with_body: bool = True):
    def handle():
        user = orders.signed_in_user()
        orders.require_portfolio_owner(user)
        return step(user, orders.json_body()) if with_body else step(user)

    return orders.private_json(*orders.answer_for(handle))


@stops_bp.route("/api/portfolio/stops/plan", methods=["POST"])
def plan_stops():
    return _for_owner(lambda user, _data: _make_plan(user))


@stops_bp.route("/api/portfolio/stops/start", methods=["POST"])
def start_stops():
    return _for_owner(_start)


@stops_bp.route("/api/portfolio/stops/status", methods=["GET"])
def stops_status():
    return _for_owner(_status, with_body=False)


@stops_bp.route("/api/portfolio/stops/halt", methods=["POST"])
def halt_stops():
    return _for_owner(lambda user, _data: _halt(user))
