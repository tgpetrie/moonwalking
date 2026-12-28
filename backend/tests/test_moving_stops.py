"""Stops that follow their coin up. Every Coinbase answer is a local fake, and an
hour passes when a test says so.

What a single move may send, and what each answer to it means, is in
test_stop_moves.py.
"""

from decimal import Decimal
from pathlib import Path
import random
import sys
import threading
from types import SimpleNamespace

import numpy as np
import pytest
import requests

import app as backend_app
import coinbase_orders as orders
import holdings_brief
import moving_stops
import portfolio_mode

from .test_coinbase_orders import OWNER, Response, desk, refused  # noqa: F401
from .test_coinbase_orders_adversarial import resting
from .test_stop_moves import edit, reason, shown

LIST = "/api/portfolio/stops/moving"
ON = f"{LIST}/on"
OFF = f"{LIST}/off"
HOUR = 3600
TEN = 497_602 * HOUR  # 10:00 UTC on some day


class Tape:
    """One coin at 100 with a stop at 90, hour after hour. The server looks at it
    40 seconds after each hour closed."""

    def __init__(self, venue):
        self.venue, self.http = venue, venue.http
        self.now, self.hour = TEN + 20 * 60, TEN
        self.candles, self.down, self.fetched = [], False, 0
        self.told, self.telegram = [], True

    def fetch(self, symbol):
        self.fetched += 1
        return None if self.down else self.candles[::-1]

    def send(self, text):
        if not self.telegram:
            return False, "network:URLError"
        self.told.append(text)
        return True, "sent"

    def price(self, value):
        self.venue.bid = self.venue.ask = str(value)
        backend_app.last_current_prices["data"]["BTC-USD"] = float(value)

    def close(self, close, low=None, *, then=None, look=True):
        """An hour that closed at ``close``. ``then`` is the price right after."""
        self.candles.append([self.hour, low or close, close, close, close, 1])
        self.hour += HOUR
        self.price(then or close)
        self.now = self.hour + 40
        if look:
            moving_stops.tick(self.now)

    def wait(self, seconds):
        self.now += seconds
        moving_stops.tick(self.now)

    def on(self, *, live=True, order_id="stop-1"):
        return self.http.post(ON, json={"order_id": order_id, "live": live})

    @property
    def stops(self):
        return self.http.get(LIST).get_json()["stops"]

    @property
    def one(self):
        (stop,) = self.stops
        return stop

    @property
    def events(self):
        """The history, oldest first."""
        return [e["event"] for e in self.http.get(LIST).get_json()["log"]][::-1]

    @property
    def rests_at(self):
        return shown(self.venue.order("stop-1"))["stop_price"]


@pytest.fixture
def tape(desk, monkeypatch, tmp_path):  # noqa: F811
    order = resting("BTC-USD", "2", stop="90", limit="89.64")
    order["order_id"] = "stop-1"
    desk.open_orders, desk.balance, desk.held = [order], "0", "2"
    tape = Tape(desk)
    monkeypatch.setenv(moving_stops.SWITCH, "1")
    clock = SimpleNamespace(
        time=lambda: tape.now, time_ns=lambda: int(tape.now * 10**9)
    )
    monkeypatch.setattr(moving_stops, "time", clock)
    monkeypatch.setattr(moving_stops, "_WOKE", 0.0)
    monkeypatch.setattr(moving_stops, "_candles", tape.fetch)
    store = holdings_brief.HoldingsBriefStore(tmp_path / "brief.db")
    monkeypatch.setattr(holdings_brief, "get_store", lambda: store)
    monkeypatch.setattr(
        moving_stops, "get_user", lambda i: dict(OWNER) if i == OWNER["id"] else None
    )
    reader = portfolio_mode.CoinbaseAdvancedTradeClient
    monkeypatch.setattr(reader, "_jwt", lambda *a: "test")
    monkeypatch.setattr(
        moving_stops, "_read_client", lambda: reader("key", "test", http_session=desk)
    )
    monkeypatch.setattr(
        moving_stops,
        "sender",
        SimpleNamespace(configured=lambda: True, send_html=tape.send),
    )
    return tape


@pytest.fixture
def live(tape):
    assert tape.on().status_code == 200
    tape.venue.posts.clear()
    return tape


@pytest.fixture
def practice(tape):
    assert tape.on(live=False).status_code == 200
    return tape


# --- when a stop moves ------------------------------------------------------


