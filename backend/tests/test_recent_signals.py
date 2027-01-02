"""The Coin Dossier's list of recent signals, and what the price did after each.

It gives plain price moves. It never says whether a signal was right, because
those could be counted into the success rate that is withheld until there are
matched control coins to compare with.
"""

from __future__ import annotations

import itertools

import pytest

try:
    import signal_outcomes
    from alert_events import derive_event_read, plain_read
    from signal_outcomes import SignalOutcomeStore
except Exception:  # pragma: no cover
    from backend import signal_outcomes  # type: ignore
    from backend.alert_events import derive_event_read, plain_read  # type: ignore
    from backend.signal_outcomes import SignalOutcomeStore  # type: ignore

PERIOD = signal_outcomes.MARKET_PERIOD_SECONDS
MINUTE, HOUR = 60, 3600
# The start of a market period, so "+ n * PERIOD" is n whole periods later.
T0 = 1_700_000_000 // PERIOD * PERIOD

BREAKOUT_UP = ("Breakout", "up", "CONTINUATION FAVORED")
SELLING_DOWN = ("Reversal Risk", "down", "BREAKDOWN CONFIRMED")
HEAVY_TRADING_UP = ("Building", "up", "QUIET FLOW BUILDING")
HEAVY_TRADING_DOWN = ("Building", "down", "QUIET FLOW BUILDING")

_ids = itertools.count()


@pytest.fixture(autouse=True)
def gap_threshold(monkeypatch):
    monkeypatch.setenv("MW_OUTCOME_GAP_SECONDS", "300")


@pytest.fixture
def store(tmp_path):
    return SignalOutcomeStore(tmp_path / "outcomes.sqlite")


def add(store, started_ts, signal=BREAKOUT_UP, **columns):
    """One finished signal. The price rose 1% in its hour unless told otherwise."""
    state, direction, label = signal
    row = {
        "signal_id": f"sig-{next(_ids)}",
        "event_id": "evt",
        "product_id": "BTC-USD",
        "primary_state": state,
        "direction": direction,
        "read_label": label,
        "confidence": 80,
        "started_ts": started_ts,
        "start_price": 100.0,
        "last_ts": started_ts + HOUR,
        "last_price": 101.0,
        "return_60m": -1.0 if direction == "down" else 1.0,
        "outcome": "did_not_follow_through",
        "complete": 1,
        **columns,
    }
    conn = store._connect()
    try:
        names = ", ".join(row)
        marks = ", ".join("?" * len(row))
        conn.execute(
            f"INSERT INTO signal_outcomes ({names}) VALUES ({marks})", [*row.values()]
        )
        conn.commit()
    finally:
        conn.close()


def track(store, signal, prices):
    """Let the real tracker see a signal at $200, then a price every 4 minutes."""
    state, direction, label = signal
    event = {
        "id": "live-1",
        "product_id": "BTC-USD",
        "primary_state": state,
        "direction": direction,
        "the_read": {"label": label},
    }
    store.observe([event], {"BTC-USD": 200}, now_ts=T0)
    now = T0
    for price in prices:
        now += 4 * MINUTE
        store.observe([], {"BTC-USD": price}, now_ts=now)
    return now


def recent(store, now_ts=T0 + 100 * PERIOD):
    return store.coin_scorecard("BTC-USD", now_ts=now_ts)["recent_signals"]


# --- what the price did ----------------------------------------------------


@pytest.mark.parametrize("signal", [BREAKOUT_UP, SELLING_DOWN])
def test_a_finished_signal_tells_what_the_price_did_whichever_way_it_pointed(
    store, signal
):
    """A down signal is stored the other way round: a fall counts as positive."""
    now = track(store, signal, [190] * 5 + [206] * 5 + [196] * 5)

    [line] = recent(store, now)

    assert line["running"] is False
    assert (line["first_ts"], line["price"]) == (T0, 200)
    assert line["move_pct"] == -2.0
    assert (line["high_pct"], line["low_pct"]) == (3.0, -5.0)


