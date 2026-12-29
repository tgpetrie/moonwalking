"""Stops on many coins in one go. Every Coinbase answer here is a local fake,
and every run uses the real background thread."""

from datetime import timedelta
from decimal import Decimal
import threading
import time

import pytest
import requests

import app as backend_app
import coinbase_orders as orders
import holdings_brief
import moving_stops
import portfolio_mode
import stop_history
import stop_sweep

from .test_coinbase_orders import OWNER, Coinbase, Response, open_desk, refused
from .test_coinbase_orders_adversarial import resting

PLAN = "/api/portfolio/stops/plan"
HISTORY = "/api/portfolio/stops/history"
START = "/api/portfolio/stops/start"
STATUS = "/api/portfolio/stops/status"
HALT = "/api/portfolio/stops/halt"

# The coins of the shared tier table in test_holding_defense.py, sizes made up.
QNT = dict(
    symbol="QNT",
    available=True,
    quantity=10,
    stop_trigger=118.65,
    active_stop=118.65,
    deep_structure_floor=108.4,
    hourly_atr=1.1,
    atr_48h=1.2,
)
AURORA = dict(
    symbol="AURORA",
    available=True,
    quantity=1000,
    stop_trigger=0.026309,
    active_stop=0.026309,
    deep_structure_floor=0.023575,
    hourly_atr=0.0003,
    atr_48h=0.00035,
)
SOL = dict(
    symbol="SOL",
    available=True,
    quantity=2,
    stop_trigger=92,
    hourly_atr=1,
    atr_48h=1,
)


class Account(Coinbase):
    """Several coins, each with its own balance and price."""

    def __init__(self):
        super().__init__()
        self.coins, self.listed, self.entries = {}, {}, {}
        self.total_usd, self.stale = 50_000, False
        self.quiet = {}  # seconds since a book last changed, by coin
        self.spread = "0"

    def hold(self, symbol, free, bid, entry=None, *, held="0", **product):
        self.coins[symbol] = {"free": free, "held": held}
        rules = {
            "base_max_size": "1000000000",
            "approximate_quote_24h_volume": "9000000",
            **product,
        }
        for quote in ("USD", "USDC"):
            self.listed[f"{symbol}-{quote}"] = self.product(**rules)
        self.price(symbol, bid)
        if entry:
            self.entries[symbol] = entry

    def price(self, symbol, bid):
        self.coins[symbol]["bid"] = bid
        for quote in ("USD", "USDC"):
            self.listed[f"{symbol}-{quote}"]["price"] = bid
        backend_app.last_current_prices["data"][f"{symbol}-USD"] = float(bid)

    def levels(self, coins):
        self.asked = coins
        return {
            "entries": self.entries,
            "total_usd": self.total_usd,
            "stale": self.stale,
        }

    def get(self, url, params=None, headers=None, timeout=None):
        path = url.removeprefix(portfolio_mode.COINBASE_BASE_URL)
        if path.endswith("/accounts"):
            self.gets.append(path)
            accounts = [
                {
                    "uuid": symbol,
                    "currency": symbol,
                    "available_balance": {"value": coin["free"]},
                    "hold": {"value": coin["held"]},
                }
                for symbol, coin in {
                    "USDC": {"free": "700", "held": "0"},
                    **self.coins,
                }.items()
            ]
            return Response({"accounts": accounts, "has_next": False})
        if path.endswith("/best_bid_ask"):
            self.gets.append(path)
            return Response(
                {"pricebooks": [self.book(i) for i in params["product_ids"]]}
            )
        return super().get(url, params=params, headers=headers, timeout=timeout)

    def book(self, product_id):
        """A quote carries the time its book last changed, as on Coinbase."""
        symbol = product_id.split("-")[0]
        coin = {"bid": "64000", **self.coins.get(symbol, {})}
        changed = self.quote_time() - timedelta(seconds=self.quiet.get(symbol, 0))
        return {
            "product_id": product_id,
            "bids": [{"price": coin["bid"]}],
            "asks": [{"price": str(Decimal(coin["bid"]) + Decimal(self.spread))}],
            "time": changed.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        }

    def lock(self, product_id, size):
        coin = self.coins[product_id.split("-")[0]]
        coin["held"] = str(Decimal(coin["held"]) + size)
        coin["free"] = str(Decimal(coin["free"]) - size)

    def sold(self):
        """(book, size, stop, limit) of every order that reached Coinbase."""
        terms = [
            (b["product_id"], b["order_configuration"]["stop_limit_stop_limit_gtc"])
            for b in self.submits
        ]
        return [
            (book, t["base_size"], t["stop_price"], t["limit_price"])
            for book, t in terms
        ]


@pytest.fixture
def desk(monkeypatch):
    account = open_desk(monkeypatch, Account())
    backend_app.last_current_prices["data"].clear()
    client = portfolio_mode.CoinbaseAdvancedTradeClient
    monkeypatch.setattr(client, "_jwt", lambda *a: "test")
    monkeypatch.setattr(
        stop_sweep, "_read_client", lambda: client("key", "test", http_session=account)
    )
    monkeypatch.setattr(stop_sweep, "_levels", account.levels)
    monkeypatch.setattr(stop_sweep, "_PLAN", None)
    monkeypatch.setattr(stop_sweep, "_RUN", None)
    monkeypatch.setattr(stop_sweep, "RETRY_WAIT_SECONDS", 0)
    account.hold("QNT", "10", "117.87", QNT)
    account.hold(
        "AURORA",
        "1000",
        "0.025757",
        AURORA,
        quote_increment="0.000001",
        approximate_quote_24h_volume="90000",
    )
    account.hold("SOL", "2", "100", SOL)
    return account


def plan(desk):
    answer = desk.http.post(PLAN, json={})
    assert answer.status_code == 200, answer.get_json()
    data = answer.get_json()
    data["by"] = {coin["symbol"]: coin for coin in data["coins"]}
    return data


def picks(**tiers):
    return [{"symbol": symbol, "tier": tier} for symbol, tier in tiers.items()]


def start(desk, ready, **tiers):
    chosen = picks(**(tiers or dict.fromkeys(("SOL", "AURORA", "QNT"), "normal")))
    return desk.http.post(START, json={"plan_id": ready["plan_id"], "coins": chosen})