def test_an_hour_that_closes_higher_takes_the_stop_with_it(live):
    live.close("104")
    # Still 10% under the high, and the limit the usual 0.4% under the stop.
    assert live.venue.edits == [("93.6", "93.22", "2")]
    live.close("106.5")
    assert live.venue.edits[1:] == [("95.85", "95.46", "2")]
    stop = live.one
    assert (stop["stop_price"], stop["resting_stop"]) == ("95.85", "95.85")
    assert (stop["high"], stop["distance_pct"], stop["moves"]) == ("106.5", 10.0, 2)
    assert (stop["state"], stop["live"], stop["note"]) == ("on", True, None)
    assert live.events == ["on", "moved", "moved"]
    # It is the same order all along, and nothing else was sent.
    assert {path for path, _ in live.venue.posts} == {orders.EDIT_PATH}
    assert len(live.venue.open_orders) == 1


def test_a_price_inside_the_hour_moves_nothing(live):
    live.price("130")
    live.venue.gets.clear()
    for _ in range(40):
        live.wait(60)
    # Not even a request goes out before the hour has closed.
    assert (live.venue.gets, live.venue.posts, live.fetched) == ([], [], 0)
    live.close("99")
    assert live.venue.posts == [] and live.one["high"] == "100"


def test_a_stop_never_moves_down(live):
    live.close("110")
    for close in ("108", "100.5", "105", "110"):
        live.close(close)
    assert live.venue.edits == [("99", "98.6", "2")]
    assert live.rests_at == "99"


def test_small_rises_are_saved_up_for_one_move(live):
    # A fifth of the distance: 10% under the high waits for a 2% rise.
    assert live.one["moves_above"] == 102
    live.close("101")
    live.close("101.99")
    assert live.venue.posts == []
    live.close("102")
    assert live.venue.edits == [("91.8", "91.43", "2")]


@pytest.mark.parametrize(
    "then, stop, high",
    [
        # Still above where the stop goes: it counts from the hourly close.
        ("118", "117", "130"),
        # Already below. Counted from the price of now, the stop still moves up.
        ("112", "100.8", "112"),
        # Less than a move's worth above the old stop.
        ("101", "90", "101"),
        ("85", "90", "85"),
    ],
)
def test_a_price_that_already_fell_back_counts_from_where_it_is(live, then, stop, high):
    live.close("130", then=then)
    assert (live.rests_at, live.one["high"]) == (stop, high)
    assert live.one["state"] == "on"


def test_a_spike_does_not_hold_the_stop_back_later(live):
    live.close("130", then="101")
    live.close("105")
    assert live.rests_at == "94.5"


def test_each_hour_is_looked_at_once(live):
    live.close("104")
    asked = len(live.venue.gets), live.fetched
    for _ in range(50):
        live.wait(60)
    assert (len(live.venue.gets), live.fetched) == asked
    assert len(live.venue.edits) == 1


def test_a_quiet_hour_only_checks_that_the_stop_still_rests(live):
    live.venue.gets.clear()
    live.close("100")
    assert live.venue.gets == ["/api/v3/brokerage/orders/historical/stop-1"]


def test_hours_missed_while_the_server_was_off_are_caught_up_in_one_move(live):
    for close in ("104", "115", "111"):
        live.close(close, look=False)
    live.wait(0)
    assert live.venue.edits == [("103.5", "103.08", "2")]
    assert live.one["high"] == "115"


@pytest.mark.parametrize(
    "stop, limit, close, moved",
    [("10", "9.96", "120", "12"), ("99.9", "99.5", "101", "100.59")],
)
def test_very_wide_and_very_close_stops_follow_too(tape, stop, limit, close, moved):
    shown(tape.venue.order("stop-1")).update(stop_price=stop, limit_price=limit)
    assert tape.on().status_code == 200
    tape.close(close)
    assert tape.rests_at == moved


@pytest.mark.parametrize("stop, limit", [("90000", "89640"), ("97000", "96610")])
def test_the_study_replays_the_rule_that_ships(tape, monkeypatch, stop, limit):
    """docs/PORTFOLIO_MODE.md quotes scripts/calibration/moving_tiers.py."""
    scripts = Path(__file__).resolve().parents[2] / "scripts" / "calibration"
    monkeypatch.setattr(sys, "path", [str(scripts), *sys.path])
    from moving_tiers import follow, moves_made

    start = 100_000.0  # high enough that Coinbase's price steps decide nothing
    tape.price(start)
    shown(tape.venue.order("stop-1")).update(stop_price=stop, limit_price=limit)
    assert tape.on().status_code == 200
    rng, price, closes, opens, stops = random.Random(1), start, [], [start], []
    while len(closes) < 40:
        stops.append(float(tape.rests_at))
        close, back = price * (1 + rng.gauss(0.005, 0.015)), 0
        if len(closes) % 7 == 6:  # a jump that is gone before the server looks
            close, back = price * 1.05, 0.04
        close, price = round(close, 2), round(close * (1 - back), 2)
        if min(close, price) <= stops[-1] * 1.01:
            close = price = round(stops[-1] * 1.02, 2)
        tape.close(close, then=price)
        closes.append(close)
        opens.append(price)
    path = follow(
        np.array([start]),
        np.array([closes]),
        np.array([opens[:-1]]),
        np.array([float(stop)]),
    )
    assert path[0] == pytest.approx(stops, rel=1e-6)
    week = SimpleNamespace(
        traded=np.full(path.shape, True), low=np.array([closes]), horizon=len(closes)
    )
    assert moves_made(week, path)[0] == tape.one["moves"] >= 5
    week.low[0, 10] = 0  # sold in this hour, so nothing after it counts
    assert moves_made(week, path)[0] == len(set(stops[:11])) - 1 >= 1