@pytest.mark.parametrize("signal", [BREAKOUT_UP, SELLING_DOWN])
def test_a_running_signal_tells_how_far_the_price_has_moved_so_far(store, signal):
    now = track(store, signal, [])
    [line] = recent(store, now)
    assert line["running"] is True
    assert line["move_pct"] is None, "no price has come in since"

    store.observe([], {"BTC-USD": 197}, now_ts=T0 + 4 * MINUTE)
    [line] = recent(store, T0 + 5 * MINUTE)
    assert line["running"] is True
    assert (line["price"], line["move_pct"]) == (200, -1.5)


@pytest.mark.parametrize("second_hour", [[300] * 5, [300] * 15])
def test_a_longer_grading_window_does_not_stretch_the_hour(store, second_hour):
    """Whether it is still being graded or done, nothing from after the hour shows."""
    store.horizon_seconds = 2 * HOUR
    now = track(store, BREAKOUT_UP, [198] * 15 + second_hour)

    [line] = recent(store, now)

    assert line["running"] is False
    assert line["move_pct"] == -1.0
    assert (line["high_pct"], line["low_pct"]) == (None, None)


def test_a_signal_watched_for_an_hour_keeps_its_extremes_if_the_window_grows(store):
    now = track(store, BREAKOUT_UP, [190] * 5 + [206] * 5 + [196] * 5)
    store.horizon_seconds = 2 * HOUR

    [line] = recent(store, now)

    assert line["move_pct"] == -2.0
    assert (line["high_pct"], line["low_pct"]) == (3.0, -5.0)


def test_the_highest_and_lowest_always_take_in_the_price_an_hour_later(store):
    """That price can be read just after the extremes stop being kept."""
    add(store, T0, return_60m=2.4, max_favorable_pct=2.1, max_adverse_pct=-0.3)

    [line] = recent(store)

    assert (line["move_pct"], line["high_pct"], line["low_pct"]) == (2.4, 2.4, -0.3)


@pytest.mark.parametrize(
    "columns",
    [
        pytest.param(
            {"outcome": "interrupted", "return_60m": None}, id="tracking stopped"
        ),
        pytest.param({"return_60m": None}, id="no price an hour later"),
        pytest.param({"last_ts": T0 + 3 * 86400}, id="read three days late"),
        pytest.param(
            {"outcome": None, "complete": 0, "return_60m": None}, id="never closed"
        ),
    ],
)
def test_a_signal_whose_hour_was_not_watched_is_listed_without_a_move(store, columns):
    add(store, T0, **columns)

    [line] = recent(store)

    assert (line["first_ts"], line["price"]) == (T0, 100)
    assert line["running"] is False
    assert line["move_pct"] is line["high_pct"] is line["low_pct"] is None


# --- folding repeats -------------------------------------------------------


def test_repeats_in_one_market_period_share_a_line_that_follows_the_first(store):
    add(store, T0 + 50 * MINUTE, start_price=103.0, return_60m=-4.0)
    add(store, T0 + 5 * MINUTE, start_price=100.0, return_60m=2.5)
    add(store, T0 + 20 * MINUTE, start_price=101.0, return_60m=0.5)

    [line] = recent(store)

    assert line["count"] == 3
    assert line["first_ts"] == T0 + 5 * MINUTE
    assert line["last_ts"] == T0 + 50 * MINUTE
    assert (line["price"], line["move_pct"]) == (100, 2.5)


def test_a_new_market_period_starts_a_new_line_and_the_newest_comes_first(store):
    add(store, T0 + PERIOD - MINUTE)
    add(store, T0 + PERIOD + MINUTE)
    add(store, T0 + 9 * PERIOD)

    assert [line["first_ts"] for line in recent(store)] == [
        T0 + 9 * PERIOD,
        T0 + PERIOD + MINUTE,
        T0 + PERIOD - MINUTE,
    ]


def test_signals_that_read_alike_share_a_line_and_others_do_not(store):
    add(store, T0, HEAVY_TRADING_UP)
    add(store, T0 + MINUTE, HEAVY_TRADING_DOWN)
    add(store, T0 + 2 * MINUTE, SELLING_DOWN)

    assert [(line["words"], line["count"]) for line in recent(store)] == [
        ("Strong selling", 1),
        ("Heavy trading, price barely moving", 2),
    ]


