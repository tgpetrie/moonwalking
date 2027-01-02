"""Authenticated, owner-only, view-only Coinbase Portfolio Mode.

This module deliberately exposes GET routes only. It validates Coinbase key
permissions before loading balances. A key that can transfer is always refused;
a key that can trade is refused unless ENABLE_LIVE_COINBASE_ORDERS=true. Orders
themselves live in ``coinbase_orders``.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import logging
import os
import threading
import time
from typing import Any, Iterable

import requests
from flask import Blueprint, jsonify, request

try:
    from watchlist import get_authenticated_user
except ImportError:  # package-style imports used by pytest from the repo root
    from backend.watchlist import get_authenticated_user


portfolio_bp = Blueprint("portfolio_mode", __name__)

COINBASE_HOST = "api.coinbase.com"
COINBASE_BASE_URL = f"https://{COINBASE_HOST}"
OPEN_ORDER_STATUSES = {"PENDING", "OPEN", "QUEUED", "CANCEL_QUEUED", "EDIT_QUEUED"}
USD_EQUIVALENTS = {"USD", "USDC"}
# Open orders only decorate holdings, so a slow answer is dropped early.
OPEN_ORDERS_TIMEOUT_S = 5.0
AVERAGE_COSTS_TIMEOUT_S = 5.0
# Coins locked beyond what the visible sell orders explain (share of holding).
UNEXPLAINED_HOLD_TOLERANCE = Decimal("0.01")


def _decimal(value: Any) -> Decimal:
    try:
        parsed = Decimal(str(value or "0"))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")
    return parsed if parsed.is_finite() else Decimal("0")


def _float(value: Decimal | Any) -> float | None:
    if value in (None, "") or isinstance(value, bool):
        return None
    raw = str(value).strip()
    if raw.endswith("%"):
        raw = raw[:-1]
    try:
        parsed = Decimal(raw)
    except (InvalidOperation, TypeError, ValueError):
        return None
    return float(parsed) if parsed.is_finite() else None


def _iso_now() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _normalize_secret(value: str) -> str:
    return str(value or "").strip().replace("\\n", "\n")


def live_orders_enabled() -> bool:
    """Only the literal value "true" turns live Coinbase orders on."""
    value = os.environ.get("ENABLE_LIVE_COINBASE_ORDERS") or ""
    return value.strip().lower() == "true"


class PortfolioModeError(RuntimeError):
    code = "portfolio_error"
    http_status = 503

    def __init__(self, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.details = details or {}


class PortfolioNotConfigured(PortfolioModeError):
    code = "coinbase_not_configured"


class PortfolioDependencyMissing(PortfolioModeError):
    code = "coinbase_auth_dependency_missing"


class CoinbaseRequestError(PortfolioModeError):
    code = "coinbase_unavailable"


class UnsafeCoinbasePermissions(PortfolioModeError):
    code = "unsafe_coinbase_permissions"
    http_status = 409


@dataclass
class PageResult:
    items: list[dict[str, Any]]
    complete: bool = True


def _coinbase_session() -> requests.Session:
    """A session that ignores ~/.netrc and proxy environment variables.

    With the default ``trust_env=True`` requests re-reads ``~/.netrc`` and the
    proxy env on every call (156 netrc parses in one portfolio refresh). These
    calls carry their own Authorization header and go direct to Coinbase, and
    TLS still verifies against certifi's bundle, so neither is needed.
    """
    session = requests.Session()
    session.trust_env = False
    return session


class CoinbaseAdvancedTradeClient:
    """Small read-only Advanced Trade client using Coinbase App JWT auth or OAuth Bearer token."""

    def __init__(
        self,
        api_key_name: str = "",
        api_key_secret: str = "",
        *,
        oauth_access_token: str = "",
        http_session: requests.Session | None = None,
        timeout: float = 10.0,
    ):
        self.api_key_name = str(api_key_name or "").strip()
        self.api_key_secret = _normalize_secret(api_key_secret)
        self.oauth_access_token = str(oauth_access_token or "").strip()
        self.http = http_session or _coinbase_session()
        self.timeout = timeout
        self.request_deadline_monotonic: float | None = None
        self.auth_method = "oauth" if self.oauth_access_token else "jwt"

    @classmethod
    def from_environment(cls) -> "CoinbaseAdvancedTradeClient":
        key_name = os.environ.get("COINBASE_API_KEY_NAME", "").strip()
        key_secret = _normalize_secret(os.environ.get("COINBASE_API_KEY_SECRET", ""))
        if not key_name or not key_secret:
            raise PortfolioNotConfigured(
                "Coinbase Portfolio Mode is not configured on this server."
            )
        return cls(key_name, key_secret)

    def _jwt(self, method: str, path: str) -> str:
        try:
            from cdp.auth.utils.jwt import JwtOptions, generate_jwt
        except ImportError as exc:
            raise PortfolioDependencyMissing(
                "Coinbase authentication support is not installed on this server."
            ) from exc

        return generate_jwt(
            JwtOptions(
                api_key_id=self.api_key_name,
                api_key_secret=self.api_key_secret,
                request_method=method.upper(),
                request_host=COINBASE_HOST,
                request_path=path,
                expires_in=120,
            )
        )

    def get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        deadline = self.request_deadline_monotonic
        try:
            if self.auth_method == "oauth":
                auth_header = f"Bearer {self.oauth_access_token}"
            else:
                auth_header = f"Bearer {self._jwt('GET', path)}"

            timeout = self.timeout if timeout is None else timeout
            if deadline is not None:
                timeout = min(timeout, deadline - time.monotonic())
                if timeout <= 0:
                    raise CoinbaseRequestError(
                        "Coinbase preflight time budget expired."
                    )
            response = self.http.get(
                f"{COINBASE_BASE_URL}{path}",
                params=params or None,
                headers={
                    "Authorization": auth_header,
                    "Accept": "application/json",
                    "Cache-Control": "no-cache",
                },
                timeout=timeout,
            )
        except PortfolioModeError:
            raise
        except requests.RequestException as exc:
            raise CoinbaseRequestError("Coinbase did not respond in time.") from exc

        if response.status_code >= 400:
            if response.status_code in (401, 403):
                message = "Coinbase rejected the configured key or its permissions."
            elif response.status_code == 429:
                message = "Coinbase temporarily rate-limited Portfolio Mode."
            else:
                message = "Coinbase portfolio data is temporarily unavailable."
            raise CoinbaseRequestError(message)

        try:
            payload = response.json()
        except ValueError as exc:
            raise CoinbaseRequestError(
                "Coinbase returned an unreadable response."
            ) from exc
        if deadline is not None and time.monotonic() >= deadline:
            raise CoinbaseRequestError("Coinbase preflight time budget expired.")
        return payload if isinstance(payload, dict) else {}

    def _pages(
        self,
        path: str,
        field: str,
        *,
        limit: int,
        max_pages: int = 5,
        require_complete: bool = False,
        filters: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> PageResult:
        request_options = {} if timeout is None else {"timeout": timeout}
        if max_pages < 1:
            raise ValueError("pagination requires at least one page")
        cursor = ""
        seen_cursors: set[str] = set()
        items: list[dict[str, Any]] = []
        complete = True
        for page_index in range(max_pages):
            params: dict[str, Any] = {**(filters or {}), "limit": limit}
            if cursor:
                params["cursor"] = cursor
            payload = self.get(path, params=params, **request_options)
            page_items = payload.get(field)
            if require_complete and (
                not isinstance(page_items, list)
                or any(not isinstance(item, dict) for item in page_items)
            ):
                return PageResult(items, complete=False)
            if isinstance(page_items, list):
                items.extend(item for item in page_items if isinstance(item, dict))
            if payload.get("proof_token_required") is True:
                return PageResult(items=items, complete=False)
            cursor_value = payload.get("cursor")
            if (
                require_complete
                and cursor_value is not None
                and not isinstance(cursor_value, str)
            ):
                return PageResult(items, complete=False)
            next_cursor = str(cursor_value or "")
            has_next_value = payload.get("has_next")
            if require_complete:
                has_next = (
                    bool(next_cursor) if has_next_value is None else has_next_value
                )
                if type(has_next) is not bool:
                    return PageResult(items, complete=False)
                if not has_next:
                    return PageResult(items)
                if not next_cursor or next_cursor in seen_cursors:
                    return PageResult(items, complete=False)
                seen_cursors.add(next_cursor)
                cursor = next_cursor
                complete = False
                continue
            cursor = next_cursor
            has_next = (
                bool(has_next_value)
                if has_next_value is not None
                else bool(cursor)
                and isinstance(page_items, list)
                and len(page_items) >= limit
            )
            if not has_next or not cursor:
                return PageResult(items=items, complete=True)
            if page_index == max_pages - 1:
                complete = False
        return PageResult(items=items, complete=complete)

    def get_key_permissions(self) -> dict[str, Any]:
        return self.get("/api/v3/brokerage/key_permissions")

    def sell_fee_rate(self) -> float | None:
        """What Coinbase charges this account when a stop sells, or None."""
        try:
            summary = self.get(
                "/api/v3/brokerage/transaction_summary", params={"product_type": "SPOT"}
            )
        except PortfolioModeError:
            return None
        tier = summary.get("fee_tier")
        rate = _float(tier.get("taker_fee_rate") if isinstance(tier, dict) else None)
        return rate if rate is not None and 0 <= rate < 0.1 else None

    def average_costs(self, portfolio_id: str) -> dict[str, Decimal]:
        """What one of each coin cost on average, by account id.

        Coinbase's own figure, the one its app shows. It covers coins that came
        in without a trade, and trades older than any page of fills.
        """
        payload = self.get(
            f"/api/v3/brokerage/portfolios/{portfolio_id}",
            timeout=AVERAGE_COSTS_TIMEOUT_S,
        )
        breakdown = payload.get("breakdown")
        rows = breakdown.get("spot_positions") if isinstance(breakdown, dict) else None
        costs: dict[str, Decimal] = {}
        for row in rows if isinstance(rows, list) else []:
            average = row.get("average_entry_price") if isinstance(row, dict) else None
            if not isinstance(average, dict) or average.get("currency") != "USD":
                continue
            price = _decimal(average.get("value"))
            # Zero is "not known" as often as it is "free", so it says nothing.
            if price > 0 and row.get("account_uuid"):
                costs[str(row["account_uuid"])] = price
        return costs

    def list_accounts(self, *, require_complete: bool = False) -> PageResult:
        return self._pages(
            "/api/v3/brokerage/accounts",
            "accounts",
            limit=250,
            require_complete=require_complete,
        )

    def list_fills(
        self,
        *,
        asset: str | None = None,
        require_complete: bool = False,
        max_pages: int = 5,
    ) -> PageResult:
        return self._pages(
            "/api/v3/brokerage/orders/historical/fills",
            "fills",
            limit=100 if require_complete else 1000,
            max_pages=max_pages,
            require_complete=require_complete,
            filters={"asset_filters": [asset]} if asset else None,
        )

    def list_open_orders(self) -> PageResult:
        """Resting orders only.

        Filtering at Coinbase matters: an unfiltered read pages newest first,
        so an old stop could sit past the page limit and look like no stop.
        """
        return self._pages(
            "/api/v3/brokerage/orders/historical/batch",
            "orders",
            limit=250,
            max_pages=4,
            require_complete=True,
            filters={"order_status": ["OPEN"]},
            timeout=OPEN_ORDERS_TIMEOUT_S,
        )

    def get_product(self, product_id: str) -> dict[str, Any]:
        return self.get(f"/api/v3/brokerage/products/{product_id}")

    def list_products(self, product_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Many products in one request each 100 ids, keyed by product id.

        One call replaces ~90 sequential get_product calls, which made a full
        portfolio load take 25-57 s. Ids Coinbase does not list are absent.
        """
        found: dict[str, dict[str, Any]] = {}
        ids = list(dict.fromkeys(product_ids))
        for start in range(0, len(ids), 100):
            chunk = ids[start : start + 100]
            payload = self.get(
                "/api/v3/brokerage/products",
                params={"product_ids": chunk, "limit": len(chunk)},
            )
            for product in payload.get("products") or []:
                if isinstance(product, dict) and product.get("product_id"):
                    found[str(product["product_id"]).upper()] = product
        return found


