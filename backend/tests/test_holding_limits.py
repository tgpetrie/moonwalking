"""The owner's two limits on sharp-move phone messages: saved, read and obeyed."""

import sqlite3
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import holding_levels
import holding_limits as hl
import holdings_brief as hb
import holdings_watch as hw

RISE, FALL = 104.0, 96.0
MEDIUM = 10  # coins held, at about $100 each


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for name in (
        *hl.SETTINGS.values(),
        "MW_ALERT_CAP_RESET_TS",
        "MW_WATCH_COOLDOWN_SECONDS",
        "MW_WATCH_MAX_MINOR_PER_DAY",
        "MW_WATCH_MAX_URGENT_PER_HOUR",
        "MW_WATCH_SENSITIVITY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MW_WATCH_PROXIMITY_MODE", "legacy")
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "0")


@pytest.fixture
def store(tmp_path):
    return hb.HoldingsBriefStore(tmp_path / "limits.sqlite")


class Sender:
    """Telegram stand-in that records new messages and quiet edits."""

    def __init__(self):
        self.sent, self.edits = [], []
        self.local = threading.local()

    def configured(self):
        return True

    def dispatch(self, text, topic, edit=None, markup=None, loud=False):
        if edit:
            self.edits.append((edit[2], text))
        else:
            self.sent.append(text)
        self.local.receipt = edit or ("-100", None, len(self.sent))
        return True, "sent"


def seen(symbol, price, held=MEDIUM, stop=50.0):
    """What the watch reports for a coin that went from 100 to ``price`` in 5 minutes."""
    tape = hw.PriceTape()
    tape.add(symbol, 0, 100.0)
    tape.add(symbol, 300, price)
    entry = dict(
        symbol=symbol,
        available=True,
        quantity=held,
        value_usd=held * 100,
        share_pct=None,
        stop_trigger=stop,
        first_trim=300.0,
        atr_pct=1.0,
    )
    return hw.evaluate(
        [entry], {symbol: price}, tape=tape, now=300, total_usd=1_000_000
    )


def send(store, sender, events, now):
    results = hw.deliver(events, store=store, sender=sender, now=now)
    return [(r["symbol"], r["kind"], r["delivery"]) for r in results]


def limits(store):
    return {k: v["per_day"] for k, v in hl.snapshot(store, 300)["limits"].items()}


def broken():
    raise sqlite3.OperationalError("disk I/O error")


def test_the_starting_numbers_hold_until_the_owner_saves_their_own(store, monkeypatch):
    first = hl.snapshot(store, 300)
    assert first == {
        "limits": {
            "sharp_rise": {"per_day": 3, "saved": False, "sent_24h": 0},
            "sharp_drop": {"per_day": 8, "saved": False, "sent_24h": 0},
        },
        "most": 200,
        "unreadable": False,
    }
    monkeypatch.setenv(hl.SETTINGS["sharp_rise"], "5")
    monkeypatch.setenv(hl.SETTINGS["sharp_drop"], "6")
    assert limits(store) == {"sharp_rise": 5, "sharp_drop": 6}
    hl.save(store, {"sharp_rise": 1}, 300)
    after = hl.snapshot(store, 300)["limits"]
    assert after["sharp_rise"] == {"per_day": 1, "saved": True, "sent_24h": 0}
    assert after["sharp_drop"] == {"per_day": 6, "saved": False, "sent_24h": 0}


@pytest.mark.parametrize("kind, price", [("sharp_rise", RISE), ("sharp_drop", FALL)])
def test_a_saved_limit_works_from_the_next_alert_and_after_a_restart(
    store, kind, price
):
    sender = Sender()
    hl.save(store, {kind: 1}, 300)
    assert send(store, sender, seen("AAA", price), 300) == [("AAA", kind, "sent")]
    capped = [("BBB", kind, "skipped:daily_cap")]
    assert send(store, sender, seen("BBB", price), 310) == capped
    hl.save(store, {kind: 2}, 320)
    assert send(store, sender, seen("CCC", price), 330) == [("CCC", kind, "sent")]
    assert hl.snapshot(store, 340)["limits"][kind]["sent_24h"] == 2

    restarted = hb.HoldingsBriefStore(store.db_path)
    assert limits(restarted)[kind] == 2
    capped = [("DDD", kind, "skipped:daily_cap")]
    assert send(restarted, sender, seen("DDD", price), 350) == capped
    # The first message is a day old by then, so there is room again.
    day_later = 300 + 86_400 + 1
    assert send(restarted, sender, seen("EEE", price), day_later) == [
        ("EEE", kind, "sent")
    ]


def test_zero_sends_none_and_the_page_still_lists_every_alert(store):
    sender = Sender()
    hl.save(store, {"sharp_rise": 0, "sharp_drop": 0}, 300)
    for symbol, price in (("AAA", RISE), ("BBB", FALL)):
        [(_, _, delivery)] = send(store, sender, seen(symbol, price), 300)
        assert delivery == "skipped:daily_cap"
    assert sender.sent == []
    listed = {
        (a["symbol"], a["kind"], a["small"])
        for a in holding_levels.past_alerts(store, 400)
    }
    assert listed == {("AAA", "sharp_rise", False), ("BBB", "sharp_drop", False)}


