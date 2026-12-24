import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import paper_broker
import paper_execution_store as store

COST = {"fee_bps": 60.0, "slippage_bps": 10.0, "source": "test"}
OWNER = -1
BASE = 1_699_992_000  # 2023-11-14 20:00 UTC, when the first bar opens


@pytest.fixture(autouse=True)
def ledger(monkeypatch, tmp_path):
    monkeypatch.setenv("MW_PAPER_EXECUTION_DB", str(tmp_path / "paper.sqlite"))


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The ledger's clock: a second before the first bar, until a test moves it.

    A ticket is stamped with this clock and fills only from a bar that opens at or
    after its stamp. On the real clock, a quarter hour passing mid-run stamped
    tickets after the first bar had opened.
    """
    clock = SimpleNamespace(now=BASE - 1)
    clock.time = lambda: clock.now
    monkeypatch.setattr(store, "time", clock)
    return clock


def bar(i, low, high, opened, close=None):
    return [BASE + 900 * i, low, high, opened, close or opened, 1.0]


def stage(status="auto_approved_autonomous", **over):
    ticket = {
        "product_id": "BTC-USD",
        "side": "buy",
        "status": status,
        "entry_price": 100.0,
        "stop_limit_price": 94.0,
        "stop_trigger_price": 95.0,
        "target_price": 115.0,
        "base_size": 1.0,
        "evidence_expires_at_ts": BASE + 100000,
        **over,
    }
    return store.stage_ticket(OWNER, ticket)


def run(bars, now=None):
    return paper_broker.run_broker_pass(
        OWNER, lambda *_: list(reversed(bars)), now=now or BASE + 900 * 40, cost=COST
    )


def test_buy_fills_at_the_limit_with_entry_fee():
    ticket = stage()
    out = run([bar(0, 99.0, 101.0, 100.5)])
    assert out["filled"] == [ticket["id"]]
    pos = store.list_positions(OWNER)[0]
    # Opened above the limit, so it fills at the limit: slippage cannot lift it.
    assert pos["entry_price"] == 100.0
    assert pos["fees_usd"] == pytest.approx(100.0 * 0.006)
    stored = store.list_tickets(OWNER)[0]
    assert stored["fill_price_source"] == paper_broker.BROKER_SOURCE
    assert stored["order_submitted"] is False


def test_gap_below_the_limit_fills_at_the_open_plus_slippage():
    stage()
    run([bar(0, 96.0, 98.0, 97.0)])
    assert store.list_positions(OWNER)[0]["entry_price"] == pytest.approx(97.0 * 1.001)


def test_no_fill_when_price_never_reaches_the_limit_or_gaps_through_the_stop():
    stage()
    assert run([bar(0, 101.0, 105.0, 102.0)])["filled"] == []
    assert run([bar(1, 90.0, 93.0, 92.0)])["filled"] == []
    assert store.list_positions(OWNER) == []


def test_no_fill_on_a_candle_before_the_ticket_or_after_its_evidence_expires():
    stage(evidence_expires_at_ts=BASE + 900 * 2)
    early = [BASE - 900, 99.0, 101.0, 100.0, 100.0, 1.0]
    assert run([early])["filled"] == []
    assert run([bar(1, 99.0, 101.0, 100.0)])["filled"] == []  # closes at expiry


@pytest.mark.parametrize(
    "seconds, first_bar",
    [(-1, 0), (0, 0), (1, 1), (899, 1), (900, 1), (901, 2)],
    ids=[":59:59", ":00:00", ":00:01", ":14:59", ":15:00", ":15:01"],
)
def test_the_first_bar_to_fill_a_ticket_opens_at_or_after_it(clock, seconds, first_bar):
    clock.now = BASE + seconds
    ticket = stage()
    out = run([bar(i, 99.0, 101.0, 100.0) for i in range(-1, 4)])
    assert out["filled"] == [ticket["id"]]
    assert store.list_tickets(OWNER)[0]["fill_bar_ts"] == BASE + 900 * first_bar


def test_a_quarter_hour_may_pass_between_two_tickets(clock):
    clock.now = BASE + 899.9  # :14:59
    before = stage()
    clock.now = BASE + 901.0  # :15:01
    after = stage()
    run([bar(i, 99.0, 101.0, 100.0) for i in range(4)])
    filled = {t["id"]: t["fill_bar_ts"] for t in store.list_tickets(OWNER)}
    assert filled == {before["id"]: BASE + 900, after["id"]: BASE + 1800}


def test_stop_exit_is_a_net_loss_after_fees_and_slippage():
    stage()
    run([bar(0, 99.0, 101.0, 100.0), bar(1, 93.0, 99.0, 98.0)])
    pos = store.list_positions(OWNER)[0]
    assert pos["closed_ts"] is not None
    assert pos["exit_price"] == pytest.approx(94.0 * 0.999)
    assert pos["realized_r"] < -1.0  # fees and slippage on top of the 1R stop
    ticket = store.list_tickets(OWNER)[0]
    assert ticket["status"] == "closed_paper" and ticket["exit_reason"] == "stop"


def test_target_exit_is_a_net_win_and_a_stop_wins_a_two_sided_candle():
    stage()
    run([bar(0, 99.0, 101.0, 100.0), bar(1, 99.0, 116.0, 100.0)])
    pos = store.list_positions(OWNER)[0]
    assert pos["exit_price"] == 115.0
    expected = (15.0 - pos["fees_usd"]) / pos["risk_usd"]
    assert pos["realized_r"] == pytest.approx(expected)
    assert store.list_tickets(OWNER)[0]["exit_reason"] == "target"


def test_stop_beats_target_inside_one_candle():
    stage()
    run([bar(0, 99.0, 101.0, 100.0), bar(1, 90.0, 120.0, 100.0)])
    assert store.list_tickets(OWNER)[0]["exit_reason"] == "stop"


def test_a_target_hit_on_the_fill_candle_is_ignored_but_a_stop_is_not():
    stage()
    run([bar(0, 99.0, 120.0, 100.0)])
    assert store.list_positions(OWNER)[0]["closed_ts"] is None
    stage_two = stage()
    run([bar(0, 90.0, 101.0, 100.0)])
    closed = [p for p in store.list_positions(OWNER) if p["closed_ts"] is not None]
    assert closed and stage_two["id"]


def test_a_second_pass_changes_nothing_and_manual_fills_are_left_alone():
    ticket = stage(status="approved_paper")
    store.fill_ticket(OWNER, ticket["id"], 99.0, now=BASE)
    out = run([bar(0, 80.0, 120.0, 100.0)])
    assert out["closed"] == [] and out["filled"] == []
    assert store.list_positions(OWNER)[0]["closed_ts"] is None

    other = stage()
    bars = [bar(0, 99.0, 101.0, 100.0), bar(1, 99.0, 116.0, 100.0)]
    assert run(bars)["closed"][0]["ticket_id"] == other["id"]
    again = run(bars)
    assert again["filled"] == [] and again["closed"] == []


def test_a_product_without_candles_is_reported_and_left_pending():
    stage()
    out = paper_broker.run_broker_pass(
        OWNER, lambda *_: None, now=BASE + 9000, cost=COST
    )
    assert out["no_candles"] == ["BTC-USD"] and out["filled"] == []


def test_performance_summary_is_net_of_fees():
    stage()
    stage()
    run([bar(0, 99.0, 101.0, 100.0), bar(1, 99.0, 116.0, 100.0)])
    summary = paper_broker.performance_summary(OWNER)
    assert summary["closed_trades"] == 2 and summary["wins"] == 2
    assert summary["net_usd_after_fees"] == pytest.approx(
        2 * (15.0 - 0.006 * 100 - 0.006 * 115)
    )
    assert summary["order_submitted"] is False


def test_realized_loss_cap_counts_fees(monkeypatch):
    stage()
    run([bar(0, 99.0, 101.0, 100.0), bar(1, 93.0, 99.0, 98.0)])
    metrics = store.account_risk_snapshot(OWNER, now=BASE + 900 * 5, risk_unit_usd=10.0)
    pos = store.list_positions(OWNER)[0]
    gross = (pos["exit_price"] - pos["entry_price"]) * pos["quantity"]
    assert metrics["daily_realized_usd"] == pytest.approx(gross - pos["fees_usd"])


def test_an_existing_ledger_gains_the_fees_column(monkeypatch, tmp_path):
    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE paper_execution_positions (
            ticket_id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL, product_id TEXT NOT NULL,
            quantity REAL NOT NULL, entry_price REAL NOT NULL, risk_usd REAL NOT NULL,
            opened_ts INTEGER NOT NULL, closed_ts INTEGER, exit_price REAL, realized_r REAL);
        INSERT INTO paper_execution_positions VALUES ('t',1,'BTC-USD',1,100,5,1,NULL,NULL,NULL);
        """
    )
    conn.commit()
    conn.close()
    monkeypatch.setenv("MW_PAPER_EXECUTION_DB", str(path))
    assert store.list_positions(1)[0]["fees_usd"] == 0


