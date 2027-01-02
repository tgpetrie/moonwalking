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
MEDIUM, LARGE = 10, 100  # coins held, at about $100 each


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
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "0")  # the last tests turn it on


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


def test_a_large_holdings_sharp_drop_passes_every_limit(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_MAX_URGENT_PER_HOUR", "1")
    sender = Sender()
    hl.save(store, {"sharp_rise": 0, "sharp_drop": 0}, 300)
    assert send(store, sender, seen("AAA", 99.0, stop=99.5), 300) == [
        ("AAA", "stop_hit", "sent")
    ]
    # That was this hour's only urgent message for every other alert.
    assert send(store, sender, seen("BBB", 99.0, stop=99.5), 310) == [
        ("BBB", "stop_hit", "skipped:urgent_hourly_cap")
    ]
    assert send(store, sender, seen("BIG", FALL, LARGE), 320) == [
        ("BIG", "sharp_drop", "sent")
    ]
    assert send(store, sender, seen("MID", FALL), 330) == [
        ("MID", "sharp_drop", "skipped:daily_cap")
    ]
    # Only the drop: a large holding's sharp rise keeps to the owner's number.
    assert send(store, sender, seen("UP", RISE, LARGE), 340) == [
        ("UP", "sharp_rise", "skipped:daily_cap")
    ]
    # It took nothing from the limit it does not fall under.
    assert hl.snapshot(store, 350)["limits"]["sharp_drop"]["sent_24h"] == 0


def test_a_large_drop_goes_out_while_the_limits_cannot_be_read(store, monkeypatch):
    sender = Sender()
    monkeypatch.setattr(store, "_connect", broken)
    assert send(store, sender, seen("BIG", FALL, LARGE), 300) == [
        ("BIG", "sharp_drop", "sent")
    ]


def test_one_large_holding_falling_does_not_pile_up(store):
    sender = Sender()
    sent = [("BIG", "sharp_drop", "sent")]
    assert send(store, sender, seen("BIG", FALL, LARGE), 300) == sent
    for later in (308, 600, 2000):  # the same fall, seen again and again
        assert send(store, sender, seen("BIG", FALL, LARGE), later) == []
    assert send(store, sender, seen("BIG", 92.0, LARGE), 2010) == sent  # much worse
    assert send(store, sender, seen("BIG", 92.0, LARGE), 2020) == []
    assert send(store, sender, seen("BIG", FALL, LARGE), 2010 + 1801) == sent
    assert len(sender.sent) == 3


def test_a_large_drop_joining_a_group_message_sends_it_again(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "1")
    sender = Sender()
    together = [*seen("AAA", FALL), *seen("BBB", FALL), *seen("BIG", FALL, LARGE)]
    send(store, sender, together, 300)
    assert len(sender.sent) == 1  # three coins at once still share one message
    send(store, sender, seen("CCC", FALL), 310)
    assert len(sender.sent) == 1 and sender.edits[-1][0] == 1
    send(store, sender, seen("HUGE", FALL, LARGE), 320)
    assert len(sender.sent) == 2
    assert "HUGE" in sender.sent[-1] and "5 holdings" in sender.sent[-1]
    send(store, sender, seen("DDD", FALL), 330)
    assert len(sender.sent) == 2
    assert sender.edits[-1][0] == 2 and "DDD" in sender.edits[-1][1]


def test_large_holdings_crashing_together_share_their_messages(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "1")
    sender = Sender()
    coins = ("AAA", "BBB", "CCC", "DDD")

    def fall(price, now):
        for at, symbol in enumerate(coins):
            send(store, sender, seen(symbol, price, LARGE), now + 10 * at)

    fall(FALL, 300)
    # Two on their own, the group at the third, and again for the fourth.
    assert len(sender.sent) == 4 and len(sender.edits) == 0
    fall(92.0, 400)  # every one of them gets much worse
    fall(84.0, 900)
    assert len(sender.sent) == 4 and len(sender.edits) == 8
    # The sell-off goes on: mid-sized coins keep the group open, by edits.
    send(store, sender, seen("M1", FALL), 1500)
    send(store, sender, seen("M2", FALL), 2200)
    assert len(sender.sent) == 4
    fall(FALL, 2800)  # over half an hour later: one more for all four
    assert len(sender.sent) == 5 and "6 holdings" in sender.sent[-1]


def test_a_large_drop_is_not_lost_when_every_coin_had_its_own_message(
    store, monkeypatch
):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "1")
    sender = Sender()
    send(store, sender, seen("BIG", FALL, LARGE), 300)
    for symbol, now in (("AAA", 310), ("BBB", 320)):
        send(store, sender, seen(symbol, 99.0, stop=99.5), now)
    assert len(sender.sent) == 3  # one each, and no group message on top
    send(store, sender, seen("BIG", 92.0, LARGE), 330)
    assert len(sender.sent) == 4 and "BIG" in sender.sent[-1]


