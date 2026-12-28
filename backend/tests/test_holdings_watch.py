import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import holdings_brief as hb
import holdings_watch as hw


class FakeSender:
    def __init__(self, configured=True, ok=True):
        self._configured = configured
        self._ok = ok
        self.sent = []

    def configured(self):
        return self._configured

    def send_html(self, text):
        self.sent.append(text)
        return (True, "sent") if self._ok else (False, "http429")


def _entry(
    symbol="SOL", *, qty=100.0, stop=95.0, trim=112.0, atr_pct=1.0, available=True
):
    return {
        "symbol": symbol,
        "available": available,
        "quantity": qty,
        "value_usd": qty * 100,
        "share_pct": None,
        "stop_trigger": stop if available else None,
        "first_trim": trim if available else None,
        "atr_pct": atr_pct,
    }


@pytest.fixture
def store(tmp_path):
    return hb.HoldingsBriefStore(tmp_path / "watch.sqlite")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in (
        "MW_WATCH_SENSITIVITY",
        "MW_WATCH_COOLDOWN_SECONDS",
        "MW_WATCH_MAX_MINOR_PER_DAY",
        "MW_WATCH_MAX_URGENT_PER_HOUR",
        "MW_WATCH_LARGE_USD",
        "MW_WATCH_MEDIUM_USD",
        "MW_WATCH_LARGE_SHARE_PCT",
        "MW_WATCH_MEDIUM_SHARE_PCT",
    ):
        monkeypatch.delenv(name, raising=False)
    # These tests cover the flat-band per-tick path; the structural state
    # engine has its own tests in test_holding_proximity.py.
    monkeypatch.setenv("MW_WATCH_PROXIMITY_MODE", "legacy")


def _kinds(events):
    return [e["kind"] for e in events]


def test_quiet_market_gives_no_events():
    tape = hw.PriceTape()
    events = hw.evaluate(
        [_entry()], {"SOL": 100.0}, tape=tape, now=1000, total_usd=50_000
    )
    assert events == []


def test_large_position_near_stop_is_urgent_look_now():
    events = hw.evaluate(
        [_entry()], {"SOL": 97.0}, tape=hw.PriceTape(), now=1, total_usd=50_000
    )
    assert _kinds(events) == ["near_stop"]
    event = events[0]
    assert event["tier"] == "large" and event["urgent"] is True
    text = hw.format_message(event)
    assert "LOOK NOW" in text and "SOL is 2.1% above its stop" in text
    assert "no orders placed" in text and "/app/portfolio" in text


def test_medium_position_has_a_narrower_band():
    entry = _entry(qty=8)  # $800 of $50k: medium
    assert (
        hw.evaluate(
            [entry], {"SOL": 97.0}, tape=hw.PriceTape(), now=1, total_usd=50_000
        )
        == []
    )
    events = hw.evaluate(
        [entry], {"SOL": 96.0}, tape=hw.PriceTape(), now=1, total_usd=50_000
    )
    assert _kinds(events) == ["near_stop"] and events[0]["urgent"] is False
    assert "Heads up" in hw.format_message(events[0])


def test_small_position_alerts_only_on_stop_hit():
    entry = _entry(qty=1)  # $100: small
    tape = hw.PriceTape()
    assert hw.evaluate([entry], {"SOL": 95.5}, tape=tape, now=1, total_usd=50_000) == []
    events = hw.evaluate([entry], {"SOL": 94.0}, tape=tape, now=1, total_usd=50_000)
    assert _kinds(events) == ["stop_hit"] and events[0]["urgent"] is True
    assert "small position" in hw.format_message(events[0])


