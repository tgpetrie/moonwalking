import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import holdings_brief as hb


def _entry(symbol, price, stop, trim, available=True, tier="large", value=10_000.0):
    return {
        "symbol": symbol,
        "available": available,
        "price": price,
        "stop_trigger": stop,
        "first_trim": trim,
        "stop_distance_pct": hb._pct_from(price, stop),
        "trim_distance_pct": hb._pct_from(price, trim),
        "tier": tier,
        "value_usd": value,
    }


def _row(symbol, price, stop, trim, *, available=True, qty=2.0, atr_pct=1.5):
    plan = {"available": available, "current_price": price}
    if available:
        plan.update(
            stop={"trigger_price": stop, "limit_price": stop * 0.99},
            profit={"first_trim_price": trim},
            support_zone={"low": stop * 0.98, "high": stop * 1.01},
            market_structure={"atr_pct": atr_pct},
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

    def send_html(self, text):
        self.sent.append(text)
        return (True, "sent") if self._ok else (False, "http400")


@pytest.fixture
def store(tmp_path):
    return hb.HoldingsBriefStore(tmp_path / "brief.sqlite")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in (
        "MW_HOLDINGS_BRIEF_NOTIFY_KINDS",
        "MW_HOLDINGS_BRIEF_MAX_PER_DAY",
        "MW_WATCH_LARGE_USD",
        "MW_WATCH_LARGE_SHARE_PCT",
        "MW_WATCH_MEDIUM_USD",
        "MW_WATCH_MEDIUM_SHARE_PCT",
        "MW_APP_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)


def test_position_tiers_use_value_or_share():
    assert hb.position_tier(6000, 1) == "large"
    assert hb.position_tier(100, 12) == "large"
    assert hb.position_tier(600, 0.5) == "medium"
    assert hb.position_tier(50, 3) == "medium"
    assert hb.position_tier(50, 0.5) == "small"
    assert hb.position_tier(None, None) == "small"


def test_tier_thresholds_are_configurable(monkeypatch):
    monkeypatch.setenv("MW_WATCH_LARGE_USD", "1000")
    assert hb.position_tier(1500, 0) == "large"


def test_entries_cover_all_holdings_biggest_first():
    rows = [_row("DOGE", 0.1, 0.09, 0.12, qty=100), _row("SOL", 100, 95, 112, qty=60)]
    entries = hb.entries_from_rows(rows, total_usd=10_000, watchlist=["SOL-USD"])
    assert [e["symbol"] for e in entries] == ["SOL", "DOGE"]
    sol = entries[0]
    assert sol["value_usd"] == 6000 and sol["share_pct"] == 60.0
    assert sol["tier"] == "large" and sol["on_watchlist"] is True
    assert sol["stop_distance_pct"] == -5.0 and sol["trim_distance_pct"] == 12.0
    assert sol["atr_pct"] == 1.5
    assert entries[1]["tier"] == "small" and entries[1]["on_watchlist"] is False


def test_unavailable_plan_publishes_no_levels():
    entry = hb.entries_from_rows([_row("NEW", 5, 4, 6, available=False)])[0]
    assert entry["available"] is False
    assert entry["stop_trigger"] is None and entry["first_trim"] is None
    assert "candle history" in entry["reason"]


def test_first_snapshot_has_no_changes():
    assert hb.detect_changes(None, [_entry("SOL", 100, 95, 112)]) == []


def test_near_stop_fires_once_not_every_cycle():
    far = [_entry("SOL", 100, 95, 112)]
    near = [_entry("SOL", 96, 95, 112)]
    assert [c["kind"] for c in hb.detect_changes(far, near)] == ["near_stop"]
    assert hb.detect_changes(near, near) == []


def test_breach_does_not_repeat():
    near = [_entry("SOL", 96, 95, 112)]
    breached = [_entry("SOL", 94, 95, 112)]
    assert [c["kind"] for c in hb.detect_changes(near, breached)] == ["stop_breached"]
    assert hb.detect_changes(breached, breached) == []


def test_small_level_wobble_is_not_a_move():
    before = [_entry("SOL", 100, 95.0, 112)]
    after = [_entry("SOL", 100, 95.5, 112)]
    assert hb.detect_changes(before, after, move=1.0) == []


def test_stop_move_is_reported():
    before = [_entry("SOL", 100, 90.0, 112)]
    after = [_entry("SOL", 100, 93.0, 112)]
    change = hb.detect_changes(before, after)[0]
    assert change["kind"] == "stop_moved" and change["change_pct"] == 3.33
    assert hb.describe_change(change) == "SOL stop up 90.00 to 93.00"


def test_added_and_removed_coins():
    kinds = hb.detect_changes([_entry("ETH", 10, 9, 12)], [_entry("SOL", 100, 90, 112)])
    assert sorted(c["kind"] for c in kinds) == ["added", "removed"]
    assert (
        hb.describe_change({"kind": "removed", "symbol": "ETH"}) == "ETH no longer held"
    )


def test_brief_message_is_html_with_link_and_note(monkeypatch):
    monkeypatch.setenv("MW_APP_BASE_URL", "https://example.test/")
    change = {
        "kind": "stop_moved",
        "symbol": "S<B>",
        "entry": {**_entry("S<B>", 100, 93, 112), "tier": "large"},
        "from": 90.0,
        "change_pct": 3.33,
    }
    text = hb.brief_message([change])
    assert "S&lt;B&gt;" in text and "<B>" not in text
    assert 'href="https://example.test/app/portfolio"' in text
    assert "not proven to predict" in text and "No orders are placed" in text


def test_long_brief_message_is_capped():
    changes = [{"kind": "removed", "symbol": f"C{i:03d}"} for i in range(400)]
    text = hb.brief_message(changes, limit=600)
    assert len(text) <= 700
    assert "more on the page" in text


def test_only_stop_moves_on_big_positions_are_sent(store):
    sender = FakeSender()
    hb.run_cycle(
        store=store,
        rows=[_row("SOL", 100, 90, 112, qty=60)],
        sender=sender,
        now=1,
        total_usd=10_000,
    )
    # price nears the stop: the real-time watcher handles that, not the brief
    result = hb.run_cycle(
        store=store,
        rows=[_row("SOL", 91, 90, 112, qty=60)],
        sender=sender,
        now=2,
        total_usd=10_000,
    )
    assert result["delivery"] == "page_only" and sender.sent == []
    result = hb.run_cycle(
        store=store,
        rows=[_row("SOL", 91, 85, 112, qty=60)],
        sender=sender,
        now=3,
        total_usd=10_000,
    )
    assert result["delivery"] == "sent" and len(sender.sent) == 1
    assert store.brief_sent_since(0) == 1


@pytest.mark.parametrize(
    "prior,stop,spot,sent",
    [
        (569.0807, 575.0986, 730.66, False),  # recorded ZEC move
        (86.9, 88, 100, True),  # exactly 12% below spot
        (86.9, 87.999, 100, False),  # just over, even though display rounds
        (85, 86.7, 100, True),  # 2% rise still matters
        (86, 85, 100, True),  # widening risk
        (86, 87, None, False),  # no fresh per-symbol quote
    ],
)
def test_delivery_uses_live_gap_and_keeps_every_move(store, prior, stop, spot, sent):
    sender = FakeSender()
    for n, trigger in enumerate((prior, stop), 1):
        result = hb.run_cycle(
            store=store,
            rows=[_row("ZEC", 727.92, trigger, 844.44)],
            total_usd=10_000,
            sender=sender,
            now=n,
            live_prices={"ZEC": spot} if spot else {},
        )
    assert result["delivery"] == ("sent" if sent else "page_only")
    assert store.latest()["changes"][-1]["kind"] == "stop_moved"
    assert store.brief_sent_since(0) == int(sent)
    if sent:
        assert f"Spot ${spot:.2f}" in sender.sent[0]
        assert (
            f"${spot - stop:.2f} ({(spot - stop) / spot:.2%}) below spot"
            in sender.sent[0]
        )


def test_zec_snapshot_replays_into_playbook_reference():
    from sell_side_intelligence import build_sell_plan

    price = 730.66
    plan = build_sell_plan(
        product_id="ZEC-USD",
        current_price=price,
        levels={"support": 587.30, "atr": 12.20142857},
    )
    (entry,) = hb.entries_from_rows(
        [{"symbol": "ZEC", "price_usd": price, "quantity": 2, "plan": plan}],
        total_usd=10000,
    )
    assert entry["tier"] == "large"
    assert entry["stop_trigger"] == 575.0986
    assert entry["plan_spot"] == price
    assert entry["volatility_reference_price"] == 718.4586


def test_small_positions_never_send_from_the_brief(store):
    sender = FakeSender()
    hb.run_cycle(
        store=store,
        rows=[_row("PEPE", 1, 0.9, 1.2, qty=10)],
        sender=sender,
        now=1,
        total_usd=100_000,
    )
    result = hb.run_cycle(
        store=store,
        rows=[_row("PEPE", 1, 0.8, 1.2, qty=10)],
        sender=sender,
        now=2,
        total_usd=100_000,
    )
    assert result["delivery"] == "page_only" and sender.sent == []


def test_notify_kinds_can_be_changed(monkeypatch):
    monkeypatch.setenv(
        "MW_HOLDINGS_BRIEF_NOTIFY_KINDS", "near_stop, bogus ,stop_breached"
    )
    assert hb.notify_kinds() == {"near_stop", "stop_breached"}


def test_next_run_lands_on_the_half_hour():
    assert hb.next_run_ts(1_000_000, 1800) == 1_000_800
    assert hb.next_run_ts(1_000_800, 1800) == 1_002_600


def test_daily_cap_stops_sending(store, monkeypatch):
    monkeypatch.setenv("MW_HOLDINGS_BRIEF_MAX_PER_DAY", "1")
    sender = FakeSender()
    stops = [90, 85, 80]
    for i, stop in enumerate(stops):
        result = hb.run_cycle(
            store=store,
            rows=[_row("SOL", 100, stop, 112, qty=60)],
            sender=sender,
            now=i + 1,
            total_usd=10_000,
        )
    assert result["delivery"] == "skipped:daily_cap" and len(sender.sent) == 1


def test_unconfigured_sender_still_records(store):
    sender = FakeSender(configured=False)
    hb.run_cycle(
        store=store,
        rows=[_row("SOL", 100, 90, 112, qty=60)],
        sender=sender,
        now=1,
        total_usd=10_000,
    )
    result = hb.run_cycle(
        store=store,
        rows=[_row("SOL", 100, 85, 112, qty=60)],
        sender=sender,
        now=2,
        total_usd=10_000,
    )
    assert result["delivery"] == "skipped:not_configured"
    assert store.latest()["entries"][0]["stop_trigger"] == 85


def test_failed_send_is_recorded_and_not_counted(store):
    sender = FakeSender(ok=False)
    hb.run_cycle(
        store=store,
        rows=[_row("SOL", 100, 90, 112, qty=60)],
        sender=sender,
        now=1,
        total_usd=10_000,
    )
    result = hb.run_cycle(
        store=store,
        rows=[_row("SOL", 100, 85, 112, qty=60)],
        sender=sender,
        now=2,
        total_usd=10_000,
    )
    assert result["delivery"] == "failed:http400"
    assert store.brief_sent_since(0) == 0


def test_outage_keeps_old_levels_and_does_not_replay_alerts(store):
    sender = FakeSender()
    hb.run_cycle(
        store=store,
        rows=[_row("SOL", 96, 95, 112, qty=60)],
        sender=sender,
        now=1,
        total_usd=10_000,
    )
    hb.run_cycle(
        store=store,
        rows=[_row("SOL", 96, 95, 112, qty=60, available=False)],
        sender=sender,
        now=2,
        total_usd=10_000,
    )
    kept = store.latest()["entries"][0]
    assert kept["stale"] is True and kept["stop_trigger"] == 95 and kept["as_of"] == 1
    result = hb.run_cycle(
        store=store,
        rows=[_row("SOL", 96, 95, 112, qty=60)],
        sender=sender,
        now=3,
        total_usd=10_000,
    )
    assert result["changes"] == 0


def test_carried_levels_take_this_cycles_price(store):
    sender = FakeSender()
    hb.run_cycle(store=store, rows=[_row("SOL", 100, 95, 110)], sender=sender, now=1)
    hb.run_cycle(
        store=store,
        rows=[_row("SOL", 96, 95, 110, available=False)],
        sender=sender,
        now=2,
    )
    kept = store.latest()["entries"][0]
    assert kept["stale"] is True and kept["stop_trigger"] == 95
    assert kept["price"] == 96
    assert kept["stop_distance_pct"] == hb._pct_from(96, 95)
    assert kept["trim_distance_pct"] == hb._pct_from(96, 110)


def test_carried_levels_expire(store, monkeypatch):
    monkeypatch.setenv("MW_HOLDINGS_BRIEF_CARRY_MAX_SECONDS", "3600")
    sender = FakeSender()
    hb.run_cycle(
        store=store, rows=[_row("SOL", 100, 95, 110)], sender=sender, now=1_000
    )
    down = [_row("SOL", 96, 95, 110, available=False)]
    hb.run_cycle(store=store, rows=down, sender=sender, now=1_000 + 3_600)
    assert store.latest()["entries"][0]["stale"] is True
    hb.run_cycle(store=store, rows=down, sender=sender, now=1_000 + 3_601)
    dropped = store.latest()["entries"][0]
    assert not dropped.get("available") and not dropped.get("stale")
    assert dropped["stop_trigger"] is None


def test_snapshot_meta_keeps_portfolio_total(store):
    hb.run_cycle(
        store=store,
        rows=[_row("SOL", 100, 90, 112)],
        sender=FakeSender(),
        now=1,
        total_usd=12_345,
    )
    assert store.latest()["meta"]["portfolio_total_usd"] == 12_345


def test_old_database_gains_the_meta_column(tmp_path):
    import sqlite3

    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE holdings_brief_snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "created_ts INTEGER NOT NULL, entries_json TEXT NOT NULL, changes_json TEXT NOT NULL, "
        "delivery TEXT NOT NULL DEFAULT 'none', delivered_ts INTEGER)"
    )
    conn.execute(
        "INSERT INTO holdings_brief_snapshots (created_ts, entries_json, changes_json) VALUES (1, '[]', '[]')"
    )
    conn.commit()
    conn.close()
    store = hb.HoldingsBriefStore(path)
    assert store.latest()["meta"] == {}


def test_cap_reset_restarts_the_daily_count_without_removing_the_cap(
    store, monkeypatch
):
    monkeypatch.setenv("MW_HOLDINGS_BRIEF_MAX_PER_DAY", "1")
    sender = FakeSender()

    def cycle(now, stop):
        return hb.run_cycle(
            store=store,
            rows=[_row("SOL", 100, stop, 112, qty=60)],
            sender=sender,
            now=now,
            total_usd=10_000,
        )

    cycle(1, 90)  # first sight: quiet baseline
    assert cycle(2, 85)["delivery"] == "sent"
    assert cycle(3, 80)["delivery"] == "skipped:daily_cap"
    monkeypatch.setenv("MW_ALERT_CAP_RESET_TS", "4")
    assert cycle(5, 75)["delivery"] == "sent"
    assert cycle(6, 70)["delivery"] == "skipped:daily_cap"  # still capped
    assert len(sender.sent) == 2
    # The old rows are still there.
    assert store.brief_sent_since(0) == 2


def test_cap_since_ignores_a_bad_or_old_reset(monkeypatch):
    monkeypatch.setenv("MW_ALERT_CAP_RESET_TS", "soon")
    assert hb.cap_since(500) == 500
    monkeypatch.setenv("MW_ALERT_CAP_RESET_TS", "100")
    assert hb.cap_since(500) == 500 and hb.cap_since(50) == 100