def finished(desk):
    until = time.monotonic() + 10
    while time.monotonic() < until:
        run = desk.http.get(STATUS).get_json()["run"]
        if run["state"] == "done":
            assert run["finished_at"]
            run["by"] = {coin["symbol"]: coin for coin in run["coins"]}
            return run
        time.sleep(0.01)
    raise AssertionError("the run never ended")


def sweep(desk, **tiers):
    answer = start(desk, plan(desk), **tiers)
    assert answer.status_code == 202, answer.get_json()
    return finished(desk)


def results(run):
    return {symbol: (c["status"], c["code"]) for symbol, c in run["by"].items()}


# --- the plan ---------------------------------------------------------------


def test_a_plan_has_every_tier_of_every_coin_and_sends_nothing(desk):
    ready = plan(desk)
    assert [c["symbol"] for c in ready["coins"]] == ["QNT", "SOL", "AURORA"]
    assert ready["placing"] == {"allowed": True}
    assert ready["levels_stale"] is False
    qnt = ready["by"]["QNT"]
    assert qnt["skip"] is None
    assert (qnt["product_id"], qnt["base_size"]) == ("QNT-USD", "10")
    assert (qnt["value_usd"], qnt["protects_pct"]) == (1178.7, 100.0)
    # The shared tier table, with the 0.4% limit buffer of a liquid coin.
    assert {
        t: (v["stop_price"], v["limit_price"]) for t, v in qnt["tiers"].items()
    } == {
        "conservative": ("113.07", "112.61"),
        "normal": ("114.87", "114.41"),
        "aggressive": ("115.77", "115.3"),
        "very_aggressive": ("116.67", "116.2"),
    }
    assert qnt["tiers"]["normal"] == {
        "stop_price": "114.87",
        "limit_price": "114.41",
        "distance_pct": 2.55,
        "risk_usd": 30.0,
        "too_close": False,
        "rung": 17,
    }
    # A small coin keeps its structural stop, and a thin one gets a wider limit.
    assert ready["by"]["SOL"]["tiers"]["normal"]["stop_price"] == "92"
    assert ready["by"]["AURORA"]["tiers"]["normal"]["limit_price"] == "0.024508"
    assert desk.posts == []


def test_a_plan_reads_each_list_once(desk):
    plan(desk)
    lists = [p.rsplit("/", 1)[-1] for p in desk.gets if "key_permissions" not in p]
    assert sorted(lists) == [
        "accounts",
        "batch",
        "best_bid_ask",
        "products",
        "transaction_summary",
    ]


def test_a_plan_has_every_step_of_the_slider(desk):
    qnt = plan(desk)["by"]["QNT"]
    rungs = [tuple(Decimal(n) for n in rung.split()) for rung in qnt["rungs"]]
    stops = [stop for stop, _ in rungs]
    assert stops == sorted(set(stops)) and 40 <= len(rungs) <= 44
    # From Conservative to 0.4% under the price, each limit 0.4% under its stop.
    assert (stops[0], stops[-1]) == (Decimal("113.07"), Decimal("117.39"))
    assert all(0.4 <= (s - l) / s * 100 < 0.42 for s, l in rungs)
    assert {t: qnt["rungs"][v["rung"]] for t, v in qnt["tiers"].items()} == {
        "conservative": "113.07 112.61",
        "normal": "114.87 114.41",
        "aggressive": "115.77 115.3",
        "very_aggressive": "116.67 116.2",
    }


def test_a_plan_says_what_an_hour_and_a_sale_usually_cost(desk):
    ready = plan(desk)
    assert ready["fee_rate"] == 0.006
    # One hourly ATR of 1.1 on a price of 117.87, and a bid level with its ask.
    assert ready["by"]["QNT"]["hour_swing_pct"] == 0.933
    assert ready["by"]["QNT"]["spread_pct"] is None
    desk.spread = "0.25"
    assert plan(desk)["by"]["QNT"]["spread_pct"] == 0.212


@pytest.mark.parametrize(
    "fees",
    [
        Response({}, status=500),
        requests.Timeout("slow"),
        {},
        {"fee_tier": None},
        {"fee_tier": ["0.006"]},
        {"fee_tier": {"taker_fee_rate": ""}},
        {"fee_tier": {"taker_fee_rate": "nan"}},
        {"fee_tier": {"taker_fee_rate": "60"}},
    ],
)
def test_a_plan_works_without_the_accounts_fee(desk, fees):
    desk.fees = fees
    ready = plan(desk)
    assert ready["fee_rate"] is None
    assert ready["by"]["QNT"]["skip"] is None


def test_a_free_account_pays_nothing(desk):
    desk.fees = {"fee_tier": {"taker_fee_rate": "0"}}
    assert plan(desk)["fee_rate"] == 0


def test_a_plan_works_with_live_orders_off_but_nothing_can_start(desk, monkeypatch):
    # The live site today: a view-only key, and no order settings at all.
    monkeypatch.delenv("ENABLE_LIVE_COINBASE_ORDERS")
    monkeypatch.delenv("ACCOUNT_OWNER_EMAIL")
    desk.permissions["can_trade"] = False
    ready = plan(desk)
    assert ready["placing"]["allowed"] is False
    assert ready["placing"]["code"] == "live_orders_disabled"
    assert ready["by"]["QNT"]["tiers"]["normal"]["stop_price"] == "114.87"
    refused(start(desk, ready), 403, "live_orders_disabled")
    assert desk.http.get(STATUS).get_json()["run"] is None
    assert desk.posts == []


def test_a_plan_says_what_placing_still_needs(desk, monkeypatch):
    desk.permissions["can_trade"] = False
    assert plan(desk)["placing"]["code"] == "trade_permission_missing"
    monkeypatch.delenv("ACCOUNT_OWNER_EMAIL")
    assert plan(desk)["placing"]["code"] == "orders_owner_only"