def _fill_base_quantity(fill: dict[str, Any]) -> Decimal:
    size = _decimal(fill.get("size"))
    price = _decimal(fill.get("price"))
    if fill.get("size_in_quote") is True:
        return (size / price) if price > 0 else Decimal("0")
    return size


def _weighted_fill_inventory(
    fills: Iterable[dict[str, Any]], *, require_covered_sales: bool = False
) -> tuple[Decimal, Decimal]:
    covered_quantity = Decimal("0")
    covered_cost = Decimal("0")
    for fill in fills:
        quantity = _fill_base_quantity(fill)
        price = _decimal(fill.get("price"))
        commission = _decimal(fill.get("commission"))
        if quantity <= 0 or price <= 0:
            continue
        side = str(fill.get("side") or "").upper()
        if side == "BUY":
            covered_quantity += quantity
            covered_cost += (quantity * price) + commission
        elif side == "SELL":
            if require_covered_sales and quantity > covered_quantity:
                raise ValueError("fill history contains a sale of uncovered inventory")
            if covered_quantity > 0:
                removed = min(quantity, covered_quantity)
                average = covered_cost / covered_quantity
                covered_quantity -= removed
                covered_cost = max(Decimal("0"), covered_cost - (average * removed))
    return covered_quantity, covered_cost