@pytest.mark.parametrize("spot", [0.004291, 0.005795])
def test_bigtime_breach_uses_portfolio_stop_and_never_lists_old_target(spot):
    entry = dict(
        _entry("BIGTIME", qty=55_000, stop=0.005795, trim=0.007),
        hourly_atr=0.0001,
        atr_48h=0.00015,
        volume_24h_usd=500_000,
        price_increment="0.000001",
        orders_known=True,
    )
    observations = []
    hw.evaluate(
        [entry],
        {"BIGTIME": spot},
        tape=hw.PriceTape(),
        now=1,
        total_usd=23_600,
        observations=observations,
        level_mode="state",
    )
    move = {
        "symbol": "BIGTIME",
        "kind": "stop_hit",
        "from": "NEAR_STOP",
        "to": "STOP_HIT",
    }
    (event,) = hw.transition_events([move], observations)
    text = hw.format_message(event)
    assert "POST-STOP / BREACHED" in text and "+35.1%" not in text
    assert "Stop " not in text.split("<pre>")[1].split("</pre>")[0]
    assert "Trim" not in text and "UNPROTECTED" in text
    assert event["volume_24h_usd"] == entry["volume_24h_usd"]
    trigger, limit = hb.holding_defense.next_stop(entry, spot)
    assert 0 < limit < trigger < spot
    assert (
        f"New stop under spot ${hb.level_price(trigger)} / limit ${hb.level_price(limit)}"
        in text
    )

    del entry["atr_48h"]
    entry["orders_known"] = False
    legacy = hw.evaluate(
        [entry],
        {"BIGTIME": spot},
        tape=hw.PriceTape(),
        now=1,
        total_usd=23_600,
        level_mode="legacy",
    )[0]
    unknown = hw.format_message(legacy)
    assert "New stop" not in unknown and "UNPROTECTED" not in unknown
    assert "order status unknown" in unknown


def test_trim_hit_and_near_trim():
    events = hw.evaluate(
        [_entry()], {"SOL": 113.0}, tape=hw.PriceTape(), now=1, total_usd=50_000
    )
    assert _kinds(events) == ["trim_hit"]
    events = hw.evaluate(
        [_entry()], {"SOL": 110.5}, tape=hw.PriceTape(), now=1, total_usd=50_000
    )
    assert _kinds(events) == ["near_trim"]


def test_unavailable_levels_still_watch_moves_but_not_levels():
    tape = hw.PriceTape()
    entry = _entry(available=False)
    tape.add("SOL", 0, 100.0)
    tape.add("SOL", 300, 96.0)
    events = hw.evaluate([entry], {"SOL": 96.0}, tape=tape, now=300, total_usd=50_000)
    assert _kinds(events) == ["sharp_drop"]


def test_sharp_drop_threshold_scales_with_volatility():
    calm, wild = _entry(atr_pct=1.0, stop=80), _entry(atr_pct=8.0, stop=80)
    for entry in (calm, wild):
        tape = hw.PriceTape()
        for ts in range(0, 301, 10):
            tape.add("SOL", ts, 100.0 - 3.0 * ts / 300)  # -3% over 5 min
        entry["events"] = _kinds(
            hw.evaluate([entry], {"SOL": 97.0}, tape=tape, now=300, total_usd=50_000)
        )
    assert calm["events"] == ["sharp_drop"]
    assert wild["events"] == []  # 3% is ordinary for a coin with 8% hourly ATR


def test_move_threshold_has_a_floor():
    rule = hw.TIER_RULES["large"]
    assert hw.move_threshold(rule, 0.1, 300, 1.0) == rule["move_floor_300"]
    assert hw.move_threshold(rule, 6.0, 900, 1.0) == pytest.approx(2.0 * 6.0 * 0.5)
    assert hw.move_threshold(rule, None, 300, 1.0) == rule["move_floor_300"] * 1.5
    assert hw.move_threshold(rule, 0.1, 300, 2.0) == rule["move_floor_300"] / 2


def test_sharp_rise_is_not_urgent():
    tape = hw.PriceTape()
    tape.add("SOL", 0, 100.0)
    tape.add("SOL", 300, 103.0)
    events = hw.evaluate(
        [_entry(trim=200)], {"SOL": 103.0}, tape=tape, now=300, total_usd=50_000
    )
    assert _kinds(events) == ["sharp_rise"] and events[0]["urgent"] is False


def test_tape_needs_a_sample_near_the_window_start():
    tape = hw.PriceTape()
    tape.add("SOL", 250, 100.0)
    tape.add("SOL", 300, 90.0)
    assert tape.change_pct("SOL", 300, 300) is None  # only 50 s of history
    tape = hw.PriceTape()
    tape.add("SOL", 0, 100.0)
    tape.add("SOL", 300, 90.0)
    assert tape.change_pct("SOL", 300, 300) == pytest.approx(-10.0)
    assert tape.change_pct("SOL", 300, 300 + hw.MAX_PRICE_AGE_SECONDS + 1) is None