@pytest.mark.parametrize(
    "permissions, flag",
    [({"can_transfer": True}, "true"), ({"can_trade": True}, "false")],
)
def test_an_unsafe_key_gets_no_plan(desk, monkeypatch, permissions, flag):
    monkeypatch.setenv("ENABLE_LIVE_COINBASE_ORDERS", flag)
    desk.permissions.update(permissions)
    refused(desk.http.post(PLAN, json={}), 409, "unsafe_coinbase_permissions")
    assert desk.gets == ["/api/v3/brokerage/key_permissions"]


@pytest.mark.parametrize(
    "method, path",
    [
        ("post", PLAN),
        ("post", HISTORY),
        ("post", START),
        ("get", STATUS),
        ("post", HALT),
    ],
)
def test_strangers_get_nothing(desk, monkeypatch, method, path):
    ask = getattr(desk.http, method)
    body = {} if method == "get" else {"json": {}}
    desk.user = None
    refused(ask(path, **body), 401, "unauthorized")
    desk.user = {"id": 8, "email": "other@example.test"}
    refused(ask(path, **body), 403, "orders_owner_only")
    desk.user = dict(OWNER)
    monkeypatch.delenv("COINBASE_PORTFOLIO_OWNER_EMAIL")
    refused(ask(path, **body), 403, "orders_owner_only")
    assert desk.gets == [] and desk.posts == []


@pytest.mark.parametrize("path", [PLAN, START, HALT, HISTORY])
def test_a_plain_form_post_is_refused(desk, path):
    refused(desk.http.post(path, data={"plan_id": "x"}), 400, "invalid_request")
    assert desk.gets == []


def _resting(**order):
    def change(desk):
        desk.coins["QNT"].update(free="0", held="10")
        desk.open_orders = [resting("QNT-USD", "10", **order)]

    return change


def _closed(desk):
    for quote in ("USD", "USDC"):
        desk.listed[f"QNT-{quote}"]["trading_disabled"] = True


def _half_closed(desk):
    # One of the two is still there, so this one may come back.
    del desk.listed["QNT-USD"]
    desk.listed["QNT-USDC"]["trading_disabled"] = True


def _not_listed(desk):
    for quote in ("USD", "USDC"):
        del desk.listed[f"QNT-{quote}"]


def _tiny(desk):
    desk.hold("QNT", "0.005", "117.87", QNT)


def _tiny_and_closed(desk):
    _tiny(desk)
    _closed(desk)


def _no_level(desk):
    desk.entries["QNT"] = {
        "symbol": "QNT",
        "available": False,
        "reason": "Not enough closed candles yet.",
    }


@pytest.mark.parametrize(
    "change, code, words",
    [
        (_resting(stop="110", limit="109.5"), "already_covered", "Already has a stop"),
        (_resting(limit="150"), "balance_locked", "0 of your 10 QNT is free"),
        (_resting(stop="118", limit="117.9"), "stop_stranded", "have not sold"),
        (
            _resting(stop="110", limit="109", trigger_status="STOP_TRIGGERED"),
            "stop_stranded",
            "have not sold",
        ),
        (_tiny, "size_too_small", "$1"),
        # Too small says enough. The owner need not look into the rest.
        (_tiny_and_closed, "size_too_small", "$1"),
        (_closed, "market_unavailable", "cannot take a sell order"),
        (_half_closed, "market_unavailable", "QNT-USD: not listed"),
        (_not_listed, "not_listed", "no market"),
        (
            lambda desk: backend_app.last_current_prices.update(timestamp=1),
            "stale_price",
            "stale",
        ),
        (_no_level, "no_level", "Not enough closed candles yet."),
        (lambda desk: desk.entries.clear(), "no_level", "No stop level"),
    ],
)
def test_a_coin_without_a_stop_says_why(desk, change, code, words):
    change(desk)
    coin = plan(desk)["by"]["QNT"]
    assert coin["skip"]["code"] == code
    assert words in coin["skip"]["error"]
    assert coin["tiers"] == {}


def test_a_holding_just_over_the_minimum_gets_the_stops_that_reach_it(desk):
    # Worth $1.01. A sale at any of the four tiers would bring less than $1.
    desk.hold("QNT", "0.0086", "117.87", QNT, base_increment="0.0001")
    ready = plan(desk)
    coin = ready["by"]["QNT"]
    assert coin["skip"] is None and coin["tiers"] == {}
    limits = [Decimal(rung.split()[1]) for rung in coin["rungs"]]
    assert limits and all(limit * Decimal("0.0086") >= 1 for limit in limits)
    body = {"plan_id": ready["plan_id"], "coins": [{"symbol": "QNT", "rung": 0}]}
    assert desk.http.post(START, json=body).status_code == 202
    placed = finished(desk)["by"]["QNT"]
    assert (placed["status"], placed["limit_price"]) == ("placed", str(limits[0]))


def test_a_stablecoin_needs_no_stop(desk):
    desk.hold("DAI", "500", "1")
    assert plan(desk)["by"]["DAI"]["skip"]["code"] == "stablecoin"
    assert "DAI" not in [coin["symbol"] for coin in desk.asked]


def test_only_the_free_rest_of_a_partly_covered_coin_gets_a_stop(desk):
    desk.coins["QNT"].update(free="4", held="6")
    desk.open_orders = [resting("QNT-USDC", "6", stop="110", limit="109.5")]
    coin = plan(desk)["by"]["QNT"]
    assert coin["skip"] is None
    # On the book its other stop already uses.
    assert (coin["base_size"], coin["product_id"]) == ("4", "QNT-USDC")
    assert (coin["covered_pct"], coin["protects_pct"]) == (60.0, 40.0)
    assert coin["resting_stop"] == "110"
    sweep(desk, QNT="normal")
    assert desk.sold() == [("QNT-USDC", "4", "114.87", "114.41")]


def test_unreadable_open_orders_never_read_as_unprotected(desk, monkeypatch):
    def fail(self):
        raise portfolio_mode.CoinbaseRequestError("down")

    monkeypatch.setattr(
        portfolio_mode.CoinbaseAdvancedTradeClient, "list_open_orders", fail
    )
    desk.coins["QNT"].update(free="0", held="10")
    assert plan(desk)["by"]["QNT"]["skip"]["code"] == "orders_unknown"