def reconstruct_cost_basis(
    currency: str,
    current_quantity: Decimal,
    fills: Iterable[dict[str, Any]],
    *,
    history_complete: bool = True,
) -> dict[str, Any]:
    """Reconstruct weighted cost only for quantity covered by USD fills.

    Any current quantity above fill-covered inventory is explicitly unknown.
    """

    relevant: list[dict[str, Any]] = []
    for fill in fills:
        product_id = str(fill.get("product_id") or "").upper()
        parts = product_id.split("-")
        if len(parts) < 2 or parts[0] != currency or parts[1] not in USD_EQUIVALENTS:
            continue
        relevant.append(fill)
    relevant.sort(
        key=lambda item: str(
            item.get("trade_time") or item.get("sequence_timestamp") or ""
        )
    )

    covered_quantity, covered_cost = _weighted_fill_inventory(relevant)

    tolerance = max(Decimal("0.00000001"), current_quantity * Decimal("0.005"))
    unknown_quantity = max(Decimal("0"), current_quantity - covered_quantity)
    known_quantity = min(current_quantity, covered_quantity)
    average_price = (covered_cost / covered_quantity) if covered_quantity > 0 else None
    known_cost = (average_price * known_quantity) if average_price is not None else None

    if current_quantity <= 0:
        status = "not_applicable"
    elif known_quantity <= tolerance:
        status = "unavailable"
    elif unknown_quantity > tolerance or not history_complete:
        status = "partial"
    else:
        status = "complete"

    return {
        "status": status,
        "average_price": _float(average_price) if average_price is not None else None,
        "known_quantity": _float(known_quantity),
        "unknown_quantity": _float(unknown_quantity),
        "known_cost_usd": _float(known_cost) if known_cost is not None else None,
        "fill_count": len(relevant),
        "history_complete": bool(history_complete),
        "source": "coinbase_advanced_trade_fills",
    }


def coinbase_cost_basis(average: Decimal, quantity: Decimal) -> dict[str, Any]:
    """The cost of ``quantity`` coins at the average Coinbase itself shows."""
    return {
        "status": "complete",
        "average_price": _float(average),
        "known_quantity": _float(quantity),
        "unknown_quantity": 0.0,
        "known_cost_usd": _float(average * quantity),
        "source": "coinbase_average_cost",
    }


def apply_manual_cost_basis(
    snapshot: dict[str, Any],
    manual_map: dict[str, dict[str, Any]] | None,
) -> dict[str, Any]:
    """Overlay user-entered average cost onto holdings whose fill-based cost
    basis is ``partial`` or ``unavailable``, unlocking unrealized P&L.

    manual_map: ``{SYMBOL: {"average_price": float, "note": str | None}}``.

    - ``partial`` fills → blend: known fill cost + (unknown qty × manual avg),
      status becomes ``blended``.
    - ``unavailable`` (no USD fills) → the manual average defines the whole
      position, status becomes ``manual``.
    - ``complete`` is left untouched; Coinbase's figure always wins over an estimate.

    Mutates and returns the snapshot (summary aggregates are recomputed so the
    P&L and coverage headline stay consistent). Pure otherwise — no I/O.
    """
    if not manual_map:
        return snapshot

    normalized = {str(k).upper(): v for k, v in manual_map.items() if v}

    for holding in snapshot.get("holdings") or []:
        if holding.get("is_cash"):
            continue
        symbol = str(holding.get("symbol") or "").upper()
        manual = normalized.get(symbol)
        if not manual:
            continue
        avg = _decimal(manual.get("average_price"))
        if avg <= 0:
            continue

        basis = holding.get("cost_basis") or {}
        status = basis.get("status")
        quantity = _decimal(holding.get("quantity"))
        if quantity <= 0 or status not in ("partial", "unavailable"):
            continue

        if status == "partial":
            known_cost = _decimal(basis.get("known_cost_usd"))
            unknown_quantity = _decimal(basis.get("unknown_quantity"))
            total_cost = known_cost + (unknown_quantity * avg)
            new_status = "blended"
            source = "advanced_trade_fills_plus_manual"
        else:  # unavailable — manual entry defines the whole position
            total_cost = quantity * avg
            new_status = "manual"
            source = "manual_entry"

        new_average = total_cost / quantity if quantity > 0 else None
        basis.update(
            {
                "status": new_status,
                "average_price": _float(new_average),
                "known_quantity": _float(quantity),
                "unknown_quantity": 0.0,
                "known_cost_usd": _float(total_cost),
                "source": source,
                "manual_average_price": _float(avg),
                "manual_note": manual.get("note") or None,
            }
        )
        holding["cost_basis"] = basis

        market_value = holding.get("market_value_usd")
        if market_value is not None and total_cost > 0:
            unrealized = _decimal(market_value) - total_cost
            holding["unrealized_pnl_usd"] = _float(unrealized)
            holding["unrealized_pnl_pct"] = _float(
                (unrealized / total_cost) * Decimal("100")
            )

    _recompute_cost_basis_summary(snapshot)
    return snapshot


_COVERED_STATUSES = ("complete", "blended", "manual")


def _recompute_cost_basis_summary(snapshot: dict[str, Any]) -> None:
    """Recompute P&L and cost-basis-coverage aggregates after a manual overlay."""
    summary = snapshot.get("summary")
    if not isinstance(summary, dict):
        return
    holdings = snapshot.get("holdings") or []

    known_pnl = sum(
        (
            _decimal(row.get("unrealized_pnl_usd"))
            for row in holdings
            if row.get("unrealized_pnl_usd") is not None
        ),
        Decimal("0"),
    )
    covered_value = sum(
        (
            _decimal(row.get("market_value_usd"))
            for row in holdings
            if not row.get("is_cash")
            and row.get("market_value_usd") is not None
            and (row.get("cost_basis") or {}).get("status") in _COVERED_STATUSES
        ),
        Decimal("0"),
    )
    crypto_value = _decimal(summary.get("crypto_value_usd"))

    summary["known_unrealized_pnl_usd"] = _float(known_pnl)
    summary["cost_basis_coverage_pct"] = _float(
        (covered_value / crypto_value) * Decimal("100")
        if crypto_value > 0
        else Decimal("100")
    )