# --- candles ----------------------------------------------------------------


def test_a_candle_that_is_late_is_waited_for(live):
    live.close("104", look=False)
    late = live.candles.pop()
    live.wait(0)
    live.wait(60)
    assert live.venue.edits == []
    live.candles.append(late)
    live.wait(60)
    assert live.rests_at == "93.6"


def test_an_hour_nobody_traded_in_is_skipped(live):
    live.close("100", look=False)
    live.candles.pop()
    for _ in range(6):
        live.wait(60)
    fetched = live.fetched
    live.wait(60)
    assert live.fetched == fetched
    live.close("104")
    assert live.rests_at == "93.6"


def test_candles_that_cannot_be_read_are_tried_again(live):
    live.down = True
    live.close("104")
    live.wait(60)
    assert live.fetched == 1 and live.venue.posts == []
    assert live.one["note"] == "Its hourly prices did not load."
    live.down = False
    live.wait(300)
    assert live.rests_at == "93.6" and live.one["note"] is None


def test_the_apps_candles_come_from_the_usd_pair_first(monkeypatch):
    asked = []

    def history(product_id, granularity, pages):
        asked.append((product_id, granularity, pages))
        return [[1]] if product_id == "NEW-USDC" else None

    monkeypatch.setattr(backend_app, "_levels_fetch_pace", lambda: None)
    monkeypatch.setattr(backend_app, "_fetch_coinbase_candle_history", history)
    assert backend_app._hourly_candles("NEW") == [[1]]
    assert asked == [("NEW-USD", 3600, 1), ("NEW-USDC", 3600, 1)]
    assert backend_app._hourly_candles("OLD") is None


# --- practice ---------------------------------------------------------------


@pytest.fixture
def read_only(tape, monkeypatch):
    """The live site today: a view-only key, and no order settings at all."""
    monkeypatch.delenv("ENABLE_LIVE_COINBASE_ORDERS")
    monkeypatch.delenv("ACCOUNT_OWNER_EMAIL")
    tape.venue.permissions["can_trade"] = False


def test_practice_shows_where_the_stop_would_be_and_sends_nothing(
    read_only, practice, monkeypatch
):
    practice.close("104")
    practice.close("110")
    stop = practice.one
    assert (stop["live"], stop["stop_price"], stop["resting_stop"]) == (
        False,
        "99",
        "90",
    )
    assert (stop["moves"], stop["sent_stop"]) == (2, None)
    assert practice.events == ["on", "moved", "moved"]
    # Turning live orders on does not turn practice into the real thing.
    monkeypatch.setenv("ENABLE_LIVE_COINBASE_ORDERS", "true")
    monkeypatch.setenv("ACCOUNT_OWNER_EMAIL", OWNER["email"])
    practice.venue.permissions["can_trade"] = True
    practice.close("120")
    assert practice.one["stop_price"] == "108"
    assert practice.venue.posts == [] and practice.rests_at == "90"


def test_a_dip_to_the_practice_level_ends_the_practice(practice):
    # Before it has moved, only the real stop counts.
    practice.close("100", low="90.5")
    practice.close("110")
    practice.close("112", low="99.01")
    assert practice.one["state"] == "on"
    practice.close("112", low="98.5")
    stop = practice.one
    assert (stop["state"], stop["code"]) == ("ended", "practice_sold")
    assert "came down to $99" in stop["note"] and "rests at $90" in stop["note"]
    practice.close("130")
    assert practice.events == ["on", "moved", "ended"]
    assert practice.venue.posts == [] and practice.told == []


# --- switching it on and off ------------------------------------------------


def test_switching_on_asks_coinbase_first_and_changes_nothing(tape):
    answer = tape.on()
    assert answer.status_code == 200
    (stop,) = answer.get_json()["stops"]
    assert (stop["order_id"], stop["stop_price"]) == ("stop-1", "90")
    assert (stop["high"], stop["distance_pct"]) == ("100", 10.0)
    assert [path for path, _ in tape.venue.posts] == [orders.EDIT_PREVIEW_PATH]
    # The thread does not ask again.
    tape.wait(60)
    assert len(tape.venue.posts) == 1


