"""Ways a live Coinbase sell can go wrong. Every Coinbase answer is a local fake.

Product steps marked "real" were read from Coinbase's public product list on
2026-12-24. The coarser ones are there because Coinbase changes steps.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import threading
import time

import pytest
import requests

import app as backend_app
import coinbase_orders as orders
import portfolio_mode

from .test_coinbase_orders import (  # noqa: F401  (desk is a fixture)
    PREVIEW,
    PROTECT,
    SUBMIT,
    TRIM,
    Response,
    desk,
    refused,
    signed_off,
)

FUNDS = "INSUFFICIENT_FUND"


def coin(desk, symbol, *, bid, ask=None, free="0", held="0", **product):
    """Put the account in one coin, listed on both books."""
    desk.symbol, desk.balance, desk.held = symbol, free, held
    desk.bid, desk.ask = bid, ask or bid
    rules = {"price": bid, "base_max_size": "1000000000", **product}
    desk.listed = {f"{symbol}-{q}": desk.product(**rules) for q in ("USD", "USDC")}
    backend_app.last_current_prices["data"] = {f"{symbol}-USD": float(bid)}


def resting(product_id, size, *, stop=None, limit="1", side="SELL", **extra):
    terms = {"base_size": size, "limit_price": limit}
    kind = "limit_limit_gtc"
    if stop:
        kind = "stop_limit_stop_limit_gtc"
        terms.update(stop_price=stop, stop_direction="STOP_DIRECTION_STOP_DOWN")
    return {
        "order_id": f"{product_id}-{size}",
        "product_id": product_id,
        "side": side,
        "status": "OPEN",
        "order_configuration": {kind: terms},
        **extra,
    }


def ask_for(desk, intent="protect", **ticket):
    return desk.http.post(
        PREVIEW, json={"symbol": desk.symbol, "intent": intent, **ticket}
    )


def submit(desk, ready):
    return desk.http.post(SUBMIT, json=ready)


def ids(answer):
    data = answer.get_json()
    return {k: data[k] for k in ("preview_id", "client_order_id")}


# --- coins locked by orders that already rest on Coinbase -------------------


def qnt(desk):
    coin(desk, "QNT", bid="119.89", free="5.19", held="10")
    desk.open_orders = [resting("QNT-USDC", "10", stop="110", limit="109.5")]


def test_a_partly_locked_coin_says_what_is_free_and_what_is_locked(desk):
    qnt(desk)
    answer = ask_for(desk, base_size="15.19", stop_price="112", limit_price="111.5")
    refused(answer, 422, "balance_locked")
    data = answer.get_json()
    assert data["error"] == (
        "5.19 of your 15.19 QNT is free to sell. "
        "10 is locked in 1 open sell order on Coinbase."
    )
    assert data["balance"] == {
        "total": "15.19",
        "free": "5.19",
        "locked": "10",
        "locked_in_orders": "10",
        "locked_other": "0",
        "orders_known": True,
        "open_sells": [
            {
                "order_id": "QNT-USDC-10",
                "product_id": "QNT-USDC",
                "order_type": "stop_limit",
                "size": "10",
                "stop_price": "110",
                "limit_price": "109.5",
                "stranded": False,
            }
        ],
    }
    assert desk.posts == []


def test_the_free_part_can_still_be_protected(desk):
    qnt(desk)
    answer = ask_for(desk, base_size="5.19", stop_price="112", limit_price="111.5")
    data = answer.get_json()
    assert answer.status_code == 200, data
    assert (data["base_size"], data["product_id"]) == ("5.19", "QNT-USDC")
    assert data["balance"]["locked_in_orders"] == "10"


def test_a_fully_locked_coin(desk):
    coin(desk, "ZEC", bid="767.03", held="1.5", base_increment="0.00000001")
    desk.open_orders = [resting("ZEC-USDC", "1.5", stop="700", limit="697.2")]
    answer = ask_for(desk, base_size="0.4", stop_price="720", limit_price="717")
    refused(answer, 422, "balance_locked")
    assert answer.get_json()["error"].startswith("0 of your 1.5 ZEC is free to sell.")


@pytest.mark.parametrize(
    "bid,extra",
    [
        ("0.01210", {}),  # price fell through the stop and past its limit
        ("0.01310", {"trigger_status": "STOP_TRIGGERED"}),  # and came back up
    ],
)
def test_a_stranded_stop_is_named_as_one(desk, bid, extra):
    coin(desk, "LMTS", bid=bid, held="9000", price_increment="0.00001")
    desk.open_orders = [
        resting("LMTS-USDC", "9000", stop="0.01300", limit="0.01294", **extra)
    ]
    answer = ask_for(desk, base_size="9000", stop_price="0.0119", limit_price="0.01185")
    refused(answer, 422, "balance_locked")
    assert answer.get_json()["balance"]["open_sells"][0]["stranded"] is True


def test_only_the_unfilled_part_of_this_coins_spot_sells_counts(desk):
    coin(desk, "QNT", bid="119.89", free="5", held="7")
    desk.open_orders = [
        resting("QNT-USDC", "10", stop="110", limit="109", filled_size="3"),
        resting("QNT-USD", "4", limit="100", side="BUY"),
        resting("QNTX-USD", "50"),
        resting("QNT-31DEC26-CDE", "2"),
    ]
    data = ask_for(desk, base_size="6", stop_price="112", limit_price="111").get_json()
    assert data["balance"]["locked_in_orders"] == "7"
    assert [o["size"] for o in data["balance"]["open_sells"]] == ["7"]


def test_a_hold_no_order_explains_is_not_blamed_on_an_order(desk):
    coin(desk, "QNT", bid="119.89", free="5", held="10")
    data = ask_for(desk, base_size="6", stop_price="112", limit_price="111").get_json()
    assert data["code"] == "balance_locked"
    assert data["error"].endswith("10 is on hold at Coinbase for another reason.")
    assert data["balance"]["locked_other"] == "10"


def test_unreadable_orders_do_not_hide_the_locked_amount(desk, monkeypatch):
    qnt(desk)

    def down(self):
        raise portfolio_mode.CoinbaseRequestError("slow")

    monkeypatch.setattr(orders.CoinbaseOrderClient, "list_open_orders", down)
    order = {"stop_price": "112", "limit_price": "111"}
    answer = ask_for(desk, base_size="6", **order)
    refused(answer, 422, "balance_locked")
    assert answer.get_json()["balance"]["orders_known"] is False
    # Balances alone are enough to protect what is free.
    assert ask_for(desk, base_size="5", **order).status_code == 200


def test_more_than_the_whole_holding_is_a_different_mistake(desk):
    qnt(desk)
    answer = ask_for(desk, base_size="16", stop_price="112", limit_price="111")
    refused(answer, 422, "insufficient_balance")
    assert answer.get_json()["balance"]["total"] == "15.19"


def test_a_bare_funds_error_from_the_venue_is_explained(desk):
    qnt(desk)
    desk.venue_preview = {"errs": [f"PREVIEW_{FUNDS}"]}
    answer = ask_for(desk, base_size="5", stop_price="112", limit_price="111")
    refused(answer, 422, "balance_locked")
    data = answer.get_json()
    assert data["errors"] == [f"PREVIEW_{FUNDS}"]
    assert data["balance"]["free"] == "5.19"


def test_coins_locked_after_the_preview_stop_the_submit(desk):
    ready = signed_off(desk)
    desk.balance, desk.held = "0.2", "1.8"
    desk.open_orders = [resting("BTC-USD", "1.8", stop="80", limit="79")]
    answer = submit(desk, ready)
    refused(answer, 422, "balance_locked")
    assert answer.get_json()["balance"]["locked_in_orders"] == "1.8"
    assert desk.submits == []
    desk.balance, desk.held, desk.open_orders = "2", "0", []
    assert submit(desk, ready).status_code == 200  # nothing had been sent


def test_a_funds_error_on_submit_is_explained_too(desk):
    ready = signed_off(desk)

    def refuse(body):
        desk.balance, desk.held = "0", "2"
        desk.open_orders = [resting("BTC-USD", "2", stop="80", limit="79")]
        failure = {"error": FUNDS, "message": "Insufficient balance"}
        return Response({"success": False, "error_response": failure})

    desk.submit_answers = [refuse]
    answer = submit(desk, ready)
    refused(answer, 422, "balance_locked")
    assert answer.get_json()["errors"] == [FUNDS]
    assert answer.get_json()["balance"]["locked_in_orders"] == "2"


# --- price and size steps on sub-penny coins --------------------------------


@pytest.mark.parametrize(
    "symbol,tick,bid,stop,limit,sent",
    [
        ("AMP", "0.0000001", "0.0004588", 0.00045, 0.0004482, ("0.00045", "0.0004482")),
        ("AMP", "0.00001", "0.00046", 0.00045, 0.0004482, ("0.00045", "0.00043")),
        ("COTI", "0.000001", "0.005995", 0.00595, 0.0059262, ("0.00595", "0.005926")),
        ("COTI", "0.00001", "0.00600", 0.00595, 0.0059262, ("0.00595", "0.00592")),
        ("COTI", "0.0001", "0.0060", 0.00595, 0.0059262, ("0.0059", "0.0057")),
        ("LMTS", "0.00001", "0.01314", 0.0130, 0.012948, ("0.013", "0.01294")),
        ("LMTS", "0.0001", "0.0131", 0.0130, 0.012948, ("0.013", "0.0128")),
    ],
    ids=["AMP-real", "AMP", "COTI-real", "COTI", "COTI-coarse", "LMTS-real", "LMTS"],
)
def test_sub_penny_stops_keep_two_ticks_above_their_limit(
    desk, symbol, tick, bid, stop, limit, sent
):
    coin(
        desk,
        symbol,
        bid=bid,
        free="500000",
        price_increment=tick,
        quote_increment=tick,
        base_increment="1",
        base_min_size="1",
    )
    answer = ask_for(desk, base_size=250000.9, stop_price=stop, limit_price=limit)
    assert answer.status_code == 200, answer.get_json()
    terms = desk.posts[0][1]["order_configuration"]["stop_limit_stop_limit_gtc"]
    assert (terms["stop_price"], terms["limit_price"]) == sent
    assert terms["base_size"] == "250000"
    data = answer.get_json()
    assert data["limit_buffer"]["ticks"] >= 2
    assert not any("E" in str(v).upper() for v in (*sent, terms["base_size"]))


def test_a_lowered_limit_is_reported(desk):
    coin(desk, "AMP", bid="0.00046", free="500000", price_increment="0.00001")
    ticket = {"base_size": "250000", "stop_price": "0.00045"}
    data = ask_for(desk, **ticket, limit_price="0.0004482").get_json()
    assert data["adjustments"] == ["LIMIT_LOWERED_TO_KEEP_GAP"]
    assert data["limit_buffer"] == {
        "per_coin": "0.00002",
        "pct": 4.4444,
        "ticks": 2,
        "value": "5",
    }
    data = ask_for(desk, **ticket, limit_price="0.00042").get_json()
    assert data["adjustments"] == []
    assert data["warnings"] == ["WIDE_LIMIT_BUFFER"]


def test_every_snapped_stop_is_exact_ordered_and_under_the_market():
    bids = {"0.0000001": "0.0004588", "0.00001": "0.0132", "0.01": "119.89"}
    for tick_text, bid_text in bids.items():
        tick, bid = Decimal(tick_text), Decimal(bid_text)
        product = {
            "base_increment": "0.1",
            "price_increment": tick_text,
            "quote_min_size": "0",
        }
        for step in range(1, 400):
            stop = bid * (1 - Decimal(step) / 7919)
            limit = stop * (1 - Decimal(step % 9 + 1) / 100000)
            ticket = orders.Ticket("X", "protect", Decimal("12345.67"), limit, stop)
            out = orders._snap_ticket(ticket, product, bid)
            assert out.stop_price % tick == out.limit_price % tick == 0
            assert out.stop_price - out.limit_price >= 2 * tick
            assert out.limit_price <= limit and out.stop_price < bid
            assert abs(out.stop_price - stop) < tick
            assert out.base_size == Decimal("12345.6")


def test_rounding_a_stop_up_never_pushes_it_to_the_market(desk):
    coin(desk, "AMP", bid="0.00046", free="500000", price_increment="0.00001")
    data = ask_for(
        desk, base_size="250000", stop_price="0.000455", limit_price="0.00045"
    ).get_json()
    assert (data["stop_price"], data["limit_price"]) == ("0.00045", "0.00043")


def test_a_price_step_too_coarse_for_a_stop_is_refused(desk):
    coin(desk, "AMP", bid="0.00003", free="9000000", price_increment="0.00001")
    answer = ask_for(
        desk, base_size="9000000", stop_price="0.00002", limit_price="0.000019"
    )
    refused(answer, 422, "invalid_stop_price")
    assert answer.get_json()["price_increment"] == "0.00001"
    assert desk.posts == []


def test_a_limit_at_or_above_the_stop_is_not_quietly_widened(desk):
    coin(desk, "AMP", bid="0.00046", free="500000", price_increment="0.0000001")
    for limit in ("0.00045", "0.000451"):
        answer = ask_for(
            desk, base_size="250000", stop_price="0.00045", limit_price=limit
        )
        refused(answer, 422, "invalid_limit_price")


def test_a_trim_limit_never_rounds_down(desk):
    coin(desk, "AMP", bid="0.00046", free="500000", price_increment="0.00001")
    data = ask_for(desk, "trim", base_size="250000", limit_price="0.0004701").get_json()
    assert (data["limit_price"], data["limit_buffer"]) == ("0.00048", None)


def test_a_long_size_never_rounds_up_to_the_next_step():
    nearly_one = Decimal("0." + "9" * 40)
    step = Decimal("0.001")
    assert orders._snap(nearly_one, step, orders.ROUND_FLOOR) == Decimal("0.999")
    assert orders._snap(nearly_one, step, orders.ROUND_CEILING) == 1
    assert orders._positive("0." + "9" * 100) is None


def test_padded_increments_do_not_add_decimals():
    snapped = orders._snap(Decimal("0.123"), Decimal("0.0100"), orders.ROUND_FLOOR)
    assert orders._text(snapped) == "0.12"


def test_size_refusals_name_the_minimum(desk):
    coin(
        desk, "LMTS", bid="0.0131", free="500", base_increment="0.1", base_min_size="10"
    )
    answer = ask_for(desk, "trim", base_size="9.9", limit_price="0.02")
    refused(answer, 422, "size_too_small")
    assert answer.get_json()["min_base_size"] == "10"
    answer = ask_for(desk, "trim", base_size="30", limit_price="0.02")
    refused(answer, 422, "size_too_small")  # 60 cents
    assert answer.get_json()["min_order_value"] == "1"
    desk.listed["LMTS-USD"]["quote_max_size"] = "5"
    refused(
        ask_for(desk, "trim", base_size="500", limit_price="0.02"),
        422,
        "size_too_large",
    )


# --- which quote book, and whether it is open -------------------------------

CLOSED = [
    ("trading_disabled", True),
    ("is_disabled", True),
    ("cancel_only", True),
    ("view_only", True),
    ("post_only", True),
    ("auction_mode", True),
    ("status", "delisted"),
]


@pytest.mark.parametrize("field,value", CLOSED)
def test_a_closed_book_is_skipped_then_named(desk, field, value):
    desk.listed["BTC-USD"][field] = value
    assert desk.http.post(PREVIEW, json=PROTECT).get_json()["product_id"] == "BTC-USDC"
    desk.listed["BTC-USDC"][field] = value
    answer = desk.http.post(PREVIEW, json=PROTECT)
    refused(answer, 409, "market_unavailable")
    reason = value if field == "status" else field
    assert answer.get_json()["books"] == {"BTC-USD": reason, "BTC-USDC": reason}


@pytest.mark.parametrize("field,value", CLOSED)
def test_a_book_that_closes_after_the_preview_stops_the_submit(desk, field, value):
    ready = signed_off(desk)
    desk.listed["BTC-USD"][field] = value
    refused(submit(desk, ready), 409, "market_unavailable")
    assert desk.submits == []
    desk.listed["BTC-USD"] = desk.product()
    assert submit(desk, ready).status_code == 200


def test_a_new_sell_uses_the_book_its_open_sells_use(desk):
    ticket = {"base_size": "1", "stop_price": "112", "limit_price": "111"}
    coin(desk, "QNT", bid="119.89", free="5")
    assert ask_for(desk, **ticket).get_json()["product_id"] == "QNT-USD"
    qnt(desk)
    assert ask_for(desk, **ticket).get_json()["product_id"] == "QNT-USDC"
    asked = ask_for(desk, **ticket, product_id="QNT-USD").get_json()
    assert asked["product_id"] == "QNT-USD"
    desk.listed["QNT-USDC"]["cancel_only"] = True
    assert ask_for(desk, **ticket).get_json()["product_id"] == "QNT-USD"


def test_an_asked_for_book_is_never_swapped(desk):
    desk.listed["BTC-USDC"]["cancel_only"] = True
    answer = desk.http.post(PREVIEW, json={**PROTECT, "product_id": "btc-usdc"})
    refused(answer, 409, "market_unavailable")
    for other in ("ETH-USD", "BTC-EUR", "BTC-PERP-INTX"):
        answer = desk.http.post(PREVIEW, json={**PROTECT, "product_id": other})
        refused(answer, 400, "invalid_request")
    assert desk.posts == []


@pytest.mark.parametrize(
    "bid,ask,age",
    [
        ("100", "100.1", 61),
        ("100", "100.1", -30),  # a clock that cannot be trusted
        ("100.2", "100.1", 0),  # crossed
        ("0", "100.1", 0),  # nobody is bidding
    ],
)
def test_a_quote_that_cannot_be_trusted_stops_both_steps(desk, bid, ask, age):
    ready = signed_off(desk)
    desk.bid, desk.ask = bid, ask
    desk.quote_time = lambda: datetime.now(timezone.utc) - timedelta(seconds=age)
    refused(desk.http.post(PREVIEW, json=PROTECT), 409, "stale_price")
    refused(submit(desk, ready), 409, "stale_price")
    assert desk.submits == []


# --- one sign-off, one order ------------------------------------------------


def race(desk, bodies):
    """Submit every body at the same moment, against a slow Coinbase."""
    gate = threading.Barrier(len(bodies))

    def slow(body):
        time.sleep(0.15)
        return desk.place(body)

    desk.submit_answers = [slow] * len(bodies)

    def click(body):
        with backend_app.app.test_client() as http:
            gate.wait(timeout=10)
            answer = http.post(SUBMIT, json=body)
            return answer.status_code, answer.get_json()

    with ThreadPoolExecutor(len(bodies)) as pool:
        return list(pool.map(click, bodies))


def test_clicks_racing_on_one_preview_place_one_order(desk):
    ready = signed_off(desk)
    answers = race(desk, [ready] * 8)
    assert len(desk.submits) == 1
    won = [data for status, data in answers if status == 200]
    lost = [data["code"] for status, data in answers if status != 200]
    assert {data["order_id"] for data in won} == {"order-1"}
    assert set(lost) <= {"submit_in_progress"} and len(won) + len(lost) == 8


def test_two_tabs_racing_on_the_same_coin_place_one_order(desk):
    small = {**TRIM, "base_size": "0.5"}
    answers = race(desk, [signed_off(desk, small) for _ in range(4)])
    assert len(desk.submits) == 1
    codes = {data.get("code") for status, data in answers if status != 200}
    assert codes <= {"submit_in_progress", "preview_superseded"}


def lost_but_placed(desk):
    def answer(body):
        desk.place(body)
        return requests.Timeout("slow")

    return answer


def test_a_timeout_after_the_order_was_placed_is_found(desk):
    ready = signed_off(desk)
    desk.submit_answers = [lost_but_placed(desk)]
    answer = submit(desk, ready)
    data = answer.get_json()
    assert answer.status_code == 200, data
    assert (data["status"], data["order_id"]) == ("submitted", "order-1")
    assert (data["reconciled"], data["venue_status"]) == (True, "OPEN")
    assert submit(desk, ready).get_json() == {**data, "replayed": True}
    assert len(desk.submits) == len(desk.open_orders) == 1


def test_the_audit_log_spells_numbers_out(desk, caplog):
    coin(desk, "AMP", bid="0.0004588", free="500000", price_increment="0.0000001")
    ticket = {"stop_price": 0.00045, "limit_price": 0.0004482}
    ready = ids(ask_for(desk, base_size=250000, **ticket))
    with caplog.at_level("INFO", logger=orders.log.name):
        assert submit(desk, ready).status_code == 200
    line = next(m for m in caplog.messages if "sending" in m)
    assert "size=250000 limit=0.0004482 stop=0.00045 " in line


def duplicate(body):
    failure = {"error": "DUPLICATE_CLIENT_ORDER_ID", "message": "Already used"}
    return Response({"success": False, "error_response": failure})


def test_a_duplicate_id_answer_means_the_order_exists(desk, monkeypatch):
    ready = signed_off(desk)

    def placed_then_duplicate(body):
        desk.place(body)
        return duplicate(body)

    desk.submit_answers = [placed_then_duplicate]
    with monkeypatch.context() as patch:
        patch.setattr(orders.CoinbaseOrderClient, "find_sell", lambda *a: 1 / 0)
        answer = submit(desk, ready)
        refused(answer, 502, "order_outcome_unknown")
        assert answer.get_json()["status"] == "unknown"  # never "rejected"
    assert submit(desk, ready).get_json()["order_id"] == "order-1"
    assert len(desk.submits) == 1


@pytest.fixture
def lost(desk):
    """An order whose answer was lost and which is not on Coinbase's list."""
    desk.ready = signed_off(desk, TRIM)
    desk.submit_answers = [requests.Timeout("slow")]
    refused(submit(desk, desk.ready), 502, "order_outcome_unknown")
    desk.record = orders._PREVIEWS[desk.ready["preview_id"]]
    return desk