def test_tape_ignores_repeated_quotes_and_drops_old_samples():
    tape = hw.PriceTape(keep_seconds=100)
    tape.add("SOL", 10, 1.0)
    tape.add("SOL", 10, 2.0)
    tape.add("SOL", 200, 3.0)
    assert list(tape._data["SOL"]) == [(200, 3.0)]


def test_volume_spike_uses_tier_multiple():
    events = hw.evaluate(
        [_entry()],
        {"SOL": 100.0},
        tape=hw.PriceTape(),
        now=1,
        total_usd=50_000,
        volume_ratios={"SOL": 3.5},
    )
    assert _kinds(events) == ["volume_spike"]
    assert "3.5× the previous hour" in hw.format_message(events[0])
    medium = _entry(qty=8)
    assert (
        hw.evaluate(
            [medium],
            {"SOL": 100.0},
            tape=hw.PriceTape(),
            now=1,
            total_usd=50_000,
            volume_ratios={"SOL": 3.5},
        )
        == []
    )


def test_live_value_sets_the_tier():
    entry = _entry(qty=60)  # $6,000 at 100, $3,000 at 50
    events = hw.evaluate(
        [entry], {"SOL": 50.0}, tape=hw.PriceTape(), now=1, total_usd=100_000
    )
    assert events[0]["tier"] == "medium" and events[0]["value_usd"] == 3000


def test_urgent_events_sort_first():
    entries = [_entry("AAA", qty=8, trim=101), _entry("BBB", qty=1, stop=99)]
    events = hw.evaluate(
        entries,
        {"AAA": 102.0, "BBB": 98.0},
        tape=hw.PriceTape(),
        now=1,
        total_usd=50_000,
    )
    assert [(e["symbol"], e["kind"]) for e in events] == [
        ("BBB", "stop_hit"),
        ("AAA", "trim_hit"),
    ]


def test_cooldown_suppresses_repeats(store):
    sender = FakeSender()
    event = hw.evaluate(
        [_entry()], {"SOL": 97.0}, tape=hw.PriceTape(), now=1, total_usd=50_000
    )
    assert (
        hw.deliver(event, store=store, sender=sender, now=1000)[0]["delivery"] == "sent"
    )
    assert hw.deliver(event, store=store, sender=sender, now=1100) == []
    assert len(sender.sent) == 1
    # after the cooldown the same event may alert again
    assert (
        hw.deliver(event, store=store, sender=sender, now=1000 + 1801)[0]["delivery"]
        == "sent"
    )


def test_escalation_only_when_materially_worse(store):
    sender = FakeSender()
    first = hw.evaluate(
        [_entry()], {"SOL": 97.0}, tape=hw.PriceTape(), now=1, total_usd=50_000
    )
    hw.deliver(first, store=store, sender=sender, now=1000)
    slightly = hw.evaluate(
        [_entry()], {"SOL": 96.8}, tape=hw.PriceTape(), now=1, total_usd=50_000
    )
    assert hw.deliver(slightly, store=store, sender=sender, now=1010) == []
    much = hw.evaluate(
        [_entry()], {"SOL": 95.8}, tape=hw.PriceTape(), now=1, total_usd=50_000
    )
    result = hw.deliver(much, store=store, sender=sender, now=1020)
    assert result[0]["delivery"] == "sent"
    assert "worse than the last alert" in sender.sent[-1]