# ── review fixes ────────────────────────────────────────────────────────────


def test_an_old_open_position_is_still_managed_behind_100_newer_tickets():
    old = stage()
    run([bar(0, 99.0, 101.0, 100.0)])
    for _ in range(105):
        stage(status="cancelled_paper")
    out = run([bar(0, 99.0, 101.0, 100.0), bar(1, 90.0, 99.0, 98.0)])
    assert out["closed"] == [{"ticket_id": old["id"], "reason": "stop"}]


def test_an_old_pending_ticket_still_fills_behind_100_newer_tickets():
    old = stage()
    for _ in range(105):
        stage(status="cancelled_paper")
    assert run([bar(0, 99.0, 101.0, 100.0)])["filled"] == [old["id"]]


@pytest.mark.parametrize("opened", [94.0, 93.95])
def test_slippage_cannot_lift_a_stop_gap_open_into_a_fill(opened):
    stage()
    assert opened * 1.001 > 94.0
    assert run([bar(0, 93.0, 99.0, opened)])["filled"] == []


def test_a_stop_hit_during_long_downtime_is_found_by_fetching_more_history():
    ticket = stage()
    run([bar(0, 99.0, 101.0, 100.0)])
    bars = [bar(i, 99.0, 101.0, 100.0) for i in range(400)]
    bars[5] = bar(5, 93.0, 99.0, 98.0)
    asked = []

    def fetch(_product, _step, count):
        asked.append(count)
        return list(reversed(bars))[:count]

    out = paper_broker.run_broker_pass(OWNER, fetch, now=BASE + 900 * 400, cost=COST)
    assert asked[0] > 300
    assert out["closed"] == [{"ticket_id": ticket["id"], "reason": "stop"}]
    assert store.list_positions(OWNER)[0]["closed_ts"] == BASE + 900 * 6