def test_refreshing_after_a_lost_answer_cannot_sell_twice(lost):
    refused(lost.http.post(PREVIEW, json=TRIM), 409, "order_unresolved")
    assert len(lost.submits) == 1
    # Another coin is not held up.
    coin(lost, "QNT", bid="119.89", free="5")
    trim = {"base_size": "1", "limit_price": "130"}
    assert ask_for(lost, "trim", **trim).status_code == 200


def test_a_lost_order_that_turns_up_is_reported_before_a_new_preview(lost):
    lost.place(lost.submits[0])
    answer = lost.http.post(PREVIEW, json=TRIM)
    refused(answer, 409, "earlier_order_placed")
    assert answer.get_json()["order"]["order_id"] == "order-1"
    again = lost.http.post(PREVIEW, json=TRIM)  # now a deliberate second order
    assert again.status_code == 200
    assert again.get_json()["balance"]["locked_in_orders"] == "0.5"


def test_an_expired_preview_still_finds_its_lost_order(lost):
    lost.record.expires_at = time.monotonic() - 1
    lost.place(lost.submits[0])
    assert submit(lost, lost.ready).get_json()["order_id"] == "order-1"
    assert len(lost.submits) == 1


def test_an_order_coinbase_never_saw_frees_the_coin_after_a_minute(lost):
    lost.record.expires_at = time.monotonic() - 1
    lost.record.sent_at = time.monotonic() - orders.RECONCILE_GRACE_SECONDS + 5
    refused(submit(lost, lost.ready), 502, "order_outcome_unknown")
    lost.record.sent_at -= 6
    refused(submit(lost, lost.ready), 409, "order_not_placed")
    assert lost.http.post(PREVIEW, json=TRIM).status_code == 200
    assert len(lost.submits) == 1


