"""Structural proximity states: lines, hysteresis, hold, routing, persistence."""

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import holding_proximity as hp
import holdings_brief as hb
import holdings_watch as hw

# AMP on 2026-12-21 01:48 (Mac alert table): stop 0.00044658, support zone
# from 0.00044885, price 0.0004483, hourly ATR about 0.6%.
AMP_STOP = 0.00044658
AMP_LOW = 0.00044885
AMP_HIGH = 0.00044950
AMP = dict(
    symbol="AMP",
    available=True,
    stop_trigger=AMP_STOP,
    first_trim=0.00047100,
    support_low=AMP_LOW,
    support_high=AMP_HIGH,
    atr_pct=0.6,
    quantity=4_000_000,  # about $1,800
)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("MW_WATCH_SMALL_TELEGRAM", "1")
    for name in (
        "MW_WATCH_SENSITIVITY",
        "MW_WATCH_COOLDOWN_SECONDS",
        "MW_WATCH_MAX_MINOR_PER_DAY",
        "MW_WATCH_MAX_URGENT_PER_HOUR",
        "MW_WATCH_LARGE_USD",
        "MW_WATCH_MEDIUM_USD",
        "MW_WATCH_LARGE_SHARE_PCT",
        "MW_WATCH_MEDIUM_SHARE_PCT",
        "MW_WATCH_STATE_HOLD_SECONDS",
        "MW_HOLDINGS_TELEGRAM_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MW_WATCH_PROXIMITY_MODE", "state")
    monkeypatch.setenv("SELL_LEVELS_MODE", "v1")
    monkeypatch.setenv("COINBASE_WS_ENABLED", "false")


@pytest.fixture
def store(tmp_path):
    return hb.HoldingsBriefStore(tmp_path / "prox.sqlite")


def _lines(entry=AMP, price=0.0004483, tier="large", sens=1.0):
    return hp.lines(entry, price, tier, sens)


# --- lines ---------------------------------------------------------------


def test_amp_slip_below_support_is_broke_support_not_near_stop():
    g = _lines()
    atr = 0.0004483 * 0.006
    gap = AMP_LOW - AMP_STOP
    assert g["broke"] == pytest.approx(AMP_LOW - min(0.15 * atr, 0.25 * gap))
    assert g["near_stop"] == pytest.approx(AMP_STOP + min(0.5 * atr, 0.45 * gap))
    assert hp.classify(0.0004483, g) == "BROKE_SUPPORT"
    assert hp.classify(0.0004475, g) == "NEAR_STOP"
    assert hp.classify(AMP_STOP, g) == "STOP_HIT"
    assert hp.classify(0.0004490, g) == "TESTING_SUPPORT"
    assert hp.classify(0.0004520, g) == "ABOVE_SUPPORT"
    assert hp.classify(0.0004700, g) == "NEAR_TRIM"
    assert hp.classify(0.0004710, g) == "TRIM_HIT"


def test_lines_never_overlap_whatever_the_gap():
    rng = random.Random(7)
    for _ in range(2000):
        stop = 100.0
        low = stop * (1 + rng.uniform(0.0001, 0.08))
        high = low * (1 + rng.uniform(0, 0.03))
        entry = dict(
            available=True,
            stop_trigger=stop,
            first_trim=high * 1.2,
            support_low=low,
            support_high=high,
            atr_pct=rng.uniform(0.05, 10),
        )
        g = hp.lines(entry, low, "large")
        assert stop < g["near_stop"] < g["broke"] < low <= high < g["testing"]
        gap = low - stop
        assert g["broke"] - stop >= 0.75 * gap - 1e-9
        assert g["near_stop"] - stop <= 0.45 * gap + 1e-9


