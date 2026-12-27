"""What the Coin Dossier's Track Record says has been graded.

Every row used to read "0 of 100 market periods" on coins with months of graded
signals. That counter only moves for outcomes with a matched control coin, and
nothing collects those yet. These tests cover the counts that do move, and check
that showing them never lets a success rate out.
"""

from __future__ import annotations

import itertools
import threading

import pytest

try:
    import signal_outcomes
    from signal_outcomes import LEGACY_METHODOLOGY_VERSION, SignalOutcomeStore
except Exception:  # pragma: no cover
    from backend import signal_outcomes  # type: ignore
    from backend.signal_outcomes import (  # type: ignore
        LEGACY_METHODOLOGY_VERSION,
        SignalOutcomeStore,
    )

PERIOD = signal_outcomes.MARKET_PERIOD_SECONDS
HOUR = 3600
# The start of a market period, so "+ n * PERIOD" is n whole periods later.
T0 = 1_700_000_000 // PERIOD * PERIOD

BREAKOUT_UP = ("Breakout", "up", "CONTINUATION FAVORED")
BUILDING_DOWN = ("Building", "down", "DOWNSIDE PRESSURE BUILDING")

_ids = itertools.count()


@pytest.fixture(autouse=True)
def gap_threshold(monkeypatch):
    monkeypatch.setenv("MW_OUTCOME_GAP_SECONDS", "300")


@pytest.fixture
def store(tmp_path):
    """Configured the way production is: no controls, nothing publishable."""
    return SignalOutcomeStore(
        tmp_path / "outcomes.sqlite",
        collection_methodology=LEGACY_METHODOLOGY_VERSION,
        publishable_methodology=None,
    )


def add(store, product_id, signal, *starts, outcome="followed_through"):
    """Insert outcomes; ``outcome=None`` leaves the window open."""
    state, direction, label = signal
    conn = store._connect()
    try:
        conn.executemany(
            """
            INSERT INTO signal_outcomes (
                signal_id, event_id, product_id, primary_state, read_label,
                direction, confidence, started_ts, start_price, last_ts,
                last_price, outcome, complete, methodology_version
            ) VALUES (?, 'evt', ?, ?, ?, ?, 80, ?, 100, ?, 100, ?, ?, ?)
            """,
            [
                (
                    f"sig-{next(_ids)}",
                    product_id,
                    state,
                    label,
                    direction,
                    start,
                    start,
                    outcome,
                    int(outcome is not None),
                    store.collection_methodology,
                )
                for start in starts
            ],
        )
        conn.commit()
    finally:
        conn.close()


def card_for(result, signal):
    return next(
        card
        for card in result["signal_types"]
        if (card["state"], card["direction"], card["label"]) == signal
    )


def event(signal=BREAKOUT_UP, signal_id="live-1"):
    state, direction, label = signal
    return {
        "id": signal_id,
        "product_id": "BTC-USD",
        "primary_state": state,
        "direction": direction,
        "confidence": 80,
        "the_read": {"label": label},
    }


# --- graded periods on the coin --------------------------------------------


def test_graded_periods_are_counted_while_the_rate_stays_withheld(store):
    # Two outcomes share the first period, so four outcomes make three periods.
    add(store, "BTC-USD", BREAKOUT_UP, T0, T0 + 60, T0 + PERIOD, T0 + 5 * PERIOD)

    result = store.coin_scorecard("BTC-USD")
    card = card_for(result, BREAKOUT_UP)

    assert card["coin_graded_periods"] == 3
    assert result["coin_graded_periods"] == 3
    assert result["market_period_minutes"] == 120

    # The new counts are progress only. Nothing about publication moved.
    assert result["matched_controls_active"] is False
    assert result["measurement_status"] == "learning"
    assert result["total_outcomes"] == 0
    assert card["peer_status"] == "learning"
    assert card["peer_market_periods"] == 0
    assert card["sample_size"] == 0
    assert card["win_rate"] is None


def test_the_coin_total_counts_a_shared_period_once(store):
    add(store, "BTC-USD", BREAKOUT_UP, T0, T0 + PERIOD)
    add(store, "BTC-USD", BUILDING_DOWN, T0 + 30, T0 + 2 * PERIOD)

    result = store.coin_scorecard("BTC-USD")

    assert card_for(result, BREAKOUT_UP)["coin_graded_periods"] == 2
    assert card_for(result, BUILDING_DOWN)["coin_graded_periods"] == 2
    assert result["coin_graded_periods"] == 3


