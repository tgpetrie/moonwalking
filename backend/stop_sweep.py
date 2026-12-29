"""Stops on every coin that needs one, in one go.

In two steps, like a single order. A *plan* reads the account and works out every
stop each coin can get, from wide to close; nothing is sent. A *run* then places
exactly the numbers of a plan the owner has just looked at, one coin after the
other, each through ``coinbase_orders.preview`` and ``submit`` with all their
checks.

The owner confirms all coins of a plan at once or one by one. Either way they
join the plan's one run, and a coin is tried once: another tap on it does
nothing, and trying it again takes a new plan with new prices.

A run is a thread of this server, so a locked phone does not end it. Plans and
runs live in memory. After a restart the next plan starts from the stops that
really rest on Coinbase, so no coin gets a second one.

Only the owner's own request starts a run. It never changes or cancels an order
that already rests on Coinbase. When the owner asks for it, ``moving_stops.py``
takes over a stop once it is placed, and moves it up as its coin rises.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
import logging
import re
import secrets
import threading
import time
from typing import Any, Callable

from flask import Blueprint

try:
    import coinbase_orders as orders
    import holding_defense
    import moving_stops
    import portfolio_mode as portfolio
    import stop_history
    from holdings_brief import STABLECOINS
except ImportError:  # package-style imports used by pytest from the repo root
    from backend import coinbase_orders as orders
    from backend import holding_defense, moving_stops, stop_history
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
# Worth one more try: nothing was sent.
PASSING = frozenset({"coinbase_unavailable", "holding_unavailable", "stale_price"})
# This many coins in a row, and Coinbase is the problem rather than the coin.
MAX_STRIKES = 3
STRIKES = frozenset(
    {"coinbase_unavailable", "coinbase_rejected", orders.UNKNOWN_OUTCOME}
)
# Past prices take the server a moment per coin, so the page asks in turns.
HISTORY_COINS = 6


# --- hooks the app provides -------------------------------------------------
# app.py owns the levels on the Portfolio page. This gets [{symbol, quantity,
# price_usd}] and returns {"entries": {symbol: brief entry}, "total_usd",
# "stale": whether the brief behind them is overdue}.

_levels: Callable[[list[dict[str, Any]]], dict[str, Any]] | None = None

# And a coin's hourly candles: (symbol, pages of 300) -> rows, or None.

_candles: Callable[[str, int], list | None] | None = None


def configure(*, levels, candles) -> None:
    global _levels, _candles
    _levels, _candles = levels, candles


# --- the plan ---------------------------------------------------------------


@dataclass(frozen=True)
class Offer:
    """What one coin can get."""

    # The price all of it is measured from.
    price: Decimal
    # The order behind every step of the slider, furthest stop first.
    rungs: list[orders.Ticket]
    # tier -> its place in ``rungs``. Of a holding worth little more than Coinbase's
    # minimum only stops closer than every tier may be left.
    tiers: dict[str, int]


@dataclass
class Plan:
    user_id: Any
    plan_id: str
    expires_at: float
    offers: dict[str, Offer]  # by symbol, biggest holding first


def _read_client():
    """GET only: this client has no way to send an order."""
    return portfolio.CoinbaseAdvancedTradeClient.from_environment()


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
) -> tuple[dict[str, tuple[float, float]], list[tuple[float, float]]]:
    """(stop, limit) of each tier and of every step of the slider, from the published
    levels and the size, price step and volume of right now."""
    if not entry or not position.price_tick:
        return {}, []
    share = float(position.value) / total_usd * 100 if total_usd else None
    entry = {
        **entry,
        "price_increment": str(position.price_tick),
        "volume_24h_usd": position.volume_24h_usd,
    }
    quantity, spot = float(position.balance.total), float(position.price)
    tiers = holding_defense.tier_stops(
        holding_defense.resize(entry, quantity, share, spot), spot
    )
    return tiers, holding_defense.stop_ladder(entry, spot, tiers) if tiers else []


def _offer(
    position: orders.Position, entry: dict[str, Any], total_usd: float | None
) -> tuple[Offer | None, dict[str, str] | None]:
    """Every stop-limit the coin can get, or why there is none."""
    tiers, ladder = _stops(position, entry, total_usd)
    if not tiers:
        reason = entry.get("reason") or "No stop level can be worked out yet."
        return None, _skip("no_level", reason)
    rungs: list[orders.Ticket] = []
    at: dict[tuple[float, float], int] = {}  # where each pair went in ``rungs``
    refusal = None
    for pair in ladder:
        try:
            ticket = orders.shape_stop(position, *(Decimal(str(n)) for n in pair))
        except orders.OrderError as error:
            refusal = error
            continue
        if not rungs or ticket != rungs[-1]:
            rungs.append(ticket)
        at[pair] = len(rungs) - 1
    if rungs:
        named = {tier: at[pair] for tier, pair in tiers.items() if pair in at}
        return Offer(position.price, rungs, named), None
    if refusal.code == "size_too_small" and position.balance.locked > 0:
        # What is free is dust: the rest sits in other orders.
        text = orders.locked_sentence(position.symbol, position.balance)
        return None, _skip("balance_locked", text)
    return None, _skip(refusal.code, str(refusal))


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


def _resting_json(sell: dict[str, Any]) -> dict[str, Any]:
    return {
        "order_id": sell["order_id"],
        "product_id": sell["product_id"],
        "size": format(sell["remaining"], "f"),
        "stop_price": format(sell["stop_price"], "f"),
        "limit_price": sell["limit_price"] and format(sell["limit_price"], "f"),
        # Of the one kind of order that can move up.
        "movable": sell["movable"],
    }


def _share_pct(part: float | Decimal | None, price: Decimal | None) -> float | None:
    """``part`` as a percentage of the price."""
    if not part or not price:
        return None
    return round(float(part) / float(price) * 100, 3)


def _coin_json(
    position: orders.Position,
    offer: Offer | None,
    skip: dict[str, str] | None,
    entry: dict[str, Any],
) -> dict[str, Any]:
    balance, price = position.balance, position.price
    armed, _stranded = balance.loss_stops(position.bid)
    covered = sum((s["remaining"] for s in armed), Decimal("0"))
    size = offer and offer.rungs[0].base_size
    spread = position.ask - position.bid if position.ask and position.bid else None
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
        # Every stop under the price, the closest first.
        "resting": [
            _resting_json(s) for s in sorted(armed, key=lambda s: -s["stop_price"])
        ],
        # "stop limit" of every step of the slider, furthest first.
        "rungs": [
            f"{t.stop_price:f} {t.limit_price:f}"
            for t in (offer.rungs if offer else [])
        ],
        "tiers": (
            {
                tier: {**_tier_json(offer.rungs[rung], price), "rung": rung}
                for tier, rung in offer.tiers.items()
            }
            if offer
            else {}
        ),
        # What this coin does in an ordinary hour, and what crossing its book costs.
        "hour_swing_pct": _share_pct(
            entry.get("hourly_atr") or entry.get("atr"), price
        ),
        "spread_pct": _share_pct(spread, price),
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
            closed = set(position.problem.details.get("books", {}).values())
            skip = (
                _skip("not_listed", "Coinbase has no market for it.")
                if closed == {"not_listed"}
                else _skip(position.problem.code, str(position.problem))
            )
        else:
            skip = _nothing_free(position)
        skips[position.symbol] = skip
    levels = _read_levels([p for p in positions if skips[p.symbol] is None])

    coins, offers = [], {}
    for position in positions:
        symbol, skip, offer = position.symbol, skips[position.symbol], None
        entry = levels["entries"].get(symbol) or {}
        if skip is None:
            offer, skip = _offer(position, entry, levels.get("total_usd"))
        if offer:
            offers[symbol] = offer
        coins.append(_coin_json(position, offer, skip, entry))

    plan = Plan(
        user_id=user["id"],
        plan_id=secrets.token_urlsafe(24),
        expires_at=time.monotonic() + PLAN_TTL_SECONDS,
        offers=offers,
    )
    global _PLAN
    with _LOCK:
        _PLAN = plan
    return {
        "status": "planned",
        "plan_id": plan.plan_id,
        "expires_in_seconds": int(PLAN_TTL_SECONDS),
        "placing": orders.placing(user, client),
        "can_move": moving_stops.enabled(),
        "fee_rate": client.sell_fee_rate(),
        "levels_stale": bool(levels.get("stale")),
        "coins": coins,
    }, 200


def _histories(data: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """What each coin's past prices say about a stop at each distance."""
    symbols = data.get("symbols")
    if (
        not isinstance(symbols, list)
        or not 1 <= len(symbols) <= HISTORY_COINS
        or not all(
            isinstance(name, str) and re.fullmatch(r"[A-Z0-9]{1,20}", name)
            for name in symbols
        )
    ):
        raise orders.OrderError(
            "invalid_request", f"Ask for 1 to {HISTORY_COINS} coins.", 400
        )
    coins = {symbol: stop_history.of(symbol, _candles) for symbol in symbols}
    return {
        "status": "ok",
        "window_hours": stop_history.WINDOW_H,
        "rebound_hours": stop_history.REBOUND_H,
        "coins": coins,
    }, 200