def test_a_stop_coinbase_will_not_move_is_not_followed(tape):
    name = "ORDER_EDIT_ORDER_TYPE_NOT_SUPPORTED"
    tape.venue.edit_preview = {"errors": [{"edit_failure_reason": name}]}
    refused(tape.on(), 409, "stop_not_movable")
    assert tape.stops == []


def test_live_needs_live_orders(tape, monkeypatch):
    tape.venue.permissions["can_trade"] = False
    refused(tape.on(), 409, "trade_permission_missing")
    monkeypatch.setenv("ENABLE_LIVE_COINBASE_ORDERS", "false")
    refused(tape.on(), 403, "live_orders_disabled")
    assert tape.stops == [] and tape.venue.posts == []
    # Anything but a plain yes is practice.
    for live in (None, "true", 1):
        assert tape.on(live=live).status_code == 200
        assert tape.one["live"] is False


def test_only_a_stop_that_rests_under_the_price_can_follow(tape):
    refused(tape.on(order_id="stop-9"), 503, "coinbase_unavailable")
    refused(tape.on(order_id="../accounts"), 400, "invalid_request")
    tape.price("89.9")
    refused(tape.on(), 409, "price_too_near")
    tape.venue.order("stop-1")["side"] = "BUY"
    refused(tape.on(), 409, "stop_not_movable")
    assert tape.stops == []


def test_a_stop_whose_level_coinbase_does_not_show_cannot_follow(tape):
    # Edited before, to a limit that does not belong to the stop on show.
    tape.venue.order("stop-1")["edit_history"] = [edit("95")]
    answer = tape.on(live=False)
    refused(answer, 409, "stop_changed")
    assert "does not show its new price" in answer.get_json()["error"]


def test_switching_off_leaves_the_order_alone(live):
    live.close("104")
    posts = list(live.venue.posts)
    assert live.http.post(OFF, json={"order_id": "stop-1"}).get_json()["stops"] == []
    live.close("120")
    assert live.venue.posts == posts and live.rests_at == "93.6"
    assert live.events == ["on", "moved", "off"]


def test_switching_off_one_stop_or_all_of_them(tape):
    second = resting("BTC-USD", "1", stop="85", limit="84.6")
    second["order_id"] = "stop-2"
    tape.venue.open_orders.append(second)
    tape.on()
    tape.on(order_id="stop-2")
    assert len(tape.http.post(OFF, json={}).get_json()["stops"]) == 2
    tape.close("110")
    # Two stops on one coin need its candles once.
    assert tape.fetched == 1 and len(tape.venue.edits) == 2
    assert tape.http.post(OFF, json={"all": True}).get_json()["stops"] == []


def test_a_stop_switched_off_during_a_move_stays_off(live, monkeypatch):
    real = moving_stops.orders.raise_stop

    def meanwhile(*args):
        live.http.post(OFF, json={"order_id": "stop-1"})
        return real(*args)

    monkeypatch.setattr(moving_stops.orders, "raise_stop", meanwhile)
    live.close("104")
    assert live.stops == []
    # The move that was on its way did happen, and the history says so.
    assert live.rests_at == "93.6" and live.events == ["on", "off", "moved"]


def test_a_stop_switched_off_just_before_a_move_is_not_moved(live, monkeypatch):
    real = moving_stops.orders.plan_raise

    def meanwhile(*args):
        live.http.post(OFF, json={"order_id": "stop-1"})
        return real(*args)

    monkeypatch.setattr(moving_stops.orders, "plan_raise", meanwhile)
    live.close("104")
    assert live.stops == [] and live.venue.edits == []


def test_the_server_switch_turns_it_all_off(tape, monkeypatch):
    monkeypatch.setenv(moving_stops.SWITCH, "0")
    refused(tape.on(), 503, "moving_stops_off")
    assert tape.http.get(LIST).get_json()["enabled"] is False
    monkeypatch.setattr(backend_app, "_MOVING_STOPS_THREAD", None)
    backend_app._maybe_start_moving_stops()
    assert backend_app._MOVING_STOPS_THREAD is None


def test_the_page_can_tell_when_nothing_is_watching(live):
    assert live.http.get(LIST).get_json()["awake"] is False
    live.close("100")
    assert live.http.get(LIST).get_json()["awake"] is True
    live.now += 3600
    assert live.http.get(LIST).get_json()["awake"] is False