def _account_quantity(account: dict[str, Any]) -> tuple[Decimal, Decimal, Decimal]:
    available = _decimal((account.get("available_balance") or {}).get("value"))
    held = _decimal((account.get("hold") or {}).get("value"))
    return available + held, available, held


def _order_value(order: dict[str, Any], keys: tuple[str, ...]) -> Any:
    configuration = order.get("order_configuration")
    if not isinstance(configuration, dict):
        return None
    for child in configuration.values():
        if not isinstance(child, dict):
            continue
        for key in keys:
            if child.get(key) not in (None, ""):
                return child.get(key)
    return None


def _order_type(order: dict[str, Any]) -> str:
    configuration = order.get("order_configuration")
    name = next(iter(configuration), "") if isinstance(configuration, dict) else ""
    for prefix, label in (
        ("trigger_bracket", "bracket"),
        ("stop_limit", "stop_limit"),
        ("limit", "limit"),
        ("sor_limit", "limit"),
    ):
        if name.startswith(prefix):
            return label
    return "other"


def _quote_volume_24h(product: dict[str, Any], price: Decimal) -> float | None:
    """24h dollar volume of the coin's own book, or None when not reported."""
    for key, factor in (("approximate_quote_24h_volume", 1), ("volume_24h", price)):
        volume = _float(product.get(key))
        if volume is not None:
            return float(Decimal(str(volume)) * factor)
    return None


def _is_usd_spot(product_id: str) -> bool:
    """BASE-USD or BASE-USDC. Futures ids also start with the coin's symbol."""
    parts = product_id.split("-")
    return len(parts) == 2 and bool(parts[0]) and parts[1] in USD_EQUIVALENTS


def _serialize_open_order(order: dict[str, Any]) -> dict[str, Any]:
    product_id = str(order.get("product_id") or "").upper()
    side = str(order.get("side") or "").upper()
    stop_price = _float(_order_value(order, ("stop_price", "stop_trigger_price")))
    direction = str(_order_value(order, ("stop_direction",)) or "").upper()
    triggered = str(order.get("trigger_status") or "").upper() == "STOP_TRIGGERED"
    pending_cancel = order.get("pending_cancel") is True
    return {
        "order_id": order.get("order_id"),
        "product_id": order.get("product_id"),
        "symbol": product_id.split("-")[0],
        "side": side,
        "status": str(order.get("status") or "UNKNOWN").upper(),
        "order_type": _order_type(order),
        "created_at": order.get("created_time") or order.get("created_at"),
        "limit_price": _float(_order_value(order, ("limit_price", "stop_price"))),
        "stop_price": stop_price,
        "stop_triggered": triggered,
        "pending_cancel": pending_cancel,
        # A resting sell that fires when price falls. The page still compares
        # stop_price with the live price before calling a position protected.
        "protects_downside": bool(
            side == "SELL"
            and stop_price
            and "STOP_UP" not in direction
            and not triggered
            and not pending_cancel
            and _is_usd_spot(product_id)
        ),
        "base_size": _float(_order_value(order, ("base_size",))),
        "quote_size": _float(_order_value(order, ("quote_size",))),
        "filled_size": _float(order.get("filled_size")),
    }


def attach_open_orders(
    holdings: list[dict[str, Any]],
    orders: list[dict[str, Any]],
    *,
    orders_known: bool,
) -> None:
    """Give each coin its own resting sell orders and whether they are all known.

    ``orders_known`` is False for a coin when the order read failed or was cut
    short, or when Coinbase has more of the coin locked than these orders
    explain (the endpoint lists Advanced Trade orders only by default). The
    page must then say "unknown", never "unprotected".
    """
    quantity: dict[str, Decimal] = {}
    locked: dict[str, Decimal] = {}
    for row in holdings:
        symbol = row["symbol"]
        quantity[symbol] = quantity.get(symbol, Decimal("0")) + _decimal(
            row.get("quantity")
        )
        locked[symbol] = locked.get(symbol, Decimal("0")) + _decimal(
            row.get("held_quantity")
        )
    selling: dict[str, Decimal] = {}
    by_symbol: dict[str, list[dict[str, Any]]] = {}
    for order in orders:
        symbol = order["symbol"]
        product_id = str(order.get("product_id") or "").upper()
        # A sell on any two-part spot pair locks the coin, but only USD pairs
        # carry prices that can be compared with the page's levels.
        if order["side"] != "SELL" or product_id.count("-") != 1:
            continue
        remaining = max(
            Decimal("0"),
            _decimal(order.get("base_size")) - _decimal(order.get("filled_size")),
        )
        selling[symbol] = selling.get(symbol, Decimal("0")) + remaining
        total = quantity.get(symbol, Decimal("0"))
        if not _is_usd_spot(product_id) or total <= 0:
            continue
        by_symbol.setdefault(symbol, []).append(
            {
                **order,
                "remaining_size": _float(remaining),
                "covered_pct_of_holding": _float(
                    min(Decimal("100"), remaining / total * Decimal("100"))
                ),
            }
        )
    for row in holdings:
        if row.get("is_cash"):
            continue
        symbol = row["symbol"]
        unexplained = locked[symbol] - selling.get(symbol, Decimal("0"))
        row["open_orders"] = [dict(order) for order in by_symbol.get(symbol, [])]
        row["orders_known"] = bool(
            orders_known
            and unexplained <= quantity[symbol] * UNEXPLAINED_HOLD_TOLERANCE
        )


def holding_order_context(holding, snapshot):
    """Compact downside orders from the last owner read, already grouped by coin."""
    live = snapshot.get("status") == "live"
    return {
        "orders_known": holding.get("orders_known") if live else None,
        "stop_orders": (
            [
                {
                    k: order.get(k)
                    for k in (
                        "stop_price",
                        "limit_price",
                        "order_type",
                        "covered_pct_of_holding",
                        "stop_triggered",
                    )
                }
                for order in holding.get("open_orders") or []
                if order.get("protects_downside") or order.get("stop_triggered")
            ]
            if live
            else []
        ),
        "orders_as_of": snapshot.get("updated_at"),
        "fee_rate": snapshot.get("fee_rate") if live else None,
    }