def test_a_stop_right_under_the_price_is_marked(desk):
    desk.entries["QNT"] = {**QNT, "active_stop": 117.8}
    tiers = plan(desk)["by"]["QNT"]["tiers"]
    assert {t: v["too_close"] for t, v in tiers.items()} == {
        "conservative": False,
        "normal": True,
        "aggressive": True,
        "very_aggressive": True,
    }


def test_a_coin_nobody_traded_for_minutes_still_gets_its_stop(desk):
    desk.quiet["AURORA"] = 25 * 60
    ready = plan(desk)
    assert ready["by"]["AURORA"]["skip"] is None
    run = sweep(desk, AURORA="normal")
    assert results(run) == {"AURORA": ("placed", None)}


@pytest.mark.parametrize(
    "quiet, stale",
    [
        ({"AURORA": 31 * 60}, {"AURORA"}),
        # Nothing in the answer is fresh, so it may be an old one.
        ({"AURORA": 90, "BTC": 61}, {"AURORA"}),
        ({"AURORA": 90, "QNT": 90, "SOL": 59, "BTC": 90}, {"AURORA", "QNT"}),
    ],
)
def test_a_quote_that_may_be_old_is_never_used(desk, quiet, stale):
    desk.quiet = quiet
    skipped = {c["symbol"]: c["skip"]["code"] for c in plan(desk)["coins"] if c["skip"]}
    assert skipped == dict.fromkeys(stale, "stale_price")


def test_a_plan_without_levels_fails_as_a_whole(desk, monkeypatch):
    monkeypatch.setattr(stop_sweep, "_levels", lambda coins: {}["missing"])
    refused(desk.http.post(PLAN, json={}), 503, "levels_unavailable")


# --- the run ----------------------------------------------------------------


def test_a_run_places_the_numbers_of_the_plan_biggest_first(desk):
    ready = plan(desk)
    answer = start(desk, ready)
    assert answer.status_code == 202
    run = finished(desk)
    assert run["run_id"] == answer.get_json()["run"]["run_id"]
    assert desk.sold() == [
        ("QNT-USD", "10", "114.87", "114.41"),
        ("SOL-USD", "2", "92", "91.63"),
        ("AURORA-USD", "1000", "0.024882", "0.024508"),
    ]
    assert results(run) == dict.fromkeys(("QNT", "SOL", "AURORA"), ("placed", None))
    assert [c["order_id"] for c in run["coins"]] == ["order-1", "order-2", "order-3"]
    assert (run["reason"], run["halted"]) == (None, False)
    # Running it again finds the stops on Coinbase and leaves them alone.
    again = plan(desk)
    assert {c["skip"]["code"] for c in again["coins"]} == {"already_covered"}
    refused(start(desk, again), 400, "invalid_request")
    assert len(desk.submits) == 3


def test_each_coin_can_have_its_own_tier(desk):
    run = sweep(desk, SOL="very_aggressive", QNT="conservative")
    assert desk.sold() == [
        ("QNT-USD", "10", "113.07", "112.61"),
        ("SOL-USD", "2", "99", "98.6"),
    ]
    assert [c["tier"] for c in run["coins"]] == ["conservative", "very_aggressive"]


