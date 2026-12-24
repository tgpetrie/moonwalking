"""Owner-gated Coinbase sell orders: venue preview, then explicit submit.

This is the only module that may send an order to Coinbase, and
``CoinbaseOrderClient`` may POST to exactly the two paths in ORDER_PATHS.
``test_paper_safety_gate.py`` enforces both.

Every request must pass all of these, on preview and again on submit:

* a signed-in session whose email is ACCOUNT_OWNER_EMAIL;
* ENABLE_LIVE_COINBASE_ORDERS=true in the backend environment;
* a key that can view and trade but can never transfer;
* a live app price and a live Coinbase quote, neither older than 60 s;
* order prices that still make sense against that quote.

Only sells of coins the owner holds are supported: ``trim`` (a resting limit
above the market) and ``protect`` (a stop-limit below it).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation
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
MAX_CLOCK_SKEW_SECONDS = 5.0
WIDE_SPREAD_PCT = Decimal("1")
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
        headers = {
            "Authorization": f"Bearer {self._jwt('POST', path)}",
            "Accept": "application/json",
        }
        try:
            response = self.http.post(
                f"{portfolio.COINBASE_BASE_URL}{path}",
                json=body,
                headers=headers,
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise OrderOutcomeUnknown("Coinbase did not respond in time.") from exc
        if 400 <= response.status_code < 500 and response.status_code != 408:
            raise OrderError(
                "coinbase_rejected",
                f"Coinbase refused the request (HTTP {response.status_code}).",
                502,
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


def _order_client() -> CoinbaseOrderClient:
    return CoinbaseOrderClient.from_environment()


# --- hooks the app provides -------------------------------------------------
# app.py owns the live price feed and the intel cache. Until it calls
# configure(), there is no live price and every order is refused.

_live_price: Callable[[str], dict[str, Any]] | None = None
_forget_intel: Callable[[Any], None] | None = None


def configure(*, live_price, forget_intel) -> None:
    global _live_price, _forget_intel
    _live_price = live_price
    _forget_intel = forget_intel


# --- gates ------------------------------------------------------------------


def _email(value: Any) -> str:
    return str(value or "").strip().lower()


def _require_order_access() -> dict[str, Any]:
    user = get_authenticated_user()
    if not user:
        raise OrderError("unauthorized", "Authentication required.", 401)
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
    if not portfolio.live_orders_enabled():
        raise OrderError(
            "live_orders_disabled", "Live orders are turned off on this server.", 403
        )
    return user


def _require_trade_key(client) -> None:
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
    return number


def _text(value: Decimal) -> str:
    return format(value, "f")


def _snap(value: Decimal, increment: Decimal, rounding: str) -> Decimal:
    return (value / increment).to_integral_value(rounding=rounding) * increment


@dataclass(frozen=True)
class Ticket:
    symbol: str
    intent: str
    base_size: Decimal
    limit_price: Decimal
    stop_price: Decimal | None


def _json_body() -> dict[str, Any]:
    # Requiring JSON also keeps plain cross-site form posts out.
    data = request.get_json(silent=True) if request.is_json else None
    if not isinstance(data, dict):
        raise OrderError("invalid_request", "A JSON object is required.", 400)
    return data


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
    return Ticket(symbol, intent, size, limit, stop)


def _stale(message: str) -> OrderError:
    return OrderError("stale_price", message, 409)


def _require_app_price(symbol: str, product_id: str | None = None) -> None:
    """The app's own live-price rule, the one behind its stop alerts.

    The feed follows USD pairs only. A coin it does not carry, or whose USD pair
    is halted, may pass only for a USDC book, where the Coinbase quote below is
    then the live price. ``product_id`` is None until the book is chosen.
    """
    state = str((_live_price(symbol) if _live_price else {}).get("state") or "")
    if state == "LIVE" or (
        state in ("UNTRACKED", "PAIR_HALTED")
        and (product_id is None or product_id.endswith("-USDC"))
    ):
        return
    if state == "PAIR_HALTED":
        raise OrderError("market_halted", f"{symbol} is not trading right now.", 409)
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


def _venue_quote(client, product_id: str) -> tuple[Decimal, Decimal]:
    payload = client.get(
        "/api/v3/brokerage/best_bid_ask", params={"product_ids": [product_id]}
    )
    book = next(
        (
            b
            for b in payload.get("pricebooks") or []
            if isinstance(b, dict) and b.get("product_id") == product_id
        ),
        {},
    )
    try:
        bid = _positive(book["bids"][0]["price"])
        ask = _positive(book["asks"][0]["price"])
    except (KeyError, IndexError, TypeError):
        bid = ask = None
    stamp = _timestamp(book.get("time"))
    age = None if stamp is None else time.time() - stamp
    if (
        bid is None
        or ask is None
        or bid > ask
        or age is None
        or not -MAX_CLOCK_SKEW_SECONDS <= age <= MAX_QUOTE_AGE_SECONDS
    ):
        raise _stale(f"Coinbase has no fresh {product_id} quote. Try again shortly.")
    return bid, ask


def _tradable(product: dict[str, Any]) -> bool:
    return (
        _positive(product.get("price")) is not None
        and str(product.get("status") or "online").lower() == "online"
        and str(product.get("product_type") or "SPOT").upper() == "SPOT"
        and not any(
            product.get(flag)
            for flag in (
                "trading_disabled",
                "is_disabled",
                "cancel_only",
                "view_only",
                "post_only",
                "auction_mode",
            )
        )
    )


def _resolve_product(client, symbol: str) -> tuple[str, dict[str, Any]]:
    """The holding's own quote book: USD first, else USDC, as Portfolio shows."""
    ids = [f"{symbol}-USD", f"{symbol}-USDC"]
    listed = client.list_products(ids)
    for product_id in ids:
        if _tradable(listed.get(product_id) or {}):
            return product_id, listed[product_id]
    raise OrderError(
        "market_unavailable", f"{symbol} has no open USD or USDC market.", 409
    )


