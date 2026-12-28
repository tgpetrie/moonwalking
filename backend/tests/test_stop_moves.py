"""One resting stop moved up on Coinbase. Every Coinbase answer is a local fake.

When a stop moves is in test_moving_stops.py. This is about a single change: the
only order it may touch, the numbers it may send, and what every answer means.
"""

from decimal import Decimal

import pytest
import requests

import app as backend_app
import coinbase_orders as orders
import portfolio_mode

from .test_coinbase_orders import (  # noqa: F401  (desk is a fixture)
    OWNER,
    Response,
    desk,
)
from .test_coinbase_orders_adversarial import resting

D = Decimal


def terms(stop, limit, size="2"):
    return orders.Terms(D(size), D(stop), D(limit))


OLD = terms("90", "89.64")
NEW = terms("94", "93.62")


@pytest.fixture
def stop(desk):  # noqa: F811
    """A stop on all of the coin at 90, with the price at 100."""
    order = resting("BTC-USD", "2", stop="90", limit="89.64")
    order["order_id"] = "stop-1"
    desk.open_orders = [order]
    desk.balance, desk.held = "0", "2"
    return order


def shown(order):
    return order["order_configuration"]["stop_limit_stop_limit_gtc"]


def move(new=NEW, known=(OLD,), order_id="stop-1"):
    return orders.raise_stop(OWNER, order_id, list(known), new)


def client():
    return orders._order_client()


def planned(target):
    """What a stop at ``target`` would be, from the market as it is now."""
    found = orders.read_stop(client(), "stop-1")
    return orders.plan_raise(found.terms, orders.look_at(client(), found), D(target))


def refusal(answer, code):
    payload, status = answer
    assert status != 200 and payload["code"] == code, payload
    return payload["error"]


# --- a move that works ------------------------------------------------------


def test_a_move_changes_the_order_in_place(desk, stop):  # noqa: F811
    payload, status = move()
    assert (status, payload["status"], payload["confirmed"]) == (200, "moved", True)
    assert (payload["stop_price"], payload["limit_price"]) == ("94", "93.62")
    # The same order, the same size, and nothing else was sent.
    assert desk.posts == [
        (
            orders.EDIT_PATH,
            {
                "order_id": "stop-1",
                "price": "93.62",
                "size": "2",
                "stop_price": "94",
            },
        )
    ]
    assert shown(stop)["stop_price"] == "94"


def test_the_page_reads_open_orders_again_after_a_move(
    desk, stop, monkeypatch  # noqa: F811
):
    forgotten = []
    monkeypatch.setattr(orders, "_forget_intel", forgotten.append)
    move()
    assert forgotten == [OWNER["id"]]


def test_the_numbers_come_from_the_target_in_price_steps(desk, stop):  # noqa: F811
    assert planned("94.808") == terms("94.8", "94.42")
    desk.listed["BTC-USD"]["quote_increment"] = "0.5"
    # Down to the step, never up, and the limit at least two steps under it.
    assert planned("94.8") == terms("94.5", "93.5")
    assert desk.posts == []


def test_a_thinner_market_never_lowers_what_the_owner_keeps(desk, stop):  # noqa: F811
    desk.listed["BTC-USD"]["approximate_quote_24h_volume"] = "1000"
    # 1.5% under 90.5 would be 89.14, less than the limit that rests there now. One
    # step above that one, so that no two moves look the same.
    assert planned("90.5") == terms("90.5", "89.65")


def test_a_limit_right_under_its_stop_waits_for_a_bigger_rise(desk, stop):  # noqa: F811
    shown(stop)["limit_price"] = "90"
    # The limit has to go up too, and stay two steps under the stop.
    with pytest.raises(orders.OrderError) as error:
        planned("90.02")
    assert error.value.code == "stop_high_enough"
    assert planned("90.03") == terms("90.03", "90.01")
    assert planned("94") == terms("94", "93.62")


# --- what may be moved ------------------------------------------------------


def edit(limit, size="2", at="2026-12-28T10:00:31Z"):
    """An edit as Coinbase lists it: without the stop."""
    return {"price": limit, "size": size, "replace_accept_timestamp": at}


def _other_type(order):
    order["order_configuration"] = {"stop_limit_stop_limit_gtd": shown(order)}


