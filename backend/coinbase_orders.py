"""Owner-gated Coinbase sell orders: venue preview, then explicit submit.

This is the only module that may send an order to Coinbase, and
``CoinbaseOrderClient`` may POST to exactly the two paths in ORDER_PATHS.
``test_paper_safety_gate.py`` enforces both.

Every order must pass all of these, on preview and again on submit:

* a signed-in session whose email is ACCOUNT_OWNER_EMAIL;
* ENABLE_LIVE_COINBASE_ORDERS=true in the backend environment;
* a key that can view and trade but can never transfer;
* a live app price and a live Coinbase quote, neither older than 60 s;
* an open quote book, and enough of the coin free to sell;
* order prices that still make sense against that quote.

Only sells of coins the owner holds are supported: ``trim`` (a resting limit
above the market) and ``protect`` (a stop-limit below it).

One preview can become at most one order. When Coinbase's answer is lost, the
order is looked up by its client_order_id, and until that settles no other
order for the same coin can be previewed or sent.

``stop_sweep.py`` puts stops on many coins with ``survey``, ``shape_stop``,
``preview`` and ``submit``. Each of its orders passes every check above.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import (
    ROUND_CEILING,
    ROUND_FLOOR,
    Decimal,
    InvalidOperation,
    localcontext,
)
import logging
import os
import re
import secrets
import threading
import time
from typing import Any, Callable
import uuid

import requests
from flask import Blueprint, jsonify, request

try:
    import portfolio_mode as portfolio
    from watchlist import get_authenticated_user
except ImportError:  # package-style imports used by pytest from the repo root
    from backend import portfolio_mode as portfolio
    from backend.watchlist import get_authenticated_user


orders_bp = Blueprint("coinbase_orders", __name__)
log = logging.getLogger(__name__)

PREVIEW_PATH = "/api/v3/brokerage/orders/preview"
SUBMIT_PATH = "/api/v3/brokerage/orders"
ORDER_PATHS = frozenset({PREVIEW_PATH, SUBMIT_PATH})

PREVIEW_TTL_SECONDS = 30.0
# A finished submit is remembered so a repeated click gets the same answer.
RESULT_RETENTION_SECONDS = 600.0
MAX_QUOTE_AGE_SECONDS = 60.0
# A quote carries the time its book last changed. On a quiet coin that is often
# minutes ago, and the quote is still the current one if this book, which changes
# many times a second, is fresh in the same answer.
CLOCK_BOOK = "BTC-USD"
MAX_QUIET_QUOTE_AGE_SECONDS = 1800.0
MAX_CLOCK_SKEW_SECONDS = 5.0
WIDE_SPREAD_PCT = Decimal("1")
# A stop's limit rests at least this many price ticks under its trigger, so
# rounding can never leave the two equal.
MIN_STOP_LIMIT_TICKS = 2
WIDE_LIMIT_BUFFER_PCT = Decimal("5")
# After a lost answer: look for the order at once, then once more.
RECONCILE_WAITS = (0.0, 0.75)
# Missing from a complete order list this long after sending: never placed.
# Longer than the preview lifetime, so no resend can still be on its way.
RECONCILE_GRACE_SECONDS = 60.0
# The answers that prove Coinbase did not take the order. Any other status
# leaves the outcome open.
DEFINITE_REFUSALS = frozenset({400, 401, 403, 404, 422, 429})
DUPLICATE_ORDER_ID = "DUPLICATE_CLIENT_ORDER_ID"
UNKNOWN_OUTCOME = "order_outcome_unknown"
INTENTS = {"trim": "limit_limit_gtc", "protect": "stop_limit_stop_limit_gtc"}


class OrderError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, **details: Any):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details


class OrderOutcomeUnknown(Exception):
    """The order was sent but Coinbase did not give a readable answer."""


class CoinbaseOrderClient(portfolio.CoinbaseAdvancedTradeClient):
    """The read client plus POST, limited to ORDER_PATHS. Never retries."""

    def send(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        if path not in ORDER_PATHS:
            raise ValueError("this client may only preview and submit orders")
        try:
            token = self._jwt("POST", path)
        except Exception as exc:
            raise OrderError(
                "coinbase_key_error",
                "The Coinbase key could not sign this request, so nothing was sent.",
                503,
            ) from exc
        try:
            response = self.http.post(
                f"{portfolio.COINBASE_BASE_URL}{path}",
                json=body,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                },
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise OrderOutcomeUnknown("Coinbase did not respond in time.") from exc
        if response.status_code in DEFINITE_REFUSALS:
            raise OrderError(
                "coinbase_rejected",
                f"Coinbase refused the request (HTTP {response.status_code}).",
                502,
                errors=_refusal_reasons(response),
            )
        if response.status_code != 200:
            raise OrderOutcomeUnknown(f"HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise OrderOutcomeUnknown("unreadable response") from exc
        if not isinstance(payload, dict):
            raise OrderOutcomeUnknown("unreadable response")
        return payload

    def find_sell(self, client_order_id: str, since: float) -> tuple[Any, bool]:
        """The sell with this client_order_id in any state, and whether the list
        was complete. ``since`` is wall-clock time; 5 minutes allow for skew."""
        start = datetime.fromtimestamp(since - 300, timezone.utc)
        page = self._pages(
            "/api/v3/brokerage/orders/historical/batch",
            "orders",
            limit=250,
            max_pages=4,
            require_complete=True,
            filters={
                "order_side": "SELL",
                "start_date": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
            timeout=portfolio.OPEN_ORDERS_TIMEOUT_S,
        )
        wanted = client_order_id.lower()
        for order in page.items:
            if str(order.get("client_order_id") or "").lower() == wanted:
                return order, page.complete
        return None, page.complete


def _refusal_reasons(response) -> list[str]:
    try:
        body = response.json()
    except ValueError:
        return []
    if not isinstance(body, dict):
        return []
    return [str(body[k])[:200] for k in ("error", "message") if body.get(k)]


def _order_client() -> CoinbaseOrderClient:
    return CoinbaseOrderClient.from_environment()


# --- hooks the app provides -------------------------------------------------
# app.py owns the live price feed and the intel cache. Until it calls
# configure(), there is no live price and every order is refused.

_live_price: Callable[[str, str | None], dict[str, Any]] | None = None
_forget_intel: Callable[[Any], None] | None = None


def configure(*, live_price, forget_intel) -> None:
    global _live_price, _forget_intel
    _live_price = live_price
    _forget_intel = forget_intel


# --- gates ------------------------------------------------------------------


def _email(value: Any) -> str:
    return str(value or "").strip().lower()


def signed_in_user() -> dict[str, Any]:
    user = get_authenticated_user()
    if not user:
        raise OrderError("unauthorized", "Authentication required.", 401)
    return user


def require_portfolio_owner(user: dict[str, Any]) -> None:
    """For reading the account. Ordering needs :func:`require_order_access`."""
    owner = _email(os.environ.get("COINBASE_PORTFOLIO_OWNER_EMAIL"))
    if not owner or _email(user.get("email")) != owner:
        raise OrderError(
            "orders_owner_only", "This portfolio is private to its owner.", 403
        )


def require_order_access(user: dict[str, Any]) -> None:
    """The server switch, then the owner. Checked again for every single order."""
    # Said first: a server that never set up orders has no owner setting either,
    # and its real owner must see "off", not "private to the account owner".
    if not portfolio.live_orders_enabled():
        raise OrderError(
            "live_orders_disabled", "Live orders are turned off on this server.", 403
        )
    owner = _email(os.environ.get("ACCOUNT_OWNER_EMAIL"))
    # The API key belongs to the portfolio owner, so both settings must agree.
    if (
        not owner
        or _email(user.get("email")) != owner
        or _email(os.environ.get("COINBASE_PORTFOLIO_OWNER_EMAIL")) != owner
    ):
        raise OrderError(
            "orders_owner_only", "Orders are private to the account owner.", 403
        )


def require_trade_key(client) -> None:
    raw = client.get_key_permissions()
    # "is" on purpose: a missing or odd answer counts as unsafe.
    if raw.get("can_transfer") is not False:
        raise OrderError(
            "unsafe_coinbase_permissions",
            "Coinbase keys that can transfer funds are never accepted.",
            409,
        )
    if raw.get("can_view") is not True or raw.get("can_trade") is not True:
        raise OrderError(
            "trade_permission_missing",
            "The configured Coinbase key does not have Trade permission.",
            409,
        )


# --- input and quotes -------------------------------------------------------


def _positive(value: Any) -> Decimal | None:
    if value is None or isinstance(value, (bool, dict, list)):
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not number.is_finite() or number <= 0 or abs(number.adjusted()) > 30:
        return None
    if len(number.as_tuple().digits) > 60:
        return None
    return number


def _text(value: Decimal) -> str:
    return format(value, "f")


def _amount(value: Decimal) -> str:
    """For people: 10, not 10.00000000."""
    return format(value.normalize(), "f")


def _snap(value: Decimal, increment: Decimal, rounding: str) -> Decimal:
    # At Decimal's default 28 digits a long size could round UP to the next
    # step before the floor is taken. 120 digits keep every step exact.
    with localcontext() as context:
        context.prec = 120
        steps, rest = divmod(value, increment)
        if rest and rounding == ROUND_CEILING:
            steps += 1
        # No padding zeros: "0.0100" could exceed the allowed decimals.
        return (steps * increment).normalize()


@dataclass(frozen=True)
class Ticket:
    symbol: str
    intent: str
    base_size: Decimal
    limit_price: Decimal
    stop_price: Decimal | None
    product_id: str | None = None


def _parse_ticket(data: dict[str, Any]) -> Ticket:
    symbol = str(data.get("symbol") or "").strip().upper()
    intent = str(data.get("intent") or "").strip().lower()
    if not re.fullmatch(r"[A-Z0-9]{1,20}", symbol) or symbol in (
        portfolio.USD_EQUIVALENTS
    ):
        raise OrderError("invalid_request", "A held coin symbol is required.", 400)
    if intent not in INTENTS:
        raise OrderError("invalid_request", "intent must be trim or protect.", 400)
    if str(data.get("side") or "SELL").upper() != "SELL":
        raise OrderError("invalid_request", "Only sell orders are supported.", 400)
    size = _positive(data.get("base_size"))
    limit = _positive(data.get("limit_price"))
    stop = _positive(data.get("stop_price"))
    if size is None or limit is None:
        raise OrderError(
            "invalid_request", "base_size and limit_price must be positive.", 400
        )
    if intent == "protect" and stop is None:
        raise OrderError("invalid_request", "stop_price must be positive.", 400)
    if intent == "trim" and data.get("stop_price") is not None:
        raise OrderError("invalid_request", "A trim order has no stop_price.", 400)
    product_id = str(data.get("product_id") or "").strip().upper() or None
    if product_id is not None and product_id not in _book_ids(symbol):
        raise OrderError(
            "invalid_request", f"product_id must be {symbol}-USD or {symbol}-USDC.", 400
        )
    return Ticket(symbol, intent, size, limit, stop, product_id)


def _stale(message: str) -> OrderError:
    return OrderError("stale_price", message, 409)


def _require_app_price(symbol: str, product_id: str | None = None) -> Decimal | None:
    """The app's own live price, by the rule behind its stop alerts.

    A halted book is refused, whatever the coin's other one does. A coin that has
    no live price because the feed does not carry it, or its USD pair is halted,
    may pass only for a USDC book, where the Coinbase quote below is then the live
    price, and this returns None. ``product_id`` is None until the book is chosen.
    """
    quote = _live_price(symbol, product_id) if _live_price else {}
    state = str(quote.get("state") or "")
    if state == "LIVE":
        return _positive(quote.get("price"))
    if state == "PAIR_HALTED":
        raise OrderError(
            "market_halted", f"{product_id} is not trading right now.", 409
        )
    if state == "UNTRACKED" and (product_id is None or product_id.endswith("-USDC")):
        return None
    raise _stale(f"The live {symbol} price is stale. Wait for a fresh price.")


def _timestamp(value: Any) -> float | None:
    try:
        # Coinbase sends 0 to 9 fraction digits; Python 3.10 reads only 3 or 6.
        text = re.sub(
            r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), str(value)
        ).replace("Z", "+00:00")
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def _changed_within(book: dict[str, Any] | None, seconds: float) -> bool:
    stamp = _timestamp((book or {}).get("time"))
    return (
        stamp is not None and -MAX_CLOCK_SKEW_SECONDS <= time.time() - stamp <= seconds
    )


def _pricebooks(client, product_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Each book's best bid and ask. ``live`` is True when the answer itself is
    known to be a current one."""
    found = {}
    for start in range(0, len(product_ids), 49):
        asked = [*product_ids[start : start + 49], CLOCK_BOOK]
        payload = client.get(
            "/api/v3/brokerage/best_bid_ask",
            params={"product_ids": list(dict.fromkeys(asked))},
        )
        books = {
            book.get("product_id"): book
            for book in payload.get("pricebooks") or []
            if isinstance(book, dict)
        }
        live = _changed_within(books.get(CLOCK_BOOK), MAX_QUOTE_AGE_SECONDS)
        found.update({key: {**book, "live": live} for key, book in books.items()})
    return found


