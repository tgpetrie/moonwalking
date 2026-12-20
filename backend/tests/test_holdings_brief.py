import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import holdings_brief as hb


def _entry(symbol, price, stop, trim, available=True):
    return {
        "symbol": symbol,
        "available": available,
        "price": price,
        "stop_trigger": stop,
        "first_trim": trim,
        "stop_distance_pct": hb._pct_from(price, stop),
        "trim_distance_pct": hb._pct_from(price, trim),
    }


def _row(symbol, price, stop, trim, *, available=True, qty=2.0):
    plan = {"available": available, "current_price": price}
    if available:
        plan.update(
            stop={"trigger_price": stop, "limit_price": stop * 0.99},
            profit={"first_trim_price": trim},
            support_zone={"low": stop * 0.98, "high": stop * 1.01},
        )
    else:
        plan["reason"] = "Not enough completed candle history yet."
    return {
        "symbol": symbol,
        "price_usd": price,
        "quantity": qty,
        "market_value_usd": qty * price,
        "plan": plan,
        "status": "clear",
    }


class FakeSender:
    def __init__(self, configured=True, ok=True):
        self._configured = configured
        self._ok = ok
        self.sent = []

    def configured(self):
        return self._configured

    def send_text(self, text):
        self.sent.append(text)
        return (True, "sent") if self._ok else (False, "http400:131026")


@pytest.fixture
def store(tmp_path):
    return hb.HoldingsBriefStore(tmp_path / "brief.sqlite")


def test_selects_only_watchlist_coins_that_are_held():
    held = {"BTC", "ETH", "DOGE"}
    watch = ["btc-usd", "ETH", "SOL", ""]
    assert hb.select_symbols(held, watch) == ["BTC", "ETH"]


def test_entries_keep_levels_and_distances():
    [entry] = hb.entries_from_rows([_row("SOL", 100.0, 95.0, 110.0)])
    assert entry["available"] is True
    assert entry["stop_trigger"] == 95.0
    assert entry["stop_limit"] == pytest.approx(94.05)
    assert entry["stop_distance_pct"] == -5.0
    assert entry["trim_distance_pct"] == 10.0
    assert entry["market_value_usd"] == 200.0


def test_unavailable_plan_publishes_no_levels():
    [entry] = hb.entries_from_rows([_row("SOL", 100.0, 95.0, 110.0, available=False)])
    assert entry["available"] is False
    assert entry["stop_trigger"] is None
    assert entry["reason"]


def test_first_snapshot_has_no_changes():
    assert hb.detect_changes(None, [_entry("SOL", 100, 95, 110)]) == []


def test_near_stop_fires_once_not_every_cycle():
    far = [_entry("SOL", 100, 95, 120)]
    near = [_entry("SOL", 96.5, 95, 120)]
    changes = hb.detect_changes(far, near, near=2.0, move=1.0)
    assert [c["kind"] for c in changes] == ["near_stop"]
    assert hb.detect_changes(near, near, near=2.0, move=1.0) == []


def test_breach_outranks_everything_and_does_not_repeat():
    near = [_entry("SOL", 96.5, 95, 120), _entry("ETH", 100, 80, 120)]
    breached = [_entry("SOL", 94.0, 95, 120), _entry("ETH", 100, 82, 120)]
    changes = hb.detect_changes(near, breached, near=2.0, move=1.0)
    assert [(c["kind"], c["symbol"]) for c in changes] == [
        ("stop_breached", "SOL"),
        ("stop_moved", "ETH"),
    ]
    assert hb.detect_changes(breached, breached, near=2.0, move=1.0) == []


def test_small_level_wobble_is_not_a_move():
    before = [_entry("SOL", 100, 90.0, 120)]
    after = [_entry("SOL", 100, 90.5, 120)]
    assert hb.detect_changes(before, after, near=2.0, move=1.0) == []


def test_trim_reached_and_near_trim():
    base = [_entry("SOL", 100, 90, 110), _entry("ETH", 100, 90, 110)]
    after = [_entry("SOL", 111, 90, 110), _entry("ETH", 108.5, 90, 110)]
    kinds = [(c["kind"], c["symbol"]) for c in hb.detect_changes(base, after, near=2.0, move=1.0)]
    assert kinds == [("trim_reached", "SOL"), ("near_trim", "ETH")]


def test_added_and_removed_coins():
    before = [_entry("SOL", 100, 90, 110)]
    after = [_entry("ETH", 100, 90, 110)]
    kinds = [(c["kind"], c["symbol"]) for c in hb.detect_changes(before, after)]
    assert kinds == [("added", "ETH"), ("removed", "SOL")]


def test_message_is_one_line_and_capped():
    changes = [
        {"kind": "stop_moved", "symbol": f"C{i}", "from": 1.0, "change_pct": 5.0,
         "entry": _entry(f"C{i}", 2.0, 1.05, 3.0)}
        for i in range(200)
    ]
    text = hb.message_summary(changes)
    assert "\n" not in text and "\t" not in text and "    " not in text
    assert len(text) <= hb.MESSAGE_PARAM_MAX_CHARS
    assert text.startswith("C0 stop up 1.00 to 1.05")
    assert text.endswith("more on the page)")
    shown = text.count(" stop up ")
    assert f"(+{200 - shown} more on the page)" in text