def _bracket(order):
    order["order_configuration"] = {
        "trigger_bracket_gtc": {
            "base_size": "2",
            "limit_price": "150",
            "stop_trigger_price": "90",
        }
    }


@pytest.mark.parametrize(
    "change, code",
    [
        (lambda o: o.update(side="BUY"), "stop_not_movable"),
        (_other_type, "stop_not_movable"),
        (_bracket, "stop_not_movable"),
        (
            lambda o: shown(o).update(stop_direction="STOP_DIRECTION_STOP_UP"),
            "stop_not_movable",
        ),
        (lambda o: o.update(product_id="BTC-31JAN27-CDE"), "stop_not_movable"),
        (lambda o: o.update(product_id="BTC-EUR"), "stop_not_movable"),
        (lambda o: shown(o).pop("base_size"), "stop_not_movable"),
        (lambda o: o.update(status="FILLED"), "stop_sold"),
        (lambda o: o.update(status="CANCELLED"), "stop_cancelled"),
        (lambda o: o.update(status="EXPIRED"), "stop_cancelled"),
        (lambda o: o.update(trigger_status="STOP_TRIGGERED"), "stop_reached"),
        (lambda o: o.update(filled_size="0.5"), "stop_reached"),
        (lambda o: o.update(pending_cancel=True), "stop_busy"),
        (lambda o: o.update(status="PENDING"), "stop_busy"),
        # Raised, lowered or resized by hand on Coinbase.
        (lambda o: shown(o).update(stop_price="95", limit_price="94"), "stop_changed"),
        (lambda o: shown(o).update(stop_price="80", limit_price="79"), "stop_changed"),
        (lambda o: shown(o).update(stop_price="89.8"), "stop_changed"),
        (lambda o: shown(o).update(limit_price="85"), "stop_changed"),
        (lambda o: shown(o).update(base_size="1"), "stop_changed"),
        # The same, when Coinbase lists the edit but shows the order as it began.
        (lambda o: o.update(edit_history=[edit("94", "2")]), "stop_changed"),
        (lambda o: o.update(edit_history=[edit("89.64", "1")]), "stop_changed"),
    ],
)
def test_only_an_untouched_plain_stop_is_moved(desk, stop, change, code):  # noqa: F811
    change(stop)
    refusal(move(), code)
    assert desk.posts == []


@pytest.mark.parametrize("order_id", ["", None, "a/b", "../fills", "x" * 65, "a b"])
def test_an_odd_order_id_never_reaches_coinbase(desk, stop, order_id):  # noqa: F811
    refusal(move(order_id=order_id), "invalid_request")
    assert desk.posts == [] and not any("historical" in p for p in desk.gets)


def test_an_order_coinbase_does_not_show_is_not_moved(desk, stop):  # noqa: F811
    refusal(move(order_id="stop-2"), "coinbase_unavailable")
    stop["order_id"] = "stop-3"
    desk.order = lambda order_id: stop  # an answer about another order
    refusal(move(), "coinbase_unavailable")
    assert desk.posts == []


def test_the_open_order_list_says_which_stops_can_move(desk, stop):  # noqa: F811
    other = resting("BTC-USD", "1", limit="150")
    gtd = resting("BTC-USD", "0.5", stop="80", limit="79")
    _other_type(gtd)
    desk.open_orders += [other, gtd]
    sells, known = orders._open_sells(client(), "BTC")
    assert known and [s["movable"] for s in sells] == [True, False, False]


# --- the numbers ------------------------------------------------------------


@pytest.mark.parametrize(
    "new, code",
    [
        (terms("90", "89.64"), "stop_high_enough"),
        (terms("89", "88.64"), "stop_high_enough"),
        # The limit has to go up as well, not only the stop.
        (terms("94", "89"), "stop_high_enough"),
        (terms("94", "89.64"), "stop_high_enough"),
        (terms("94.005", "93.62"), "numbers_changed"),
        (terms("94", "93.99"), "numbers_changed"),
        (terms("94", "94.5"), "numbers_changed"),
        # 0.4% under 100 is as close as any stop may start.
        (terms("99.61", "99.2"), "price_too_near"),
        (terms("101", "100"), "price_too_near"),
    ],
)
def test_only_a_higher_stop_with_room_under_the_price_is_sent(
    desk, stop, new, code  # noqa: F811
):
    refusal(move(new), code)
    assert desk.posts == []