def _available(client, symbol: str) -> Decimal:
    page = client.list_accounts(require_complete=True)
    if not page.complete:
        raise OrderError(
            "holding_unavailable", "Coinbase balances could not be confirmed.", 503
        )
    return sum(
        (
            _positive((account.get("available_balance") or {}).get("value"))
            or Decimal("0")
            for account in page.items
            if str(account.get("currency") or "").upper() == symbol
            and account.get("active") is not False
            and account.get("ready") is not False
        ),
        Decimal("0"),
    )


def _check_prices(
    intent: str, limit: Decimal, stop: Decimal | None, bid: Decimal
) -> None:
    """A trim must rest above the market; a stop must still be below it."""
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
    if stop >= bid:
        raise OrderError(
            "invalid_stop_price",
            "The live price is already at or below this stop.",
            best_bid=_text(bid),
        )


def _snap_ticket(ticket: Ticket, product: dict[str, Any]) -> Ticket:
    """Size rounds down; prices round up, so never a cheaper sell than asked."""
    size_step = _positive(product.get("base_increment"))
    # Coinbase publishes price_increment where price ticks are coarser than
    # quote_increment; otherwise quote_increment is the price tick.
    price_step = _positive(product.get("price_increment")) or _positive(
        product.get("quote_increment")
    )
    if size_step is None or price_step is None:
        raise OrderError(
            "market_unavailable", "Coinbase did not return order increments.", 503
        )
    size = _snap(ticket.base_size, size_step, ROUND_FLOOR)
    limit = _snap(ticket.limit_price, price_step, ROUND_CEILING)
    stop = (
        _snap(ticket.stop_price, price_step, ROUND_CEILING)
        if ticket.stop_price is not None
        else None
    )
    minimum = _positive(product.get("base_min_size")) or Decimal("0")
    maximum = _positive(product.get("base_max_size"))
    quote_minimum = _positive(product.get("quote_min_size")) or Decimal("0")
    if size <= 0 or size < minimum or size * limit < quote_minimum:
        raise OrderError("size_too_small", "This is below Coinbase's minimum order.")
    if maximum is not None and size > maximum:
        raise OrderError("size_too_large", "This is above Coinbase's maximum order.")
    return Ticket(ticket.symbol, ticket.intent, size, limit, stop)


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
    # ready -> sending -> done, or back to ready when nothing was sent.
    # "unknown" may be resent inside the TTL with the same client_order_id:
    # Coinbase then returns the first order instead of making a second one.
    state: str = "ready"
    result: tuple[dict[str, Any], int] | None = None


