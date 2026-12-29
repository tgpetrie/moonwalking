"""When a held coin may message about its stop again: chop, depth, recovery."""

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import holding_breach as breach
import holding_proximity as proximity
import holdings_brief as hb
import holdings_watch as hw

# LMTS on 2026-12-24: stop $0.0126 and one price step is $0.0001, about 0.8%.
STOP = 0.0126
LMTS = dict(
    symbol="LMTS",
    available=True,
    stop_trigger=0.0120,
    first_trim=0.0160,
    atr_pct=1.0,
    price_increment="0.0001",
    quantity=100_000,
)
# A support-based stop on a coin with fine price steps.
SOL = dict(
    symbol="SOL",
    available=True,
    stop_trigger=100.0,
    first_trim=140.0,
    atr_pct=1.0,
    price_increment="0.01",
    quantity=20,
)
MINUTE = 60


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for name in (
        "MW_WATCH_SENSITIVITY",
        "MW_WATCH_COOLDOWN_SECONDS",
        "MW_WATCH_STOP_COOLDOWN_SECONDS",
        "MW_WATCH_MAX_URGENT_PER_HOUR",
        "MW_WATCH_STATE_HOLD_SECONDS",
        "MW_HOLDINGS_TELEGRAM_ENABLED",
        "VOLUME_FEED_MODE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MW_WATCH_PROXIMITY_MODE", "state")
    monkeypatch.setenv("SELL_LEVELS_MODE", "v1")
    monkeypatch.setenv("COINBASE_WS_ENABLED", "false")


@pytest.fixture
def store(tmp_path):
    return hb.HoldingsBriefStore(tmp_path / "breach.sqlite")


class Sender:
    def __init__(self):
        self.sent = []
        self.ok = True

    def configured(self):
        return True

    def send_html(self, text):
        self.sent.append(text)
        return (True, "sent") if self.ok else (False, "network:timeout")

    @property
    def stops(self):
        return [t for t in self.sent if "at or below its stop" in t]


def _protect(store, symbol, stop):
    """Give the coin a protective stop, as the brief does for larger positions."""
    with closing(store._connect()) as db, db:
        db.execute(
            "INSERT INTO holding_defense_state VALUES(?,?,?)",
            (symbol, stop * 1.1, stop),
        )


def _watch(store, *entries, total=10_000):
    """``play((minute, price), ...)`` holds each price from that minute on and
    returns the stop messages it sent. A new price gets four ticks at the live
    8-second pace, enough to confirm any state, then one every five minutes."""
    store.record(list(entries), [], now=1, meta={"portfolio_total_usd": total})
    watcher, sender = hw.HoldingsWatcher(), Sender()

    def play(*steps, until=None):
        before = len(sender.stops)
        ends = [at for at, _ in steps[1:]] + [until or steps[-1][0] + 1]
        for (start, price), end in zip(steps, ends):
            start, end = start * MINUTE, end * MINUTE
            for second in [*range(start, start + 32, 8), *range(start + 60, end, 300)]:
                watcher.tick(
                    store=store,
                    sender=sender,
                    prices=(
                        price
                        if isinstance(price, dict)
                        else {entries[0]["symbol"]: price}
                    ),
                    prices_ts=10_000 + second,
                    now=10_000 + second,
                    volume_ratios={},
                )
        return sender.stops[before:]

    return sender, play


@pytest.fixture
def lmts(store):
    """The coin from the report, on its protective stop."""
    _protect(store, "LMTS", STOP)
    return _watch(store, LMTS)


@pytest.fixture
def sol(store):
    return _watch(store, SOL)


# --- the reported bug -----------------------------------------------------


def test_one_price_step_of_chop_sends_one_message(lmts):
    """The live bug: $0.0124, a tick over the stop, then $0.0125 two minutes
    later sent "LMTS is at or below its stop" twice."""
    _, play = lmts
    sent = play(
        (0, 0.0129),
        (1, 0.0124),
        (2, 0.0127),
        (3, 0.0125),
        (4, 0.0127),
        (5, 0.0125),
        (6, 0.0127),
        (7, 0.0124),
        until=40,
    )
    assert len(sent) == 1
    assert "0.0124" in sent[0]


def test_a_muted_breach_is_not_replayed_when_the_quiet_time_ends(lmts):
    _, play = lmts
    assert len(play((0, 0.0129), (1, 0.0124), (2, 0.0127), (3, 0.0125))) == 1
    assert play((4, 0.0125), until=45) == []
    assert play((45, 0.0125), until=60) == []
    assert play((60, 0.0125), until=600) == []


def test_sitting_below_the_stop_is_never_repeated_on_a_timer(lmts):
    _, play = lmts
    assert len(play((0, 0.0129), (1, 0.0124), until=600)) == 1


# --- deeper ---------------------------------------------------------------


def test_each_hourly_atr_further_down_sends_again_and_moves_the_reference(sol):
    _, play = sol
    assert len(play((0, 103.0), (1, 99.5))) == 1
    assert play((2, 98.7)) == []  # 0.8 lower, ATR is about 1
    (worse,) = play((3, 98.4))
    assert "Worse than the last alert." in worse
    assert play((4, 97.6)) == []  # 0.8 below that alert, not 1.9 below the first
    assert len(play((5, 97.4))) == 1
    assert play((6, 98.5), (7, 97.4)) == []  # back to a price already alerted


@pytest.mark.parametrize("atr_pct", [4.0, None])
def test_two_and_a_half_percent_is_enough_when_atr_is_wider_or_unknown(store, atr_pct):
    _, play = _watch(store, dict(SOL, atr_pct=atr_pct))
    assert len(play((0, 130.0), (1, 99.5))) == 1
    assert play((2, 97.2)) == []  # 2.3% lower
    assert len(play((3, 97.0))) == 1