def test_the_limits_touch_no_other_alert(store):
    sender = Sender()
    hl.save(store, {"sharp_rise": 0, "sharp_drop": 0}, 300)
    assert send(store, sender, seen("AAA", 99.0, stop=99.5), 300) == [
        ("AAA", "stop_hit", "sent")
    ]
    halted = dict(seen("BBB", 99.0, stop=99.5)[0], kind="pair_halted", urgent=True)
    assert send(store, sender, [halted], 310) == [("BBB", "pair_halted", "sent")]


@pytest.mark.parametrize(
    "number", [-1, 201, 10**30, 3.5, 3.0, True, "3", "", None, [3], {"n": 3}]
)
@pytest.mark.parametrize("kind", ["sharp_rise", "sharp_drop"])
def test_a_bad_number_is_refused_and_nothing_changes(store, kind, number):
    hl.save(store, {"sharp_rise": 4, "sharp_drop": 7}, 300)
    good = {"sharp_rise": 5, "sharp_drop": 6}
    with pytest.raises(ValueError, match="use a whole number from 0 to 200"):
        hl.save(store, {**good, kind: number}, 310)
    assert limits(store) == {"sharp_rise": 4, "sharp_drop": 7}


@pytest.mark.parametrize("wanted", [None, [], {}, 3, "sharp_rise", {"stop_hit": 0}])
def test_only_the_two_sharp_moves_have_a_limit_to_save(store, wanted):
    with pytest.raises(ValueError):
        hl.save(store, wanted, 300)
    with pytest.raises(ValueError):
        hl.save(store, {"sharp_rise": 5, "stop_hit": 0}, 300)
    assert not any(v["saved"] for v in hl.snapshot(store, 300)["limits"].values())


@pytest.mark.parametrize("number", [0, 200])
def test_both_ends_of_the_range_can_be_saved(store, number):
    hl.save(store, {"sharp_rise": number, "sharp_drop": number}, 300)
    assert limits(store) == {"sharp_rise": number, "sharp_drop": number}


def test_an_unreadable_file_keeps_the_last_limit_read(store, monkeypatch):
    sender = Sender()
    hl.save(store, {"sharp_rise": 1}, 300)
    monkeypatch.setattr(store, "_connect", broken)
    page = hl.snapshot(store, 300)
    assert page["unreadable"] is True
    assert page["limits"]["sharp_rise"] == {
        "per_day": 1,
        "saved": True,
        "sent_24h": None,
    }
    assert send(store, sender, seen("AAA", RISE), 300) == [
        ("AAA", "sharp_rise", "sent")
    ]
    # One is the owner's number. Three, the starting number, would let this out.
    assert send(store, sender, seen("BBB", RISE), 310) == [
        ("BBB", "sharp_rise", "skipped:daily_cap")
    ]


def test_a_limit_never_read_holds_back_only_what_it_limits(store, monkeypatch):
    sender = Sender()
    hl.save(hb.HoldingsBriefStore(store.db_path), {"sharp_rise": 1}, 200)
    monkeypatch.setattr(store, "_connect", broken)
    page = hl.snapshot(store, 300)
    assert page["unreadable"] is True
    assert [v["per_day"] for v in page["limits"].values()] == [None, None]
    for symbol, price in (("AAA", RISE), ("BBB", FALL)):
        [(_, _, delivery)] = send(store, sender, seen(symbol, price), 300)
        assert delivery == "skipped:daily_cap"
    assert send(store, sender, seen("CCC", 99.0, stop=99.5), 310) == [
        ("CCC", "stop_hit", "sent")
    ]
    monkeypatch.undo()
    assert limits(store) == {"sharp_rise": 1, "sharp_drop": 8}


def test_a_save_that_fails_keeps_the_old_limits(store, monkeypatch):
    hl.save(store, {"sharp_rise": 4, "sharp_drop": 7}, 300)
    with monkeypatch.context() as patch:
        patch.setattr(store, "_connect", broken)
        with pytest.raises(sqlite3.OperationalError):
            hl.save(store, {"sharp_rise": 9}, 310)
        assert limits(store) == {"sharp_rise": 4, "sharp_drop": 7}
    assert limits(store) == {"sharp_rise": 4, "sharp_drop": 7}


def test_a_slow_read_does_not_bring_back_the_old_number(store, monkeypatch):
    hl.save(store, {"sharp_rise": 3}, 1)
    reading, saved, rows = threading.Event(), threading.Event(), hl._rows

    def slow(db):
        found = rows(db)
        if threading.current_thread() is reader:
            reading.set()
            saved.wait(0.3)
        return found

    monkeypatch.setattr(hl, "_rows", slow)
    reader = threading.Thread(target=hl.per_day, args=(store, "sharp_rise"))
    reader.start()
    reading.wait(5)
    hl.save(store, {"sharp_rise": 9}, 2)
    saved.set()
    reader.join()
    assert store.saved_limits["sharp_rise"] == 9