_PREVIEWS: dict[str, PreviewRecord] = {}
_PREVIEWS_LOCK = threading.Lock()


def _client_order_id(preview_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"moonwalking-order:{preview_id}"))


def _remember(record: PreviewRecord, preview_id: str) -> None:
    cutoff = time.monotonic() - RESULT_RETENTION_SECONDS
    with _PREVIEWS_LOCK:
        for key in [k for k, r in _PREVIEWS.items() if r.expires_at < cutoff]:
            del _PREVIEWS[key]
        _PREVIEWS[preview_id] = record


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
        if previous == "sending":
            raise OrderError("submit_in_progress", "Already being submitted.", 409)
        if time.monotonic() >= record.expires_at:
            if previous == "unknown":
                raise _unknown_outcome()
            raise _expired()
        record.state = "sending"
        return record, previous


def _settle(record: PreviewRecord, state: str, result=None) -> None:
    with _PREVIEWS_LOCK:
        record.state = state
        record.result = result


def _unknown_outcome() -> OrderError:
    return OrderError(
        "order_outcome_unknown",
        "Coinbase did not confirm this order. Check your open orders on "
        "Coinbase before placing another.",
        502,
    )


def _bust_caches(user_id: Any) -> None:
    """The next intel read must load open orders again. Never raises: the
    order is already placed, and that answer must reach the owner."""
    try:
        portfolio.get_portfolio_service().invalidate()
        if _forget_intel is not None:
            _forget_intel(user_id)
    except Exception:
        log.exception("[Orders] portfolio cache could not be cleared")


# --- routes -----------------------------------------------------------------


def _answer(payload: dict[str, Any], status: int = 200):
    response = jsonify(payload)
    response.status_code = status
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"
    return response


def _guarded(handler):
    try:
        return handler()
    except OrderError as error:
        return _answer(
            {
                "status": "rejected",
                "code": error.code,
                "error": str(error),
                **error.details,
            },
            error.status,
        )
    except portfolio.PortfolioModeError as error:
        return _answer(
            {"status": "unavailable", "code": error.code, "error": str(error)},
            error.http_status,
        )