def test_one_price_step_is_chop_even_when_it_is_a_whole_atr(store):
    _protect(store, "LMTS", STOP)
    _, play = _watch(store, dict(LMTS, atr_pct=0.7))
    assert len(play((0, 0.0129), (1, 0.0125))) == 1
    assert play((2, 0.0127), (3, 0.0124)) == []
    assert len(play((4, 0.0123))) == 1  # two steps


# --- recovery -------------------------------------------------------------


def test_only_a_full_recovery_makes_the_next_breach_new(sol):
    _, play = sol
    assert len(play((0, 103.0), (1, 99.5))) == 1
    assert play((2, 101.4), (4, 99.5)) == []
    (again,) = play((5, 101.5), (7, 99.5))
    assert "worse than" not in again


def test_recovery_counts_inside_a_wild_coins_wider_state_margin(store):
    """A quarter of an 8% ATR is 2%, so the state never leaves Stop Hit."""
    _, play = _watch(store, dict(SOL, atr_pct=8.0))
    assert len(play((0, 125.0), (1, 99.5))) == 1
    assert play((2, 101.6), until=5) == []
    assert proximity.load(store)["SOL"]["state"] == "STOP_HIT"
    assert len(play((5, 99.5))) == 1


# --- one coin at a time, across restarts and failures -----------------------


def test_one_coins_quiet_time_does_not_mute_another(store):
    _, play = _watch(store, SOL, dict(SOL, symbol="ETH"))
    assert len(play((0, dict(SOL=103, ETH=103)), (1, dict(SOL=99.5, ETH=103)))) == 1
    (eth,) = play((2, dict(SOL=99.5, ETH=99.5)))
    assert "ETH is at or below its stop" in eth


def test_a_restart_keeps_the_quiet_time(store, lmts):
    _, play = lmts
    assert len(play((0, 0.0129), (1, 0.0124))) == 1
    _, play = _watch(hb.HoldingsBriefStore(store.db_path), LMTS)
    assert play((2, 0.0127), (3, 0.0125), until=45) == []
    assert play((45, 0.0125), until=60) == []
    assert len(play((61, 0.0127), (63, 0.0125))) == 1


def test_a_coin_already_below_its_stop_is_adopted_quietly(store, sol):
    """The first run after deploy: the breach was messaged before this rule."""
    hit = dict(state="STOP_HIT", since_ts=1, pending_count=0, worst="STOP_HIT")
    proximity.save(store, {"SOL": hit}, 1)
    _, play = sol
    assert play((0, 98.0), until=120) == []
    assert len(play((120, 97.0))) == 1


def test_a_failed_send_is_not_hammered_and_mutes_nothing(lmts):
    sender, play = lmts
    sender.ok = False
    assert len(play((0, 0.0129), (1, 0.0124), until=5)) == 1
    sender.ok = True
    assert len(play((5, 0.0127), (6, 0.0125))) == 1
    assert play((7, 0.0127), (8, 0.0125)) == []


def test_a_broken_gate_still_lets_the_stop_alert_out(lmts, monkeypatch):
    def broken(*_args):
        raise RuntimeError("gate")

    monkeypatch.setattr(breach, "gate", broken)
    _, play = lmts
    assert len(play((0, 0.0129), (1, 0.0124), until=60)) == 1


def test_an_unwritable_database_neither_blocks_nor_repeats_the_alert(
    store, lmts, monkeypatch
):
    def full(*_args):
        raise sqlite3.OperationalError("database or disk is full")

    _, play = lmts
    with monkeypatch.context() as patch:
        patch.setattr(breach, "save", full)
        assert len(play((0, 0.0129), (1, 0.0124), (2, 0.0127), (3, 0.0125))) == 1
    play((4, 0.0125))
    with closing(store._connect()) as db:
        saved = db.execute("SELECT * FROM holding_breach_state").fetchone()
    assert (saved["symbol"], saved["alert_price"]) == ("LMTS", 0.0124)


# --- limits and settings ----------------------------------------------------


def test_the_hourly_ceiling_holds_back_follow_ups_but_never_a_breach(
    store, monkeypatch
):
    monkeypatch.setenv("MW_WATCH_MAX_URGENT_PER_HOUR", "1")
    _protect(store, "SOL", 100.0)
    sender, play = _watch(store, SOL)
    assert len(play((0, 103.0), (1, 99.5))) == 1
    assert play((2, 98.4)) == []
    assert store.last_alert("SOL", "stop_hit")["delivery"] == (
        "skipped:urgent_hourly_cap"
    )
    assert len(play((3, 101.5), (4, 99.5))) == 1


def test_v2_continuation_does_not_replay_a_muted_breach(store, monkeypatch):
    monkeypatch.setenv("SELL_LEVELS_MODE", "v2")
    monkeypatch.setattr(hw.feed, "history", lambda s, now: ((97, 110, 2, 20, 0), None))
    _, play = _watch(store, dict(SOL, stop_trigger=96.0, atr_pct=None))
    assert len(play((0, 100.0), (1, 94.8))) == 1
    assert play((2, 93.8), until=45) == []
    assert play((46, 93.8)) == []


@pytest.mark.parametrize(
    "value, seconds",
    [(None, 2700), ("2400", 2400), ("60", 1800), ("86400", 3600), ("soon", 2700)],
)
def test_the_quiet_time_stays_between_30_and_60_minutes(monkeypatch, value, seconds):
    if value:
        monkeypatch.setenv("MW_WATCH_STOP_COOLDOWN_SECONDS", value)
    assert breach.cooldown_seconds() == seconds