# --- the run ----------------------------------------------------------------


@dataclass
class Item:
    symbol: str
    # The tier its stop belongs to. None for a stop between two of them.
    tier: str | None
    ticket: orders.Ticket
    # The price the stop was measured from.
    price: Decimal
    # The owner wants it to move up. ``following`` says whether it does.
    moving: bool = False
    following: bool | None = None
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
            "moving": self.moving,
            "following": self.following,
            "warnings": self.warnings,
        }


@dataclass
class Run:
    """What was confirmed of one plan so far. It grows with every coin added."""

    user: dict[str, Any]
    plan_id: str
    items: list[Item] = field(default_factory=list)
    run_id: str = field(default_factory=lambda: secrets.token_urlsafe(12))
    # running -> checking (looking up lost answers) -> done
    state: str = "running"
    halted: bool = False
    reason: dict[str, str] | None = None
    # Coins in a row that Coinbase did not answer properly.
    strikes: int = 0
    began: float = field(default_factory=time.monotonic)
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    def next_up(self) -> Item | None:
        """The next coin to place. None once the run was stopped, by whatever."""
        if self.halted or self.reason is not None:
            return None
        return next((item for item in self.items if item.status == "waiting"), None)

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
# Wakes a run that waits for a lost answer: a coin was added.
_ADDED = threading.Condition(_LOCK)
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