def test_a_short_list_never_proves_an_order_is_missing(lost, monkeypatch):
    lost.record.sent_at -= orders.RECONCILE_GRACE_SECONDS + 1
    monkeypatch.setattr(
        orders.CoinbaseOrderClient, "find_sell", lambda *a: (None, False)
    )
    refused(lost.http.post(PREVIEW, json=TRIM), 409, "order_unresolved")


def test_a_lost_order_that_failed_is_a_rejection(lost):
    lost.place(lost.submits[0])
    lost.open_orders[0].update(status="FAILED", reject_reason="LIMIT_TOO_FAR")
    answer = submit(lost, lost.ready)
    refused(answer, 422, "venue_rejected")
    assert answer.get_json()["errors"] == ["LIMIT_TOO_FAR"]


def test_an_unconfirmed_order_is_never_forgotten(lost):
    lost.record.expires_at = time.monotonic() - orders.RESULT_RETENTION_SECONDS - 1
    coin(lost, "QNT", bid="119.89", free="5")
    trim = {"base_size": "1", "limit_price": "130"}
    assert ask_for(lost, "trim", **trim).status_code == 200  # runs the cleanup
    assert lost.record in orders._PREVIEWS.values()


def test_the_order_lookup_asks_for_every_state_and_checks_the_id(desk, monkeypatch):
    asked = []

    def pages(self, path, field, **options):
        asked.append((path, options["filters"]))
        found = [{"client_order_id": "other"}, {"client_order_id": "MINE"}]
        return portfolio_mode.PageResult(found)

    monkeypatch.setattr(orders.CoinbaseOrderClient, "_pages", pages)
    client = orders.CoinbaseOrderClient("key", "test", http_session=desk)
    since = datetime(2026, 12, 24, 15, 5, tzinfo=timezone.utc).timestamp()
    assert client.find_sell("mine", since) == ({"client_order_id": "MINE"}, True)
    path, filters = asked[0]
    assert path.endswith("/orders/historical/batch")
    # No status filter: a stop that already filled must be found as well.
    assert filters == {"order_side": "SELL", "start_date": "2026-12-24T15:00:00Z"}