@pytest.mark.parametrize("method, path", [("get", LIST), ("post", ON), ("post", OFF)])
def test_strangers_get_nothing(live, method, path):
    live.venue.gets.clear()
    ask = getattr(live.http, method)
    body = {} if method == "get" else {"json": {"order_id": "stop-1", "all": True}}
    live.venue.user = None
    refused(ask(path, **body), 401, "unauthorized")
    live.venue.user = {"id": 8, "email": "other@example.test"}
    refused(ask(path, **body), 403, "orders_owner_only")
    live.venue.user = dict(OWNER)
    if method == "post":
        refused(live.http.post(path, data={"all": "1"}), 400, "invalid_request")
    assert live.venue.gets == [] and len(live.stops) == 1


# --- when it cannot go on ---------------------------------------------------


@pytest.mark.parametrize(
    "change, code",
    [
        ({"status": "FILLED"}, "stop_sold"),
        ({"status": "CANCELLED"}, "stop_cancelled"),
        ({"trigger_status": "STOP_TRIGGERED"}, "stop_reached"),
    ],
)
def test_it_ends_with_its_order(live, change, code):
    live.venue.order("stop-1").update(change)
    live.close("104")
    assert (live.one["state"], live.one["code"]) == ("ended", code)
    live.close("120")
    assert live.venue.posts == [] and live.events == ["on", "ended"]


@pytest.mark.parametrize(
    "terms",
    [
        {"stop_price": "95", "limit_price": "94.6"},
        {"stop_price": "80", "limit_price": "79"},
        {"base_size": "1"},
    ],
)
def test_a_stop_the_owner_changed_by_hand_is_theirs_again(live, terms):
    live.close("104")
    shown(live.venue.order("stop-1")).update(terms)
    live.close("120")
    assert (live.one["state"], live.one["code"]) == ("paused", "stop_changed")
    assert len(live.venue.edits) == 1
    # They are told once, and can have it follow again from where it is now.
    (message,) = live.told
    assert "<b>BTC</b>: This stop was changed on Coinbase." in message
    assert live.on().status_code == 200
    assert live.one["state"] == "on"


def test_a_stop_lowered_by_hand_is_noticed_even_with_the_old_limit(live):
    live.close("104")
    live.close("104")
    order = live.venue.order("stop-1")
    order["edit_history"] = [edit("93.22")]
    shown(order)["stop_price"] = "92"
    live.close("120")
    assert live.one["code"] == "stop_changed"


def _no_trade_key(live, monkeypatch):
    live.venue.permissions["can_trade"] = False


def _orders_off(live, monkeypatch):
    monkeypatch.setenv("ENABLE_LIVE_COINBASE_ORDERS", "false")


def _no_account(live, monkeypatch):
    monkeypatch.setattr(moving_stops, "get_user", lambda user_id: None)


@pytest.mark.parametrize(
    "change, close, code",
    [
        (_no_trade_key, "104", "trade_permission_missing"),
        # Noticed within the hour, not only when a move is due.
        (_orders_off, "100", "live_orders_disabled"),
        (_no_account, "100", "orders_owner_only"),
    ],
)
def test_losing_permission_pauses_it(live, monkeypatch, change, close, code):
    change(live, monkeypatch)
    live.close(close)
    assert (live.one["state"], live.one["code"]) == ("paused", code)
    assert live.venue.posts == [] and len(live.told) == 1
    monkeypatch.undo()


def test_switching_live_orders_off_sends_one_message_for_all_stops(live, monkeypatch):
    for order_id, price in (("stop-2", "85"), ("stop-3", "80")):
        order = resting("BTC-USD", "1", stop=price, limit="79")
        order["order_id"] = order_id
        live.venue.open_orders.append(order)
        live.on(order_id=order_id, live=order_id == "stop-2")
    _orders_off(live, monkeypatch)
    live.close("100")
    # Practice goes on: it never needed them.
    assert [stop["state"] for stop in live.stops] == ["paused", "paused", "on"]
    (message,) = live.told
    assert message.count("<b>BTC, BTC</b>: ") == 1


def test_no_message_goes_out_for_a_stop_that_was_just_switched_off(live, monkeypatch):
    real = moving_stops.orders.require_order_access

    def meanwhile(user):
        live.http.post(OFF, json={"order_id": "stop-1"})
        real(user)

    _orders_off(live, monkeypatch)
    monkeypatch.setattr(moving_stops.orders, "require_order_access", meanwhile)
    live.close("100")
    assert (live.stops, live.told) == ([], [])


@pytest.mark.parametrize("name", sorted(orders.UNMOVABLE))
def test_a_stop_coinbase_no_longer_moves_is_paused_at_once(live, name):
    live.venue.edit_answers = [reason(name)]
    live.close("104")
    live.close("120")
    stop = live.one
    assert (stop["state"], stop["code"]) == ("paused", "stop_not_movable")
    assert (stop["resting_stop"], live.rests_at) == ("90", "90")
    assert len(live.venue.edits) == 1