def test_a_history_gap_is_reported_and_never_closes_at_a_later_price():
    stage()
    run([bar(0, 99.0, 101.0, 100.0)])
    recent = [bar(i, 80.0, 90.0, 85.0) for i in range(10, 13)]  # 1..9 missing
    out = run(recent)
    assert out["history_gaps"] == ["BTC-USD"] and out["closed"] == []
    assert store.list_positions(OWNER)[0]["closed_ts"] is None


def test_checked_candles_are_not_fetched_again():
    stage()
    run([bar(i, 99.0, 101.0, 100.0) for i in range(3)])
    assert store.list_tickets(OWNER)[0]["broker_checked_bar_ts"] == BASE + 1800
    # History before the last checked candle is no longer needed.
    out = run([bar(3, 93.0, 99.0, 98.0)])
    assert out["history_gaps"] == [] and len(out["closed"]) == 1


def test_an_approval_with_no_recorded_time_is_never_filled():
    ticket = stage(status="approved_paper")
    out = run([bar(0, 99.0, 101.0, 100.0)])
    assert out["filled"] == []
    assert out["skipped"] == [
        {"ticket_id": ticket["id"], "reason": "approval_time_unknown"}
    ]


def test_totals_cover_every_position_and_open_entry_fees():
    for _ in range(503):
        stage()
    run([bar(0, 99.0, 101.0, 100.0)])
    summary = paper_broker.performance_summary(OWNER)
    assert summary["open_positions"] == 503
    assert summary["fees_usd"] == pytest.approx(503 * 0.6)


# ── second review ───────────────────────────────────────────────────────────


def test_the_stop_fires_at_its_trigger_and_exits_at_the_limit():
    stage()  # trigger 95, limit 94, target 115
    run([bar(0, 99.0, 101.0, 100.0), bar(1, 94.5, 99.0, 98.0), bar(2, 99, 116, 100)])
    pos = store.list_positions(OWNER)[0]
    assert store.list_tickets(OWNER)[0]["exit_reason"] == "stop"
    assert pos["exit_price"] == pytest.approx(94.0 * 0.999)


