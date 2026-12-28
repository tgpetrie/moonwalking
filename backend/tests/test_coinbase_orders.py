"""Owner-gated Coinbase orders. Every Coinbase answer here is a local fake."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import time
import uuid

import pytest
import requests

import app as backend_app
import coinbase_orders as orders
import portfolio_mode
import watchlist

OWNER = {"id": 7, "email": "owner@example.test"}
PREVIEW = "/api/portfolio/orders/preview"
SUBMIT = "/api/portfolio/orders/submit"
PROTECT = {
    "symbol": "BTC",
    "intent": "protect",
    "base_size": 0.51239,
    "limit_price": "89.001",
    "stop_price": "90.001",
}
TRIM = {"symbol": "BTC", "intent": "trim", "base_size": "0.5", "limit_price": "120"}


class Response:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status_code = status

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class Coinbase:
    """Stands in for the HTTP session, so the real client code runs."""

    def __init__(self):
        self.permissions = {"can_view": True, "can_trade": True, "can_transfer": False}
        self.bid, self.ask = "100", "100.1"
        self.quote_time = lambda: datetime.now(timezone.utc)
        self.listed = {"BTC-USD": self.product(), "BTC-USDC": self.product()}
        self.symbol = "BTC"
        self.balance, self.held = "2", "0"
        self.open_orders = []
        self.closed_orders = []  # filled or cancelled: only a direct look finds them
        self.venue_preview = {
            "errs": [],
            "warning": [],
            "commission_total": "0.27",
            "order_total": "45.38",
            "slippage": "0",
        }
        self.submit_answers = []
        self.edit_answers = []
        self.edit_preview = {"errors": []}
        self.fees = {"fee_tier": {"taker_fee_rate": "0.006", "maker_fee_rate": "0.004"}}
        self.gets, self.posts = [], []

    @staticmethod
    def product(**changes):
        return {
            "price": "100",
            "status": "online",
            "product_type": "SPOT",
            "base_increment": "0.001",
            "quote_increment": "0.01",
            "base_min_size": "0.001",
            "base_max_size": "1000",
            "quote_min_size": "1",
            **changes,
        }

    def sent(self, path):
        return [body for posted, body in self.posts if posted == path]

    @property
    def submits(self):
        return self.sent(orders.SUBMIT_PATH)

    @property
    def edits(self):
        """(stop, limit, size) of every change asked for."""
        return [
            (body["stop_price"], body["price"], body["size"])
            for body in self.sent(orders.EDIT_PATH)
        ]

    def get(self, url, params=None, headers=None, timeout=None):
        path = url.removeprefix(portfolio_mode.COINBASE_BASE_URL)
        self.gets.append(path)
        params = params or {}
        if path.endswith("/key_permissions"):
            return Response(self.permissions)
        if path.endswith("/transaction_summary"):
            return self.answer([self.fees], None, Response)
        if path.endswith("/accounts"):
            account = {
                "uuid": "a",
                "currency": self.symbol,
                "available_balance": {"value": self.balance},
                "hold": {"value": self.held},
            }
            return Response({"accounts": [account], "has_next": False})
        if path.endswith("/products"):
            found = [
                {**self.listed[i], "product_id": i}
                for i in params["product_ids"]
                if i in self.listed
            ]
            return Response({"products": found})
        if path.endswith("/best_bid_ask"):
            stamp = self.quote_time()
            book = {
                "product_id": params["product_ids"][0],
                "bids": [{"price": self.bid, "size": "1"}],
                "asks": [{"price": self.ask, "size": "1"}],
                "time": stamp and stamp.strftime("%Y-%m-%dT%H:%M:%S.%f") + "123Z",
            }
            return Response({"pricebooks": [book]})
        if path.endswith("/historical/batch"):
            return Response({"orders": self.open_orders, "has_next": False})
        if path.endswith("/historical/fills"):
            return Response({"fills": []})
        if "/orders/historical/" in path:
            order = self.order(path.rsplit("/", 1)[-1])
            return Response({"order": order} if order else {}, 200 if order else 404)
        raise AssertionError(path)

    def order(self, order_id):
        for order in self.open_orders + self.closed_orders:
            if order["order_id"] == order_id:
                return order
        return None

    def post(self, url, json=None, headers=None, timeout=None, allow_redirects=True):
        path = url.removeprefix(portfolio_mode.COINBASE_BASE_URL)
        self.posts.append((path, json))
        assert allow_redirects is False
        if path == orders.PREVIEW_PATH:
            return Response(self.venue_preview)
        if path == orders.EDIT_PREVIEW_PATH:
            return self.answer([self.edit_preview], json, Response)
        if path == orders.EDIT_PATH:
            return self.answer(self.edit_answers, json, self.edit)
        assert path == orders.SUBMIT_PATH
        return self.answer(self.submit_answers, json, self.place)

    @staticmethod
    def answer(waiting, body, usual):
        """The next answer in line, or the usual one."""
        answer = waiting.pop(0) if waiting else None
        if callable(answer):
            answer = answer(body)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, dict):
            answer = Response(answer)
        return answer if answer is not None else usual(body)

    def edit(self, body):
        """Change a resting stop in place, as Coinbase does."""
        terms = self.order(body["order_id"])["order_configuration"]
        terms["stop_limit_stop_limit_gtc"].update(
            stop_price=body["stop_price"], limit_price=body["price"]
        )
        return Response({"success": True, "errors": []})

    def place(self, body):
        """Accept an order. A repeated client_order_id returns the first one."""
        for order in self.open_orders:
            if order.get("client_order_id") == body["client_order_id"]:
                return self.accepted(order)
        size = next(iter(body["order_configuration"].values()))["base_size"]
        self.lock(body["product_id"], Decimal(size))
        order = {
            "order_id": f"order-{len(self.open_orders) + 1}",
            "client_order_id": body["client_order_id"],
            "product_id": body["product_id"],
            "side": body["side"],
            "status": "OPEN",
            "order_configuration": body["order_configuration"],
        }
        self.open_orders.append(order)
        return self.accepted(order)

    def lock(self, product_id, size):
        self.held = str(Decimal(self.held) + size)
        self.balance = str(Decimal(self.balance) - size)

    @staticmethod
    def accepted(order):
        return Response(
            {"success": True, "success_response": {"order_id": order["order_id"]}}
        )


@pytest.fixture
def desk(monkeypatch):
    return open_desk(monkeypatch, Coinbase())


def open_desk(monkeypatch, venue):
    """The owner is signed in, live orders are on and every price is live."""
    monkeypatch.setenv("ACCOUNT_OWNER_EMAIL", OWNER["email"])
    monkeypatch.setenv("COINBASE_PORTFOLIO_OWNER_EMAIL", OWNER["email"])
    monkeypatch.setenv("ENABLE_LIVE_COINBASE_ORDERS", "true")
    venue.user = dict(OWNER)
    monkeypatch.setattr(orders, "get_authenticated_user", lambda: venue.user)
    monkeypatch.setattr(watchlist, "get_authenticated_user", lambda: venue.user)
    monkeypatch.setattr(orders.CoinbaseOrderClient, "_jwt", lambda *a: "test")

    def client():
        return orders.CoinbaseOrderClient("key", "test", http_session=venue)

    monkeypatch.setattr(orders, "_order_client", client)
    venue.service = portfolio_mode.PortfolioService(client())
    monkeypatch.setattr(portfolio_mode, "_SERVICE", venue.service)
    monkeypatch.setattr(orders, "_PREVIEWS", {})
    monkeypatch.setattr(orders, "RECONCILE_WAITS", (0.0, 0.0))
    monkeypatch.setattr(
        backend_app,
        "last_current_prices",
        {"data": {"BTC-USD": 100.0}, "timestamp": time.time()},
    )
    monkeypatch.setattr(backend_app, "_mw_ensure_background_started", lambda: None)
    venue.http = backend_app.app.test_client()
    return venue


def preview(desk, **changes):
    return desk.http.post(PREVIEW, json={**PROTECT, **changes})


def signed_off(desk, body=PROTECT):
    answer = desk.http.post(PREVIEW, json=body)
    assert answer.status_code == 200, answer.get_json()
    data = answer.get_json()
    return {k: data[k] for k in ("preview_id", "client_order_id")}


def refused(response, status, code):
    assert (response.status_code, response.get_json()["code"]) == (status, code)


# (a) keys that can move funds are refused in every mode


@pytest.mark.parametrize("flag", [None, "false", "true"])
@pytest.mark.parametrize("can_trade", [False, True])
def test_a_transfer_key_never_loads_the_portfolio(desk, monkeypatch, flag, can_trade):
    monkeypatch.delenv("ENABLE_LIVE_COINBASE_ORDERS")
    if flag is not None:
        monkeypatch.setenv("ENABLE_LIVE_COINBASE_ORDERS", flag)
    desk.permissions = {"can_view": True, "can_trade": can_trade, "can_transfer": True}
    with pytest.raises(portfolio_mode.UnsafeCoinbasePermissions):
        desk.service.snapshot()
    assert desk.gets == ["/api/v3/brokerage/key_permissions"]


@pytest.mark.parametrize("can_transfer", [True, None, "false"])
def test_a_transfer_key_cannot_preview_or_submit(desk, can_transfer):
    ready = signed_off(desk)
    desk.permissions["can_transfer"] = can_transfer
    desk.posts.clear()
    refused(preview(desk), 409, "unsafe_coinbase_permissions")
    refused(desk.http.post(SUBMIT, json=ready), 409, "unsafe_coinbase_permissions")
    assert desk.posts == []


def test_a_trade_key_loads_the_portfolio_only_with_live_orders_on(desk, monkeypatch):
    assert desk.service.snapshot()["holdings"]
    for value in ("", "false", "1", "yes"):
        monkeypatch.setenv("ENABLE_LIVE_COINBASE_ORDERS", value)
        with pytest.raises(portfolio_mode.UnsafeCoinbasePermissions):
            desk.service.snapshot(force=True)
    desk.permissions["can_trade"] = False
    assert desk.service.snapshot(force=True)["holdings"]


def test_a_view_only_key_cannot_order(desk):
    desk.permissions["can_trade"] = False
    refused(preview(desk), 409, "trade_permission_missing")
    assert desk.posts == []


# (b) owner session and the server flag are both required, on both steps


def _signed_out(desk, monkeypatch):
    desk.user = None


def _someone_else(desk, monkeypatch):
    desk.user = {"id": 7, "email": "other@example.test"}


def _flag(value):
    def change(desk, monkeypatch):
        monkeypatch.setenv("ENABLE_LIVE_COINBASE_ORDERS", value)

    return change


def _no_flag(desk, monkeypatch):
    monkeypatch.delenv("ENABLE_LIVE_COINBASE_ORDERS")


def _no_owner(desk, monkeypatch):
    monkeypatch.delenv("ACCOUNT_OWNER_EMAIL")


def _never_set_up(desk, monkeypatch):
    """A server with orders off, where nobody added the owner setting yet."""
    _no_flag(desk, monkeypatch)
    _no_owner(desk, monkeypatch)


def _other_key_owner(desk, monkeypatch):
    monkeypatch.setenv("COINBASE_PORTFOLIO_OWNER_EMAIL", "other@example.test")


@pytest.mark.parametrize(
    "change,status,code",
    [
        (_signed_out, 401, "unauthorized"),
        (_someone_else, 403, "orders_owner_only"),
        (_no_owner, 403, "orders_owner_only"),
        (_other_key_owner, 403, "orders_owner_only"),
        (_no_flag, 403, "live_orders_disabled"),
        (_flag("false"), 403, "live_orders_disabled"),
        (_flag("1"), 403, "live_orders_disabled"),
        (_never_set_up, 403, "live_orders_disabled"),
    ],
)
def test_preview_and_submit_need_the_owner_and_the_flag(
    desk, monkeypatch, change, status, code
):
    ready = signed_off(desk)
    change(desk, monkeypatch)
    desk.gets.clear()
    desk.posts.clear()
    refused(preview(desk), status, code)
    refused(desk.http.post(SUBMIT, json=ready), status, code)
    assert desk.gets == desk.posts == []


def test_a_form_post_is_refused(desk):
    refused(desk.http.post(PREVIEW, data=PROTECT), 400, "invalid_request")
    assert desk.gets == desk.posts == []


def test_a_preview_belongs_to_the_user_who_made_it(desk):
    ready = signed_off(desk)
    desk.user = {**OWNER, "id": 8}
    refused(desk.http.post(SUBMIT, json=ready), 404, "preview_not_found")


# (c) stale prices and prices the market has passed


def _old_feed(desk, monkeypatch):
    backend_app.last_current_prices["timestamp"] = time.time() - 61


def _no_feed(desk, monkeypatch):
    monkeypatch.setattr(orders, "_live_price", None)


def _untracked_usd_coin(desk, monkeypatch):
    backend_app.last_current_prices["data"] = {"ETH-USD": 1.0}


def _old_quote(desk, monkeypatch):
    desk.quote_time = lambda: datetime.now(timezone.utc) - timedelta(seconds=61)


def _undated_quote(desk, monkeypatch):
    desk.quote_time = lambda: None


@pytest.mark.parametrize(
    "change", [_old_feed, _no_feed, _untracked_usd_coin, _old_quote, _undated_quote]
)
def test_stale_prices_block_preview_and_submit(desk, monkeypatch, change):
    ready = signed_off(desk)
    desk.posts.clear()
    change(desk, monkeypatch)
    refused(preview(desk), 409, "stale_price")
    refused(desk.http.post(SUBMIT, json=ready), 409, "stale_price")
    assert desk.posts == []


def test_a_halted_pair_is_refused(desk, monkeypatch):
    import holding_feed

    monkeypatch.setitem(holding_feed.statuses, "BTC-USD", ("offline", time.time()))
    refused(preview(desk), 409, "market_halted")


def _only_usdc_trades(monkeypatch, price):
    """BTC-USD is halted, and the app has a live price from BTC-USDC."""
    import holding_feed

    now = time.time()
    monkeypatch.setitem(holding_feed.statuses, "BTC-USD", ("offline", now))
    backend_app.last_current_prices["data"] = {"ETH-USD": 1.0}
    holding_feed.remember({"BTC": price}, now, {"BTC": "BTC-USDC"})


def test_a_live_usdc_price_does_not_open_a_halted_usd_pair(desk, monkeypatch):
    ready = signed_off(desk)
    desk.posts.clear()
    _only_usdc_trades(monkeypatch, 100.0)
    # Coinbase's product list has not caught up: it still calls BTC-USD open.
    refused(preview(desk), 409, "market_halted")
    refused(preview(desk, product_id="BTC-USD"), 409, "market_halted")
    refused(desk.http.post(SUBMIT, json=ready), 409, "market_halted")
    assert desk.posts == []
    # The pair that trades takes the order.
    answer = preview(desk, product_id="BTC-USDC").get_json()
    assert answer["product_id"] == "BTC-USDC"
    desk.listed["BTC-USD"] = desk.product(trading_disabled=True)
    assert preview(desk).get_json()["product_id"] == "BTC-USDC"


def test_a_usdc_order_is_checked_against_the_live_usdc_price(desk, monkeypatch):
    # The bid is still 100, but trades print under the stop at 90.
    _only_usdc_trades(monkeypatch, 88.0)
    answer = preview(desk, product_id="BTC-USDC")
    refused(answer, 422, "invalid_stop_price")
    assert "Price has reached this stop" in answer.get_json()["error"]


def test_a_halted_usdc_pair_is_refused_too(desk, monkeypatch):
    import holding_feed

    monkeypatch.setitem(holding_feed.statuses, "BTC-USDC", ("offline", time.time()))
    refused(preview(desk, product_id="BTC-USDC"), 409, "market_halted")
    assert preview(desk).status_code == 200  # BTC-USD still trades


@pytest.mark.parametrize(
    "body,code",
    [
        ({**PROTECT, "stop_price": "100"}, "invalid_stop_price"),
        ({**PROTECT, "limit_price": "91"}, "invalid_limit_price"),
        ({**PROTECT, "limit_price": "90.001"}, "invalid_limit_price"),
        ({**TRIM, "limit_price": "100"}, "invalid_limit_price"),
    ],
)
def test_prices_that_do_not_fit_the_live_quote_are_refused(desk, body, code):
    refused(desk.http.post(PREVIEW, json=body), 422, code)
    assert desk.posts == []


def test_a_stop_at_or_above_the_last_price_is_refused_even_under_the_bid(
    desk, monkeypatch
):
    def last_price(value):
        monkeypatch.setattr(
            backend_app,
            "last_current_prices",
            {"data": {"BTC-USD": value}, "timestamp": time.time()},
        )

    ready = signed_off(desk)
    checked = len(desk.posts)
    # A thin book: the bid stays above the stop while trades print under it.
    for value in (90.0, 88.0):
        last_price(value)
        answer = preview(desk)
        refused(answer, 422, "invalid_stop_price")
        assert "Price has reached this stop" in answer.get_json()["error"]
        assert f"${value:g}" in answer.get_json()["error"]
        refused(desk.http.post(SUBMIT, json=ready), 422, "invalid_stop_price")
    assert desk.submits == []
    assert len(desk.posts) == checked
    last_price(100.0)
    assert desk.http.post(SUBMIT, json=ready).status_code == 200


def test_a_market_that_moves_through_the_stop_blocks_the_submit(desk):
    ready = signed_off(desk)
    desk.bid = "89.5"
    refused(desk.http.post(SUBMIT, json=ready), 422, "invalid_stop_price")
    assert desk.submits == []
    desk.bid = "100"  # nothing was sent, so the same preview still works
    assert desk.http.post(SUBMIT, json=ready).status_code == 200


@pytest.mark.parametrize(
    "changes",
    [
        {"base_size": "NaN"},
        {"base_size": -1},
        {"base_size": True},
        {"limit_price": None},
        {"stop_price": None},
        {"intent": "buy"},
        {"side": "BUY"},
        {"symbol": "USDC"},
        {"symbol": "../x"},
    ],
)
def test_bad_input_never_reaches_coinbase(desk, changes):
    refused(preview(desk, **changes), 400, "invalid_request")
    assert desk.gets == desk.posts == []


def test_size_limits(desk):
    refused(preview(desk, base_size="3"), 422, "insufficient_balance")
    refused(preview(desk, base_size="0.0009"), 422, "size_too_small")
    refused(preview(desk, base_size="0.002"), 422, "size_too_small")
    assert desk.posts == []


# (d) preview, sign-off, submit


def test_preview_snaps_and_returns_the_venue_cost(desk):
    answer = preview(desk)
    data = answer.get_json()
    assert answer.status_code == 200
    assert answer.headers["Cache-Control"] == "private, no-store"
    assert desk.posts == [
        (
            orders.PREVIEW_PATH,
            {
                "product_id": "BTC-USD",
                "side": "SELL",
                "order_configuration": {
                    "stop_limit_stop_limit_gtc": {
                        "base_size": "0.512",
                        "limit_price": "89",
                        "stop_price": "90.01",
                        "stop_direction": "STOP_DIRECTION_STOP_DOWN",
                    }
                },
            },
        )
    ]
    assert data["estimated_fee"] == "0.27"
    assert Decimal(data["net_proceeds"]) == Decimal("0.512") * 89 - Decimal("0.27")
    assert data["warnings"] == []
    assert data["expires_in_seconds"] == 30
    assert uuid.UUID(data["client_order_id"])


def test_trim_is_a_plain_limit_and_a_wide_spread_is_a_warning(desk):
    desk.ask = "103"
    data = desk.http.post(PREVIEW, json=TRIM).get_json()
    assert data["warnings"] == ["WIDE_SPREAD"]
    assert desk.posts[0][1]["order_configuration"] == {
        "limit_limit_gtc": {
            "base_size": "0.5",
            "limit_price": "120",
            "post_only": False,
        }
    }


def test_a_coarser_price_increment_wins(desk):
    desk.listed["BTC-USD"] = desk.product(price_increment="0.5")
    data = preview(desk).get_json()
    assert (data["limit_price"], data["stop_price"]) == ("89", "90.5")


def test_usdc_is_used_when_there_is_no_open_usd_book(desk):
    desk.listed["BTC-USD"] = desk.product(trading_disabled=True)
    assert preview(desk).get_json()["product_id"] == "BTC-USDC"
    # A coin with no USD book is not in the app's feed; the quote decides.
    del desk.listed["BTC-USD"]
    backend_app.last_current_prices["data"] = {"ETH-USD": 1.0}
    assert preview(desk).get_json()["product_id"] == "BTC-USDC"
    del desk.listed["BTC-USDC"]
    refused(preview(desk), 409, "market_unavailable")


def test_a_venue_preview_error_gives_no_preview_id(desk):
    desk.venue_preview = {"errs": ["PREVIEW_INSUFFICIENT_FUND"]}
    answer = preview(desk)
    refused(answer, 422, "venue_rejected")
    assert answer.get_json()["errors"] == ["PREVIEW_INSUFFICIENT_FUND"]
    assert "preview_id" not in answer.get_json()


@pytest.fixture
def real_intel(monkeypatch):
    """The real intel build, minus the parts that read public market feeds."""
    monkeypatch.setattr(backend_app, "_PORTFOLIO_INTEL_CACHE", {})
    monkeypatch.setattr(backend_app, "_PORTFOLIO_INTEL_BUILDING", {})
    monkeypatch.setattr(backend_app, "_PORTFOLIO_INTEL_GENERATION", {})
    monkeypatch.setattr(watchlist, "get_manual_cost_basis", lambda user_id: {})
    monkeypatch.setattr(watchlist, "sync_portfolio_to_watchlist", lambda *a: None)
    for name in (
        "_gather_board_data_for_symbols",
        "_gather_levels_for_symbols",
        "_gather_positioning_for_symbols",
    ):
        monkeypatch.setattr(backend_app, name, lambda *a, **k: {})


def test_submit_places_one_order_and_intel_shows_the_stop_at_once(desk, real_intel):
    def btc():
        answer = desk.http.get("/api/portfolio/intel")
        assert answer.status_code == 200, answer.get_json()
        return next(h for h in answer.get_json()["holdings"] if h["symbol"] == "BTC")

    assert btc()["open_orders"] == []
    ready = signed_off(desk)
    answer = desk.http.post(SUBMIT, json=ready)
    assert answer.status_code == 200
    assert answer.get_json()["order_id"] == "order-1"
    assert desk.submits == [
        {**desk.posts[0][1], "client_order_id": ready["client_order_id"]}
    ]

    # What the page turns into STOP_ARMED, well inside both cache lifetimes.
    holding = btc()
    assert holding["orders_known"] is True
    assert [
        (o["protects_downside"], o["stop_price"]) for o in holding["open_orders"]
    ] == [(True, 90.01)]

    again = desk.http.post(SUBMIT, json=ready)
    assert again.status_code == 200
    assert again.get_json() == {**answer.get_json(), "replayed": True}
    assert len(desk.submits) == 1


def test_a_load_that_began_before_the_order_is_not_cached(desk):
    service = desk.service
    load = service._load

    def slow_load():
        snapshot = load()
        service.invalidate()  # the order lands while this load is running
        return snapshot

    service._load = slow_load
    service.snapshot()
    assert service._cache is None


def test_submit_needs_its_own_unexpired_preview(desk, monkeypatch):
    ready = signed_off(desk)
    refused(desk.http.post(SUBMIT, json={}), 400, "invalid_request")
    refused(
        desk.http.post(SUBMIT, json={**ready, "preview_id": "made-up"}),
        404,
        "preview_not_found",
    )
    refused(
        desk.http.post(SUBMIT, json={**ready, "client_order_id": str(uuid.uuid4())}),
        400,
        "client_order_id_mismatch",
    )
    orders._PREVIEWS[ready["preview_id"]].expires_at = time.monotonic() - 1
    refused(desk.http.post(SUBMIT, json=ready), 410, "preview_expired")
    assert desk.submits == []


def test_a_second_click_while_sending_is_refused(desk):
    ready = signed_off(desk)
    orders._PREVIEWS[ready["preview_id"]].state = "sending"
    refused(desk.http.post(SUBMIT, json=ready), 409, "submit_in_progress")
    assert desk.submits == []


def test_a_venue_rejection_is_final_for_that_preview(desk):
    ready = signed_off(desk)
    failure = {"new_order_failure_reason": "INSUFFICIENT_FUND", "message": "No funds"}
    desk.submit_answers = [Response({"success": False, "error_response": failure})]
    for _ in range(2):
        answer = desk.http.post(SUBMIT, json=ready)
        refused(answer, 422, "venue_rejected")
        assert answer.get_json()["errors"] == ["INSUFFICIENT_FUND"]
    assert len(desk.submits) == 1


@pytest.mark.parametrize(
    "lost",
    [
        requests.Timeout("slow"),
        Response({}, status=502),
        Response(ValueError("not json")),
        Response({"success": True}),
    ],
)
def test_a_lost_answer_is_never_reported_as_failed_or_sent_as_a_new_order(desk, lost):
    ready = signed_off(desk)
    desk.service.snapshot()
    desk.submit_answers = [lost]
    refused(desk.http.post(SUBMIT, json=ready), 502, "order_outcome_unknown")
    assert desk.service._cache is None
    assert desk.http.post(SUBMIT, json=ready).status_code == 200
    first, second = desk.submits
    assert first == second  # same client_order_id: Coinbase will not duplicate it


def test_looking_up_an_order_never_sends_one(desk, monkeypatch):
    ready = signed_off(desk)
    ids = ready["preview_id"], ready["client_order_id"]
    answer, status = orders.look_up(OWNER, *ids)
    assert (status, answer["code"]) == (409, "order_not_placed")
    desk.submit_answers = [requests.Timeout("slow")]
    refused(desk.http.post(SUBMIT, json=ready), 502, "order_outcome_unknown")
    # Well inside the lifetime of the preview, where submit would send it again.
    answer, status = orders.look_up(OWNER, *ids)
    assert (status, answer["code"]) == (502, "order_outcome_unknown")
    assert len(desk.submits) == 1
    desk.place(desk.submits[0])
    answer, status = orders.look_up(OWNER, *ids)
    assert (status, answer["order_id"]) == (200, "order-1")
    assert len(desk.submits) == 1


@pytest.mark.parametrize(
    "second",
    [
        Response({"success": False, "error_response": {"message": "No funds"}}),
        Response({}, status=400),
    ],
)
def test_a_refused_resend_does_not_hide_a_possible_first_order(desk, second):
    ready = signed_off(desk)
    desk.submit_answers = [requests.Timeout("slow"), second]
    for _ in range(2):
        refused(desk.http.post(SUBMIT, json=ready), 502, "order_outcome_unknown")
    orders._PREVIEWS[ready["preview_id"]].expires_at = time.monotonic() - 1
    refused(desk.http.post(SUBMIT, json=ready), 502, "order_outcome_unknown")
    assert len(desk.submits) == 2


def _crossed_stop(desk, monkeypatch):
    desk.bid = "89.5"


def _halted(desk, monkeypatch):
    import holding_feed

    monkeypatch.setitem(holding_feed.statuses, "BTC-USD", ("offline", time.time()))


def _view_only_key(desk, monkeypatch):
    desk.permissions["can_trade"] = False


def _coinbase_down(desk, monkeypatch):
    def fail(*args, **kwargs):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(desk, "get", fail)


@pytest.mark.parametrize(
    "change",
    [_crossed_stop, _old_feed, _old_quote, _halted, _view_only_key, _coinbase_down],
)
def test_a_blocked_retry_still_says_the_first_order_may_exist(
    desk, monkeypatch, change
):
    ready = signed_off(desk)
    desk.submit_answers = [requests.Timeout("slow")]
    refused(desk.http.post(SUBMIT, json=ready), 502, "order_outcome_unknown")
    with monkeypatch.context() as patch:
        change(desk, patch)
        for _ in range(2):
            refused(desk.http.post(SUBMIT, json=ready), 502, "order_outcome_unknown")
    assert len(desk.submits) == 1


def test_a_halted_usd_pair_does_not_block_an_open_usdc_book(desk, monkeypatch):
    # BTC-USD last traded under the stop, but nothing trades at that price now.
    backend_app.last_current_prices["data"] = {"BTC-USD": 88.0}
    _halted(desk, monkeypatch)
    desk.listed["BTC-USD"] = desk.product(status="offline")
    ready = signed_off(desk)
    assert desk.posts[0][1]["product_id"] == "BTC-USDC"
    assert desk.http.post(SUBMIT, json=ready).status_code == 200
    # The USDC book still needs its own fresh quote.
    _old_quote(desk, monkeypatch)
    refused(preview(desk), 409, "stale_price")


def test_the_order_client_refuses_any_other_path():
    client = orders.CoinbaseOrderClient("key", "test", http_session=object())
    with pytest.raises(ValueError):
        client.send("/api/v3/brokerage/orders/batch_cancel", {})


@pytest.mark.parametrize("digits", ["", ".5", ".50000", ".500000", ".500000123"])
def test_quote_times_parse_at_any_precision(digits):
    whole = datetime(2026, 12, 24, tzinfo=timezone.utc).timestamp()
    expected = whole + (0.5 if digits else 0)
    assert orders._timestamp(f"2026-12-24T00:00:00{digits}Z") == expected