def _venue_quote(client, product_id: str) -> tuple[Decimal, Decimal]:
    return _read_quote(_pricebooks(client, [product_id]), product_id)


def _read_quote(
    books: dict[str, dict[str, Any]], product_id: str
) -> tuple[Decimal, Decimal]:
    book = books.get(product_id) or {}
    try:
        bid = _positive(book["bids"][0]["price"])
        ask = _positive(book["asks"][0]["price"])
    except (KeyError, IndexError, TypeError):
        bid = ask = None
    oldest = MAX_QUIET_QUOTE_AGE_SECONDS if book.get("live") else MAX_QUOTE_AGE_SECONDS
    if bid is None or ask is None or bid > ask or not _changed_within(book, oldest):
        raise _stale(f"Coinbase has no fresh {product_id} quote. Try again shortly.")
    return bid, ask


def _book_ids(symbol: str) -> list[str]:
    return [f"{symbol}-USD", f"{symbol}-USDC"]


def _closed_because(product: dict[str, Any] | None) -> str | None:
    """Why this book cannot take a resting sell now, or None when it can."""
    if not product:
        return "not_listed"
    status = str(product.get("status") or "online").lower()
    if status != "online":
        return status
    if str(product.get("product_type") or "SPOT").upper() != "SPOT":
        return "not_spot"
    for flag in (
        "trading_disabled",
        "is_disabled",
        "cancel_only",
        "view_only",
        "post_only",
        "auction_mode",
    ):
        if product.get(flag):
            return flag
    return "no_price" if _positive(product.get("price")) is None else None