def test_interrupted_windows_are_not_graded_periods(store):
    add(store, "BTC-USD", BREAKOUT_UP, T0)
    add(store, "BTC-USD", BREAKOUT_UP, T0 + PERIOD, outcome="interrupted")

    result = store.coin_scorecard("BTC-USD")

    assert result["coin_graded_periods"] == 1
    assert result["market_wide_graded_periods"] == 1


def test_signals_with_the_most_graded_periods_come_first(store):
    add(store, "BTC-USD", BREAKOUT_UP, T0)
    add(store, "BTC-USD", BUILDING_DOWN, T0, T0 + PERIOD)

    labels = [c["label"] for c in store.coin_scorecard("BTC-USD")["signal_types"]]

    assert labels == [BUILDING_DOWN[2], BREAKOUT_UP[2]]


# --- windows still open ----------------------------------------------------


def test_a_signal_is_pending_until_its_window_is_graded(store):
    store.observe([event()], {"BTC": 100}, now_ts=T0)

    opened = store.coin_scorecard("BTC-USD", now_ts=T0 + 60)
    card = card_for(opened, BREAKOUT_UP)
    assert (card["coin_graded_periods"], card["pending_open_windows"]) == (0, 1)
    assert opened["pending_open_windows"] == 1

    for now in range(T0 + 60, T0 + HOUR + 60, 60):
        store.observe([], {"BTC": 101}, now_ts=now)

    graded = store.coin_scorecard("BTC-USD", now_ts=T0 + HOUR + 60)
    card = card_for(graded, BREAKOUT_UP)
    assert (card["coin_graded_periods"], card["pending_open_windows"]) == (1, 0)
    assert graded["pending_open_windows"] == 0


def test_a_window_the_grader_missed_stops_counting_as_pending(store):
    """With the grader stopped these end as interrupted, so they aren't pending."""
    add(store, "BTC-USD", BREAKOUT_UP, T0, outcome=None)

    still_due = store.coin_scorecard("BTC-USD", now_ts=T0 + HOUR + 299)
    overdue = store.coin_scorecard("BTC-USD", now_ts=T0 + HOUR + 300)

    assert still_due["pending_open_windows"] == 1
    assert overdue["pending_open_windows"] == 0
    assert overdue["signal_types"] == []


def test_open_windows_on_another_coin_are_not_counted(store):
    add(store, "ETH-USD", BREAKOUT_UP, T0, outcome=None)

    assert store.coin_scorecard("BTC-USD", now_ts=T0)["pending_open_windows"] == 0


# --- graded periods across the market --------------------------------------


def test_market_wide_periods_cover_every_coin(store):
    add(store, "BTC-USD", BREAKOUT_UP, T0)
    add(store, "ETH-USD", BREAKOUT_UP, T0 + 60, T0 + PERIOD, T0 + 40 * 86400)
    add(store, "ETH-USD", BUILDING_DOWN, T0 + 3 * PERIOD)

    result = store.coin_scorecard("BTC-USD")

    assert card_for(result, BREAKOUT_UP)["market_wide_graded_periods"] == 3
    assert result["market_wide_graded_periods"] == 4


def test_a_coin_that_is_new_still_gets_the_market_count(store):
    add(store, "ETH-USD", BREAKOUT_UP, T0, T0 + PERIOD)
    add(store, "BTC-USD", BREAKOUT_UP, T0 + 9 * PERIOD, outcome=None)

    result = store.coin_scorecard("BTC-USD", now_ts=T0 + 9 * PERIOD)
    card = card_for(result, BREAKOUT_UP)

    assert card["coin_graded_periods"] == 0
    assert card["market_wide_graded_periods"] == 2


def test_market_wide_count_is_missing_until_the_first_pass_finishes(store, monkeypatch):
    """A large store takes a while to read, and the request must not wait."""
    add(store, "BTC-USD", BREAKOUT_UP, T0)
    market = store._market_periods
    release = threading.Event()
    refresh = market.refresh
    monkeypatch.setattr(market, "FIRST_PASS_WAIT_SECONDS", 0.01)
    monkeypatch.setattr(market, "refresh", lambda: release.wait(10) and refresh())

    pending = store.coin_scorecard("BTC-USD")
    assert pending["market_wide_graded_periods"] is None
    assert card_for(pending, BREAKOUT_UP)["market_wide_graded_periods"] is None
    assert pending["coin_graded_periods"] == 1

    running = market._thread
    store.coin_scorecard("BTC-USD")
    assert market._thread is running, "a second request must not start a second pass"

    release.set()
    running.join(10)
    assert store.coin_scorecard("BTC-USD")["market_wide_graded_periods"] == 1


