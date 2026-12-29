from decimal import Decimal

import pytest
from flask import Flask

import backend.portfolio_mode as portfolio_module
from backend.portfolio_mode import (
    PageResult,
    PortfolioService,
    UnsafeCoinbasePermissions,
    reconstruct_cost_basis,
)


def _fill(*, side="BUY", size="1", price="100", commission="0", product_id="BTC-USD"):
    return {
        "side": side,
        "size": size,
        "price": price,
        "commission": commission,
        "product_id": product_id,
        "trade_time": "2026-07-18T00:00:00Z",
        "size_in_quote": False,
    }


def test_cost_basis_is_complete_when_fills_cover_current_quantity():
    basis = reconstruct_cost_basis(
        "BTC",
        Decimal("1.5"),
        [_fill(size="2", price="100", commission="2")],
    )

    assert basis["status"] == "complete"
    assert basis["known_quantity"] == 1.5
    assert basis["unknown_quantity"] == 0.0
    assert basis["average_price"] == 101.0
    assert basis["known_cost_usd"] == 151.5


def test_transferred_in_quantity_is_marked_partial_instead_of_invented():
    basis = reconstruct_cost_basis(
        "BTC",
        Decimal("2"),
        [_fill(size="0.5", price="100")],
    )

    assert basis["status"] == "partial"
    assert basis["known_quantity"] == 0.5
    assert basis["unknown_quantity"] == 1.5
    assert basis["known_cost_usd"] == 50.0


class FakeCoinbaseClient:
    def __init__(self, *, permissions=None):
        self.permissions = permissions or {
            "can_view": True,
            "can_trade": False,
            "can_transfer": False,
            "can_receive": False,
            "portfolio_uuid": "portfolio-1",
            "portfolio_type": "DEFAULT",
        }
        self.accounts_called = False

    def get_key_permissions(self):
        return self.permissions

    def list_accounts(self):
        self.accounts_called = True
        return PageResult(
            [
                {
                    "uuid": "btc-account",
                    "name": "BTC Wallet",
                    "currency": "BTC",
                    "active": True,
                    "ready": True,
                    "available_balance": {"value": "2"},
                    "hold": {"value": "0"},
                },
                {
                    "uuid": "usd-account",
                    "name": "USD Wallet",
                    "currency": "USD",
                    "active": True,
                    "ready": True,
                    "available_balance": {"value": "100"},
                    "hold": {"value": "0"},
                },
            ]
        )

    def list_fills(self):
        return PageResult([_fill(size="2", price="100", commission="2")])

    def list_open_orders(self):
        return PageResult(
            [
                {
                    "order_id": "order-1",
                    "product_id": "BTC-USD",
                    "side": "SELL",
                    "status": "OPEN",
                    "order_configuration": {
                        "limit_limit_gtc": {"base_size": "0.1", "limit_price": "180"}
                    },
                }
            ]
        )

    def get_product(self, product_id):
        assert product_id == "BTC-USD"
        return {"price": "150", "price_percentage_change_24h": "3.2"}


def test_service_refuses_trade_permission_before_loading_accounts():
    client = FakeCoinbaseClient(
        permissions={
            "can_view": True,
            "can_trade": True,
            "can_transfer": False,
            "portfolio_uuid": "portfolio-1",
        }
    )

    with pytest.raises(UnsafeCoinbasePermissions):
        PortfolioService(client).snapshot()

    assert client.accounts_called is False


def test_service_builds_view_only_summary_and_known_pnl():
    snapshot = PortfolioService(FakeCoinbaseClient()).snapshot()

    assert snapshot["mode"] == "view_only"
    assert snapshot["permissions"]["can_trade"] is False
    assert snapshot["summary"]["total_value_usd"] == 400.0
    assert snapshot["summary"]["cash_value_usd"] == 100.0
    assert snapshot["summary"]["known_unrealized_pnl_usd"] == 98.0
    assert snapshot["summary"]["cost_basis_coverage_pct"] == 100.0
    assert snapshot["summary"]["open_order_count"] == 1
    assert snapshot["holdings"][0]["symbol"] == "BTC"
    assert snapshot["holdings"][0]["cost_basis"]["status"] == "complete"


def _route_app():
    app = Flask(__name__)
    app.config.update(
        TESTING=True,
        SECRET_KEY="portfolio-test-secret",  # pragma: allowlist secret
    )
    app.register_blueprint(portfolio_module.portfolio_bp)
    return app