def test_a_running_signal_has_its_own_line_above_everything_that_ended(store):
    add(store, T0)
    add(
        store,
        T0 + 70 * MINUTE,
        last_ts=T0 + 80 * MINUTE,
        return_60m=None,
        outcome=None,
        complete=0,
    )
    # Newer, but tracking stopped during its hour, so it isn't running.
    interrupted = {"outcome": "interrupted", "return_60m": None}
    add(store, T0 + 75 * MINUTE, SELLING_DOWN, **interrupted)

    lines = recent(store, T0 + 80 * MINUTE)

    assert [(line["running"], line["first_ts"], line["count"]) for line in lines] == [
        (True, T0 + 70 * MINUTE, 1),
        (False, T0 + 75 * MINUTE, 1),
        (False, T0, 1),
    ]


# --- how much comes back ---------------------------------------------------


def test_only_the_newest_lines_come_back_and_the_rest_are_owned_up_to(
    store, monkeypatch
):
    monkeypatch.setattr(signal_outcomes, "RECENT_SIGNAL_LINES", 3)
    for period in range(3):
        add(store, T0 + period * PERIOD)
    result = store.coin_scorecard("BTC-USD")
    assert len(result["recent_signals"]) == 3
    assert result["older_signals_left_out"] is False

    add(store, T0 + 3 * PERIOD)
    result = store.coin_scorecard("BTC-USD")
    assert [line["first_ts"] for line in result["recent_signals"]] == [
        T0 + period * PERIOD for period in (3, 2, 1)
    ]
    assert result["older_signals_left_out"] is True


def test_a_coin_without_signals_has_an_empty_list(store):
    result = store.coin_scorecard("BTC-USD")

    assert result["recent_signals"] == []
    assert result["older_signals_left_out"] is False


# --- no grades -------------------------------------------------------------


def test_a_line_does_not_say_whether_the_signal_was_right(store):
    add(store, T0, outcome="followed_through", target_hit_ts=T0 + MINUTE)
    add(store, T0 + PERIOD, adverse_hit_ts=T0 + PERIOD + MINUTE)

    lines = recent(store)

    for line in lines:
        assert set(line) == {
            "words",
            "running",
            "count",
            "first_ts",
            "last_ts",
            "price",
            "move_pct",
            "high_pct",
            "low_pct",
        }
    # The same price move reads the same, whatever each was graded.
    failed, followed_through = (
        {k: v for k, v in line.items() if not k.endswith("_ts")} for line in lines
    )
    assert failed == followed_through


# --- plain words -----------------------------------------------------------


def test_every_label_a_signal_can_carry_has_plain_words():
    said = set()
    for (
        state,
        confidence,
        direction,
        families,
        pct,
        conflict,
        relation,
    ) in itertools.product(
        ("Building", "Breakout", "Moonwalking", "Reversal Risk"),
        (50, 95),
        ("up", "down", "neutral"),
        (["price"], ["flow"], ["flow", "momentum"]),
        (None, 0.1, 3.0, -3.0),
        (False, True),
        ("neutral", "market_carried"),
    ):
        label = derive_event_read(
            state=state,
            confidence=confidence,
            direction=direction,
            families=families,
            modifiers=[],
            evidence={"pct_1m": pct},
            conflicting_directions=conflict,
            context={"market_relation": relation},
        )["label"]
        words = plain_read(state, direction, label)
        assert words.lower() != label.lower(), f"{state} / {label} has no words yet"
        assert "agree" not in words and "confirm" not in words
        said.add(words)

    assert len(said) > 10


def test_a_breakout_or_moonshot_that_pointed_down_is_called_a_fall():
    assert plain_read(*BREAKOUT_UP) == "Start of a rise, extended and unproven"
    assert (
        plain_read("Breakout", "down", "CONTINUATION FAVORED")
        == "Start of a fall, extended and unproven"
    )
    assert (
        plain_read("Moonwalking", "down", "STRONG · STILL UNPROVEN")
        == "Very strong fall, little to back it up yet"
    )


def test_a_label_without_plain_words_is_shown_as_it_is():
    assert plain_read("Breakout", "up", "SOMETHING NEW") == "Something new"
    assert plain_read("Reversal Risk", "down", "UNCLASSIFIED") == "Reversal risk signal"