@pytest.mark.parametrize("size", ["1", "3"])
def test_a_move_never_changes_the_size(desk, stop, size):  # noqa: F811
    with pytest.raises(ValueError):
        move(terms("94", "93.62", size))
    assert desk.posts == []


def test_the_app_price_counts_as_much_as_the_bid(desk, stop):  # noqa: F811
    backend_app.last_current_prices["data"]["BTC-USD"] = 94.1
    refusal(move(), "price_too_near")
    backend_app.last_current_prices["timestamp"] = 1
    refusal(move(), "stale_price")
    assert desk.posts == []


def test_a_closed_market_moves_nothing(desk, stop):  # noqa: F811
    desk.listed["BTC-USD"]["trading_disabled"] = True
    refusal(move(), "market_unavailable")
    assert desk.posts == []


# --- the gates --------------------------------------------------------------


@pytest.mark.parametrize(
    "ask", [move, lambda: orders.can_raise(OWNER, "stop-1", [OLD])]
)
def test_every_move_passes_the_same_gates_as_an_order(
    desk, stop, monkeypatch, ask  # noqa: F811
):
    monkeypatch.setenv("ENABLE_LIVE_COINBASE_ORDERS", "false")
    refusal(ask(), "live_orders_disabled")
    monkeypatch.setenv("ENABLE_LIVE_COINBASE_ORDERS", "true")
    monkeypatch.setenv("ACCOUNT_OWNER_EMAIL", "other@example.test")
    refusal(ask(), "orders_owner_only")
    monkeypatch.setenv("ACCOUNT_OWNER_EMAIL", OWNER["email"])
    assert desk.gets == []
    desk.permissions["can_trade"] = False
    refusal(ask(), "trade_permission_missing")
    desk.permissions.update(can_trade=True, can_transfer=True)
    refusal(ask(), "unsafe_coinbase_permissions")
    assert desk.posts == []


def test_the_client_has_no_way_to_cancel(desk):  # noqa: F811
    for path in (
        "/api/v3/brokerage/orders/batch_cancel",
        "/api/v3/brokerage/orders/close_position",
        "/api/v3/brokerage/portfolios/move_funds",
    ):
        with pytest.raises(ValueError):
            client().send(path, {})
    assert desk.posts == []


# --- what Coinbase's answers mean -------------------------------------------


def reason(name, **extra):
    return {"success": False, "errors": [{"edit_failure_reason": name, **extra}]}


@pytest.mark.parametrize(
    "answer, code, errors",
    [
        *(
            (reason(name), "stop_not_movable", [name])
            for name in sorted(orders.UNMOVABLE)
        ),
        (
            reason("INVALID_EDITED_STOP_PRICE"),
            "move_refused",
            ["INVALID_EDITED_STOP_PRICE"],
        ),
        # The reason can come in the second field, next to an empty first one.
        (
            reason(
                "UNKNOWN_EDIT_ORDER_FAILURE_REASON",
                preview_failure_reason="PREVIEW_INVALID_STOP_PRICE",
            ),
            "move_refused",
            ["PREVIEW_INVALID_STOP_PRICE"],
        ),
        (
            {
                "success": False,
                "error_response": {
                    "edit_order_failure_reason": "ORDER_EDIT_ORDER_TYPE_NOT_SUPPORTED"
                },
            },
            "stop_not_movable",
            ["ORDER_EDIT_ORDER_TYPE_NOT_SUPPORTED"],
        ),
        ({"success": False}, "move_refused", ["UNKNOWN_EDIT_FAILURE_REASON"]),
        ({"success": False, "errors": []}, "move_refused", None),
    ],
)
def test_a_refused_move_leaves_the_old_stop(
    desk, stop, answer, code, errors  # noqa: F811
):
    desk.edit_answers = [answer]
    payload, status = move()
    assert (status, payload["code"]) == (409, code)
    assert errors is None or payload["errors"] == errors
    assert shown(stop)["stop_price"] == "90"
    assert len(desk.posts) == 1  # not tried again, not replaced


def test_a_refused_request_is_reported(desk, stop):  # noqa: F811
    desk.edit_answers = [Response({"error": "INVALID_ARGUMENT"}, status=400)]
    payload, status = move()
    assert (status, payload["code"]) == (502, "coinbase_rejected")
    assert payload["errors"] == ["INVALID_ARGUMENT"]