class PortfolioService:
    def __init__(
        self,
        client: CoinbaseAdvancedTradeClient | Any,
        *,
        cache_ttl_seconds: int = 30,
        stale_ttl_seconds: int = 300,
    ):
        self.client = client
        self.cache_ttl_seconds = max(5, cache_ttl_seconds)
        self.stale_ttl_seconds = max(self.cache_ttl_seconds, stale_ttl_seconds)
        self._cache: dict[str, Any] | None = None
        self._cache_time = 0.0
        self._fee_rate: float | None = None
        self._average_costs: dict[str, Decimal] = {}
        # Bumped by invalidate(): a load that began earlier must not be cached.
        self._generation = 0
        # _lock guards only the cache and is never held across network calls,
        # so held_symbols(fetch=False) on the price loop never waits on a
        # ~25 s Coinbase load. _refresh_lock keeps loads one at a time.
        self._lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._background_refresh: threading.Thread | None = None

    @staticmethod
    def _safe_permissions(raw: dict[str, Any]) -> dict[str, Any]:
        return {
            "can_view": bool(raw.get("can_view")),
            "can_trade": bool(raw.get("can_trade")),
            "can_transfer": bool(raw.get("can_transfer")),
            "can_receive": bool(raw.get("can_receive")),
            "portfolio_id": raw.get("portfolio_uuid"),
            "portfolio_type": raw.get("portfolio_type"),
        }

    def _fresh_copy(self, now: float) -> dict[str, Any] | None:
        """A copy of the cache if it is within the fresh TTL. Caller holds _lock."""
        if self._cache and (now - self._cache_time) < self.cache_ttl_seconds:
            cached = deepcopy(self._cache)
            cached["cache"] = "fresh"
            return cached
        return None

    def invalidate(self) -> None:
        """Forget the last load, including one still running, so the next read
        fetches open orders again."""
        with self._lock:
            self._cache = None
            self._generation += 1

    def snapshot(self, *, force: bool = False) -> dict[str, Any]:
        if not force:
            with self._lock:
                cached = self._fresh_copy(time.monotonic())
            if cached is not None:
                return cached

        with self._refresh_lock:
            now = time.monotonic()
            if not force:
                # Another caller may have refreshed while this one waited.
                with self._lock:
                    cached = self._fresh_copy(now)
                if cached is not None:
                    return cached

            with self._lock:
                generation = self._generation
            try:
                snapshot = self._load()  # network: never under _lock
            except CoinbaseRequestError:
                with self._lock:
                    if (
                        self._cache
                        and (now - self._cache_time) < self.stale_ttl_seconds
                    ):
                        cached = deepcopy(self._cache)
                        cached["status"] = "stale"
                        cached["cache"] = "last_good"
                        cached["stale_seconds"] = int(now - self._cache_time)
                        return cached
                raise

            with self._lock:
                if self._generation == generation:
                    self._cache = deepcopy(snapshot)
                    self._cache_time = now
            return snapshot

    def snapshot_for_page(self) -> dict[str, Any]:
        """What a page visit shows: the last load at once, refreshed behind it.

        The owner refresher reloads every ~120 s, but snapshot() only trusts a
        30 s cache, so most visits used to wait for their own 25-57 s Coinbase
        load. Here any load younger than the stale window is returned at once,
        with its age, and an older-than-fresh copy starts one background
        refresh. Only an empty cache (first visit after boot) waits.
        """
        now = time.monotonic()
        with self._lock:
            cached = deepcopy(self._cache) if self._cache else None
            age = now - self._cache_time
        if cached is None or age >= self.stale_ttl_seconds:
            return self.snapshot()
        cached["cache"] = "fresh" if age < self.cache_ttl_seconds else "background"
        cached["age_seconds"] = int(age)
        if age >= self.cache_ttl_seconds:
            self._start_background_refresh()
        return cached

    def _start_background_refresh(self) -> None:
        with self._lock:
            running = self._background_refresh
            if running is not None and running.is_alive():
                return

            def run():
                try:
                    self.snapshot()
                except Exception:
                    logging.getLogger(__name__).warning(
                        "Background portfolio refresh failed", exc_info=True
                    )

            thread = threading.Thread(
                target=run, name="portfolio-page-refresh", daemon=True
            )
            self._background_refresh = thread
            # Started under _lock so no caller can see it published but not
            # yet alive and start a second load. start() does not wait for
            # run(), which takes _lock only from the new thread.
            thread.start()

    def cached_orders_for_watch(self):
        """Never block a price crossing on a Coinbase orders request."""
        with self._lock:
            if (
                not self._cache
                or time.monotonic() - self._cache_time >= self.stale_ttl_seconds
            ):
                return {}
            return {
                h["symbol"]: holding_order_context(h, self._cache)
                for h in self._cache.get("holdings", [])
                if not h.get("is_cash")
            }

    def held_symbols(self, *, fetch: bool = False) -> set[str]:
        """Non-cash currencies currently held, as base symbols (e.g. {"BTC"}).

        With fetch=False this only reads the in-memory cache and never touches
        the network, so it is safe on request paths. fetch=True may refresh
        via snapshot() and belongs in background threads only.
        """
        snapshot: dict[str, Any] | None
        if fetch:
            snapshot = self.snapshot()
        else:
            with self._lock:
                snapshot = deepcopy(self._cache) if self._cache else None
        if not snapshot:
            return set()
        # Snapshot rows carry "symbol"; "currency" is only kept as a fallback
        # for cached rows written by older builds.
        return {
            str(row.get("symbol") or row.get("currency") or "").upper()
            for row in snapshot.get("holdings") or []
            if (row.get("symbol") or row.get("currency")) and not row.get("is_cash")
        }

    @classmethod
    def checked_permissions(cls, client) -> dict[str, Any]:
        """What the key may do. Refused when it can move funds, or when it can
        trade while live orders are off."""
        permissions = cls._safe_permissions(client.get_key_permissions())
        if not permissions["can_view"]:
            raise UnsafeCoinbasePermissions(
                "The configured Coinbase key does not have View permission.",
                details={"permissions": permissions},
            )
        if permissions["can_transfer"]:
            raise UnsafeCoinbasePermissions(
                "Coinbase keys that can transfer funds are never accepted.",
                details={"permissions": permissions},
            )
        if permissions["can_trade"] and not live_orders_enabled():
            raise UnsafeCoinbasePermissions(
                "This Coinbase key can trade, but live orders are turned off. Use a View-only key.",
                details={"permissions": permissions},
            )
        return permissions

    def _read_average_costs(self, portfolio_id: str | None) -> dict[str, Decimal]:
        """Coinbase's average costs, or the last known ones while it does not
        answer. An average changes only with a purchase, and working it out in
        another way meanwhile would show another profit."""
        read = getattr(self.client, "average_costs", None)
        if callable(read) and portfolio_id:
            try:
                self._average_costs = read(portfolio_id) or self._average_costs
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "Coinbase average costs unavailable (%s)", type(exc).__name__
                )
        return self._average_costs

    def _load(self) -> dict[str, Any]:
        permissions = self.checked_permissions(self.client)
        accounts_page = self.client.list_accounts()
        average_costs = self._read_average_costs(permissions["portfolio_id"])
        try:
            orders_page = self.client.list_open_orders()
        except Exception as exc:
            # No order scope, a timeout or any other failure here must not take
            # the balances, and the brief built on them, down too.
            logging.getLogger(__name__).warning(
                "Coinbase open orders unavailable (%s); protection shown as unknown",
                type(exc).__name__,
            )
            orders_page = PageResult([], complete=False)
        active_orders = [
            order
            for order in orders_page.items
            if str(order.get("status") or "").upper() in OPEN_ORDER_STATUSES
        ]

        account_rows: list[tuple[dict[str, Any], Decimal, Decimal, Decimal]] = []
        for account in accounts_page.items:
            if account.get("active") is False or account.get("ready") is False:
                continue
            quantity, available, held = _account_quantity(account)
            if quantity <= 0:
                continue
            account_rows.append((account, quantity, available, held))

        # Thousands of trades, only read for a coin Coinbase has no average for.
        needs_fills = any(
            str(account.get("currency") or "").upper() not in USD_EQUIVALENTS
            and account.get("uuid") not in average_costs
            for account, *_ in account_rows
        )
        fills_page = self.client.list_fills() if needs_fills else PageResult([])

        prices: dict[str, tuple[Decimal, str | None, dict[str, Any]]] = {}
        listed: dict[str, dict[str, Any]] | None = None
        batch = getattr(self.client, "list_products", None)
        if callable(batch):
            wanted = [
                f"{str(account.get('currency') or '').upper()}-{quote}"
                for account, *_ in account_rows
                if str(account.get("currency") or "").upper() not in USD_EQUIVALENTS
                for quote in ("USD", "USDC")
            ]
            try:
                listed = batch(wanted) if wanted else {}
            except CoinbaseRequestError:
                listed = None  # fall back to one request per coin below
        for account, _quantity, _available, _held in account_rows:
            currency = str(account.get("currency") or "").upper()
            if currency in USD_EQUIVALENTS:
                prices[currency] = (Decimal("1"), None, {})
                continue
            product_payload: dict[str, Any] = {}
            product_id: str | None = None
            for quote in ("USD", "USDC"):
                candidate = f"{currency}-{quote}"
                if listed is not None:
                    product_payload = listed.get(candidate) or {}
                    price = _decimal(product_payload.get("price"))
                else:
                    try:
                        product_payload = self.client.get_product(candidate)
                        price = _decimal(product_payload.get("price"))
                    except CoinbaseRequestError:
                        continue
                if price > 0:
                    product_id = candidate
                    prices[currency] = (price, product_id, product_payload)
                    break
            if currency not in prices:
                prices[currency] = (Decimal("0"), product_id, product_payload)

        holdings: list[dict[str, Any]] = []
        for account, quantity, available, held in account_rows:
            currency = str(account.get("currency") or "").upper()
            price, product_id, product = prices.get(currency, (Decimal("0"), None, {}))
            market_value = quantity * price if price > 0 else None
            is_cash = currency in USD_EQUIVALENTS
            if is_cash:
                cost_basis = {
                    "status": "not_applicable",
                    "average_price": 1.0,
                    "known_quantity": _float(quantity),
                    "unknown_quantity": 0.0,
                    "known_cost_usd": _float(quantity),
                    "fill_count": 0,
                    "history_complete": fills_page.complete,
                    "source": "cash_balance",
                }
            elif account.get("uuid") in average_costs:
                cost_basis = coinbase_cost_basis(
                    average_costs[account["uuid"]], quantity
                )
            else:
                cost_basis = reconstruct_cost_basis(
                    currency,
                    quantity,
                    fills_page.items,
                    history_complete=fills_page.complete,
                )

            unrealized_pnl = None
            unrealized_pnl_pct = None
            known_cost = _decimal(cost_basis.get("known_cost_usd"))
            if (
                cost_basis["status"] == "complete"
                and market_value is not None
                and known_cost > 0
            ):
                unrealized_pnl = market_value - known_cost
                unrealized_pnl_pct = (unrealized_pnl / known_cost) * Decimal("100")

            holdings.append(
                {
                    "account_id": account.get("uuid"),
                    "product_id": product_id,
                    "symbol": currency,
                    "name": account.get("name") or currency,
                    "quantity": _float(quantity),
                    "available_quantity": _float(available),
                    "held_quantity": _float(held),
                    "price_usd": _float(price) if price > 0 else None,
                    "price_increment": product.get("price_increment")
                    or product.get("quote_increment"),
                    "volume_24h_usd": _quote_volume_24h(product, price),
                    "market_value_usd": (
                        _float(market_value) if market_value is not None else None
                    ),
                    "allocation_pct": None,
                    "price_change_24h_pct": _float(
                        product.get("price_percentage_change_24h")
                    ),
                    "is_cash": is_cash,
                    "cost_basis": cost_basis,
                    "unrealized_pnl_usd": (
                        _float(unrealized_pnl) if unrealized_pnl is not None else None
                    ),
                    "unrealized_pnl_pct": (
                        _float(unrealized_pnl_pct)
                        if unrealized_pnl_pct is not None
                        else None
                    ),
                }
            )

        valued = [row for row in holdings if row["market_value_usd"] is not None]
        total_value = sum(
            (_decimal(row["market_value_usd"]) for row in valued), Decimal("0")
        )
        cash_value = sum(
            (_decimal(row["market_value_usd"]) for row in valued if row["is_cash"]),
            Decimal("0"),
        )
        complete_value = sum(
            (
                _decimal(row["market_value_usd"])
                for row in valued
                if not row["is_cash"] and row["cost_basis"]["status"] == "complete"
            ),
            Decimal("0"),
        )
        crypto_value = max(Decimal("0"), total_value - cash_value)
        known_pnl = sum(
            (
                _decimal(row["unrealized_pnl_usd"])
                for row in holdings
                if row["unrealized_pnl_usd"] is not None
            ),
            Decimal("0"),
        )
        for row in holdings:
            if total_value > 0 and row["market_value_usd"] is not None:
                row["allocation_pct"] = _float(
                    (_decimal(row["market_value_usd"]) / total_value) * Decimal("100")
                )
        holdings.sort(key=lambda row: _decimal(row["market_value_usd"]), reverse=True)
        open_orders = [_serialize_open_order(order) for order in active_orders]
        attach_open_orders(holdings, open_orders, orders_known=orders_page.complete)
        read_fee = getattr(self.client, "sell_fee_rate", None)
        fee_rate = read_fee() if callable(read_fee) else None
        if fee_rate is not None:
            self._fee_rate = fee_rate

        return {
            "status": "live",
            "mode": "view_only",
            "updated_at": _iso_now(),
            "cache": "refreshed",
            "permissions": permissions,
            # The last known one: it hardly ever changes, and a guess would.
            "fee_rate": self._fee_rate,
            "summary": {
                "total_value_usd": _float(total_value),
                "cash_value_usd": _float(cash_value),
                "crypto_value_usd": _float(crypto_value),
                "holding_count": sum(1 for row in holdings if not row["is_cash"]),
                "open_order_count": (
                    len(active_orders) if orders_page.complete else None
                ),
                "known_unrealized_pnl_usd": _float(known_pnl),
                "cost_basis_coverage_pct": _float(
                    (complete_value / crypto_value) * Decimal("100")
                    if crypto_value > 0
                    else Decimal("100")
                ),
            },
            "holdings": holdings,
            "orders_known": orders_page.complete,
            "open_orders": open_orders[:100],
            "data_quality": {
                "accounts_complete": accounts_page.complete,
                "fills_complete": fills_page.complete if needs_fills else None,
                "orders_complete": orders_page.complete,
                "cost_basis_rule": (
                    "coinbase_average_cost"
                    if average_costs
                    else "advanced_trade_fills_only"
                ),
            },
        }