def test_a_coin_that_becomes_large_in_an_open_group_is_sent(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "1")
    sender = Sender()
    for at, symbol in enumerate(("AAA", "BBB", "CCC")):
        send(store, sender, seen(symbol, FALL), 300 + 10 * at)
    before = len(sender.sent)
    send(store, sender, seen("AAA", 84.0, LARGE), 400)
    assert len(sender.sent) == before + 1


def test_another_warning_in_between_does_not_add_a_message(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "1")
    sender = Sender()
    together = [*seen("AAA", FALL), *seen("BBB", FALL), *seen("BIG", FALL, LARGE)]
    send(store, sender, together, 300)
    near = send(store, sender, seen("BIG", 99.5, LARGE, stop=99.0), 400)
    worse = send(store, sender, seen("BIG", 92.0, LARGE), 500)
    assert [near[0], worse[0]] == [
        ("BIG", "near_stop", "DIGEST_BUNDLED"),
        ("BIG", "sharp_drop", "DIGEST_BUNDLED"),
    ]
    assert len(sender.sent) == 1 and len(sender.edits) == 2


def drops_used(store, now=400):
    return hl.snapshot(store, now)["limits"]["sharp_drop"]["sent_24h"]


def fall(store, sender, coins, start=300):
    """Mid-sized coins drop ten seconds apart: what came of each, in order."""
    ticks = enumerate(coins)
    sent = [send(store, sender, seen(s, FALL), start + 10 * i) for i, s in ticks]
    return [[delivery for _, _, delivery in tick] for tick in sent]


@pytest.mark.parametrize("together", [True, False])
def test_zero_sends_no_group_message_either(store, monkeypatch, together):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "1")
    sender = Sender()
    hl.save(store, {"sharp_drop": 0}, 300)
    coins = ["AAA", "BBB", "CCC", "DDD"]
    if together:
        send(store, sender, [e for s in coins for e in seen(s, FALL)], 300)
    else:
        assert fall(store, sender, coins) == [["skipped:daily_cap"]] * 4
    assert sender.sent == sender.edits == []
    assert drops_used(store) == 0
    listed = [a["symbol"] for a in holding_levels.past_alerts(store, 400)]
    assert sorted(listed) == coins


def test_a_group_message_for_drops_takes_one_of_their_limit(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "1")
    sender = Sender()
    hl.save(store, {"sharp_drop": 3}, 300)
    assert fall(store, sender, ["AAA", "BBB", "CCC", "DDD"]) == [
        ["sent"],
        ["sent"],
        ["DIGEST_BUNDLED", "sent"],  # the group message, and the last one allowed
        ["skipped:daily_cap"],
    ]
    assert len(sender.sent) == 3 and sender.edits == []
    assert drops_used(store) == 3
    restarted = hb.HoldingsBriefStore(store.db_path)
    assert fall(restarted, sender, ["EEE"], 350) == [["skipped:daily_cap"]]
    assert drops_used(restarted) == 3
    assert hl.snapshot(store, 400)["limits"]["sharp_rise"]["sent_24h"] == 0


def test_a_drop_added_to_the_group_by_an_edit_takes_none(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "1")
    sender = Sender()
    hl.save(store, {"sharp_drop": 4}, 300)
    fall(store, sender, ["AAA", "BBB", "CCC", "DDD", "EEE"])
    assert len(sender.sent) == 3 and len(sender.edits) == 2
    assert drops_used(store) == 3
    # That group has closed by now: one more message, and the limit is used up.
    later = fall(store, sender, ["FFF", "GGG"], 2000)
    assert later == [["sent"], ["skipped:daily_cap"]]
    assert drops_used(store, 1000 + 86_400) == 1  # the group's is a day old


def test_a_group_message_that_failed_takes_none(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "1")
    sender = Sender()
    fall(store, sender, ["AAA", "BBB"])
    with monkeypatch.context() as down:
        down.setattr(sender, "dispatch", lambda *_, **__: (False, "http500"))
        failed = fall(store, sender, ["CCC"], 320)
    assert failed == [["DIGEST_BUNDLED", "failed:http500"]]
    assert drops_used(store) == 2
    fall(store, sender, ["DDD"], 330)  # this time the group gets through
    assert len(sender.sent) == 3 and "CCC" in sender.sent[-1]
    assert drops_used(store) == 3