def test_three_refusals_in_a_row_pause_it(live):
    live.venue.edit_answers = [reason("INVALID_EDITED_STOP_PRICE")] * 9
    live.close("104")
    assert live.one["state"] == "on"
    assert "would not move this stop" in live.one["note"]
    live.wait(600)  # not again before the next hour
    assert len(live.venue.edits) == 1
    live.close("104")
    live.close("104")
    assert (live.one["state"], live.one["code"]) == ("paused", "move_refused")
    assert len(live.venue.edits) == 3 and live.rests_at == "90"


def test_a_refusal_now_and_then_is_forgotten(live):
    no = reason("INVALID_EDITED_STOP_PRICE")
    live.venue.edit_answers = [no, no, None, no, no, None]
    for close in ("104", "104", "104", "108", "108", "108"):
        live.close(close)
    assert live.one["state"] == "on" and live.rests_at == "97.2"


@pytest.mark.parametrize("arrived", [True, False])
def test_a_lost_answer_is_settled_five_minutes_later(live, monkeypatch, arrived):
    def lose(body):
        if arrived:
            live.venue.edit(body)
        live.venue.order("stop-1")["status"] = "PENDING"  # not readable for now
        return requests.Timeout("slow")

    live.venue.edit_answers = [lose]
    live.close("104")
    stop = live.one
    assert (stop["code"], stop["sent_stop"]) == (orders.UNKNOWN_OUTCOME, "93.6")
    assert (stop["state"], stop["resting_stop"]) == ("on", "90")
    live.venue.order("stop-1")["status"] = "OPEN"
    live.wait(300)
    assert live.rests_at == live.one["resting_stop"] == "93.6"
    assert (live.one["note"], live.one["moves"]) == (None, 1)
    # Sent a second time only when the first one never arrived.
    assert len(live.venue.edits) == (1 if arrived else 2)


@pytest.mark.parametrize(
    "answer, sent",
    [(reason("INVALID_EDITED_STOP_PRICE"), None), (requests.Timeout("slow"), "98.64")],
)
def test_a_move_that_failed_never_counts_as_one_that_worked(tape, answer, sent):
    order = tape.venue.order("stop-1")
    shown(order).update(stop_price="97", limit_price="96.61")
    tape.on()
    tape.close("101")
    assert tape.venue.edits == [("97.97", "97.57", "2")]
    # Coinbase lists that move without its stop, so only the limit tells it from the
    # next one. And with hardly any trading the usual limit is lower than this one.
    order["edit_history"] = [edit("97.57")]
    tape.venue.listed["BTC-USD"]["approximate_quote_24h_volume"] = "1000"
    tape.venue.edit_answers = [answer] * 9
    tape.close("101.7")
    tape.close("101.7")
    assert len(tape.venue.edits) == 3
    assert tape.rests_at == tape.one["resting_stop"] == "97.97"
    assert (tape.one["moves"], tape.one["sent_stop"]) == (1, sent)
    # The limit went up by the smallest step there is.
    assert set(tape.venue.edits[1:]) == {("98.64", "97.58", "2")}


def test_a_lost_move_that_never_happened_is_not_waited_for(live):
    live.venue.edit_answers = [requests.Timeout("slow")]
    live.close("104")
    assert live.one["sent_stop"] == "93.6"
    live.price("93.7")  # back down, so no other move is due
    live.wait(300)
    assert (live.one["sent_stop"], live.one["note"]) == (None, None)
    assert (live.one["resting_stop"], len(live.venue.edits)) == ("90", 1)
    live.close("104")
    assert live.one["resting_stop"] == live.rests_at == "93.6"


def test_moves_that_never_show_up_pause_it(live):
    live.venue.edit_answers = [{"success": True, "errors": []}] * 9
    live.close("104")
    assert live.one["code"] == "move_unconfirmed"
    assert live.one["sent_stop"] == "93.6"
    live.wait(300)
    live.wait(300)
    assert (live.one["state"], len(live.venue.edits)) == ("paused", 3)


def test_an_order_that_goes_on_showing_its_first_stop_still_follows(live):
    order = live.venue.order("stop-1")
    listed = []

    def list_only(body):
        listed.append(edit(body["price"], at=f"2026-12-28T1{len(listed)}:00:00Z"))
        order["edit_history"] = listed
        return {"success": True, "errors": []}

    live.venue.edit_answers = [list_only, list_only]
    live.close("104")
    live.close("110")
    assert live.venue.edits == [("93.6", "93.22", "2"), ("99", "98.6", "2")]
    assert (live.one["resting_stop"], live.one["moves"]) == ("99", 2)