def test_the_same_change_again_is_not_a_failure(desk, stop):  # noqa: F811
    desk.edit_answers = [reason(orders.SAME_EDIT)]
    payload, status = move()
    assert (status, payload["confirmed"]) == (200, True)


@pytest.mark.parametrize(
    "answer",
    [
        requests.Timeout("slow"),
        Response({}, status=500),
        Response({}, status=200),
        Response(ValueError("not json")),
    ],
)
@pytest.mark.parametrize("arrived", [True, False])
def test_a_lost_answer_is_settled_by_looking(desk, stop, answer, arrived):  # noqa: F811
    def lose(body):
        if arrived:
            desk.edit(body)
        return answer

    desk.edit_answers = [lose]
    payload, status = move()
    if arrived:
        assert (status, payload["confirmed"]) == (200, True)
    else:
        assert (status, payload["code"]) == (502, orders.UNKNOWN_OUTCOME)
        assert payload["status"] == "unknown"
        assert "$90 or $94" in payload["error"]
    assert len(desk.edits) == 1


def test_a_change_coinbase_took_but_does_not_show_yet(desk, stop):  # noqa: F811
    desk.edit_answers = [{"success": True, "errors": []}]
    payload, status = move()
    assert (status, payload["confirmed"]) == (200, False)


def test_an_edited_order_may_go_on_showing_its_first_terms(desk, stop):  # noqa: F811
    stop["edit_history"] = [edit("93.62"), edit("91.6", at="2026-12-28T04:00:31Z")]
    found = orders.read_stop(client(), "stop-1", [OLD, NEW])
    assert (found.terms, found.exact) == (NEW, False)
    # A stop above ours is not an old one: someone raised it by hand.
    shown(stop)["stop_price"] = "95"
    with pytest.raises(orders.OrderError) as error:
        orders.read_stop(client(), "stop-1", [OLD, NEW])
    assert error.value.code == "stop_changed"
    # A change that is still going through counts too.
    shown(stop)["stop_price"] = "90"
    stop["edit_history"] = []
    stop["current_pending_replace"] = edit("93.62")
    assert orders.read_stop(client(), "stop-1", [OLD, NEW]).terms == NEW
    # Once Coinbase shows the new terms themselves, nothing has to be guessed.
    shown(stop).update(stop_price="94", limit_price="93.62")
    assert orders.read_stop(client(), "stop-1", [OLD, NEW]).exact is True


def test_a_stop_edited_by_hand_whose_trigger_is_unclear_is_left_alone(
    desk, stop  # noqa: F811
):
    # Coinbase shows the order as it began, and an edit without its stop.
    stop["edit_history"] = [edit("93")]
    with pytest.raises(orders.OrderError) as error:
        orders.read_stop(client(), "stop-1")
    assert error.value.code == "stop_changed"
    shown(stop).update(stop_price="93.4", limit_price="93")
    assert orders.read_stop(client(), "stop-1").terms == terms("93.4", "93")


# --- asking first -----------------------------------------------------------


def test_coinbase_can_be_asked_without_changing_anything(desk, stop):  # noqa: F811
    payload, status = orders.can_raise(OWNER, "stop-1", [OLD])
    assert (status, payload["status"]) == (200, "movable")
    # One price step up, and only on the path that simulates.
    assert desk.posts == [
        (
            orders.EDIT_PREVIEW_PATH,
            {
                "order_id": "stop-1",
                "price": "89.65",
                "size": "2",
                "stop_price": "90.01",
            },
        )
    ]
    assert shown(stop)["stop_price"] == "90"


def test_a_no_to_the_question_says_why(desk, stop):  # noqa: F811
    name = "ONLY_LIMIT_ORDER_EDITS_SUPPORTED"
    desk.edit_preview = {"errors": [{"edit_failure_reason": name}]}
    payload, status = orders.can_raise(OWNER, "stop-1", [OLD])
    assert (status, payload["code"]) == (409, "stop_not_movable")
    assert payload["errors"] == [name]
    desk.edit_preview = requests.Timeout("slow")
    refusal(orders.can_raise(OWNER, "stop-1", [OLD]), "coinbase_unavailable")


def test_one_order_is_read_with_a_get(desk, stop):  # noqa: F811
    reader = portfolio_mode.CoinbaseAdvancedTradeClient
    assert not hasattr(reader, "send")
    move()
    assert "/api/v3/brokerage/orders/historical/stop-1" in desk.gets