def test_no_zone_above_stop_uses_tier_width_and_skips_support_states():
    entry = dict(AMP, support_low=AMP_STOP * 0.99, support_high=AMP_STOP * 0.995)
    g = hp.lines(entry, 0.000450, "large")
    assert g["broke"] is None and g["testing"] is None
    assert g["near_stop"] == pytest.approx(AMP_STOP + 1.5 * 0.000450 * 0.006)
    medium = hp.lines(entry, 0.000450, "medium")
    assert medium["near_stop"] == pytest.approx(AMP_STOP + 1.2 * 0.000450 * 0.006)


def test_missing_atr_assumes_one_percent():
    g = hp.lines(dict(AMP, atr_pct=None), 0.000450, "large")
    assert g["atr"] == pytest.approx(0.000450 * 0.01) and g["atr_assumed"]


def test_unavailable_levels_give_no_lines():
    assert hp.lines(dict(AMP, available=False), 0.00045, "large") is None


# --- advance: hold, hysteresis, immediate hits ---------------------------


def _run(prices, start=0.0, step=8.0, record=None):
    g = _lines()
    moves = []
    t = start
    for price in prices:
        record, move = hp.advance(record, price, g, t)
        if move:
            moves.append((t, move["to"], move["kind"]))
        t += step
    return record, moves


def test_intermediate_state_needs_two_ticks_and_hold_time():
    record, moves = _run([0.0004483])
    assert moves == [] and record["pending"] == "BROKE_SUPPORT"
    record, moves = _run([0.0004483, 0.0004483])  # 8 s: under the 12 s hold
    assert moves == []
    record, moves = _run([0.0004483] * 3)
    assert moves == [(16.0, "BROKE_SUPPORT", "support_broken")]


def test_single_tick_wick_does_not_count():
    _, moves = _run([0.0004483, 0.0004520, 0.0004483, 0.0004520])
    assert moves == []


def test_stop_and_trim_hits_fire_on_the_first_tick():
    _, moves = _run([AMP_STOP * 0.999])
    assert moves == [(0.0, "STOP_HIT", "stop_hit")]
    _, moves = _run([0.000472])
    assert moves == [(0.0, "TRIM_HIT", "trim_hit")]


def test_reclaim_needs_quarter_atr_clearance():
    g = _lines()
    record = dict(state="NEAR_STOP", since_ts=0)
    just_above = g["near_stop"] + 0.1 * g["margin"]
    record, move = hp.advance(record, just_above, g, 10)
    assert move is None and record["state"] == "NEAR_STOP" and record["pending"] is None
    clear = g["near_stop"] + 1.2 * g["margin"]
    for t in (20, 28, 36):
        record, move = hp.advance(record, clear, g, t)
    assert record["state"] == "BROKE_SUPPORT"
    assert move == {"from": "NEAR_STOP", "to": "BROKE_SUPPORT", "kind": None}


def test_staying_in_a_state_never_repeats():
    _, moves = _run([0.0004483] * 3 + [0.0004482, 0.0004484] * 1000)
    assert [m[2] for m in moves] == ["support_broken"]


def test_full_descent_and_bounce_sends_one_message_per_step():
    prices = (
        [0.0004520] * 3  # above support
        + [0.0004492] * 3  # testing (page only)
        + [0.0004483] * 3  # broke support
        + [0.0004472] * 3  # near stop
        + [0.0004470] * 3
        + [0.0004520] * 3  # bounced back above support
    )
    _, moves = _run(prices)
    assert [(to, kind) for _, to, kind in moves] == [
        ("TESTING_SUPPORT", None),
        ("BROKE_SUPPORT", "support_broken"),
        ("NEAR_STOP", "near_stop"),
        ("ABOVE_SUPPORT", "support_held"),
    ]


def test_testing_without_a_break_is_not_a_bounce():
    _, moves = _run([0.0004492] * 3 + [0.0004520] * 3)
    assert [kind for *_, kind in moves] == [None, None]