def test_portfolio_route_requires_authenticated_session(monkeypatch):
    monkeypatch.setattr(portfolio_module, "get_authenticated_user", lambda: None)
    response = _route_app().test_client().get("/api/portfolio")

    assert response.status_code == 401
    assert response.get_json()["status"] == "unauthorized"


def test_portfolio_route_is_owner_only(monkeypatch):
    monkeypatch.setenv("COINBASE_PORTFOLIO_OWNER_EMAIL", "owner@example.com")
    monkeypatch.setattr(
        portfolio_module,
        "get_authenticated_user",
        lambda: {"id": 2, "email": "other@example.com"},
    )
    response = _route_app().test_client().get("/api/portfolio")

    assert response.status_code == 403
    assert response.get_json()["code"] == "portfolio_owner_only"


class BatchPriceClient(FakeCoinbaseClient):
    def __init__(self, *, batch_fails=False):
        super().__init__()
        self.batch_fails = batch_fails
        self.batch_calls = []
        self.single_calls = []

    def list_products(self, product_ids):
        self.batch_calls.append(list(product_ids))
        if self.batch_fails:
            raise portfolio_module.CoinbaseRequestError(
                "Coinbase portfolio data is temporarily unavailable."
            )
        return {
            "BTC-USD": {
                "product_id": "BTC-USD",
                "price": "150",
                "price_percentage_change_24h": "3.2",
            }
        }

    def get_product(self, product_id):
        self.single_calls.append(product_id)
        return super().get_product(product_id)


def test_prices_come_from_one_batch_request():
    client = BatchPriceClient()
    snapshot = PortfolioService(client).snapshot()
    btc = next(h for h in snapshot["holdings"] if h["symbol"] == "BTC")
    assert btc["price_usd"] == 150.0
    assert btc["product_id"] == "BTC-USD"
    assert btc["price_change_24h_pct"] == 3.2
    assert client.batch_calls == [["BTC-USD", "BTC-USDC"]]
    assert client.single_calls == []


def test_a_failed_batch_falls_back_to_one_request_per_coin():
    client = BatchPriceClient(batch_fails=True)
    snapshot = PortfolioService(client).snapshot()
    btc = next(h for h in snapshot["holdings"] if h["symbol"] == "BTC")
    assert btc["price_usd"] == 150.0
    assert client.single_calls == ["BTC-USD"]


def test_the_accounts_fee_comes_along_and_outlasts_a_failed_read():
    class Fees(FakeCoinbaseClient):
        rates = [None, 0.004, None, 0.0025]

        def sell_fee_rate(self):
            return self.rates.pop(0)

    service = PortfolioService(Fees())
    seen = [service.snapshot(force=True)["fee_rate"] for _ in range(4)]
    assert seen == [None, 0.004, 0.004, 0.0025]
    assert PortfolioService(FakeCoinbaseClient()).snapshot()["fee_rate"] is None


def test_list_products_sends_ids_in_chunks_of_100():
    calls = []

    class Recording(portfolio_module.CoinbaseAdvancedTradeClient):
        def get(self, path, *, params=None):
            calls.append((path, list(params["product_ids"]), params["limit"]))
            return {
                "products": [
                    {"product_id": pid, "price": "1"}
                    for pid in params["product_ids"][:1]
                ]
            }

    client = Recording("k", "s")
    ids = [f"C{i}-USD" for i in range(150)]
    found = client.list_products(ids)
    assert [(c[0], len(c[1]), c[2]) for c in calls] == [
        ("/api/v3/brokerage/products", 100, 100),
        ("/api/v3/brokerage/products", 50, 50),
    ]
    assert set(found) == {"C0-USD", "C100-USD"}


def _order(config, *, size="1", product_id="BTC-USD", side="SELL", **extra):
    name, prices = config
    return {
        "order_id": "o",
        "product_id": product_id,
        "side": side,
        "status": "OPEN",
        "order_configuration": {name: {"base_size": size, **prices}},
        **extra,
    }


def _stop(price="120", **kwargs):
    direction = kwargs.pop("direction", "STOP_DIRECTION_STOP_DOWN")
    prices = {"stop_price": price, "limit_price": "119", "stop_direction": direction}
    return _order(("stop_limit_stop_limit_gtc", prices), **kwargs)