@pytest.fixture
def past(desk, monkeypatch):
    """Coinbase's hourly candles: one dip of 5%, a month long."""
    hour = int(time.time() // 3600)
    rows = [[(hour - n) * 3600, 100, 100, 100, 100, 1] for n in range(601)]
    rows[300][1] = 95
    asked = []

    def candles(symbol, pages):
        asked.append(symbol)
        return {"NEW": rows[:20], "GONE": None}.get(symbol, rows)

    monkeypatch.setattr(stop_history, "_KEPT", {})
    monkeypatch.setattr(stop_sweep, "_candles", candles)
    return asked


def test_past_prices_come_a_few_coins_at_a_time(desk, past):
    answer = desk.http.post(HISTORY, json={"symbols": ["QNT", "NEW", "GONE"]})
    assert answer.status_code == 200
    assert answer.headers["Cache-Control"] == "private, no-store"
    found = answer.get_json()
    assert (found["window_hours"], found["rebound_hours"]) == (8, 24)
    qnt = found["coins"]["QNT"]
    assert (qnt["available"], qnt["days"], qnt["step_pct"]) == (True, 25, 0.25)
    assert qnt["hit_pct"] == [1.4] * 20 and len(qnt["chart"]["close"]) == 168
    assert found["coins"]["NEW"]["reason"] == "Too new for a price history."
    assert found["coins"]["GONE"]["available"] is False
    # It needs no account data, so it asks Coinbase for none.
    assert desk.gets == [] and past == ["QNT", "NEW", "GONE"]


@pytest.mark.parametrize(
    "symbols",
    [
        None,
        [],
        "QNT",
        ["qnt"],
        ["QNT-USD"],
        ["../accounts"],
        [7],
        [None],
        list("ABCDEFG"),
    ],
)
def test_past_prices_refuse_anything_but_a_few_coins(desk, past, symbols):
    refused(desk.http.post(HISTORY, json={"symbols": symbols}), 400, "invalid_request")
    assert past == []


def test_a_stop_between_two_tiers_is_placed_as_shown(desk):
    ready = plan(desk)
    rungs = ready["by"]["QNT"]["rungs"]
    chosen = [{"symbol": "QNT", "rung": 20}, {"symbol": "SOL", "rung": 0}]
    body = {"plan_id": ready["plan_id"], "coins": chosen}
    assert desk.http.post(START, json=body).status_code == 202
    run = finished(desk)
    assert results(run) == {"QNT": ("placed", None), "SOL": ("placed", None)}
    assert [" ".join(sold[2:]) for sold in desk.sold()] == [
        rungs[20],
        ready["by"]["SOL"]["rungs"][0],
    ]
    # Between two tiers it has no name. On one, it does.
    assert [c["tier"] for c in run["coins"]] == [None, "conservative"]


@pytest.fixture
def follows(desk, monkeypatch, tmp_path):
    """Moving stops are on, and their database is empty."""
    monkeypatch.setenv(moving_stops.SWITCH, "1")
    store = holdings_brief.HoldingsBriefStore(tmp_path / "brief.db")
    monkeypatch.setattr(holdings_brief, "get_store", lambda: store)
    return lambda: {f.symbol: f for f in moving_stops._load("state='on'")}


def start_moving(desk, **changes):
    ready = plan(desk)
    chosen = [
        {"symbol": "QNT", "tier": "normal", "moving": True, **changes},
        {"symbol": "SOL", "tier": "normal"},
    ]
    body = {"plan_id": ready["plan_id"], "coins": chosen}
    assert desk.http.post(START, json=body).status_code == 202
    return finished(desk)


def test_a_new_stop_moves_up_when_the_owner_asks_for_it(desk, follows):
    assert plan(desk)["can_move"] is True
    run = start_moving(desk)
    assert [(c["moving"], c["following"]) for c in run["coins"]] == [
        (True, True),
        (False, None),
    ]
    follow = follows().pop("QNT")
    assert follows().keys() == {"QNT"}
    # As far under the high as the plan showed under the price.
    assert (follow.live, follow.asked, follow.order_id) == (True, False, "order-1")
    assert (follow.high, follow.resting) == (
        Decimal("117.87"),
        orders.Terms(Decimal("10"), Decimal("114.87"), Decimal("114.41")),
    )
    assert round(follow.gap * 100, 2) == Decimal("2.55")
    # Nothing but the order itself went out.
    assert {path for path, _ in desk.posts} == {orders.PREVIEW_PATH, orders.SUBMIT_PATH}


@pytest.mark.parametrize("moving", [False, None, "true", 1])
def test_a_new_stop_stays_put_unless_asked(desk, follows, moving):
    run = start_moving(desk, moving=moving)
    assert run["by"]["QNT"]["moving"] is False and follows() == {}


def test_moving_can_be_switched_off_on_the_server(desk, follows, monkeypatch):
    monkeypatch.setenv(moving_stops.SWITCH, "0")
    assert plan(desk)["can_move"] is False
    assert start_moving(desk)["by"]["QNT"]["following"] is None
    assert follows() == {}


def test_a_stop_that_cannot_follow_is_still_placed(desk, follows, monkeypatch):
    def full(*args):
        raise OSError("disk full")

    monkeypatch.setattr(moving_stops, "begin", full)
    run = start_moving(desk)
    assert results(run) == {"QNT": ("placed", None), "SOL": ("placed", None)}
    assert run["by"]["QNT"]["following"] is False


@pytest.mark.parametrize("arrived", [True, False])
def test_a_lost_order_follows_only_once_it_is_found(
    desk, follows, monkeypatch, arrived
):
    late = []

    def lose(body):
        if arrived:
            desk.place(body)
            late.append(desk.open_orders.pop())
        monkeypatch.setattr(orders, "RECONCILE_GRACE_SECONDS", -1)
        return requests.Timeout("slow")

    real = orders.look_up

    def look_up(user, *ids):
        assert follows() == {}
        desk.open_orders += late
        return real(user, *ids)

    monkeypatch.setattr(orders, "RECONCILE_WAITS", ())
    monkeypatch.setattr(orders, "look_up", look_up)
    desk.submit_answers = [lose]
    run = start_moving(desk)
    assert run["by"]["QNT"]["following"] is (True if arrived else None)
    assert follows().keys() == ({"QNT"} if arrived else set())


def test_a_covered_coin_lists_its_stops(desk):
    desk.coins["QNT"].update(free="0", held="10")
    gtd = resting("QNT-USDC", "4", stop="112", limit="111")
    terms = gtd["order_configuration"].popitem()[1]
    gtd["order_configuration"] = {"stop_limit_stop_limit_gtd": terms}
    desk.open_orders = [gtd, resting("QNT-USD", "6", stop="113", limit="112.5")]
    coin = plan(desk)["by"]["QNT"]
    assert coin["skip"]["code"] == "already_covered"
    assert [
        (s["product_id"], s["size"], s["stop_price"], s["limit_price"], s["movable"])
        for s in coin["resting"]
    ] == [
        ("QNT-USD", "6", "113", "112.5", True),
        ("QNT-USDC", "4", "112", "111", False),
    ]
    assert coin["rungs"] == []


def test_what_coinbase_remarks_on_is_passed_on(desk):
    desk.venue_preview["warning"] = ["SMALL_ORDER"]
    run = sweep(desk, QNT="normal")
    assert results(run) == {"QNT": ("placed", None)}
    assert run["by"]["QNT"]["warnings"] == ["SMALL_ORDER"]


def test_a_coin_bought_more_of_gets_the_stop_of_its_new_size(desk):
    # Under $500 in the last brief, so its level is only the one under support.
    assert plan(desk)["by"]["SOL"]["tiers"]["normal"]["stop_price"] == "92"
    desk.coins["SOL"]["free"] = "20"
    assert plan(desk)["by"]["SOL"]["tiers"]["normal"]["stop_price"] == "97.5"


def test_a_second_tap_never_places_a_plan_twice(desk):
    ready = plan(desk)
    first = start(desk, ready).get_json()["run"]["run_id"]
    again = start(desk, ready)
    assert again.status_code == 200
    assert again.get_json()["run"]["run_id"] == first
    finished(desk)
    assert start(desk, ready).get_json()["run"]["state"] == "done"
    assert len(desk.submits) == 3


# --- one coin at a time -----------------------------------------------------


@pytest.fixture
def slow(desk):
    """The first order takes until ``release`` is set."""
    desk.sending, desk.release = threading.Event(), threading.Event()

    def answer(body):
        desk.sending.set()
        assert desk.release.wait(5)
        return desk.place(body)

    desk.submit_answers = [answer]
    yield desk
    desk.release.set()


def books(desk):
    return [book for book, *_ in desk.sold()]


def test_coins_can_be_confirmed_one_by_one(desk):
    ready = plan(desk)
    assert start(desk, ready, SOL="normal").status_code == 202
    first = finished(desk)
    assert results(first) == {"SOL": ("placed", None)}

    answer = start(desk, ready, QNT="conservative")
    assert answer.status_code == 202
    # The first coin and its result stay in view.
    assert [c["symbol"] for c in answer.get_json()["run"]["coins"]] == ["SOL", "QNT"]
    both = finished(desk)
    assert both["run_id"] == first["run_id"]
    assert both["started_at"] == first["started_at"]
    assert results(both) == dict.fromkeys(("SOL", "QNT"), ("placed", None))
    assert desk.sold() == [
        ("SOL-USD", "2", "92", "91.63"),
        ("QNT-USD", "10", "113.07", "112.61"),
    ]


def test_a_coin_confirmed_while_another_is_on_its_way_comes_after_it(slow):
    ready = plan(slow)
    start(slow, ready, SOL="normal")
    assert slow.sending.wait(5)
    answer = start(slow, ready, QNT="normal")
    assert answer.status_code == 202
    run = answer.get_json()["run"]
    assert [(c["symbol"], c["status"]) for c in run["coins"]] == [
        ("SOL", "placing"),
        ("QNT", "waiting"),
    ]
    assert books(slow) == ["SOL-USD"]
    slow.release.set()
    assert results(finished(slow)) == dict.fromkeys(("SOL", "QNT"), ("placed", None))
    assert books(slow) == ["SOL-USD", "QNT-USD"]


@pytest.mark.parametrize("still_going", [True, False])
def test_placing_the_rest_leaves_the_coin_before_it_alone(slow, still_going):
    ready = plan(slow)
    start(slow, ready, SOL="normal")
    assert slow.sending.wait(5)
    if not still_going:
        slow.release.set()
        finished(slow)
    # Even with another stop: what was confirmed for this coin stays.
    answer = start(slow, ready, SOL="aggressive", AURORA="normal", QNT="normal")
    assert answer.status_code == 202
    slow.release.set()
    run = finished(slow)
    assert [c["symbol"] for c in run["coins"]] == ["SOL", "QNT", "AURORA"]
    assert run["by"]["SOL"]["stop_price"] == "92"
    assert books(slow) == ["SOL-USD", "QNT-USD", "AURORA-USD"]


@pytest.mark.parametrize("still_going", [True, False])
def test_a_coin_of_a_plan_is_tried_once(slow, still_going):
    slow.submit_answers.append(Response({}, status=400))
    ready = plan(slow)
    start(slow, ready, SOL="normal", QNT="normal")
    assert slow.sending.wait(5)
    if not still_going:
        slow.release.set()
        assert finished(slow)["by"]["SOL"]["status"] == "failed"
    for tiers in ({"SOL": "normal"}, {"QNT": "aggressive"}, {"QNT": "normal"}):
        assert start(slow, ready, **tiers).status_code == 200
    slow.release.set()
    assert results(finished(slow)) == {
        "QNT": ("placed", None),
        "SOL": ("failed", "coinbase_rejected"),
    }
    assert books(slow) == ["QNT-USD", "SOL-USD"]


def test_coins_confirmed_at_the_same_moment_are_each_placed_once(desk):
    ready = plan(desk)
    taps = [symbol for symbol in ("QNT", "SOL", "AURORA") for _ in range(4)]
    together, answers = threading.Barrier(len(taps)), []

    def tap(symbol):
        body = {"plan_id": ready["plan_id"], "coins": picks(**{symbol: "normal"})}
        phone = backend_app.app.test_client()
        together.wait(5)
        answers.append(phone.post(START, json=body))

    threads = [threading.Thread(target=tap, args=(symbol,)) for symbol in taps]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert sorted(a.status_code for a in answers) == [200] * 9 + [202] * 3
    assert len({a.get_json()["run"]["run_id"] for a in answers}) == 1
    assert results(finished(desk)) == dict.fromkeys(
        ("QNT", "SOL", "AURORA"), ("placed", None)
    )
    assert sorted(books(desk)) == ["AURORA-USD", "QNT-USD", "SOL-USD"]


def test_a_coin_can_only_join_while_its_prices_are_fresh(desk):
    ready = plan(desk)
    start(desk, ready, SOL="normal")
    finished(desk)
    stop_sweep._PLAN.expires_at = time.monotonic() - 1
    refused(start(desk, ready, QNT="normal"), 410, "plan_expired")
    newer = plan(desk)
    refused(start(desk, ready, QNT="normal"), 404, "plan_not_found")
    assert books(desk) == ["SOL-USD"]
    # The new prices start a run of their own.
    assert start(desk, newer, QNT="normal").status_code == 202
    assert results(finished(desk)) == {"QNT": ("placed", None)}


def test_only_a_coin_of_the_plan_can_join(desk):
    ready = plan(desk)
    start(desk, ready, SOL="normal")
    finished(desk)
    refused(start(desk, ready, USDC="normal"), 400, "invalid_request")
    refused(start(desk, ready, QNT="closest"), 400, "invalid_request")
    refused(start(desk, ready, SOL="normal", BTC="normal"), 400, "invalid_request")
    assert [c["symbol"] for c in finished(desk)["coins"]] == ["SOL"]


def test_nothing_joins_a_run_the_owner_stopped(slow):
    ready = plan(slow)
    start(slow, ready, SOL="normal")
    assert slow.sending.wait(5)
    start(slow, ready, QNT="normal")
    slow.http.post(HALT, json={})
    refused(start(slow, ready, AURORA="normal"), 404, "plan_not_found")
    slow.release.set()
    run = finished(slow)
    assert results(run) == {"SOL": ("placed", None), "QNT": ("not_sent", None)}
    refused(start(slow, ready, AURORA="normal"), 404, "plan_not_found")
    assert books(slow) == ["SOL-USD"]


def test_a_problem_that_ends_the_run_needs_new_prices(desk, monkeypatch):
    ready = plan(desk)
    desk.permissions["can_trade"] = False
    start(desk, ready, SOL="normal")
    assert finished(desk)["reason"]["code"] == "trade_permission_missing"
    desk.permissions["can_trade"] = True
    refused(start(desk, ready, QNT="normal"), 404, "plan_not_found")
    assert desk.submits == []


def test_refusals_count_across_coins_confirmed_one_by_one(desk):
    desk.hold("BTC", "0.001", "9000", {**SOL, "symbol": "BTC", "stop_trigger": 8000})
    desk.submit_answers = [Response({}, status=429) for _ in range(4)]
    ready = plan(desk)
    for symbol in ("QNT", "SOL", "AURORA"):
        assert start(desk, ready, **{symbol: "normal"}).status_code == 202
        run = finished(desk)
    assert run["reason"]["code"] == "coinbase_unavailable"
    refused(start(desk, ready, BTC="normal"), 404, "plan_not_found")
    assert len(desk.submits) == 3


def test_a_coin_does_not_wait_for_the_lost_order_before_it(desk, monkeypatch):
    # Coinbase never got the first order, which takes a minute to be sure of.
    monkeypatch.setattr(orders, "RECONCILE_WAITS", ())
    desk.submit_answers = [requests.Timeout("slow")]
    ready = plan(desk)
    start(desk, ready, QNT="normal")
    until = time.monotonic() + 5
    while stop_sweep._RUN.state != "checking" and time.monotonic() < until:
        time.sleep(0.01)
    start(desk, ready, SOL="normal")
    while len(desk.submits) < 2 and time.monotonic() < until:
        time.sleep(0.01)
    assert books(desk) == ["QNT-USD", "SOL-USD"]
    # A minute later. The next coin wakes the run, which then settles the lost one.
    monkeypatch.setattr(orders, "RECONCILE_GRACE_SECONDS", -1)
    start(desk, ready, AURORA="normal")
    assert results(finished(desk)) == {
        "QNT": ("failed", "order_not_placed"),
        "SOL": ("placed", None),
        "AURORA": ("placed", None),
    }
    assert books(desk) == ["QNT-USD", "SOL-USD", "AURORA-USD"]


def test_a_server_that_cannot_start_a_run_is_not_left_with_one(desk, monkeypatch):
    ready = plan(desk)

    def full(self):
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", full)
        assert start(desk, ready, SOL="normal").status_code == 500
    assert desk.http.get(STATUS).get_json()["run"] is None
    start(desk, ready, SOL="normal")
    before = finished(desk)
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", full)
        assert start(desk, ready, QNT="normal").status_code == 500
    after = finished(desk)
    assert (after["state"], after["coins"]) == ("done", before["coins"])


# --- when it cannot go as planned -------------------------------------------


@pytest.mark.parametrize(
    "coins",
    [
        None,
        [],
        "QNT",
        [None],
        [{"symbol": "QNT"}],
        picks(QNT="reckless"),
        picks(DOGE="normal"),
        picks(QNT="normal") * 2,
        [{"symbol": ["QNT"], "tier": "normal"}],
        [{"symbol": "QNT", "rung": -1}],
        [{"symbol": "QNT", "rung": 99}],
        [{"symbol": "QNT", "rung": True}],
        [{"symbol": "QNT", "rung": "3"}],
        [{"symbol": "QNT", "rung": 3.0}],
        [{"symbol": "DAI", "rung": 0}],
        [{"symbol": "QNT", "rung": 3}, {"symbol": "QNT", "tier": "normal"}],
        [{"symbol": "QNT", "rung": 3}, None],
    ],
)
def test_only_coins_and_tiers_of_the_plan_can_be_placed(desk, coins):
    body = {"plan_id": plan(desk)["plan_id"], "coins": coins}
    refused(desk.http.post(START, json=body), 400, "invalid_request")
    assert desk.posts == []


def test_a_plan_has_to_be_the_latest_one_and_fresh(desk):
    old = plan(desk)
    new = plan(desk)
    refused(start(desk, old), 404, "plan_not_found")
    refused(start(desk, {"plan_id": ""}), 404, "plan_not_found")
    stop_sweep._PLAN.expires_at = time.monotonic() - 1
    refused(start(desk, new), 410, "plan_expired")
    assert desk.posts == []


def test_a_coin_that_fell_through_its_stop_does_not_hold_up_the_rest(desk):
    ready = plan(desk)
    desk.price("QNT", "114.5")
    assert start(desk, ready).status_code == 202
    run = finished(desk)
    assert results(run) == {
        "QNT": ("failed", "invalid_stop_price"),
        "SOL": ("placed", None),
        "AURORA": ("placed", None),
    }
    assert "Price has reached this stop" in run["by"]["QNT"]["error"]


def test_a_changed_price_step_places_nothing_the_owner_did_not_see(desk):
    ready = plan(desk)
    for quote in ("USD", "USDC"):
        desk.listed[f"QNT-{quote}"]["quote_increment"] = "0.1"
    start(desk, ready, QNT="normal")
    assert results(finished(desk)) == {"QNT": ("failed", "numbers_changed")}
    assert desk.submits == []


def _lose_trade(desk, monkeypatch):
    desk.permissions["can_trade"] = False


def _turn_off(desk, monkeypatch):
    monkeypatch.setenv("ENABLE_LIVE_COINBASE_ORDERS", "false")


@pytest.mark.parametrize(
    "change, code",
    [
        (_lose_trade, "trade_permission_missing"),
        (_turn_off, "live_orders_disabled"),
    ],
)
def test_losing_permission_midway_ends_the_run(desk, monkeypatch, change, code):
    def first(body):
        change(desk, monkeypatch)
        return desk.place(body)

    desk.submit_answers = [first]
    run = sweep(desk)
    assert results(run) == {
        "QNT": ("placed", None),
        "SOL": ("failed", code),
        "AURORA": ("not_sent", None),
    }
    assert run["reason"]["code"] == code
    assert len(desk.submits) == 1


def test_three_refusals_in_a_row_end_the_run(desk):
    desk.hold("BTC", "0.001", "9000", {**SOL, "symbol": "BTC", "stop_trigger": 8000})
    desk.submit_answers = [Response({}, status=429) for _ in range(4)]
    run = sweep(desk, QNT="normal", SOL="normal", AURORA="normal", BTC="normal")
    assert [c["status"] for c in run["coins"]] == ["failed"] * 3 + ["not_sent"]
    assert run["reason"]["code"] == "coinbase_unavailable"
    assert len(desk.submits) == 3


def test_a_passing_problem_is_tried_once_more(desk):
    real, failures = desk.get, [requests.ConnectionError("down")]

    def flaky(url, **kwargs):
        if url.endswith("/products") and desk.http.started and failures:
            raise failures.pop()
        return real(url, **kwargs)

    desk.http.started = False
    desk.get = flaky
    ready = plan(desk)
    desk.http.started = True
    start(desk, ready, QNT="normal")
    assert results(finished(desk)) == {"QNT": ("placed", None)}
    assert failures == [] and len(desk.submits) == 1


@pytest.mark.parametrize(
    "found, expected",
    [
        ("OPEN", ("placed", None)),
        ("FAILED", ("failed", "venue_rejected")),
        (None, ("failed", "order_not_placed")),
    ],
)
def test_a_lost_answer_is_looked_up_and_never_sent_again(
    desk, monkeypatch, found, expected
):
    # Coinbase's order list shows the order only later, or never.
    late = []

    def lose(body):
        if found:
            desk.place(body)
            late.append({**desk.open_orders.pop(), "status": found})
        # Long enough ago for a missing order to be a definite no.
        monkeypatch.setattr(orders, "RECONCILE_GRACE_SECONDS", -1)
        return requests.Timeout("slow")

    real = orders.look_up

    def look_up(user, *ids):
        assert stop_sweep._RUN.state == "checking"
        desk.open_orders += late
        return real(user, *ids)

    monkeypatch.setattr(orders, "RECONCILE_WAITS", ())
    monkeypatch.setattr(orders, "look_up", look_up)
    desk.submit_answers = [lose]
    run = sweep(desk, QNT="normal")
    assert results(run) == {"QNT": expected}
    assert len(desk.submits) == 1


def test_an_order_that_stays_unknown_says_so(desk, monkeypatch):
    monkeypatch.setattr(orders, "RECONCILE_GRACE_SECONDS", -1)
    monkeypatch.setattr(orders.CoinbaseOrderClient, "find_sell", _down)
    desk.submit_answers = [requests.Timeout("slow")]
    run = sweep(desk)
    assert run["by"]["QNT"]["status"] == "unknown"
    assert "Check your open orders" in run["by"]["QNT"]["error"]
    # The other coins are not affected, and the lost order was sent only once.
    assert [c["status"] for c in run["coins"][1:]] == ["placed", "placed"]
    assert len(desk.submits) == 3


def _down(self, client_order_id, since):
    raise portfolio_mode.CoinbaseRequestError("down")


def test_stopping_a_run_finishes_only_the_order_on_its_way(desk):
    sending, release = threading.Event(), threading.Event()

    def slow(body):
        sending.set()
        assert release.wait(5)
        return desk.place(body)

    desk.submit_answers = [slow]
    ready = plan(desk)
    start(desk, ready)
    assert sending.wait(5)
    run = desk.http.get(STATUS).get_json()["run"]
    assert (run["state"], [c["status"] for c in run["coins"]]) == (
        "running",
        ["placing", "waiting", "waiting"],
    )
    # Another plan cannot start on top of it.
    refused(start(desk, plan(desk), SOL="normal"), 409, "sweep_running")
    assert desk.http.post(HALT, json={}).get_json()["run"]["halted"] is True
    release.set()
    run = finished(desk)
    assert [c["status"] for c in run["coins"]] == ["placed", "not_sent", "not_sent"]
    assert len(desk.submits) == 1


def test_a_run_that_takes_too_long_leaves_the_rest_for_a_new_plan(desk, monkeypatch):
    monkeypatch.setattr(stop_sweep, "RUN_LIMIT_SECONDS", -1)
    run = sweep(desk)
    assert [c["status"] for c in run["coins"]] == ["placed", "not_sent", "not_sent"]
    assert run["reason"]["code"] == "too_slow"


def test_a_crash_never_leaves_a_run_going(desk, monkeypatch):
    def crash(*args):
        raise RuntimeError("bug")

    monkeypatch.setattr(orders, "submit", crash)
    run = sweep(desk)
    # It may have been on its way, so it is not called failed.
    assert [c["status"] for c in run["coins"]] == ["unknown", "not_sent", "not_sent"]
    assert run["reason"]["code"] == "sweep_failed"
    monkeypatch.undo()


def test_another_account_cannot_see_the_run(desk, monkeypatch):
    sweep(desk, QNT="normal")
    stop_sweep._RUN.user = {"id": 99}
    assert desk.http.get(STATUS).get_json()["run"] is None
    assert desk.http.post(HALT, json={}).get_json()["run"] is None


# --- the app's side ---------------------------------------------------------


@pytest.fixture
def brief(monkeypatch, tmp_path):
    import holdings_brief

    store = holdings_brief.HoldingsBriefStore(tmp_path / "brief.db")
    monkeypatch.setattr(holdings_brief, "get_store", lambda: store)
    return store


def test_the_app_hands_over_the_levels_of_the_page(brief, monkeypatch):
    now = int(time.time())
    brief.record([QNT], [], now=now, meta={"portfolio_total_usd": 50_000})
    monkeypatch.setattr(
        backend_app,
        "_portfolio_risk_payload",
        lambda *a, **k: pytest.fail("not needed"),
    )
    found = backend_app._stop_sweep_levels([{"symbol": "QNT"}])
    assert found["entries"]["QNT"]["active_stop"] == 118.65
    assert (found["total_usd"], found["stale"]) == (50_000, False)


def test_a_coin_bought_since_the_last_brief_gets_fresh_levels(brief, monkeypatch):
    levels = {"support": 95, "resistance": 130, "atr": 1.1, "atr_48h": 1.2}
    asked = []

    def gather(symbols, prices, **options):
        asked.append((symbols, options["fetch_cap"]))
        return {symbol: dict(levels) for symbol in symbols}

    monkeypatch.setattr(backend_app, "_gather_levels_for_symbols", gather)
    monkeypatch.setattr(backend_app, "_risk_level_signal_context", lambda s: {})
    bought = {"symbol": "NEW", "quantity": 10.0, "price_usd": 117.87}
    found = backend_app._stop_sweep_levels([bought])
    assert asked == [({"NEW"}, 1)]
    entry = found["entries"]["NEW"]
    assert entry["available"] and entry["stop_trigger"] < 95
    assert (entry["hourly_atr"], entry["atr_48h"]) == (1.1, 1.2)
    # No brief at all yet counts as out of date.
    assert found["stale"] is True