def test_hold_seconds_is_configurable(monkeypatch):
    monkeypatch.setenv("MW_WATCH_STATE_HOLD_SECONDS", "0")
    _, moves = _run([0.0004483] * 2)
    assert moves == [(8.0, "BROKE_SUPPORT", "support_broken")]


# --- routing by size ------------------------------------------------------


@pytest.mark.parametrize(
    "tier,kinds",
    [
        (
            "large",
            {
                "stop_hit",
                "near_stop",
                "support_broken",
                "support_held",
                "near_trim",
                "trim_hit",
            },
        ),
        ("medium", {"stop_hit", "support_broken", "near_trim", "trim_hit"}),
        ("small", {"stop_hit", "trim_hit"}),
    ],
)
def test_routes(tier, kinds):
    assert hp.ROUTES[tier] == kinds


def test_update_routes_and_persists(store):
    g = _lines()
    obs = lambda tier, price: [dict(symbol="AMP", price=price, lines=g, tier=tier)]
    for t in (0, 8, 16):
        moves = hp.update(store, obs("small", 0.0004483), t)
    assert moves == []  # small positions do not hear about support
    assert hp.load(store)["AMP"]["state"] == "BROKE_SUPPORT"
    # a fresh process reads the saved state and does not resend
    store._proximity_cache = None
    store2 = hb.HoldingsBriefStore(store.db_path)
    assert hp.load(store2)["AMP"]["state"] == "BROKE_SUPPORT"
    assert hp.update(store2, obs("large", 0.0004483), 30) == []
    assert hp.update(store2, obs("small", AMP_STOP * 0.99), 40) == [
        dict(
            symbol="AMP",
            **{"from": "BROKE_SUPPORT", "to": "STOP_HIT", "kind": "stop_hit"},
        )
    ]


# --- the watch end to end -------------------------------------------------


class Sender:
    def __init__(self):
        self.sent = []

    def configured(self):
        return True

    def send_html(self, text):
        self.sent.append(text)
        return True, "sent"


def _watch(store, entry, total=10_000):
    store.record([entry], [], now=1, meta={"portfolio_total_usd": total})
    watcher = hw.HoldingsWatcher()
    sender = Sender()

    def tick(now, price):
        return watcher.tick(
            store=store,
            sender=sender,
            prices={entry["symbol"]: price},
            prices_ts=now,
            now=now,
            volume_ratios={},
        )

    return sender, tick


def test_amp_night_replay_sends_three_messages_not_thirty(store):
    """The Mac sent AMP near_stop 33 times between 07:57 and 01:48 as price
    hovered about 1% above the stop. In state mode the same hovering is
    page-only, and the slide below support, the near-stop and the bounce
    are one message each."""
    sender, tick = _watch(store, dict(AMP))  # $1.8k of $10k: large
    t = 1000.0
    sequence = (
        [(0.0004500, 6 * 3600)]  # hovering ~0.8-1% above the stop: testing
        + [(0.0004510, 3600), (0.0004500, 3600)]
        + [(0.0004483, 3600)]  # slipped below support
        + [(0.0004474, 1800)]  # near the stop
        + [(0.0004483, 600)]
        + [(0.0004521, 1800)]  # bounced above support
    )
    for price, seconds in sequence:
        end = t + seconds
        while t < end:
            tick(t, price)
            t += 30  # coarser than the live 8 s to keep the test quick
    kinds = [r["kind"] for r in store.recent_alerts(50)]
    assert sorted(kinds) == ["near_stop", "support_broken", "support_held"]
    assert len(sender.sent) == 3
    assert "slipped below its support zone" in sender.sent[0]


def test_reentering_same_state_inside_cooldown_stays_quiet(store):
    sender, tick = _watch(store, dict(AMP))
    t = 1000.0
    for price, seconds in [
        (0.0004530, 60),  # above support (first sight is adopted quietly)
        (0.0004483, 60),  # broke
        (0.0004530, 60),  # reclaimed (bounce message)
        (0.0004483, 60),  # broke again within 30 min: quiet
    ]:
        end = t + seconds
        while t < end:
            tick(t, price)
            t += 8
    assert [r["kind"] for r in store.recent_alerts(10)][::-1] == [
        "support_broken",
        "support_held",
    ]