class OrdersClient(FakeCoinbaseClient):
    """Holds 2 BTC, of which ``hold`` are locked by orders."""

    def __init__(self, orders=(), *, hold="0", complete=True, error=None):
        super().__init__()
        self.orders, self.hold = list(orders), hold
        self.complete, self.error = complete, error

    def list_accounts(self):
        page = super().list_accounts()
        page.items[0]["hold"] = {"value": self.hold}
        page.items[0]["available_balance"] = {"value": str(2 - float(self.hold))}
        return page

    def list_open_orders(self):
        if self.error:
            raise self.error
        return PageResult(self.orders, complete=self.complete)


def _btc(client):
    snapshot = PortfolioService(client).snapshot()
    return snapshot, next(h for h in snapshot["holdings"] if h["symbol"] == "BTC")


def test_a_resting_stop_is_attached_with_its_coverage():
    _, btc = _btc(OrdersClient([_stop(size="1.5", filled_size="0.5")], hold="1"))
    (order,) = btc["open_orders"]
    assert btc["orders_known"] is True
    assert order["order_type"] == "stop_limit"
    assert (order["stop_price"], order["limit_price"]) == (120.0, 119.0)
    assert order["remaining_size"] == 1.0
    assert order["covered_pct_of_holding"] == 50.0
    assert order["protects_downside"] is True


def test_a_bracket_is_both_a_stop_and_a_target():
    prices = {"limit_price": "200", "stop_trigger_price": "120"}
    _, btc = _btc(
        OrdersClient([_order(("trigger_bracket_gtc", prices), size="2")], hold="2")
    )
    (order,) = btc["open_orders"]
    assert order["order_type"] == "bracket"
    assert (order["stop_price"], order["limit_price"]) == (120.0, 200.0)
    assert order["protects_downside"] is True


@pytest.mark.parametrize(
    "order",
    [
        _order(("limit_limit_gtc", {"limit_price": "180"})),
        _stop(direction="STOP_DIRECTION_STOP_UP"),
        _stop(trigger_status="STOP_TRIGGERED"),
        _stop(pending_cancel=True),
    ],
)
def test_orders_that_do_not_protect_are_listed_but_not_called_protection(order):
    _, btc = _btc(OrdersClient([order], hold="1"))
    assert [o["protects_downside"] for o in btc["open_orders"]] == [False]


@pytest.mark.parametrize(
    "order",
    [
        _stop(side="BUY"),
        _stop(product_id="BTC-27DEC26-CDE"),
        _stop(product_id="ETH-USD"),
        _stop(product_id="BTC-EUR"),
    ],
)
def test_other_markets_and_buys_never_count_for_a_holding(order):
    _, btc = _btc(OrdersClient([order]))
    assert btc["open_orders"] == []


@pytest.mark.parametrize("book", ["BTC-USD", "BTC-USDC"])
@pytest.mark.parametrize("size,covered", [("2", 100.0), ("1.3166", 65.83)])
def test_usd_and_usdc_stops_protect_a_holding_equally(book, size, covered):
    _, btc = _btc(OrdersClient([_stop(product_id=book, size=size)], hold=size))
    (order,) = btc["open_orders"]
    assert btc["orders_known"] is True and order["protects_downside"] is True
    assert order["product_id"] == book
    assert order["covered_pct_of_holding"] == pytest.approx(covered)


def test_volume_is_in_dollars_from_either_coinbase_field():
    volume = portfolio_module._quote_volume_24h
    price = portfolio_module.Decimal("2")
    assert volume({"approximate_quote_24h_volume": "500"}, price) == 500.0
    assert volume({"volume_24h": "300"}, price) == 600.0
    assert volume({"approximate_quote_24h_volume": ""}, price) is None


@pytest.mark.parametrize(
    "error",
    [
        portfolio_module.CoinbaseRequestError("Coinbase did not respond in time."),
        TimeoutError(),
        ValueError("unexpected reply"),
    ],
)
def test_failed_orders_leave_balances_up_and_protection_unknown(error):
    snapshot, btc = _btc(OrdersClient(error=error))
    assert snapshot["status"] == "live"
    assert btc["market_value_usd"] == 300.0
    assert snapshot["orders_known"] is False and snapshot["open_orders"] == []
    assert btc["orders_known"] is False and btc["open_orders"] == []
    assert snapshot["summary"]["open_order_count"] is None


def test_a_cut_short_order_list_is_not_called_known():
    _, btc = _btc(OrdersClient(complete=False))
    assert btc["orders_known"] is False


def test_coins_locked_by_an_order_we_cannot_see_are_unknown_not_unprotected():
    _, btc = _btc(OrdersClient(hold="2"))
    assert btc["orders_known"] is False
    _, free = _btc(OrdersClient())
    assert free["orders_known"] is True