class Refusing(Sender):
    """Telegram turns down every edit, for instance because the message is gone."""

    def dispatch(self, text, topic, edit=None, **options):
        if edit:
            return False, "http400"
        return super().dispatch(text, topic, **options)


class Queueing(Sender):
    """Telegram is busy: messages go out a little later, so none can be edited."""

    def dispatch(self, text, topic, edit=None, **options):
        super().dispatch(text, topic, edit, **options)
        self.local.receipt = None
        return True, "queued"


@pytest.mark.parametrize("telegram", [Refusing, Queueing])
def test_every_new_group_message_takes_one(store, monkeypatch, telegram):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "1")
    sender = telegram()
    hl.save(store, {"sharp_drop": 5}, 300)
    fall(store, sender, ["AAA", "BBB", "CCC", "DDD"])
    assert len(sender.sent) == 4 and drops_used(store) == 4
    # A new one for another warning takes none...
    send(store, sender, seen("NEAR", 99.5, stop=99.0), 340)
    assert len(sender.sent) == 5 and drops_used(store) == 4
    # ...and the last one allowed is the last one sent.
    last = fall(store, sender, ["EEE", "FFF", "GGG"], 350)
    assert last[1:] == [["skipped:daily_cap"]] * 2
    assert len(sender.sent) == 6 and drops_used(store) == 5


def test_a_group_sent_again_for_a_large_drop_takes_none(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "1")
    sender = Sender()
    first = [*seen("AAA", FALL), *seen("BBB", FALL), *seen("BIG", FALL, LARGE)]
    send(store, sender, first, 300)
    assert len(sender.sent) == 1 and drops_used(store) == 1  # it is theirs as well
    send(store, sender, [*seen("CCC", FALL), *seen("HUGE", FALL, LARGE)], 310)
    assert len(sender.sent) == 2 and "CCC" in sender.sent[-1]
    assert drops_used(store) == 1


def test_a_group_message_that_cannot_be_recorded_still_counts(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "1")
    monkeypatch.setattr(hw.digest, "_save", lambda *_: broken())
    sender = Sender()
    hl.save(store, {"sharp_drop": 3}, 300)
    done = fall(store, sender, ["AAA", "BBB", "CCC", "DDD"])
    assert done[2:] == [["DIGEST_BUNDLED"], ["skipped:daily_cap"]]
    assert len(sender.sent) == 3


def test_a_group_message_for_stops_takes_nothing_from_the_drops(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "1")
    sender = Sender()
    near = [e for s in ("AAA", "BBB", "CCC") for e in seen(s, 99.5, stop=99.0)]
    send(store, sender, near, 300)
    assert len(sender.sent) == 1 and drops_used(store) == 0
    # A mid-sized drop joins it without a new message...
    assert fall(store, sender, ["DDD"], 310) == [["DIGEST_BUNDLED", "edited"]]
    assert "DDD" in sender.edits[-1][1] and drops_used(store) == 0
    # ...but not once the owner wants none of them.
    hl.save(store, {"sharp_drop": 0}, 320)
    assert fall(store, sender, ["EEE"], 330) == [["skipped:daily_cap"]]
    assert len(sender.sent) == len(sender.edits) == 1


def test_with_the_limit_used_up_the_other_warnings_still_share_one(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "1")
    sender = Sender()
    hl.save(store, {"sharp_drop": 0}, 300)
    near = [e for s in ("AAA", "BBB") for e in seen(s, 99.5, stop=99.0)]
    together = [*near, *seen("MID", FALL), *seen("BIG", FALL, LARGE)]
    assert set(send(store, sender, together, 300)) == {
        ("AAA", "near_stop", "DIGEST_BUNDLED"),
        ("BBB", "near_stop", "DIGEST_BUNDLED"),
        ("MID", "sharp_drop", "skipped:daily_cap"),
        ("BIG", "sharp_drop", "DIGEST_BUNDLED"),
        ("PORTFOLIO", "dip_digest", "sent"),
    }
    assert len(sender.sent) == 1
    assert "BIG" in sender.sent[0] and "MID" not in sender.sent[0]
    assert drops_used(store) == 0  # a large holding's drop takes none


def test_a_limit_never_read_starts_no_group_message(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "1")
    sender = Sender()
    monkeypatch.setattr(store, "_connect", broken)
    coins = ["AAA", "BBB", "CCC"]
    assert fall(store, sender, coins) == [["skipped:daily_cap"]] * 3
    assert sender.sent == []