def test_an_open_between_the_stop_limit_and_trigger_does_not_fill():
    stage()
    assert run([bar(0, 94.2, 99.0, 94.9)])["filled"] == []


@pytest.mark.parametrize("trigger", [None, 90.0, 120.0])
def test_a_missing_or_inconsistent_trigger_falls_back_to_the_limit(trigger):
    stage(stop_trigger_price=trigger)
    run([bar(0, 99.0, 101.0, 100.0), bar(1, 94.5, 99.0, 98.0)])
    assert store.list_positions(OWNER)[0]["closed_ts"] is None


def test_an_old_unfilled_ticket_does_not_grow_the_download():
    stage(
        entry_price=50.0,
        stop_limit_price=40.0,
        stop_trigger_price=41.0,
        evidence_expires_at_ts=None,
    )
    asked = []

    def fetch(_product, _step, count):
        asked.append(count)
        return [bar(i, 99.0, 101.0, 100.0) for i in range(600)][::-1]

    for passed in (500, 501, 502):
        paper_broker.run_broker_pass(OWNER, fetch, now=BASE + 900 * passed, cost=COST)
    assert asked[0] > 300 and asked[1:] == [300, 300]


def test_one_unreachable_ticket_does_not_stop_exits_for_the_same_coin():
    old = stage(status="approved_paper", evidence_expires_at_ts=None)
    with store._connect() as conn:
        record = dict(
            old, approved_ts=BASE - 900 * 20000, created_ts=BASE - 900 * 20000
        )
        conn.execute(
            "UPDATE paper_execution_tickets SET ticket_json=? WHERE id=?",
            (store._dump_ticket(record), old["id"]),
        )
    live = stage()
    out = run([bar(0, 99.0, 101.0, 100.0), bar(1, 90.0, 99.0, 98.0)])
    assert out["history_gaps"] == ["BTC-USD"]
    assert out["filled"] == [live["id"]]
    assert out["closed"] == [{"ticket_id": live["id"], "reason": "stop"}]


def test_a_candle_is_not_used_until_it_has_settled():
    stage()
    early = [bar(0, 99.0, 101.0, 100.0)]
    close = BASE + 900
    assert run(early, now=close + 1)["filled"] == []
    assert "broker_checked_bar_ts" not in store.list_tickets(OWNER)[0]
    assert len(run(early, now=close + 30)["filled"]) == 1


@pytest.mark.parametrize("stored", [True, False], ids=["stored", "configured"])
def test_a_kill_switch_stops_fills_but_not_exits(stored):
    held = stage()
    run([bar(0, 99.0, 101.0, 100.0)])
    waiting = stage()
    if stored:
        store.set_loop_kill_switch(OWNER, True)
    bars = [bar(0, 99.0, 101.0, 100.0), bar(1, 90.0, 99.0, 98.0)]

    def go(**kw):
        return paper_broker.run_broker_pass(
            OWNER, lambda *_: bars[::-1], now=BASE + 900 * 40, cost=COST, **kw
        )

    out = go() if stored else go(allow_fills=False)
    assert out["filled"] == []
    assert out["closed"] == [{"ticket_id": held["id"], "reason": "stop"}]
    assert out["skipped"] == [{"ticket_id": waiting["id"], "reason": "kill_switch"}]
    # Releasing it must not fill from candles that passed while it was on.
    store.set_loop_kill_switch(OWNER, False)
    assert go()["filled"] == []


def test_the_kill_switch_is_read_again_inside_the_fill():
    ticket = stage()
    store.set_loop_kill_switch(OWNER, True)
    with pytest.raises(ValueError, match="kill switch"):
        store.fill_ticket(OWNER, ticket["id"], 99.0, now=BASE, respect_kill_switch=True)


def test_a_fill_close_to_the_stop_cannot_swamp_the_r_totals():
    stage()
    run([bar(0, 94.0, 99.0, 95.01), bar(1, 99.0, 116.0, 100.0)])
    # Low 94 on the fill candle is a stop: about -0.4R of the planned $6 risk,
    # not a multiple of the few cents left between the fill and the stop.
    pos = store.list_positions(OWNER)[0]
    assert pos["risk_usd"] < 1.2
    net = (pos["exit_price"] - pos["entry_price"]) - pos["fees_usd"]
    assert pos["realized_r"] == pytest.approx(net / 6.0)