def test_open_orders_are_filtered_at_coinbase_with_a_short_timeout():
    calls = []

    class Recording(portfolio_module.CoinbaseAdvancedTradeClient):
        def get(self, path, *, params=None, timeout=None):
            calls.append((path, params, timeout))
            return {"orders": [], "has_next": False}

    assert Recording("k", "s").list_open_orders().complete is True
    ((path, params, timeout),) = calls
    assert path == "/api/v3/brokerage/orders/historical/batch"
    assert params["order_status"] == ["OPEN"]
    assert timeout == portfolio_module.OPEN_ORDERS_TIMEOUT_S


# --- what a coin cost -------------------------------------------------------


class CostClient(FakeCoinbaseClient):
    """Two BTC at $150. ``answers`` are its average costs, one per load."""

    def __init__(self, *answers, permissions=None):
        super().__init__(permissions=permissions)
        self.answers, self.asked, self.fills_read = list(answers), [], 0

    def average_costs(self, portfolio_id):
        self.asked.append(portfolio_id)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def list_fills(self):
        self.fills_read += 1
        return super().list_fills()


def _down():
    return portfolio_module.CoinbaseRequestError("down")


def test_profit_is_measured_from_coinbases_own_average_cost():
    client = CostClient({"btc-account": Decimal("120")})
    snapshot, btc = _btc(client)
    assert btc["cost_basis"] == {
        "status": "complete",
        "average_price": 120.0,
        "known_quantity": 2.0,
        "unknown_quantity": 0.0,
        "known_cost_usd": 240.0,
        "source": "coinbase_average_cost",
    }
    assert (btc["unrealized_pnl_usd"], btc["unrealized_pnl_pct"]) == (60.0, 25.0)
    assert snapshot["summary"]["known_unrealized_pnl_usd"] == 60.0
    assert snapshot["summary"]["cost_basis_coverage_pct"] == 100.0
    assert snapshot["data_quality"]["cost_basis_rule"] == "coinbase_average_cost"
    # Every coin has its cost, so the trades are not read at all.
    assert (client.asked, client.fills_read) == (["portfolio-1"], 0)
    assert snapshot["data_quality"]["fills_complete"] is None


def test_a_coin_without_an_average_is_worked_out_from_its_trades():
    client = CostClient({"another-account": Decimal("5")})
    _, btc = _btc(client)
    assert btc["cost_basis"]["source"] == "coinbase_advanced_trade_fills"
    assert (btc["unrealized_pnl_usd"], client.fills_read) == (98.0, 1)


def test_the_average_costs_outlast_a_failed_read():
    known = {"btc-account": Decimal("120")}
    service = PortfolioService(CostClient(_down(), known, _down(), {}))
    seen = [
        service.snapshot(force=True)["summary"]["known_unrealized_pnl_usd"]
        for _ in range(4)
    ]
    # Never read yet: from the trades. After that the profit does not jump.
    assert seen == [98.0, 60.0, 60.0, 60.0]


def test_an_account_without_a_portfolio_id_uses_its_trades():
    permissions = {"can_view": True, "can_trade": False, "can_transfer": False}
    client = CostClient(permissions=permissions)
    _, btc = _btc(client)
    assert (btc["unrealized_pnl_usd"], client.asked) == (98.0, [])


def test_average_costs_are_read_per_account_and_only_when_they_say_something():
    def row(account, value, currency="USD"):
        average = {"value": value, "currency": currency}
        return {"asset": "ETH", "account_uuid": account, "average_entry_price": average}

    calls = []

    class Recording(portfolio_module.CoinbaseAdvancedTradeClient):
        payload = {
            "breakdown": {
                "spot_positions": [
                    row("wallet", "2000.5"),
                    row("staked", "1500"),  # same coin, bought at another price
                    row("free", "0"),
                    row("euro", "10", "EUR"),
                    row("", "10"),
                    {"account_uuid": "bare"},
                    None,
                ]
            }
        }

        def get(self, path, *, params=None, timeout=None):
            calls.append((path, timeout))
            return self.payload

    client = Recording("k", "s")
    assert client.average_costs("p-1") == {
        "wallet": Decimal("2000.5"),
        "staked": Decimal("1500"),
    }
    assert calls == [
        (
            "/api/v3/brokerage/portfolios/p-1",
            portfolio_module.AVERAGE_COSTS_TIMEOUT_S,
        )
    ]
    for client.payload in ({}, {"breakdown": None}, {"breakdown": {}}):
        assert client.average_costs("p-1") == {}