def test_a_crash_halfway_is_picked_up_again(live, monkeypatch):
    def crash(*args):
        live.venue.edit(
            {"order_id": "stop-1", "stop_price": "93.6", "price": "93.22", "size": "2"}
        )
        raise RuntimeError("power cut")

    with monkeypatch.context() as patch:
        patch.setattr(moving_stops.orders, "raise_stop", crash)
        live.close("104")
    # The stop on Coinbase is still known as our own.
    live.wait(300)
    assert (live.one["resting_stop"], live.one["state"]) == ("93.6", "on")
    assert live.events == ["on", "moved"]


def test_a_passing_problem_is_tried_again_and_a_long_one_is_told(live, monkeypatch):
    backend_app.last_current_prices["timestamp"] = 1
    live.close("104")
    assert live.one["code"] == "stale_price"
    order = live.venue.open_orders.pop()  # Coinbase does not show it at all
    for _ in range(23):
        live.close("104")
    assert (live.one["state"], live.told) == ("on", [])
    live.close("104")
    assert live.one["state"] == "paused"
    assert "could not be checked or moved for a day" in live.one["note"]
    assert live.venue.posts == [] and len(live.told) == 1
    live.venue.open_orders.append(order)


def _no_prices(tape, monkeypatch):
    tape.down = True


def _odd_prices(tape, monkeypatch):
    monkeypatch.setattr(moving_stops, "_candles", lambda symbol: [["?"]])


def _no_market(tape, monkeypatch):
    tape.venue.listed["BTC-USD"]["trading_disabled"] = True


def _no_answer(tape, monkeypatch):
    def fail(*args):
        raise orders.OrderError("coinbase_unavailable", "Coinbase is down.", 503)

    monkeypatch.setattr(orders, "read_stop", fail)


def _bug(tape, monkeypatch):
    monkeypatch.setattr(moving_stops, "_act", lambda *a: 1 / 0)


@pytest.mark.parametrize(
    "break_it, code",
    [
        (_no_prices, "prices_unavailable"),
        (_odd_prices, "server_error"),
        (_no_market, "market_unavailable"),
        (_no_answer, "coinbase_unavailable"),
        (_bug, "server_error"),
    ],
)
def test_a_day_without_a_working_look_is_told_whatever_the_reason(
    live, monkeypatch, break_it, code
):
    break_it(live, monkeypatch)
    for _ in range(24):
        live.close("104")
    assert (live.one["state"], live.one["code"], live.told) == ("on", code, [])
    live.close("104")
    assert (live.one["state"], live.one["code"]) == ("paused", code)
    (message,) = live.told
    assert "<b>BTC</b>: This stop could not be checked or moved for a day." in message
    assert live.venue.edits == [] and live.rests_at == "90"


def test_one_look_that_works_starts_the_day_anew(live):
    for _ in range(3):
        live.down = True
        for _ in range(20):
            live.close("100")
        live.down = False
        live.close("100")
    assert (live.one["state"], live.told) == ("on", [])


@pytest.mark.parametrize("break_it", [_no_prices, _no_market, _no_answer])
def test_the_first_look_after_a_long_break_may_fail(live, monkeypatch, break_it):
    # The server was off for three days, and is back before its internet is.
    live.hour += 72 * HOUR
    with monkeypatch.context() as patch:
        break_it(live, patch)
        live.close("104")
    assert (live.one["state"], live.told) == ("on", [])
    live.down = live.venue.listed["BTC-USD"]["trading_disabled"] = False
    live.wait(300)
    assert live.rests_at == "93.6"


def test_a_message_that_does_not_get_through_is_sent_again(live, monkeypatch):
    live.telegram = False
    _orders_off(live, monkeypatch)
    live.close("100")
    live.wait(300)
    assert (live.one["state"], live.told) == ("paused", [])
    live.telegram = True
    live.wait(60)
    assert live.told == []  # not every minute
    for _ in range(20):
        live.wait(240)
    assert len(live.told) == 1


def test_a_stop_switched_off_before_its_message_went_out_is_not_mentioned(
    live, monkeypatch
):
    live.telegram = False
    _orders_off(live, monkeypatch)
    live.close("100")
    live.http.post(OFF, json={"order_id": "stop-1"})
    live.telegram = True
    live.wait(600)
    assert (live.stops, live.told) == ([], [])


def test_two_servers_send_one_message(live, monkeypatch):
    _orders_off(live, monkeypatch)
    real = moving_stops._message

    def meanwhile(paused):
        moving_stops._tell(live.now)  # the other one, while this one is sending
        return real(paused)

    monkeypatch.setattr(moving_stops, "_message", meanwhile)
    live.close("100")
    assert len(live.told) == 1


def test_a_second_server_never_moves_the_same_stop_twice(live):
    (theirs,) = moving_stops._load("state='on'")
    live.close("104")
    moving_stops._look(theirs, live.now, {})
    assert len(live.venue.edits) == 1 and live.events == ["on", "moved"]