_SERVICE: PortfolioService | None = None
_SERVICE_LOCK = threading.Lock()


def get_portfolio_service(
    client: CoinbaseAdvancedTradeClient | None = None,
) -> PortfolioService:
    global _SERVICE
    if client is not None:
        # Return a new service with the provided client (for OAuth use)
        return PortfolioService(client)

    with _SERVICE_LOCK:
        if _SERVICE is None:
            _SERVICE = PortfolioService(CoinbaseAdvancedTradeClient.from_environment())
        return _SERVICE


def owner_held_symbols(*, fetch: bool = False) -> set[str]:
    """Held symbols of the **server owner** (env-key account), not of a user.

    This reads the process-global service built from COINBASE_API_KEY_*, so it
    represents one specific account regardless of who is signed in. It is only
    appropriate for server-side work that genuinely has no user context (e.g.
    background notification prioritization).

    Never call this to answer "what does this user hold" — use
    ``held_symbols_for_user(user_id)``.

    Never raises: prioritization must degrade rather than break delivery.
    """
    try:
        return get_portfolio_service().held_symbols(fetch=fetch)
    except Exception:
        return set()


# Back-compat alias: the old name did not say whose holdings it returned,
# which is precisely how the single-owner assumption spread.
get_held_symbols = owner_held_symbols