def test_stop_hit_is_sent_on_the_first_tick(store):
    sender, tick = _watch(store, dict(AMP))
    tick(1000, AMP_STOP * 0.998)
    assert len(sender.sent) == 1 and "at or below its stop" in sender.sent[0]
    for t in range(1008, 1008 + 3 * 3600, 60):
        tick(t, AMP_STOP * 0.995)  # hours later, less than one ATR lower
    assert len(sender.sent) == 1


def test_small_position_hears_trim_hit(store):
    sender, tick = _watch(store, dict(AMP, quantity=10_000), total=100_000)
    tick(990, 0.0004530)
    tick(1000, 0.0004712)
    assert len(sender.sent) == 1 and "reached its take-profit level" in sender.sent[0]


def test_legacy_mode_restores_flat_bands(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_PROXIMITY_MODE", "legacy")
    entry = dict(
        symbol="SOL",
        available=True,
        stop_trigger=95.0,
        first_trim=112.0,
        atr_pct=1.0,
        quantity=100.0,
        value_usd=10_000,
    )
    events = hw.evaluate(
        [entry], {"SOL": 97.0}, tape=hw.PriceTape(), now=1, total_usd=50_000
    )
    assert [e["kind"] for e in events] == ["near_stop"]


def test_first_sight_adopts_state_quietly_except_a_stop_hit(store):
    g = _lines()
    near = [dict(symbol="AMP", price=0.0004474, lines=g, tier="large")]
    assert hp.update(store, near, 0) == []
    assert hp.load(store)["AMP"]["state"] == "NEAR_STOP"
    hit = [dict(symbol="ZZZ", price=AMP_STOP * 0.99, lines=g, tier="large")]
    assert [m["kind"] for m in hp.update(store, hit, 0)] == ["stop_hit"]


@pytest.mark.parametrize(
    "start",
    [
        "TRIM_HIT",
        "NEAR_TRIM",
        "ABOVE_SUPPORT",
        "TESTING_SUPPORT",
        "BROKE_SUPPORT",
        "NEAR_STOP",
    ],
)
def test_stop_hit_confirms_on_tick_one_from_any_state(start):
    g = _lines()
    rec, move = hp.advance({"state": start}, AMP_STOP * 0.999, g, 1000)
    assert rec["state"] == "STOP_HIT"
    assert move == {"from": start, "to": "STOP_HIT", "kind": "stop_hit"}


@pytest.mark.parametrize(
    "start",
    [
        "STOP_HIT",
        "NEAR_STOP",
        "BROKE_SUPPORT",
        "TESTING_SUPPORT",
        "ABOVE_SUPPORT",
        "NEAR_TRIM",
    ],
)
def test_trim_hit_confirms_on_tick_one_from_any_state(start):
    g = _lines()
    rec, move = hp.advance({"state": start}, g["trim"] * 1.001, g, 1000)
    assert rec["state"] == "TRIM_HIT"
    assert move == {"from": start, "to": "TRIM_HIT", "kind": "trim_hit"}


def test_watch_sends_stop_hit_on_a_one_tick_crash_from_near_trim(store):
    sender, tick = _watch(store, dict(AMP))
    tick(1000, 0.0004530)  # first sight, above support
    for t in range(1008, 1100, 8):
        tick(t, 0.0004700)  # settles into near trim
    assert hp.load(store)["AMP"]["state"] == "NEAR_TRIM"
    sent_before = len(sender.sent)
    tick(1108, AMP_STOP * 0.995)
    assert len(sender.sent) == sent_before + 1
    assert "at or below its stop" in sender.sent[-1]