def _placed(user: dict[str, Any], item: Item, answer: dict[str, Any]) -> None:
    ticket = item.ticket
    if item.moving:
        terms = orders.Terms(ticket.base_size, ticket.stop_price, ticket.limit_price)
        try:
            moving_stops.begin(
                user, str(answer["order_id"]), ticket.product_id, terms, item.price
            )
            item.following = True
        except Exception:  # the stop itself is safe on Coinbase
            log.exception("[Sweep] %s does not follow", item.symbol)
            item.following = False
    _update(item, "placed", answer)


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
    if status == 200:
        return _placed(user, item, answer)
    _update(item, "failed", answer)


def _ends(run: Run, item: Item) -> dict[str, str] | None:
    """Why the run should not go on after this coin."""
    if item.code in orders.FATAL:  # the next coins would fail in the same way
        return _skip(item.code, item.error)
    if run.strikes >= MAX_STRIKES:
        return _skip("coinbase_unavailable", "Coinbase is not answering properly.")
    if time.monotonic() - run.began > RUN_LIMIT_SECONDS:
        return _skip("too_slow", "This took too long, so prices may have moved.")
    return None


def _place_all(run: Run) -> None:
    while True:
        with _LOCK:
            item = run.next_up()
            if item is None:
                return
            run.state, item.status = "running", "placing"
        _place(run.user, item)
        run.strikes = run.strikes + 1 if item.code in STRIKES else 0
        run.reason = _ends(run, item)


def _look_up_lost(run: Run) -> None:
    """Settle orders whose answer was lost, once Coinbase has to know them.

    A coin the owner adds in the meantime does not wait for that.
    """
    for item in [i for i in run.items if i.status == "unknown"]:
        due = item.sent_at + orders.RECONCILE_GRACE_SECONDS + 1
        with _ADDED:
            run.state = "checking"
            if _ADDED.wait_for(run.next_up, max(0.0, due - time.monotonic())):
                return
        answer, status = orders.look_up(run.user, *item.sent)
        if status == 200:
            _placed(run.user, item, answer)
        elif answer.get("code") in ("order_not_placed", "venue_rejected"):
            _update(item, "failed", answer)


def _finish(run: Run) -> bool:
    """End the run, unless a coin was added while it was finishing."""
    with _LOCK:
        if run.next_up() is not None:
            return False
        for item in run.items:
            if item.status == "waiting":
                item.status = "not_sent"
            elif item.status == "placing":
                # Only a crash leaves one here, and it may have been sent.
                item.status, item.code = "unknown", orders.UNKNOWN_OUTCOME
                item.error = "Check your open orders on Coinbase."
        run.state, run.finished_at = "done", time.time()
        counts = Counter(item.status for item in run.items)
    log.info("[Sweep] done %s reason=%s", dict(counts), run.reason)
    return True


def _work(run: Run) -> None:
    done = False
    while not done:
        try:
            _place_all(run)
            _look_up_lost(run)
        except Exception:
            log.exception("[Sweep] failed")
            run.reason = _skip("sweep_failed", "Something went wrong on the server.")
        done = _finish(run)