def _oauth_client_for_user(user_id) -> CoinbaseAdvancedTradeClient | None:
    """Build a Coinbase client from *this user's* stored OAuth token.

    Reuses the existing per-user token columns on ``users`` and refreshes when
    the token is near expiry, mirroring the logic already used by
    ``portfolio_snapshot``. Returns None when the user has no linked account or
    OAuth is not configured on this server. Never raises.

    (Known follow-up: ``portfolio_snapshot`` still has its own inline copy of
    this flow. It is working and live-verified, so it is intentionally left
    alone here; collapsing the two is a separate, isolated refactor.)
    """
    if not user_id:
        return None
    try:
        from datetime import datetime, timedelta, timezone

        from coinbase_oauth import (
            CoinbaseOAuthConfig,
            OAuthTokenError,
            compute_expiry_timestamp,
            refresh_access_token,
        )
        from watchlist import _DB_LOCK, _db_connect, _utc_now_iso

        conn = _db_connect()
        try:
            row = conn.execute(
                """
                SELECT coinbase_oauth_access_token,
                       coinbase_oauth_refresh_token,
                       coinbase_oauth_expires_at
                FROM users WHERE id = ?
                """,
                (user_id,),
            ).fetchone()
        finally:
            conn.close()

        if not row or not row[0]:
            return None

        config = CoinbaseOAuthConfig()
        if not config.is_configured():
            return None

        access_token, refresh_token, expires_at = row[0], row[1], row[2]

        needs_refresh = False
        if expires_at:
            try:
                exp = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
                needs_refresh = datetime.now(timezone.utc) >= exp - timedelta(minutes=5)
            except Exception:
                needs_refresh = True

        if needs_refresh and refresh_token:
            try:
                token_data = refresh_access_token(config, refresh_token)
                access_token = token_data.get("access_token", access_token)
                new_refresh = token_data.get("refresh_token", refresh_token)
                new_expires = compute_expiry_timestamp(
                    token_data.get("expires_in", 3600)
                )
                with _DB_LOCK:
                    wconn = _db_connect()
                    try:
                        wconn.execute(
                            """
                            UPDATE users
                            SET coinbase_oauth_access_token = ?,
                                coinbase_oauth_refresh_token = ?,
                                coinbase_oauth_expires_at = ?,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (
                                access_token,
                                new_refresh,
                                new_expires,
                                _utc_now_iso(),
                                user_id,
                            ),
                        )
                        wconn.commit()
                    finally:
                        wconn.close()
            except OAuthTokenError:
                pass

        if not access_token:
            return None
        return CoinbaseAdvancedTradeClient(oauth_access_token=access_token)
    except Exception:
        logging.debug("Per-user OAuth client unavailable", exc_info=True)
        return None


def _is_portfolio_owner(user_id) -> bool:
    """True when this user is the configured env-key owner account."""
    owner_email = (
        str(os.environ.get("COINBASE_PORTFOLIO_OWNER_EMAIL") or "").strip().lower()
    )
    if not owner_email or not user_id:
        return False
    try:
        from watchlist import _db_connect

        conn = _db_connect()
        try:
            row = conn.execute(
                "SELECT email FROM users WHERE id = ?", (user_id,)
            ).fetchone()
        finally:
            conn.close()
    except Exception:
        return False
    return bool(row) and str(row[0] or "").strip().lower() == owner_email


def _manual_cost_basis_symbols(user_id) -> set[str]:
    """Symbols this user recorded a manual cost basis for (already per-user)."""
    try:
        from watchlist import _db_connect

        conn = _db_connect()
        try:
            rows = conn.execute(
                "SELECT symbol FROM manual_cost_basis WHERE user_id = ?", (user_id,)
            ).fetchall()
        finally:
            conn.close()
        return {str(r[0]).upper() for r in rows if r and r[0]}
    except Exception:
        return set()


def held_symbols_for_user(user_id, *, fetch: bool = False) -> set[str]:
    """Holdings belonging to **this user**, and nobody else.

    Resolution order, each strictly scoped to ``user_id``:

    1. The user's own linked Coinbase account (their OAuth token), only with
       ``fetch=True``: its holdings are not kept in memory, so reading them
       always goes over the network.
    2. The env-key account — only when this user *is* the configured owner,
       which preserves existing owner behaviour unchanged.
    3. Manual cost-basis rows the user entered themselves.

    With ``fetch=False`` nothing here touches the network, so it is safe on
    request paths.

    A signed-in user who is neither linked nor the owner gets an empty set; the
    process-global owner service is never consulted on their behalf. Never
    raises, so callers can treat holdings as an optional relevance signal.
    """
    if not user_id:
        return set()

    symbols: set[str] = set()

    client = _oauth_client_for_user(user_id) if fetch else None
    if client is not None:
        try:
            symbols |= PortfolioService(client).held_symbols(fetch=True)
        except Exception:
            logging.debug("Per-user portfolio fetch failed", exc_info=True)
    elif _is_portfolio_owner(user_id):
        symbols |= owner_held_symbols(fetch=fetch)

    symbols |= _manual_cost_basis_symbols(user_id)
    return {s for s in symbols if s}


def _error_payload(error: PortfolioModeError):
    payload = {
        "status": "unavailable",
        "code": error.code,
        "error": str(error),
        "mode": "view_only",
    }
    payload.update(error.details)
    return jsonify(payload), error.http_status


@portfolio_bp.route("/api/portfolio", methods=["GET"])
def portfolio_snapshot():
    user = get_authenticated_user()
    if not user:
        return (
            jsonify({"status": "unauthorized", "error": "Authentication required"}),
            401,
        )

    user_id = user.get("id")
    user_email = str(user.get("email") or "").strip().lower()

    # Try OAuth first
    try:
        from coinbase_oauth import (
            CoinbaseOAuthConfig,
            refresh_access_token,
            compute_expiry_timestamp,
            OAuthTokenError,
        )
        from watchlist import _db_connect, _DB_LOCK, _utc_now_iso
        from datetime import datetime, timezone, timedelta

        conn = _db_connect()
        try:
            oauth_row = conn.execute(
                "SELECT coinbase_oauth_access_token, coinbase_oauth_refresh_token, coinbase_oauth_expires_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        finally:
            conn.close()

        if oauth_row and oauth_row[0]:
            config = CoinbaseOAuthConfig()
            if config.is_configured():
                access_token, refresh_token, expires_at = (
                    oauth_row[0],
                    oauth_row[1],
                    oauth_row[2],
                )
                needs_refresh = False
                if expires_at:
                    try:
                        exp = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
                        needs_refresh = datetime.now(timezone.utc) >= exp - timedelta(
                            minutes=5
                        )
                    except Exception:
                        needs_refresh = True

                if needs_refresh and refresh_token:
                    try:
                        token_data = refresh_access_token(config, refresh_token)
                        access_token = token_data.get("access_token", access_token)
                        new_refresh = token_data.get("refresh_token", refresh_token)
                        new_expires = compute_expiry_timestamp(
                            token_data.get("expires_in", 3600)
                        )
                        with _DB_LOCK:
                            wconn = _db_connect()
                            try:
                                wconn.execute(
                                    "UPDATE users SET coinbase_oauth_access_token=?, coinbase_oauth_refresh_token=?, coinbase_oauth_expires_at=?, updated_at=? WHERE id=?",
                                    (
                                        access_token,
                                        new_refresh,
                                        new_expires,
                                        _utc_now_iso(),
                                        user_id,
                                    ),
                                )
                                wconn.commit()
                            finally:
                                wconn.close()
                    except OAuthTokenError:
                        pass

                if access_token:
                    force = str(request.args.get("refresh") or "").lower() in {
                        "1",
                        "true",
                        "yes",
                    }
                    try:
                        client = CoinbaseAdvancedTradeClient(
                            oauth_access_token=access_token
                        )
                        return jsonify(
                            get_portfolio_service(client).snapshot(force=force)
                        )
                    except PortfolioModeError as error:
                        return _error_payload(error)
    except ImportError:
        pass
    except Exception:
        logging.debug(
            "OAuth portfolio path failed, falling back to env vars", exc_info=True
        )

    # Fall back to environment-variable based auth
    owner_email = (
        str(os.environ.get("COINBASE_PORTFOLIO_OWNER_EMAIL") or "").strip().lower()
    )
    if not owner_email:
        return (
            jsonify(
                {
                    "status": "setup_required",
                    "code": "portfolio_owner_not_configured",
                    "error": "Portfolio Mode owner access is not configured on this server.",
                    "mode": "view_only",
                    "required_secrets": [
                        "COINBASE_PORTFOLIO_OWNER_EMAIL",
                        "COINBASE_API_KEY_NAME",
                        "COINBASE_API_KEY_SECRET",
                    ],
                }
            ),
            503,
        )
    if user_email != owner_email:
        return (
            jsonify(
                {
                    "status": "forbidden",
                    "code": "portfolio_owner_only",
                    "error": "Portfolio Mode is private to the configured owner account.",
                }
            ),
            403,
        )

    force = str(request.args.get("refresh") or "").lower() in {"1", "true", "yes"}
    try:
        service = get_portfolio_service()
        snapshot = (
            service.snapshot(force=True) if force else service.snapshot_for_page()
        )
    except PortfolioModeError as error:
        return _error_payload(error)

    try:
        from watchlist import sync_portfolio_to_watchlist

        held = {
            str(h.get("symbol") or h.get("currency") or "").upper()
            for h in snapshot.get("holdings") or []
            if not h.get("is_cash") and (h.get("symbol") or h.get("currency"))
        }
        sync_portfolio_to_watchlist(user_id, held)
    except Exception:
        pass

    return jsonify(snapshot)


__all__ = [
    "CoinbaseAdvancedTradeClient",
    "PortfolioService",
    "PortfolioModeError",
    "UnsafeCoinbasePermissions",
    "portfolio_bp",
    "reconstruct_cost_basis",
    "apply_manual_cost_basis",
]