def test_a_later_pass_adds_windows_that_closed_since_and_reads_nothing_older(store):
    add(store, "ETH-USD", BREAKOUT_UP, T0)
    add(store, "SOL-USD", BREAKOUT_UP, T0 + 3 * PERIOD, outcome=None)
    add(store, "ETH-USD", BREAKOUT_UP, T0 + 4 * PERIOD)
    assert store.coin_scorecard("BTC-USD")["market_wide_graded_periods"] == 2

    # SOL's window closes out of order. ETH's first row is removed so that a
    # pass which started from the beginning again would lose its period.
    conn = store._connect()
    conn.execute(
        "UPDATE signal_outcomes SET complete = 1, outcome = 'followed_through' "
        "WHERE product_id = 'SOL-USD'"
    )
    conn.execute("DELETE FROM signal_outcomes WHERE started_ts = ?", (T0,))
    conn.commit()
    conn.close()
    store._market_periods.refresh()

    assert store.coin_scorecard("BTC-USD")["market_wide_graded_periods"] == 3


def test_a_failed_market_count_leaves_the_rest_of_the_track_record(
    store, monkeypatch, caplog
):
    add(store, "BTC-USD", BREAKOUT_UP, T0)

    def fail():
        raise RuntimeError("disk I/O error")

    monkeypatch.setattr(store._market_periods, "refresh", fail)
    result = store.coin_scorecard("BTC-USD")

    assert result["market_wide_graded_periods"] is None
    assert result["coin_graded_periods"] == 1
    assert "Counting market-wide signal periods failed" in caplog.text


# --- cost ------------------------------------------------------------------


def test_one_coin_is_read_through_its_own_index(store, monkeypatch):
    """Opening a dossier read every finished row in the store: 1.7 GB live."""
    add(store, "BTC-USD", BREAKOUT_UP, T0)
    connect, statements = store._connect, []

    def traced():
        conn = connect()
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(store, "_connect", traced)
    store.coin_scorecard("BTC-USD")

    conn = connect()
    try:
        reads = [sql for sql in statements if "product_id = " in sql]
        assert len(reads) == 2
        for sql in reads:
            plan = conn.execute(
                f"EXPLAIN QUERY PLAN {sql}", ("BTC-USD",) * sql.count("?")
            ).fetchall()
            assert "ix_signal_outcomes_product" in plan[0]["detail"], sql
    finally:
        conn.close()


# --- once matched controls exist -------------------------------------------


def test_controls_are_active_only_when_they_are_really_being_collected(
    tmp_path, enable_controls
):
    configured = SignalOutcomeStore(
        tmp_path / "configured.sqlite", collection_methodology="v2_test"
    )
    assert configured.coin_scorecard("BTC-USD")["matched_controls_active"] is False
    assert configured.history_for({})["matched_controls_active"] is False

    enable_controls(configured)
    assert configured.coin_scorecard("BTC-USD")["matched_controls_active"] is True
    configured._history_cache.clear()
    assert configured.history_for({})["matched_controls_active"] is True

    legacy = enable_controls(
        SignalOutcomeStore(
            tmp_path / "legacy.sqlite",
            collection_methodology=LEGACY_METHODOLOGY_VERSION,
        )
    )
    assert legacy.coin_scorecard("BTC-USD")["matched_controls_active"] is False


def test_a_measured_card_says_so(tmp_path, relaxed_evidence_gate, enable_controls):
    """The dossier shows a rate only on a track marked measured, and the
    server never marked one, so a published rate would have stayed hidden."""
    store = enable_controls(
        SignalOutcomeStore(
            tmp_path / "measured.sqlite",
            collection_methodology="v2_test",
            publishable_methodology="v2_test",
        )
    )
    add(store, "BTC-USD", BREAKOUT_UP, *(T0 + n * PERIOD for n in range(6)))

    card = card_for(store.coin_scorecard("BTC-USD"), BREAKOUT_UP)

    assert card["win_rate"] == 1.0
    assert card["peer_status"] == "measured"
    assert card["peer_market_periods"] == 6
    assert card["placebo_status"] == "learning"
    assert card["coin_graded_periods"] == 6