def _choose(offers: dict[str, Offer], pick: Any) -> Item | None:
    """The stop ``pick`` stands for: {"symbol", "rung" or "tier", "moving"}."""
    if not isinstance(pick, dict) or not isinstance(pick.get("symbol"), str):
        return None
    offer = offers.get(pick["symbol"])
    if offer is None:
        return None
    rung, tier = pick.get("rung"), pick.get("tier")
    if rung is None and isinstance(tier, str):
        rung = offer.tiers.get(tier)
    # Not isinstance: True is an int too.
    if type(rung) is not int or not 0 <= rung < len(offer.rungs):
        return None
    name = next((t for t, place in offer.tiers.items() if place == rung), None)
    return Item(
        symbol=pick["symbol"],
        tier=tier if isinstance(tier, str) and offer.tiers.get(tier) == rung else name,
        ticket=offer.rungs[rung],
        price=offer.price,
        moving=pick.get("moving") is True and moving_stops.enabled(),
    )


def _chosen(plan: Plan, picks: Any) -> list[Item]:
    """The coins asked for, in the plan's order, with the plan's own numbers."""
    items = [_choose(plan.offers, p) for p in picks] if isinstance(picks, list) else []
    by_symbol = {item.symbol: item for item in items if item is not None}
    if not items or len(by_symbol) != len(items):
        raise orders.OrderError("invalid_request", "Choose coins from this plan.", 400)
    return [by_symbol[symbol] for symbol in plan.offers if symbol in by_symbol]


def _names(picks: Any) -> set[str]:
    picks = picks if isinstance(picks, list) else []
    names = (pick.get("symbol") for pick in picks if isinstance(pick, dict))
    return {name for name in names if isinstance(name, str)}


def _start(user: dict[str, Any], data: dict[str, Any]) -> tuple[dict[str, Any], int]:
    global _RUN
    orders.require_order_access(user)
    plan_id, picks = str(data.get("plan_id") or ""), data.get("coins")
    with _LOCK:
        run, plan = _RUN, _PLAN
        if run and (run.plan_id != plan_id or run.user["id"] != user["id"]):
            if run.state != "done":
                raise orders.OrderError(
                    "sweep_running", "Stops are already being placed.", 409
                )
            run = None
        tried = {item.symbol for item in run.items} if run else set()
        if run and _names(picks) <= tried:
            # A second tap. A coin of a plan is tried once.
            return {"status": "started", "run": run.as_json()}, 200
        if (
            plan is None
            or (plan.plan_id, plan.user_id) != (plan_id, user["id"])
            # Stopped by the owner, or by a problem that needs a fresh look.
            or (run and (run.halted or run.reason))
        ):
            raise orders.OrderError(
                "plan_not_found", "Check the prices again, then place the stops.", 404
            )
        if time.monotonic() >= plan.expires_at:
            raise orders.OrderError(
                "plan_expired", "These prices are too old. Check them again.", 410
            )
        added = [item for item in _chosen(plan, picks) if item.symbol not in tried]
        run = run or Run(user=dict(user), plan_id=plan_id)
        if not run.items or run.state == "done":
            # Started first: a server that cannot is then not left with a stuck run.
            threading.Thread(
                target=_work, args=(run,), name="stop-sweep", daemon=True
            ).start()
            run.state, run.finished_at = "running", None
        run.items += added
        _ADDED.notify_all()
        _RUN = run
        log.info("[Sweep] started coins=%d of %d", len(added), len(run.items))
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
        if run is not None and (run.state == "running" or run.next_up()):
            run.halted = True
        return {"status": "ok", "run": run and run.as_json()}, 200


# --- routes -----------------------------------------------------------------


@stops_bp.route("/api/portfolio/stops/plan", methods=["POST"])
def plan_stops():
    return orders.for_owner(lambda user, _data: _make_plan(user))


@stops_bp.route("/api/portfolio/stops/history", methods=["POST"])
def stop_histories():
    return orders.for_owner(lambda _user, data: _histories(data))


@stops_bp.route("/api/portfolio/stops/start", methods=["POST"])
def start_stops():
    return orders.for_owner(_start)


@stops_bp.route("/api/portfolio/stops/status", methods=["GET"])
def stops_status():
    return orders.for_owner(_status, with_body=False)


@stops_bp.route("/api/portfolio/stops/halt", methods=["POST"])
def halt_stops():
    return orders.for_owner(lambda user, _data: _halt(user))