def test_minor_alerts_respect_daily_cap_but_urgent_do_not(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_MAX_MINOR_PER_DAY", "1")
    sender = FakeSender()
    minor_a = hw.evaluate(
        [_entry("AAA", trim=101)],
        {"AAA": 100.5},
        tape=hw.PriceTape(),
        now=1,
        total_usd=50_000,
    )
    minor_b = hw.evaluate(
        [_entry("BBB", trim=101)],
        {"BBB": 100.5},
        tape=hw.PriceTape(),
        now=1,
        total_usd=50_000,
    )
    assert (
        hw.deliver(minor_a, store=store, sender=sender, now=10)[0]["delivery"] == "sent"
    )
    assert (
        hw.deliver(minor_b, store=store, sender=sender, now=20)[0]["delivery"]
        == "skipped:daily_cap"
    )
    urgent = hw.evaluate(
        [_entry("CCC")], {"CCC": 94.0}, tape=hw.PriceTape(), now=1, total_usd=50_000
    )
    assert (
        hw.deliver(urgent, store=store, sender=sender, now=30)[0]["delivery"] == "sent"
    )


def test_urgent_alerts_have_an_hourly_ceiling(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_MAX_URGENT_PER_HOUR", "2")
    sender = FakeSender()
    results = []
    for i, sym in enumerate(["AAA", "BBB", "CCC"]):
        events = hw.evaluate(
            [_entry(sym)], {sym: 94.0}, tape=hw.PriceTape(), now=1, total_usd=50_000
        )
        results += hw.deliver(events, store=store, sender=sender, now=100 + i)
    assert [r["delivery"] for r in results] == [
        "sent",
        "sent",
        "skipped:urgent_hourly_cap",
    ]


def test_unconfigured_sender_records_alert_for_the_page(store):
    events = hw.evaluate(
        [_entry()], {"SOL": 94.0}, tape=hw.PriceTape(), now=1, total_usd=50_000
    )
    hw.deliver(events, store=store, sender=FakeSender(configured=False), now=5)
    recent = store.recent_alerts()
    assert (
        recent[0]["kind"] == "stop_hit"
        and recent[0]["delivery"] == "skipped:not_configured"
    )
    assert recent[0]["urgent"] is True


def test_failed_send_does_not_count_toward_caps(store):
    events = hw.evaluate(
        [_entry()], {"SOL": 94.0}, tape=hw.PriceTape(), now=1, total_usd=50_000
    )
    hw.deliver(events, store=store, sender=FakeSender(ok=False), now=5)
    assert store.alerts_sent_since(0, urgent=True) == 0


def test_tick_skips_on_stale_prices_and_without_a_brief(store):
    watcher = hw.HoldingsWatcher()
    assert watcher.tick(
        store=store, sender=FakeSender(), prices={}, prices_ts=0, now=100
    ) == {"skipped": "prices_stale"}
    assert watcher.tick(
        store=store, sender=FakeSender(), prices={}, prices_ts=100, now=100
    ) == {"skipped": "no_brief_yet"}


def test_tick_uses_latest_brief_and_total(store):
    store.record([_entry()], [], now=1, meta={"portfolio_total_usd": 50_000})
    watcher = hw.HoldingsWatcher()
    sender = FakeSender()
    result = watcher.tick(
        store=store, sender=sender, prices={"SOL": 94.0}, prices_ts=100, now=101
    )
    assert result["events"] == 1 and result["recorded"][0]["kind"] == "stop_hit"
    assert len(sender.sent) == 1


def test_tick_ignores_expired_carried_levels_but_keeps_moves(store, monkeypatch):
    monkeypatch.setenv("MW_HOLDINGS_BRIEF_CARRY_MAX_SECONDS", "3600")
    carried = dict(_entry(), stale=True, as_of=1_000)
    store.record([carried], [], now=1_000, meta={"portfolio_total_usd": 50_000})
    sender = FakeSender()

    within = hw.HoldingsWatcher().tick(
        store=store, sender=sender, prices={"SOL": 94.0}, prices_ts=4_590, now=4_600
    )
    assert within["recorded"][0]["kind"] == "stop_hit"

    watcher = hw.HoldingsWatcher()
    watcher.tape.add("SOL", 4_610, 100.0)
    late = watcher.tick(
        store=store, sender=sender, prices={"SOL": 80.0}, prices_ts=4_900, now=4_910
    )
    kinds = {r["kind"] for r in late["recorded"]}
    assert "stop_hit" not in kinds and "near_stop" not in kinds
    assert "sharp_drop" in kinds  # non-level alerts still fire


def test_expire_carried_only_touches_old_carried_levels(monkeypatch):
    monkeypatch.setenv("MW_HOLDINGS_BRIEF_CARRY_MAX_SECONDS", "3600")
    fresh = dict(_entry("SOL"), as_of=1_000)
    carried = dict(_entry("ETH"), stale=True, as_of=1_000)
    recent = dict(_entry("BTC"), stale=True, as_of=4_000)
    out = {e["symbol"]: e for e in hb.expire_carried([fresh, carried, recent], 5_000)}
    assert out["SOL"] == fresh and out["BTC"] == recent
    assert out["ETH"]["available"] is False and out["ETH"]["stop_trigger"] is None
    assert out["ETH"]["quantity"] == carried["quantity"]
    assert out["ETH"]["atr_pct"] == carried["atr_pct"]


def test_alert_carries_context_lines_not_the_old_faq():
    events = hw.evaluate(
        [_entry()], {"SOL": 97.0}, tape=hw.PriceTape(), now=1, total_usd=50_000
    )
    text = hw.format_message(
        events[0],
        context_lines=["1h -2.0% vs BTC -0.1%: weaker than BTC."],
    )
    assert "Why this alert" not in text and "<blockquote" not in text
    assert "• 1h -2.0% vs BTC -0.1%: weaker than BTC." in text
    assert "/app/portfolio?focus=SOL" in text


def test_cap_reset_reopens_the_daily_minor_cap(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_MAX_MINOR_PER_DAY", "1")
    sender = FakeSender()

    def minor(sym):
        return hw.evaluate(
            [_entry(sym, trim=101)],
            {sym: 100.5},
            tape=hw.PriceTape(),
            now=1,
            total_usd=50_000,
        )

    assert (
        hw.deliver(minor("AAA"), store=store, sender=sender, now=10)[0]["delivery"]
        == "sent"
    )
    assert (
        hw.deliver(minor("BBB"), store=store, sender=sender, now=20)[0]["delivery"]
        == "skipped:daily_cap"
    )
    monkeypatch.setenv("MW_ALERT_CAP_RESET_TS", "25")
    assert (
        hw.deliver(minor("CCC"), store=store, sender=sender, now=30)[0]["delivery"]
        == "sent"
    )
    assert (
        hw.deliver(minor("DDD"), store=store, sender=sender, now=40)[0]["delivery"]
        == "skipped:daily_cap"
    )


@pytest.mark.parametrize("mode", ["legacy", "state"])
def test_stablecoins_get_no_level_alerts_even_from_an_old_snapshot(
    store, monkeypatch, mode
):
    monkeypatch.setenv("MW_WATCH_PROXIMITY_MODE", mode)
    # Saved before stablecoins lost their levels: price is past the first trim.
    entries = [
        dict(
            _entry(symbol, stop=0.9, trim=0.999, qty=9000),
            hourly_atr=0.005,
            support_low=0.92,
            support_high=0.93,
        )
        for symbol in ("USDT", "SOL")
    ]
    store.record(entries, [], now=990)
    sender = FakeSender()
    watcher = hw.HoldingsWatcher()
    for now, price in ((1000, 0.98), (1008, 1.0)):
        prices = {"USDT": price, "SOL": price}
        watcher.tick(store=store, sender=sender, prices=prices, prices_ts=now, now=now)
    alerts = [(a["symbol"], a["kind"]) for a in store.recent_alerts()]
    assert ("SOL", "trim_hit") in alerts
    assert not [a for a in alerts if a[0] == "USDT"]
    assert not any("USDT" in text for text in sender.sent)


def test_a_stablecoin_losing_its_peg_still_alerts():
    tape = hw.PriceTape()
    tape.add("USDC", 100, 1.0)
    tape.add("USDC", 1000, 0.93)
    entry = _entry("USDC", qty=9000, available=False)
    events = hw.evaluate([entry], {"USDC": 0.93}, tape=tape, now=1000)
    assert _kinds(events) == ["sharp_drop"]


def test_history_hides_old_stablecoin_level_alerts(store):
    base = dict(now=1, tier="small", urgent=False, severity=1, delivery="sent")
    for symbol, kind in (
        ("PYUSD", "trim_hit"),
        ("DAI", "near_stop"),
        ("DAI", "sharp_drop"),
        ("AMP", "trim_hit"),
    ):
        store.record_alert(symbol=symbol, kind=kind, text=symbol, **base)
    assert [(a["symbol"], a["kind"]) for a in store.recent_alerts()] == [
        ("AMP", "trim_hit"),
        ("DAI", "sharp_drop"),
    ]