def test_one_stop_never_holds_up_the_others(live, monkeypatch):
    second = resting("BTC-USD", "1", stop="85", limit="84.6")
    second["order_id"] = "stop-2"
    live.venue.open_orders.append(second)
    live.on(order_id="stop-2")
    real = moving_stops._act

    def crash(user, follow, now):
        if follow.order_id == "stop-1":
            raise RuntimeError("bug")
        return real(user, follow, now)

    monkeypatch.setattr(moving_stops, "_act", crash)
    live.close("110")
    assert [body["order_id"] for body in live.venue.sent(orders.EDIT_PATH)] == [
        "stop-2"
    ]
    first, _ = sorted(live.stops, key=lambda stop: stop["order_id"])
    assert (first["state"], first["code"]) == ("on", "server_error")


# --- the thread -------------------------------------------------------------


def test_the_thread_outlives_an_error(tape, monkeypatch):
    seen = []

    class Stop:
        def is_set(self):
            return len(seen) == 3

        def wait(self, seconds):
            assert seconds == moving_stops.WAKE_SECONDS

    def crash(now):
        seen.append(now)
        raise RuntimeError("disk full")

    monkeypatch.setattr(moving_stops, "tick", crash)
    moving_stops.loop(Stop())
    assert len(seen) == 3


def test_nothing_is_created_while_nothing_follows(tape):
    moving_stops.tick(tape.now)
    assert not holdings_brief.get_store().db_path.exists()


def test_the_app_starts_one_thread(tape, monkeypatch):
    stop = threading.Event()
    monkeypatch.setattr(backend_app, "_MOVING_STOPS_THREAD", None)
    monkeypatch.setattr(backend_app, "_MOVING_STOPS_STOP", stop)
    backend_app._maybe_start_moving_stops()
    thread = backend_app._MOVING_STOPS_THREAD
    backend_app._maybe_start_moving_stops()
    assert backend_app._MOVING_STOPS_THREAD is thread
    stop.set()
    thread.join(5)
    assert not thread.is_alive()


def test_what_is_kept_survives_a_newer_or_older_version(live):
    (follow,) = moving_stops._load("state='on'")
    assert follow.gap == Decimal("0.1") and follow.new_stop is None
    row = {"data": moving_stops._pack(follow)[:-1] + ', "later": 1}', "version": 3}
    assert moving_stops._unpack(row).size == Decimal("2")


def test_finished_stops_are_forgotten_after_a_month(live):
    live.venue.order("stop-1")["status"] = "FILLED"
    live.close("100")
    assert live.one["state"] == "ended"
    other = resting("BTC-USD", "1", stop="85", limit="84.6")
    other["order_id"] = "stop-2"
    live.venue.open_orders.append(other)
    live.now += 29 * 86_400
    live.on(order_id="stop-2")
    assert len(live.stops) == 2
    live.now += 2 * 86_400
    live.on(order_id="stop-2", live=False)
    assert live.one["order_id"] == "stop-2" and len(live.events) == 2


def test_a_stop_can_begin_to_follow_right_after_it_was_placed(tape):
    terms = orders.Terms(Decimal("2"), Decimal("90"), Decimal("89.64"))
    moving_stops.begin(OWNER, "stop-1", "BTC-USD", terms, Decimal("100"))
    assert tape.venue.posts == []
    # The thread then asks Coinbase whether it would move it, within a minute.
    tape.wait(60)
    assert [path for path, _ in tape.venue.posts] == [orders.EDIT_PREVIEW_PATH]
    tape.close("104")
    assert tape.rests_at == "93.6"


def test_a_new_stop_coinbase_will_not_move_is_told_within_a_minute(tape):
    name = "ONLY_LIMIT_ORDER_EDITS_SUPPORTED"
    tape.venue.edit_preview = {"errors": [{"edit_failure_reason": name}]}
    terms = orders.Terms(Decimal("2"), Decimal("90"), Decimal("89.64"))
    moving_stops.begin(OWNER, "stop-1", "BTC-USD", terms, Decimal("100"))
    tape.wait(60)
    assert (tape.one["state"], tape.one["code"]) == ("paused", "stop_not_movable")
    assert len(tape.told) == 1 and tape.venue.edits == []


def test_asking_goes_on_quietly_while_coinbase_is_down(tape):
    tape.venue.edit_preview = Response({}, status=503)
    terms = orders.Terms(Decimal("2"), Decimal("90"), Decimal("89.64"))
    moving_stops.begin(OWNER, "stop-1", "BTC-USD", terms, Decimal("100"))
    tape.wait(60)
    tape.wait(60)
    assert len(tape.venue.posts) == 1 and tape.one["state"] == "on"
    tape.venue.edit_preview = {"errors": []}
    tape.wait(300)
    assert tape.one["note"] is None