def _market_unavailable(symbol: str, books: dict[str, str]) -> OrderError:
    why = ", ".join(f"{i}: {r.replace('_', ' ')}" for i, r in books.items())
    return OrderError(
        "market_unavailable",
        f"{symbol} cannot take a sell order right now ({why}).",
        409,
        books=books,
    )


def _resolve_product(
    client, ticket: Ticket, sells: list[dict[str, Any]]
) -> tuple[str, dict[str, Any]]:
    ids = [ticket.product_id] if ticket.product_id else _book_ids(ticket.symbol)
    return _pick_book(ticket.symbol, ids, client.list_products(ids), sells)


def _pick_book(
    symbol: str,
    ids: list[str],
    listed: dict[str, dict[str, Any]],
    sells: list[dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    """The book asked for. Otherwise the one this coin's open sells already
    use, then USD, then USDC."""
    used = [sell["product_id"] for sell in sells]
    # Stable, so USD stays first on a tie.
    ids = sorted(ids, key=used.count, reverse=True)
    books: dict[str, str] = {}
    for product_id in ids:
        reason = _closed_because(listed.get(product_id))
        if reason is None:
            return product_id, listed[product_id]
        books[product_id] = reason
    raise _market_unavailable(symbol, books)


def _require_open_book(client, symbol: str, product_id: str) -> None:
    reason = _closed_because(client.list_products([product_id]).get(product_id))
    if reason is not None:
        raise _market_unavailable(symbol, {product_id: reason})


# --- what is free to sell ---------------------------------------------------


def _open_sells(client, symbol: str) -> tuple[list[dict[str, Any]], bool]:
    """This coin's resting spot sells, and whether all of them are known."""
    sells, known = _all_open_sells(client)
    return sells.get(symbol, []), known


def _all_open_sells(client) -> tuple[dict[str, list[dict[str, Any]]], bool]:
    try:
        page = client.list_open_orders()
    except portfolio.PortfolioModeError:
        return {}, False
    sells: dict[str, list[dict[str, Any]]] = {}
    for order in page.items:
        product_id = str(order.get("product_id") or "").upper()
        base, _, quote = product_id.partition("-")
        if (
            not base
            or not quote
            or "-" in quote  # futures ids start with the coin too
            or str(order.get("side") or "").upper() != "SELL"
        ):
            continue
        size = _positive(portfolio._order_value(order, ("base_size",)))
        filled = _positive(order.get("filled_size")) or Decimal("0")
        sells.setdefault(base, []).append(
            {
                "order_id": order.get("order_id"),
                "product_id": product_id,
                "order_type": portfolio._order_type(order),
                "remaining": max(Decimal("0"), (size or Decimal("0")) - filled),
                "stop_price": _positive(
                    portfolio._order_value(order, ("stop_price", "stop_trigger_price"))
                ),
                "limit_price": _positive(
                    portfolio._order_value(order, ("limit_price",))
                ),
                "stops_loss": "STOP_UP"
                not in str(
                    portfolio._order_value(order, ("stop_direction",)) or ""
                ).upper(),
                "triggered": str(order.get("trigger_status") or "").upper()
                == "STOP_TRIGGERED",
            }
        )
    return sells, page.complete


@dataclass(frozen=True)
class Balance:
    free: Decimal
    locked: Decimal
    sells: list[dict[str, Any]]
    orders_known: bool

    @property
    def total(self) -> Decimal:
        return self.free + self.locked

    @property
    def in_orders(self) -> Decimal:
        listed = sum((s["remaining"] for s in self.sells), Decimal("0"))
        return min(self.locked, listed)

    def loss_stops(self, bid: Decimal | None) -> tuple[list[dict], list[dict]]:
        """Resting stops under the price, and stranded ones: reached, but the coins
        are still unsold, so they lock them without protecting them."""
        stops = [s for s in self.sells if s["stop_price"] and s["stops_loss"]]
        stranded = [
            s for s in stops if s["triggered"] or (bid and bid <= s["stop_price"])
        ]
        return [s for s in stops if s not in stranded], stranded

    def as_json(self, bid: Decimal | None = None) -> dict[str, Any]:
        stranded = self.loss_stops(bid)[1]
        return {
            "total": _amount(self.total),
            "free": _amount(self.free),
            "locked": _amount(self.locked),
            "locked_in_orders": _amount(self.in_orders),
            # On hold at Coinbase, but not by an order we can see.
            "locked_other": _amount(self.locked - self.in_orders),
            "orders_known": self.orders_known,
            "open_sells": [
                {
                    "order_id": sell["order_id"],
                    "product_id": sell["product_id"],
                    "order_type": sell["order_type"],
                    "size": _amount(sell["remaining"]),
                    "stop_price": sell["stop_price"] and _text(sell["stop_price"]),
                    "limit_price": sell["limit_price"] and _text(sell["limit_price"]),
                    "stranded": sell in stranded,
                }
                for sell in self.sells
            ],
        }


def _free_and_locked(client, symbol: str) -> tuple[Decimal, Decimal]:
    return _all_free_and_locked(client).get(symbol, (Decimal("0"), Decimal("0")))


def _all_free_and_locked(client) -> dict[str, tuple[Decimal, Decimal]]:
    page = client.list_accounts(require_complete=True)
    if not page.complete:
        raise OrderError(
            "holding_unavailable", "Coinbase balances could not be confirmed.", 503
        )
    found: dict[str, tuple[Decimal, Decimal]] = {}
    for account in page.items:
        if account.get("active") is not False and account.get("ready") is not False:
            symbol = str(account.get("currency") or "").upper()
            balance, hold = account.get("available_balance"), account.get("hold")
            free, locked = found.get(symbol, (Decimal("0"), Decimal("0")))
            found[symbol] = (
                free + (_positive((balance or {}).get("value")) or Decimal("0")),
                locked + (_positive((hold or {}).get("value")) or Decimal("0")),
            )
    return found


def _balance(client, symbol: str) -> Balance:
    free, locked = _free_and_locked(client, symbol)
    sells, known = _open_sells(client, symbol)
    return Balance(free, locked, sells, known)


def locked_sentence(symbol: str, balance: Balance) -> str:
    text = (
        f"{_amount(balance.free)} of your {_amount(balance.total)} {symbol} is free "
        "to sell."
    )
    count = sum(1 for sell in balance.sells if sell["remaining"] > 0)
    if balance.in_orders > 0:
        text += (
            f" {_amount(balance.in_orders)} is locked in {count} open sell "
            f"order{'' if count == 1 else 's'} on Coinbase."
        )
    other = balance.locked - balance.in_orders
    if other > 0:
        text += f" {_amount(other)} is on hold at Coinbase for another reason."
    return text


def _require_free(
    symbol: str, size: Decimal, balance: Balance, bid: Decimal | None = None
) -> None:
    if size <= balance.free:
        return
    details = {
        "available_size": _text(balance.free),
        "balance": balance.as_json(bid),
    }
    if size > balance.total:
        raise OrderError(
            "insufficient_balance",
            f"You hold {_amount(balance.total)} {symbol} on Coinbase, less than this "
            "order would sell.",
            **details,
        )
    raise OrderError("balance_locked", locked_sentence(symbol, balance), **details)


def _is_funds_error(reasons: list[str]) -> bool:
    return any("INSUFFICIENT" in r or "LEDGER_BALANCE" in r for r in reasons)


def _explain_funds(
    client, symbol: str, reasons: list[str], bid: Decimal | None = None
) -> dict[str, Any]:
    """Turn Coinbase's bare "insufficient funds" into what is free and locked.
    Never raises: the refusal itself must still reach the owner."""
    if not _is_funds_error(reasons):
        return {}
    try:
        balance = _balance(client, symbol)
    except (OrderError, portfolio.PortfolioModeError):
        return {}
    found: dict[str, Any] = {"balance": balance.as_json(bid)}
    if balance.locked > 0:
        found.update(code="balance_locked", error=locked_sentence(symbol, balance))
    return found


def _check_prices(
    intent: str,
    limit: Decimal,
    stop: Decimal | None,
    bid: Decimal,
    spot: Decimal | None = None,
) -> None:
    """A trim must rest above the market; a stop must still be below it.

    Coinbase holds a sell stop to the last trade, which on a thin book can sit
    under the bid. ``spot`` is the app's live last price, so both must clear it.
    """
    if intent == "trim":
        if limit <= bid:
            raise OrderError(
                "invalid_limit_price",
                "The limit is at or below the live bid, so it would sell at once.",
                best_bid=_text(bid),
            )
        return
    if stop is None or limit >= stop:
        raise OrderError(
            "invalid_limit_price", "The limit must be below the stop price."
        )
    live = min(bid, spot or bid)
    if stop >= live:
        raise OrderError(
            "invalid_stop_price",
            f"Stop already breached: the live price is ${_text(live)}, at or below "
            f"this stop at ${_text(stop)}. A sell stop has to start under the price.",
            best_bid=_text(bid),
        )


def _price_tick(product: dict[str, Any]) -> Decimal | None:
    # Coinbase publishes price_increment where price ticks are coarser than
    # quote_increment; otherwise quote_increment is the price tick.
    return _positive(product.get("price_increment")) or _positive(
        product.get("quote_increment")
    )


def _snap_ticket(
    ticket: Ticket,
    product: dict[str, Any],
    bid: Decimal,
    spot: Decimal | None = None,
) -> Ticket:
    """Size rounds down. A trim's limit rounds up, never cheaper than asked.

    A stop rounds up, so it fires no later than asked, and its limit rounds
    down to at least MIN_STOP_LIMIT_TICKS under it. Rounding both the same way
    could make them equal on a coin whose price is only a few ticks.
    """
    size_step, tick = _positive(product.get("base_increment")), _price_tick(product)
    if size_step is None or tick is None:
        raise OrderError(
            "market_unavailable", "Coinbase did not return order increments.", 503
        )
    size = _snap(ticket.base_size, size_step, ROUND_FLOOR)
    if ticket.stop_price is None:
        limit, stop = _snap(ticket.limit_price, tick, ROUND_CEILING), None
    else:
        # Judged before rounding, so widening the gap never hides a mistake.
        _check_prices(ticket.intent, ticket.limit_price, ticket.stop_price, bid, spot)
        stop = _snap(ticket.stop_price, tick, ROUND_CEILING)
        # One tick covers the room left, so round down instead.
        if stop >= min(bid, spot or bid):
            stop = _snap(ticket.stop_price, tick, ROUND_FLOOR)
        limit = min(
            _snap(ticket.limit_price, tick, ROUND_FLOOR),
            stop - MIN_STOP_LIMIT_TICKS * tick,
        )
        if limit <= 0:
            raise OrderError(
                "invalid_stop_price",
                f"Coinbase's price step for this coin ({_text(tick)}) leaves no room "
                "for a limit under this stop.",
                price_increment=_text(tick),
            )
    minimum = _positive(product.get("base_min_size")) or Decimal("0")
    maximum = _positive(product.get("base_max_size"))
    quote_minimum = _positive(product.get("quote_min_size")) or Decimal("0")
    quote_maximum = _positive(product.get("quote_max_size"))
    if size <= 0 or size < minimum or size * limit < quote_minimum:
        raise OrderError(
            "size_too_small",
            f"This is below Coinbase's minimum order ({_amount(max(minimum, size_step))}"
            f" {ticket.symbol} and ${_amount(quote_minimum)}).",
            min_base_size=_text(max(minimum, size_step)),
            min_order_value=_text(quote_minimum),
        )
    if (maximum is not None and size > maximum) or (
        quote_maximum is not None and size * limit > quote_maximum
    ):
        raise OrderError("size_too_large", "This is above Coinbase's maximum order.")
    return Ticket(ticket.symbol, ticket.intent, size, limit, stop, ticket.product_id)


def _order_body(ticket: Ticket, product_id: str) -> dict[str, Any]:
    terms: dict[str, Any] = {
        "base_size": _text(ticket.base_size),
        "limit_price": _text(ticket.limit_price),
    }
    if ticket.stop_price is None:
        terms["post_only"] = False
    else:
        terms["stop_price"] = _text(ticket.stop_price)
        terms["stop_direction"] = "STOP_DIRECTION_STOP_DOWN"
    return {
        "product_id": product_id,
        "side": "SELL",
        "order_configuration": {INTENTS[ticket.intent]: terms},
    }


# --- previews waiting for sign-off ------------------------------------------


@dataclass
class PreviewRecord:
    user_id: Any
    ticket: Ticket
    product_id: str
    body: dict[str, Any]
    client_order_id: str
    expires_at: float
    # ready -> sending -> done, or back to ready when nothing was sent. Sending
    # makes every other ready preview for the coin "superseded".
    # "unknown" may be resent inside the TTL with the same client_order_id:
    # Coinbase then returns the first order instead of making a second one.
    state: str = "ready"
    result: tuple[dict[str, Any], int] | None = None
    sent_at: float | None = None  # monotonic, last send
    first_sent_wall: float | None = None  # wall clock, for Coinbase's date filter


_PREVIEWS: dict[str, PreviewRecord] = {}
# How many orders were sent per coin. A preview is void if this moved while it
# was loading: its balance may be from before that order.
_SENDS: dict[str, int] = {}
_PREVIEWS_LOCK = threading.Lock()


def _client_order_id(preview_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"moonwalking-order:{preview_id}"))


def _rivals(record: PreviewRecord) -> list[PreviewRecord]:
    """Other previews of the same coin. Call with _PREVIEWS_LOCK held."""
    return [
        other
        for other in _PREVIEWS.values()
        if other is not record and other.ticket.symbol == record.ticket.symbol
    ]


def _remember(record: PreviewRecord, preview_id: str, sends: int) -> None:
    cutoff = time.monotonic() - RESULT_RETENTION_SECONDS
    with _PREVIEWS_LOCK:
        # An unconfirmed order is kept until Coinbase settles it.
        for key in [
            k
            for k, r in _PREVIEWS.items()
            if r.expires_at < cutoff and r.state not in ("sending", "unknown")
        ]:
            del _PREVIEWS[key]
        if _SENDS.get(record.ticket.symbol, 0) != sends:
            raise _superseded(record.ticket.symbol)
        _PREVIEWS[preview_id] = record


def _superseded(symbol: str) -> OrderError:
    return OrderError(
        "preview_superseded",
        f"Another {symbol} order was sent after this preview. Preview it again.",
        409,
    )


def _expired() -> OrderError:
    return OrderError(
        "preview_expired", "This preview has expired. Preview the order again.", 410
    )


def _claim(
    preview_id: str, client_order_id: str, user_id: Any
) -> tuple[PreviewRecord, str]:
    """Take the preview for sending. Returns it with the state it was in."""
    with _PREVIEWS_LOCK:
        record = _PREVIEWS.get(preview_id)
        if record is None or record.user_id != user_id:
            raise OrderError("preview_not_found", "Preview the order again.", 404)
        if not secrets.compare_digest(
            client_order_id.encode(), record.client_order_id.encode()
        ):
            raise OrderError(
                "client_order_id_mismatch",
                "client_order_id does not belong to this preview.",
                400,
            )
        previous = record.state
        if previous == "done":
            return record, previous
        if previous == "superseded":
            raise _superseded(record.ticket.symbol)
        rivals = {other.state for other in _rivals(record)}
        if "sending" in rivals or previous == "sending":
            raise OrderError("submit_in_progress", "Already being submitted.", 409)
        if previous == "ready":
            if time.monotonic() >= record.expires_at:
                raise _expired()
            if "unknown" in rivals:
                raise _unresolved(record.ticket.symbol)
        record.state = "sending"
        return record, previous


def _settle(record: PreviewRecord, state: str, result=None) -> None:
    with _PREVIEWS_LOCK:
        record.state = state
        record.result = result


def _unknown_outcome(record: PreviewRecord) -> OrderError:
    return OrderError(
        UNKNOWN_OUTCOME,
        "Coinbase did not confirm this order. Check your open orders on "
        "Coinbase before placing another.",
        502,
        symbol=record.ticket.symbol,
        product_id=record.product_id,
        client_order_id=record.client_order_id,
    )


def _unresolved(symbol: str) -> OrderError:
    return OrderError(
        "order_unresolved",
        f"An earlier {symbol} order was sent but Coinbase has not confirmed it. "
        "Wait a minute and try again, or check your open orders on Coinbase.",
        409,
    )


def _reconcile(client, record: PreviewRecord) -> tuple[dict[str, Any], int] | None:
    """Settle an unconfirmed order from Coinbase's own order list.

    None means still unknown. Never raises: the caller is already handling a
    lost answer, and a failed lookup must not turn that into anything else.
    """
    try:
        order, complete = client.find_sell(
            record.client_order_id, record.first_sent_wall or time.time()
        )
    except Exception as exc:
        log.warning("[Orders] lookup failed (%s) %s", exc, record.client_order_id)
        return None
    if order is not None and order.get("order_id"):
        status = str(order.get("status") or "").upper()
        log.info(
            "[Orders] found order_id=%s status=%s client_order_id=%s",
            order["order_id"],
            status,
            record.client_order_id,
        )
        if status == "FAILED":
            reason = str(order.get("reject_reason") or "UNKNOWN_FAILURE_REASON")
            answer = {
                "status": "rejected",
                "code": "venue_rejected",
                "error": str(
                    order.get("reject_message") or "Coinbase rejected this order."
                ),
                "errors": [reason],
            }
            result = (answer, 422)
        else:
            answer = _placed(record, order["order_id"])
            result = ({**answer, "reconciled": True, "venue_status": status}, 200)
    elif (
        order is None
        and complete
        and record.sent_at is not None
        and time.monotonic() - record.sent_at >= RECONCILE_GRACE_SECONDS
    ):
        log.warning("[Orders] never arrived client_order_id=%s", record.client_order_id)
        result = (
            {
                "status": "rejected",
                "code": "order_not_placed",
                "error": "Coinbase has no record of this order, so nothing was "
                "placed. Preview it again.",
            },
            409,
        )
    else:
        return None
    _settle(record, "done", result)
    return result


def _require_settled(client, symbol: str) -> None:
    """No new preview while an earlier order for this coin may exist.

    Without this, "refresh the preview" after a lost answer would get a new
    client_order_id and could sell the same coins twice.
    """
    with _PREVIEWS_LOCK:
        same = [r for r in _PREVIEWS.values() if r.ticket.symbol == symbol]
        if any(r.state == "sending" for r in same):
            raise OrderError("submit_in_progress", "Already being submitted.", 409)
        pending = [r for r in same if r.state == "unknown"]
        for record in pending:
            record.state = "sending"  # ours alone while it is looked up
    try:
        answers = [_reconcile(client, record) for record in pending]
    finally:
        with _PREVIEWS_LOCK:
            for record in pending:
                if record.state == "sending":
                    record.state = "unknown"
    placed = [a for a, status in filter(None, answers) if status == 200]
    if placed:
        _bust_caches(pending[0].user_id)
        raise OrderError(
            "earlier_order_placed",
            f"Your earlier {symbol} order did reach Coinbase. Preview again only if "
            "you want another one.",
            409,
            order=placed[0],
        )
    if None in answers:
        raise _unresolved(symbol)


def _bust_caches(user_id: Any) -> None:
    """The next intel read must load open orders again. Never raises: the
    order is already placed, and that answer must reach the owner."""
    try:
        portfolio.get_portfolio_service().invalidate()
        if _forget_intel is not None:
            _forget_intel(user_id)
    except Exception:
        log.exception("[Orders] portfolio cache could not be cleared")


# --- preview and submit -----------------------------------------------------
# These return (payload, status), so a route and a sweep share every check.


def answer_for(step: Callable[[], tuple[dict[str, Any], int]]):
    """What ``step`` returns, or the answer that explains why it was refused."""
    try:
        return step()
    except OrderError as error:
        payload = {
            # A lost answer is not a "no": the order may be resting.
            "status": "unknown" if error.code == UNKNOWN_OUTCOME else "rejected",
            "code": error.code,
            "error": str(error),
            **error.details,
        }
        return payload, error.status
    except portfolio.PortfolioModeError as error:
        payload = {"status": "unavailable", "code": error.code, "error": str(error)}
        return payload, error.http_status


def preview(user: dict[str, Any], ticket: Ticket) -> tuple[dict[str, Any], int]:
    return answer_for(lambda: _preview(user, ticket))


def submit(
    user: dict[str, Any], preview_id: str, client_order_id: str
) -> tuple[dict[str, Any], int]:
    return answer_for(lambda: _submit(user, preview_id, client_order_id))


def look_up(
    user: dict[str, Any], preview_id: str, client_order_id: str
) -> tuple[dict[str, Any], int]:
    """What became of an order whose answer was lost. Never sends anything."""
    return answer_for(
        lambda: _submit(user, preview_id, client_order_id, may_send=False)
    )


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    return [str(item) for item in value or []]


def _preview(user: dict[str, Any], ticket: Ticket) -> tuple[dict[str, Any], int]:
    require_order_access(user)
    sends = _SENDS.get(ticket.symbol, 0)
    _require_app_price(ticket.symbol)

    client = _order_client()
    require_trade_key(client)
    _require_settled(client, ticket.symbol)
    balance = _balance(client, ticket.symbol)
    product_id, product = _resolve_product(client, ticket, balance.sells)
    spot = _require_app_price(ticket.symbol, product_id)
    bid, ask = _venue_quote(client, product_id)
    asked_limit = ticket.limit_price
    ticket = _snap_ticket(ticket, product, bid, spot)
    _require_free(ticket.symbol, ticket.base_size, balance, bid)
    _check_prices(ticket.intent, ticket.limit_price, ticket.stop_price, bid, spot)

    body = _order_body(ticket, product_id)
    try:
        venue = client.send(PREVIEW_PATH, body)
    except OrderOutcomeUnknown as exc:
        raise OrderError(
            "coinbase_unavailable", "Coinbase could not preview this order.", 503
        ) from exc
    errors = _strings(venue.get("errs"))
    if errors:
        details = {
            "code": "venue_rejected",
            "error": "Coinbase would not accept this order.",
            **_explain_funds(client, ticket.symbol, errors, bid),
        }
        raise OrderError(
            details.pop("code"), details.pop("error"), errors=errors, **details
        )
    try:
        fee = Decimal(str(venue.get("commission_total")))
    except InvalidOperation:
        fee = Decimal("NaN")
    if not fee.is_finite() or fee < 0:
        raise OrderError(
            "coinbase_unavailable", "Coinbase did not return a fee estimate.", 502
        )

    gross = ticket.base_size * ticket.limit_price
    spread_pct = (ask - bid) / ((ask + bid) / 2) * 100
    warnings = _strings(venue.get("warning"))
    if spread_pct > WIDE_SPREAD_PCT:
        warnings.append("WIDE_SPREAD")
    tick = _price_tick(product)
    adjustments, buffer = [], None
    if ticket.stop_price is not None:
        gap = ticket.stop_price - ticket.limit_price
        buffer = {
            "per_coin": _text(gap),
            "pct": float(round(gap / ticket.stop_price * 100, 4)),
            "ticks": int(gap / tick),
            # The most a fast fall can cost between the trigger and the limit.
            "value": _amount(gap * ticket.base_size),
        }
        if asked_limit - ticket.limit_price >= tick:
            adjustments.append("LIMIT_LOWERED_TO_KEEP_GAP")
        if gap / ticket.stop_price * 100 > WIDE_LIMIT_BUFFER_PCT:
            warnings.append("WIDE_LIMIT_BUFFER")

    preview_id = secrets.token_urlsafe(24)
    record = PreviewRecord(
        user_id=user["id"],
        ticket=ticket,
        product_id=product_id,
        body=body,
        client_order_id=_client_order_id(preview_id),
        expires_at=time.monotonic() + PREVIEW_TTL_SECONDS,
    )
    _remember(record, preview_id, sends)
    payload = {
        "status": "previewed",
        "preview_id": preview_id,
        "client_order_id": record.client_order_id,
        "expires_in_seconds": int(PREVIEW_TTL_SECONDS),
        "intent": ticket.intent,
        "symbol": ticket.symbol,
        "product_id": product_id,
        "side": "SELL",
        "order_type": INTENTS[ticket.intent],
        "base_size": _text(ticket.base_size),
        "limit_price": _text(ticket.limit_price),
        "stop_price": _text(ticket.stop_price) if ticket.stop_price else None,
        "best_bid": _text(bid),
        "best_ask": _text(ask),
        "spread_pct": float(round(spread_pct, 4)),
        "slippage": venue.get("slippage"),
        "limit_buffer": buffer,
        "price_increment": _text(tick),
        "base_increment": _text(_positive(product.get("base_increment"))),
        "balance": balance.as_json(bid),
        "gross_proceeds": _text(gross),
        "estimated_fee": _text(fee),
        "commission_rate_pct": float(round(fee / gross * 100, 4)),
        # If the whole order fills at its limit price.
        "net_proceeds": _text(gross - fee),
        "venue_order_total": venue.get("order_total"),
        "warnings": warnings,
        "adjustments": adjustments,
    }
    return payload, 200


def _submit(
    user: dict[str, Any],
    preview_id: str,
    client_order_id: str,
    *,
    may_send: bool = True,
) -> tuple[dict[str, Any], int]:
    require_order_access(user)
    record, previous = _claim(preview_id, client_order_id, user["id"])
    if previous == "done":
        payload, status = record.result
        return {**payload, "replayed": True}, status

    sent = False
    try:
        ticket = record.ticket
        client = _order_client()
        if previous == "unknown":
            found = _reconcile(client, record)
            if found is not None:
                if found[1] == 200:
                    _bust_caches(user["id"])
                return found
            if not may_send or time.monotonic() >= record.expires_at:
                raise _unknown_outcome(record)
        elif not may_send:
            raise OrderError("order_not_placed", "This order was never sent.", 409)
        spot = _require_app_price(ticket.symbol, record.product_id)
        require_trade_key(client)
        _require_open_book(client, ticket.symbol, record.product_id)
        bid, _ask = _venue_quote(client, record.product_id)
        _check_prices(ticket.intent, ticket.limit_price, ticket.stop_price, bid, spot)
        if previous == "ready":
            # A resend skips this: the first attempt may be what locks the coin.
            free, locked = _free_and_locked(client, ticket.symbol)
            if ticket.base_size > free:
                sells, known = _open_sells(client, ticket.symbol)
                _require_free(
                    ticket.symbol,
                    ticket.base_size,
                    Balance(free, locked, sells, known),
                    bid,
                )
        if time.monotonic() >= record.expires_at:
            raise _expired()
        sent = True
        return _send_order(client, record, user["id"], resend=previous == "unknown")
    except (OrderError, portfolio.PortfolioModeError) as error:
        if previous == "unknown" and not sent:
            # The check only stopped a resend. The first attempt may be resting
            # or filled, so this must not read as "rejected".
            raise _unknown_outcome(record) from error
        raise
    except Exception as error:
        if not sent and previous == "ready":
            raise
        log.exception("[Orders] failed after sending %s", record.client_order_id)
        raise _unknown_outcome(record) from error
    finally:
        # A failed check sent nothing, so the owner may try again in the TTL.
        # Anything unexpected after sending must stay "unknown", never "ready".
        with _PREVIEWS_LOCK:
            if record.state == "sending":
                record.state = "unknown" if sent else previous


def _placed(record: PreviewRecord, order_id: Any) -> dict[str, Any]:
    ticket = record.ticket
    return {
        "status": "submitted",
        "order_id": order_id,
        "client_order_id": record.client_order_id,
        "symbol": ticket.symbol,
        "product_id": record.product_id,
        "intent": ticket.intent,
        "side": "SELL",
        "base_size": _text(ticket.base_size),
        "limit_price": _text(ticket.limit_price),
        "stop_price": _text(ticket.stop_price) if ticket.stop_price else None,
    }


def _send_order(
    client, record: PreviewRecord, user_id: Any, *, resend: bool
) -> tuple[dict[str, Any], int]:
    ticket = record.ticket
    trail = (
        f"{record.product_id} {ticket.intent} size={_text(ticket.base_size)} "
        f"limit={_text(ticket.limit_price)} "
        f"stop={_text(ticket.stop_price) if ticket.stop_price else None} "
        f"client_order_id={record.client_order_id}"
    )
    with _PREVIEWS_LOCK:
        _SENDS[ticket.symbol] = _SENDS.get(ticket.symbol, 0) + 1
        record.sent_at = time.monotonic()
        record.first_sent_wall = record.first_sent_wall or time.time()
        # Their balance and prices were read before this order.
        for other in _rivals(record):
            if other.state == "ready":
                other.state = "superseded"
    log.info("[Orders] sending %s", trail)
    try:
        venue = client.send(
            SUBMIT_PATH, {**record.body, "client_order_id": record.client_order_id}
        )
        order = venue.get("success_response")
        order_id = order.get("order_id") if isinstance(order, dict) else None
        failure = venue.get("error_response")
        failure = failure if isinstance(failure, dict) else {}
        reason = str(
            failure.get("new_order_failure_reason")
            or failure.get("error")
            or "UNKNOWN_FAILURE_REASON"
        )
        if venue.get("success") is not False and not order_id:
            raise OrderOutcomeUnknown("no order id")
        if venue.get("success") is False and resend:
            # Says nothing about the first attempt, which may have been placed.
            raise OrderOutcomeUnknown(f"resend rejected: {reason}")
        if DUPLICATE_ORDER_ID in (reason, failure.get("error")):
            # Coinbase already has this very order, so it was not rejected.
            raise OrderOutcomeUnknown(reason)
    except OrderOutcomeUnknown as exc:
        log.warning("[Orders] outcome unknown (%s) %s", exc, trail)
        return _after_lost_answer(client, record, user_id, exc)
    except OrderError as error:
        log.warning("[Orders] refused (%s) %s", error, trail)
        if resend:
            return _after_lost_answer(client, record, user_id, error)
        payload = {
            "status": "rejected",
            "code": error.code,
            "error": str(error),
            **error.details,
        }
        _settle(record, "done", (payload, error.status))
        raise

    if venue.get("success") is False:
        log.warning("[Orders] rejected (%s) %s", reason, trail)
        payload = {
            "status": "rejected",
            "code": "venue_rejected",
            "error": str(failure.get("message") or "Coinbase rejected this order."),
            "errors": [reason],
            **_explain_funds(client, ticket.symbol, [reason]),
        }
        _settle(record, "done", (payload, 422))
        return payload, 422

    log.info("[Orders] accepted order_id=%s %s", order_id, trail)
    payload = _placed(record, order_id)
    _settle(record, "done", (payload, 200))
    _bust_caches(user_id)
    return payload, 200


def _after_lost_answer(
    client, record: PreviewRecord, user_id: Any, cause: Exception
) -> tuple[dict[str, Any], int]:
    """The order may or may not exist. Look for it before saying "unknown"."""
    for wait in RECONCILE_WAITS:
        time.sleep(wait)
        found = _reconcile(client, record)
        if found is not None:
            _bust_caches(user_id)
            return found
    _settle(record, "unknown")
    _bust_caches(user_id)
    raise _unknown_outcome(record) from cause


# --- every holding at once --------------------------------------------------


@dataclass(frozen=True)
class Position:
    """One held coin as Coinbase has it now, and whether it can take a sell."""

    symbol: str
    balance: Balance
    product_id: str | None = None
    product: dict[str, Any] | None = None
    # Coinbase's best bid, and the app's live price (None when it carries none).
    bid: Decimal | None = None
    spot: Decimal | None = None
    problem: OrderError | None = None

    @property
    def price(self) -> Decimal | None:
        """What a stop has to start under."""
        if self.bid is not None:
            return min(self.bid, self.spot or self.bid)
        return _positive((self.product or {}).get("price"))

    @property
    def price_tick(self) -> Decimal | None:
        return _price_tick(self.product or {})

    @property
    def value(self) -> Decimal:
        return self.balance.total * (self.price or 0)

    @property
    def minimum_usd(self) -> Decimal:
        """The smallest order its book takes."""
        return _positive((self.product or {}).get("quote_min_size")) or Decimal("0")

    @property
    def volume_24h_usd(self) -> float | None:
        return portfolio._quote_volume_24h(self.product or {}, self.price or 0)


def survey(client) -> list[Position]:
    """Every coin in the account. Reads only, each list once."""
    held = {
        symbol: amounts
        for symbol, amounts in _all_free_and_locked(client).items()
        if symbol and symbol not in portfolio.USD_EQUIVALENTS and sum(amounts) > 0
    }
    if not held:
        return []
    sells, known = _all_open_sells(client)
    listed = client.list_products([i for symbol in held for i in _book_ids(symbol)])
    found = []
    for symbol, (free, locked) in held.items():
        balance = Balance(free, locked, sells.get(symbol, []), known)
        try:
            product_id, product = _pick_book(
                symbol, _book_ids(symbol), listed, balance.sells
            )
        except OrderError as error:
            # Still worth a price, so the owner sees what the closed coin is worth.
            product = next(filter(None, map(listed.get, _book_ids(symbol))), None)
            found.append(Position(symbol, balance, None, product, problem=error))
            continue
        found.append(Position(symbol, balance, product_id, product))
    books = _pricebooks(client, [p.product_id for p in found if p.product_id])
    return [_priced(position, books) for position in found]


def _priced(position: Position, books: dict[str, dict[str, Any]]) -> Position:
    if position.problem is not None:
        return position
    try:
        spot = _require_app_price(position.symbol, position.product_id)
        bid, _ask = _read_quote(books, position.product_id)
    except OrderError as error:
        return replace(position, problem=error)
    return replace(position, bid=bid, spot=spot)


def shape_stop(position: Position, stop: Decimal, limit: Decimal) -> Ticket:
    """A stop-limit for all that is free, exactly as :func:`preview` would shape
    it. Raises the OrderError that would refuse it."""
    if position.problem is not None:
        raise position.problem
    size = position.balance.free
    ticket = Ticket(position.symbol, "protect", size, limit, stop, position.product_id)
    return _snap_ticket(ticket, position.product, position.bid, position.spot)


# --- routes -----------------------------------------------------------------


def private_json(payload: dict[str, Any], status: int = 200):
    response = jsonify(payload)
    response.status_code = status
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"
    return response


def json_body() -> dict[str, Any]:
    # Requiring JSON also keeps plain cross-site form posts out.
    data = request.get_json(silent=True) if request.is_json else None
    if not isinstance(data, dict):
        raise OrderError("invalid_request", "A JSON object is required.", 400)
    return data


def _owner_request() -> tuple[dict[str, Any], dict[str, Any]]:
    """The owner and the request body. A stranger is refused before it is read."""
    user = signed_in_user()
    require_order_access(user)
    return user, json_body()


def _preview_request() -> tuple[dict[str, Any], int]:
    user, data = _owner_request()
    return _preview(user, _parse_ticket(data))


def _submit_request() -> tuple[dict[str, Any], int]:
    user, data = _owner_request()
    preview_id = str(data.get("preview_id") or "")
    client_order_id = str(data.get("client_order_id") or "")
    if not preview_id or not client_order_id:
        raise OrderError(
            "invalid_request", "preview_id and client_order_id are required.", 400
        )
    return _submit(user, preview_id, client_order_id)


@orders_bp.route("/api/portfolio/orders/preview", methods=["POST"])
def preview_order():
    return private_json(*answer_for(_preview_request))


@orders_bp.route("/api/portfolio/orders/submit", methods=["POST"])
def submit_order():
    return private_json(*answer_for(_submit_request))