def test_short_message_has_no_overflow_note():
    changes = [{"kind": "removed", "symbol": "ETH"}]
    assert hb.message_summary(changes) == "ETH no longer in the brief"


def test_minor_changes_stay_on_the_page(store):
    sender = FakeSender()
    hb.run_cycle(store=store, rows=[_row("SOL", 100.0, 90.0, 120.0)], sender=sender, now=0)
    result = hb.run_cycle(
        store=store,
        rows=[_row("SOL", 100.0, 90.0, 125.0), _row("ETH", 100.0, 90.0, 120.0)],
        sender=sender,
        now=1800,
    )
    assert result["changes"] == 2 and result["delivery"] == "page_only"
    assert sender.sent == [] and store.sent_since(0) == 0
    assert [c["kind"] for c in store.recent_changes()[0]["changes"]] == ["trim_moved", "added"]


def test_notify_kinds_can_be_changed(monkeypatch):
    monkeypatch.setenv("MW_HOLDINGS_BRIEF_NOTIFY_KINDS", "stop_breached, bogus")
    assert hb.notify_kinds() == {"stop_breached"}
    monkeypatch.delenv("MW_HOLDINGS_BRIEF_NOTIFY_KINDS")
    assert "stop_moved" in hb.notify_kinds() and "added" not in hb.notify_kinds()


def test_sanitize_removes_newlines_and_space_runs():
    assert hb.sanitize_param("a\nb\t\tc     d") == "a b c d"


def test_next_run_lands_on_the_half_hour():
    assert hb.next_run_ts(1_000, 1800) == 1800
    assert hb.next_run_ts(1800, 1800) == 3600


def test_cycle_records_then_sends_only_on_change(store):
    sender = FakeSender()
    first = hb.run_cycle(store=store, rows=[_row("SOL", 100.0, 95.0, 120.0)], sender=sender, now=1_000)
    assert first["changes"] == 0 and sender.sent == []
    second = hb.run_cycle(store=store, rows=[_row("SOL", 96.0, 95.0, 120.0)], sender=sender, now=2_800)
    assert second["delivery"] == "sent"
    assert len(sender.sent) == 1 and "SOL" in sender.sent[0]
    latest = store.latest()
    assert latest["delivery"] == "sent" and latest["entries"][0]["price"] == 96.0
    assert store.sent_since(0) == 1


def test_daily_cap_stops_sending(store, monkeypatch):
    monkeypatch.setenv("MW_HOLDINGS_BRIEF_MAX_PER_DAY", "1")
    sender = FakeSender()
    hb.run_cycle(store=store, rows=[_row("SOL", 100.0, 95.0, 120.0)], sender=sender, now=0)
    hb.run_cycle(store=store, rows=[_row("SOL", 96.0, 95.0, 120.0)], sender=sender, now=1800)
    third = hb.run_cycle(store=store, rows=[_row("SOL", 94.0, 95.0, 120.0)], sender=sender, now=3600)
    assert third["delivery"] == "skipped:daily_cap"
    assert len(sender.sent) == 1


def test_unconfigured_sender_still_records(store):
    sender = FakeSender(configured=False)
    hb.run_cycle(store=store, rows=[_row("SOL", 100.0, 95.0, 120.0)], sender=sender, now=0)
    result = hb.run_cycle(store=store, rows=[_row("SOL", 96.0, 95.0, 120.0)], sender=sender, now=1800)
    assert result["delivery"] == "skipped:not_configured"
    assert store.recent_changes()[0]["changes"][0]["kind"] == "near_stop"


def test_outage_keeps_old_levels_and_does_not_replay_alerts(store):
    sender = FakeSender()
    hb.run_cycle(store=store, rows=[_row("SOL", 100.0, 95.0, 120.0)], sender=sender, now=0)
    hb.run_cycle(store=store, rows=[_row("SOL", 96.0, 95.0, 120.0)], sender=sender, now=1800)
    out = hb.run_cycle(
        store=store, rows=[_row("SOL", 96.0, 95.0, 120.0, available=False)], sender=sender, now=3600
    )
    assert out["changes"] == 0
    stale = store.latest()["entries"][0]
    assert stale["stale"] is True and stale["stop_trigger"] == 95.0 and stale["as_of"] == 1800
    back = hb.run_cycle(store=store, rows=[_row("SOL", 96.0, 95.0, 120.0)], sender=sender, now=5400)
    assert back["changes"] == 0
    assert len(sender.sent) == 1


def test_test_sends_count_against_cap_but_not_as_snapshots(store):
    sender = FakeSender()
    hb.run_cycle(store=store, rows=[_row("SOL", 100.0, 95.0, 120.0)], sender=sender, now=0)
    store.record_test_send(now=10)
    assert store.sent_since(0) == 1
    assert store.latest()["entries"][0]["symbol"] == "SOL"
    assert store.recent_changes() == []


def test_failed_send_is_recorded_and_not_counted(store):
    sender = FakeSender(ok=False)
    hb.run_cycle(store=store, rows=[_row("SOL", 100.0, 95.0, 120.0)], sender=sender, now=0)
    result = hb.run_cycle(store=store, rows=[_row("SOL", 96.0, 95.0, 120.0)], sender=sender, now=1800)
    assert result["delivery"] == "failed:http400:131026"
    assert store.sent_since(0) == 0