def test_an_order_makes_older_previews_of_that_coin_useless(desk):
    first, second = signed_off(desk, TRIM), signed_off(desk, TRIM)
    assert submit(desk, first).status_code == 200
    refused(submit(desk, second), 409, "preview_superseded")
    assert len(desk.submits) == 1


def test_a_preview_that_was_loading_while_an_order_went_out_is_void(desk, monkeypatch):
    first = signed_off(desk, TRIM)
    send = orders.CoinbaseOrderClient.send

    def slow_preview(self, path, body):
        if path == orders.PREVIEW_PATH:
            monkeypatch.setattr(orders.CoinbaseOrderClient, "send", send)
            assert submit(desk, first).status_code == 200
        return send(self, path, body)

    monkeypatch.setattr(orders.CoinbaseOrderClient, "send", slow_preview)
    refused(desk.http.post(PREVIEW, json=TRIM), 409, "preview_superseded")


@pytest.mark.parametrize("status", [302, 408, 409, 425, 499, 500, 503])
def test_an_unclear_http_answer_is_an_unknown_outcome(desk, status):
    ready = signed_off(desk)
    desk.submit_answers = [Response({}, status=status)]
    refused(submit(desk, ready), 502, "order_outcome_unknown")


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422, 429])
def test_a_clear_http_refusal_is_final_and_says_why(desk, status):
    ready = signed_off(desk)
    body = {"error": "INVALID_ARGUMENT", "message": "bad size"}
    desk.submit_answers = [Response(body, status=status)]
    for _ in range(2):
        answer = submit(desk, ready)
        refused(answer, 502, "coinbase_rejected")
        assert answer.get_json()["errors"] == ["INVALID_ARGUMENT", "bad size"]
    assert len(desk.submits) == 1


def test_a_crash_after_sending_is_an_unknown_outcome(desk):
    ready = signed_off(desk)
    desk.submit_answers = [RuntimeError("bug")]
    refused(submit(desk, ready), 502, "order_outcome_unknown")
    assert orders._PREVIEWS[ready["preview_id"]].state == "unknown"


def test_a_key_that_cannot_sign_sends_nothing_and_says_so(desk, monkeypatch):
    ready = signed_off(desk)

    def jwt(self, method, path):
        if method == "POST":
            raise ValueError("bad key")
        return "test"

    monkeypatch.setattr(orders.CoinbaseOrderClient, "_jwt", jwt)
    refused(submit(desk, ready), 503, "coinbase_key_error")
    assert desk.submits == []
    # Not "unknown", so the coin is free for a new order straight away.
    refused(desk.http.post(PREVIEW, json=PROTECT), 503, "coinbase_key_error")