def _preview():
    user = _require_order_access()
    ticket = _parse_ticket(_json_body())
    _require_app_price(ticket.symbol)

    client = _order_client()
    _require_trade_key(client)
    product_id, product = _resolve_product(client, ticket.symbol)
    _require_app_price(ticket.symbol, product_id)
    ticket = _snap_ticket(ticket, product)
    available = _available(client, ticket.symbol)
    if ticket.base_size > available:
        raise OrderError(
            "insufficient_balance",
            "This is more than the amount free to sell on Coinbase.",
            available_size=_text(available),
        )
    bid, ask = _venue_quote(client, product_id)
    _check_prices(ticket.intent, ticket.limit_price, ticket.stop_price, bid)

    body = _order_body(ticket, product_id)
    try:
        venue = client.send(PREVIEW_PATH, body)
    except OrderOutcomeUnknown as exc:
        raise OrderError(
            "coinbase_unavailable", "Coinbase could not preview this order.", 503
        ) from exc
    errors = [str(item) for item in venue.get("errs") or []]
    if errors:
        raise OrderError(
            "venue_rejected", "Coinbase would not accept this order.", errors=errors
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
    warnings = [str(item) for item in venue.get("warning") or []]
    if spread_pct > WIDE_SPREAD_PCT:
        warnings.append("WIDE_SPREAD")

    preview_id = secrets.token_urlsafe(24)
    record = PreviewRecord(
        user_id=user["id"],
        ticket=ticket,
        product_id=product_id,
        body=body,
        client_order_id=_client_order_id(preview_id),
        expires_at=time.monotonic() + PREVIEW_TTL_SECONDS,
    )
    _remember(record, preview_id)
    return _answer(
        {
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
            "gross_proceeds": _text(gross),
            "estimated_fee": _text(fee),
            "commission_rate_pct": float(round(fee / gross * 100, 4)),
            # If the whole order fills at its limit price.
            "net_proceeds": _text(gross - fee),
            "venue_order_total": venue.get("order_total"),
            "warnings": warnings,
        }
    )


def _submit():
    user = _require_order_access()
    data = _json_body()
    preview_id = str(data.get("preview_id") or "")
    client_order_id = str(data.get("client_order_id") or "")
    if not preview_id or not client_order_id:
        raise OrderError(
            "invalid_request", "preview_id and client_order_id are required.", 400
        )
    record, previous = _claim(preview_id, client_order_id, user["id"])
    if previous == "done":
        payload, status = record.result
        return _answer({**payload, "replayed": True}, status)

    sent = False
    try:
        ticket = record.ticket
        _require_app_price(ticket.symbol, record.product_id)
        client = _order_client()
        _require_trade_key(client)
        bid, _ask = _venue_quote(client, record.product_id)
        _check_prices(ticket.intent, ticket.limit_price, ticket.stop_price, bid)
        if time.monotonic() >= record.expires_at:
            raise _expired()
        sent = True
        return _send_order(client, record, user["id"], resend=previous == "unknown")
    except (OrderError, portfolio.PortfolioModeError) as error:
        if previous == "unknown" and not sent:
            # The check only stopped a resend. The first attempt may be resting
            # or filled, so this must not read as "rejected".
            raise _unknown_outcome() from error
        raise
    finally:
        # A failed check sent nothing, so the owner may try again in the TTL.
        # Anything unexpected after sending must stay "unknown", never "ready".
        with _PREVIEWS_LOCK:
            if record.state == "sending":
                record.state = "unknown" if sent else previous


def _send_order(client, record: PreviewRecord, user_id: Any, *, resend: bool):
    ticket = record.ticket
    trail = (
        f"{record.product_id} {ticket.intent} size={ticket.base_size} "
        f"limit={ticket.limit_price} stop={ticket.stop_price} "
        f"client_order_id={record.client_order_id}"
    )
    log.info("[Orders] sending %s", trail)
    try:
        venue = client.send(
            SUBMIT_PATH, {**record.body, "client_order_id": record.client_order_id}
        )
        order = venue.get("success_response")
        order_id = order.get("order_id") if isinstance(order, dict) else None
        if venue.get("success") is not False and not order_id:
            raise OrderOutcomeUnknown("no order id")
        if venue.get("success") is False and resend:
            # Says nothing about the first attempt, which may have been placed.
            raise OrderOutcomeUnknown("resend rejected")
    except OrderOutcomeUnknown as exc:
        log.warning("[Orders] outcome unknown (%s) %s", exc, trail)
        _settle(record, "unknown")
        _bust_caches(user_id)
        raise _unknown_outcome() from exc
    except OrderError as error:
        log.warning("[Orders] refused (%s) %s", error, trail)
        if resend:
            _settle(record, "unknown")
            raise _unknown_outcome() from error
        payload = {"status": "rejected", "code": error.code, "error": str(error)}
        _settle(record, "done", (payload, error.status))
        raise

    if venue.get("success") is False:
        failure = venue.get("error_response")
        failure = failure if isinstance(failure, dict) else {}
        reason = str(
            failure.get("new_order_failure_reason")
            or failure.get("error")
            or "UNKNOWN_FAILURE_REASON"
        )
        log.warning("[Orders] rejected (%s) %s", reason, trail)
        payload = {
            "status": "rejected",
            "code": "venue_rejected",
            "error": str(failure.get("message") or "Coinbase rejected this order."),
            "errors": [reason],
        }
        _settle(record, "done", (payload, 422))
        return _answer(payload, 422)

    log.info("[Orders] accepted order_id=%s %s", order_id, trail)
    payload = {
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
    _settle(record, "done", (payload, 200))
    _bust_caches(user_id)
    return _answer(payload)


@orders_bp.route("/api/portfolio/orders/preview", methods=["POST"])
def preview_order():
    return _guarded(_preview)


@orders_bp.route("/api/portfolio/orders/submit", methods=["POST"])
def submit_order():
    return _guarded(_submit)
