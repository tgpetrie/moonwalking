"""The stop lab: parity with the live rule, no lookahead, execution and scoring."""

import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import numpy as np
import pytest

import holding_defense
import stop_calibration_lab as lab
from position_levels import compute_levels
from sell_side_intelligence import build_sell_plan

HOUR, DAY = lab.HOUR, lab.DAY
ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "docs/research/results/stop_calibration_20261224/RESULTS.json"
REPORT = ROOT / "docs/STOP_CALIBRATION_REPORT.md"


def walk(size, step, seed=1, start=lab.FIXTURE_START, sigma=0.006, silent=0.0):
    """Random-walk candle rows; ``silent`` is the share of slots with no trade."""
    state = np.random.RandomState(seed)
    close = 100 * np.exp(np.cumsum(state.normal(0, sigma, size)))
    open_ = np.r_[100.0, close[:-1]]
    reach = np.exp(np.abs(state.normal(0, sigma / 2, (2, size))))
    rows = np.column_stack(
        [
            start + np.arange(size) * step,
            open_,
            np.maximum(open_, close) * reach[0],
            np.minimum(open_, close) / reach[1],
            close,
            state.uniform(500, 1500, size),
        ]
    )
    keep = state.uniform(size=size) >= silent
    keep[0] = True
    return rows[keep]


def positions(seed=1, count=3, **options):
    """A few positions on random minute candles, three days in."""
    tape = lab.grid(walk(12 * 1440, 60, seed, sigma=0.0009, **options), 60)
    hours = lab.hour_state(lab.grid(lab.hour_rows(tape), HOUR))
    bars = (lab.WARMUP_H + np.arange(count) * 5) * 60
    return tape, lab.Positions(tape, hours, bars)


# --- candles ---------------------------------------------------------------


def test_a_silent_slot_repeats_the_last_close():
    rows = [(0, 10, 12, 9, 11, 5), (180, 13, 14, 13, 14, 2)]
    tape = lab.grid(rows, 60, end=300)
    assert tape.close.tolist() == [11, 11, 11, 14, 14]
    assert tape.high.tolist() == [12, 11, 11, 14, 14]
    assert tape.volume.tolist() == [5, 0, 0, 2, 0]
    assert tape.traded.tolist() == [True, False, False, True, False]


def test_hours_rebuilt_from_minutes():
    minutes = lab.grid(walk(300, 60, silent=0.4), 60)
    rebuilt = lab.hour_rows(minutes)
    assert len(rebuilt) == 5
    for row in rebuilt:
        inside = slice(*((int(row[0]) - minutes.start) // 60 + np.array([0, 60])))
        traded = minutes.traded[inside]
        assert row[1] == minutes.open[inside][traded][0]
        assert row[2] == minutes.high[inside][traded].max()
        assert row[3] == minutes.low[inside][traded].min()
        assert row[4] == minutes.close[inside][traded][-1]
        assert row[5] == pytest.approx(minutes.volume[inside].sum())


# --- parity with the live rule ---------------------------------------------


@pytest.mark.parametrize("silent", [0.0, 0.02, 0.3])
def test_hour_state_matches_the_live_levels(silent):
    rows = walk(400, HOUR, seed=4, silent=silent)
    state = lab.hour_state(lab.grid(rows, HOUR, lab.FIXTURE_START + 400 * HOUR))
    assert np.isnan(state.support[:48]).all()  # too early to open a position
    clean = 0
    for hour in range(60, 400):
        now = lab.FIXTURE_START + (hour + 1) * HOUR
        # The app asks for its newest 50 candles, one of them still forming. An hour
        # without a trade has none, so on a thin coin they reach back further.
        seen = rows[rows[:, 0] < now][-49:]
        candles = seen[:, [0, 3, 2, 1, 4, 5]].tolist()
        live = compute_levels(candles, None, as_of=now)
        assert state.fast[hour] == pytest.approx(live["atr"], rel=1e-6)
        assert state.support[hour] == pytest.approx(live["support"], rel=1e-6)
        if live["atr_48h"] is None:
            assert np.isnan(state.slow[hour])
        else:
            clean += 1
            assert state.slow[hour] == pytest.approx(live["atr_48h"], rel=1e-6)
    assert (clean > 0) == (silent < 0.3)


@pytest.mark.parametrize(
    "spot,support,atr", [(700.0, 640.0, 12.0), (700.0, 698.0, 12.0), (500, 510, 9.0)]
)
def test_structural_floor_matches_the_live_plan(spot, support, atr):
    levels = {"support": support, "resistance": spot * 1.1, "atr": atr}
    levels["band_low"] = spot - atr
    plan = build_sell_plan(product_id="X-USD", current_price=spot, levels=levels)
    floor = lab.structural_floor(np.array([spot]), np.array([support]), np.array([atr]))
    trigger = plan["stop"]["trigger_price"]
    assert floor[0] == pytest.approx(trigger, rel=1e-4)


@pytest.mark.parametrize(
    "missing",
    [(), (90,), (150, 210)],
    ids=["always clean", "no 48h ATR at first", "48h ATR lost while held"],
)
def test_current_policy_is_the_live_rule_step_by_step(missing):
    """Feed the live ``advance`` the same hours and compare every stop."""
    rows = np.delete(walk(330, HOUR, seed=9), missing, axis=0)
    # Highs at the close, so the lab's peak and the live tick peak are one number.
    rows[:, 2] = np.maximum(rows[:, 1], rows[:, 4])
    tape = lab.grid(rows, HOUR, lab.FIXTURE_START + 330 * HOUR)
    p = lab.Positions(tape, lab.hour_state(tape), np.array([100]))
    assert np.isnan(p.slow[0, 0]) == (90 in missing)
    assert np.isnan(p.slow[0, 1:]).any() == bool(missing)
    stops, _ = lab.stop_path(lab.POLICIES["current"], p)
    floors = lab.structural_floor(p.spot, p.support, p.fast)

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute(
        "CREATE TABLE holding_defense_state"
        "(symbol TEXT PRIMARY KEY, peak REAL, stop REAL)"
    )
    for hour in range(p.horizon):
        slow = p.slow[0, hour]
        entry = {
            "symbol": "X",
            "available": True,
            "quantity": lab.ORDER_USD / p.entry[0],
            "share_pct": 100.0,  # a Large bag, so the $120 cap applies
            "hourly_atr": p.fast[0, hour],
            "atr_48h": None if np.isnan(slow) else slow,
            "v1_calc_stop": floors[0, hour],
            "price": p.spot[0, hour],
        }
        live = holding_defense.advance(db, entry, p.spot[0, hour])
        assert stops[0, hour] == pytest.approx(live["active_stop"], rel=1e-9), hour


def test_live_buffers_are_the_ones_the_study_measured():
    # Pinned, not read from the app: its rule can move on, these results can't.
    volumes = np.array([50_000.0, 249_999.0, 250_000.0, 5e6])
    assert lab.buffer_for("live", volumes).tolist() == [0.015, 0.015, 0.004, 0.004]
    tiered = lab.buffer_for("tiered", np.array([50_000.0, 150_000.0, 250_000.0]))
    assert tiered.tolist() == [0.02, 0.015, 0.004]


# --- no lookahead ----------------------------------------------------------


KNOWN = ("spot", "peak", "fast", "slow", "patient", "support", "recent_low")


@pytest.fixture(scope="module")
def futures():
    """One past with three futures. They part 17 minutes into an hour."""
    rows = walk(12 * 1440, 60, seed=3, sigma=0.0012, silent=0.05)
    cut = (lab.WARMUP_H + 30) * 60 + 17
    later = rows[:, 0] >= lab.FIXTURE_START + cut * 60
    wild, calm = rows.copy(), rows.copy()
    wild[later, 1:5] *= np.linspace(1.5, 0.4, later.sum())[:, None]
    wild[later, 5] *= 7
    last = rows[~later][-1, 4]
    calm[later, 1:5] = last * (rows[later, 1:5] / last) ** 0.05
    out = []
    for version in (rows, wild, calm):
        tape = lab.grid(version, 60, lab.FIXTURE_START + 12 * DAY)
        hours = lab.hour_state(lab.grid(lab.hour_rows(tape), HOUR))
        out.append(lab.Positions(tape, hours, np.array([lab.WARMUP_H * 60])))
    # The candle at the cut may differ. What was known when it opened may not.
    return out, cut - lab.WARMUP_H * 60 + 1


def test_a_candle_only_knows_what_came_before_it(futures):
    (actual, *others), same = futures
    for name in KNOWN:
        mine = getattr(actual, name)[0]
        rest = [getattr(other, name)[0] for other in others]
        for theirs in rest:
            assert np.array_equal(mine[:same], theirs[:same], equal_nan=True), name
        assert not all(np.array_equal(mine, theirs, True) for theirs in rest), name
    assert all(np.array_equal(actual.slippage, other.slippage) for other in others)


@pytest.mark.parametrize("name", [n for n in lab.POLICIES if n != "hold"])
def test_later_candles_never_change_an_earlier_stop(name, futures):
    paths, same = futures
    actual, *others = (lab.stop_path(lab.POLICIES[name], p)[0][0] for p in paths)
    assert all(np.array_equal(actual[:same], other[:same]) for other in others)
    assert not all(np.array_equal(actual, other) for other in others)


@pytest.mark.parametrize("name", [n for n in lab.POLICIES if n != "hold"])
def test_a_stop_never_moves_down(name):
    _, p = positions(seed=6)
    stop, _ = lab.stop_path(lab.POLICIES[name], p)
    assert (np.diff(stop, axis=1) >= 0).all()


def _seen(prices, low, atr):
    """What one position knows at each price; ``low`` is the last six hours'."""
    spot = np.array([prices], dtype=float)
    return SimpleNamespace(
        entry=spot[:, 0],
        horizon=len(prices),
        spot=spot,
        peak=np.maximum.accumulate(spot, axis=1),
        fast=np.full_like(spot, atr),
        slow=np.full_like(spot, atr),
        support=np.full_like(spot, 50),
        recent_low=np.broadcast_to(np.array(low, dtype=float), spot.shape),
    )


@pytest.mark.parametrize(
    "prices, low, atr, lock",
    [
        ([100, 106], 100, 1.5, 106 - 1.5 * 1.5),
        ([100, 106], 100, 1.0, 106 - 1.35 * 1.0),
        ([100, 112], 100, 1.0, 112 - 1.2 * 1.0),
        ([100, 105], 100, 1.0, None),
        ([100, 107], 100, 2.0, None),
        ([100, 90, 97], 90, 1.0, None),
    ],
    ids=["4 ATR up", "6 ATR up", "over 8 ATR", "under 6%", "under 4 ATR", "at a loss"],
)
def test_the_ratchet_by_hand(prices, low, atr, lock):
    seen = _seen(prices, low, atr)
    stop, armed_at = lab.stop_path(lab.POLICIES["ratchet"], seen)
    plain, _ = lab.stop_path(lab.POLICIES["current"], seen)
    if lock is None:
        assert armed_at[0] == len(prices)
        assert np.array_equal(stop, plain)
    else:
        assert armed_at[0] == 1
        assert stop[0, 1] == pytest.approx(lock)
        assert stop[0, 1] > plain[0, 1]


def test_an_armed_ratchet_stays_tight_after_its_spike_has_passed():
    # 106 arms it, 1.35 ATR under. By 107 the last six hours hold no spike.
    seen = _seen([100, 106, 107, 109], [100, 100, 106, 107], 1.0)
    stop, armed_at = lab.stop_path(lab.POLICIES["ratchet"], seen)
    assert armed_at[0] == 1
    assert stop[0, 1:] == pytest.approx([104.65, 105.5, 107.5])


# --- test positions --------------------------------------------------------


def _entries(rows, spans, last_day=6, product="X-USD"):
    tape = lab.grid(rows, 60, spans[-1][1])
    hours = lab.hour_state(lab.grid(lab.hour_rows(tape), HOUR))
    first = lab.FIXTURE_START
    bars = lab.entry_bars(tape, hours, spans, product, first, first + last_day * DAY)
    return tape, tape.start + bars * 60


def test_one_position_a_day_after_the_warm_up():
    rows = walk(14 * 1440, 60, sigma=0.0009)
    start = lab.FIXTURE_START
    _, opened = _entries(rows, [[start, start + 14 * DAY]])
    assert len(opened) == 4  # days 0 and 1 have no 49 closed hours yet
    assert set(np.diff(opened)) == {DAY}
    assert opened[0] >= start + 49 * HOUR


def test_a_position_opens_at_the_next_trade_or_not_at_all():
    rows = walk(14 * 1440, 60, sigma=0.0009)
    span = [[lab.FIXTURE_START, lab.FIXTURE_START + 14 * DAY]]
    _, usual = _entries(rows, span)
    late = rows[~((rows[:, 0] >= usual[0]) & (rows[:, 0] < usual[0] + 600))]
    assert _entries(late, span)[1][0] == usual[0] + 600
    absent = rows[~((rows[:, 0] >= usual[0]) & (rows[:, 0] < usual[0] + HOUR))]
    assert _entries(absent, span)[1][0] == usual[1]


def test_no_position_crosses_a_stretch_that_was_never_fetched():
    rows = walk(30 * 1440, 60, sigma=0.0009)
    start = lab.FIXTURE_START
    hole = (start + 16 * DAY, start + 16 * DAY + 15 * HOUR)
    rows = rows[(rows[:, 0] < hole[0]) | (rows[:, 0] >= hole[1])]
    spans = [[start, hole[0]], [hole[1], start + 30 * DAY]]
    _, opened = _entries(rows, spans, last_day=30)
    assert len(opened)
    ends = opened + lab.OUTCOME_S
    assert ((ends <= hole[0]) | (opened >= hole[1])).all()
    assert (opened >= hole[1]).any()


def test_tiny_and_pegged_books_are_skipped():
    start = lab.FIXTURE_START
    span = [[start, start + 14 * DAY]]
    rows = walk(14 * 1440, 60, sigma=0.0009)
    tiny = rows.copy()
    tiny[:, 5] *= 0.9 * lab.ORDER_USD / lab.MAX_ORDER_SHARE / (1440 * 1000 * 100)
    assert len(_entries(tiny, span)[1]) == 0
    pegged = walk(14 * 1440, 60, sigma=0.00001)
    assert len(_entries(pegged, span)[1]) == 0


# --- execution -------------------------------------------------------------


class Book:
    """Just enough of ``Positions`` to sell one position."""

    step = 60

    def __init__(self, candles, volume_24h=5e6, slippage=0.001, minute_usd=1e6):
        cells = np.array(candles, dtype=float)
        self.open, self.high, self.low, self.close = (c[None, :] for c in cells.T)
        self.traded = np.isfinite(self.open)
        self.horizon = len(candles)
        self.dollars = np.full(self.open.shape, float(minute_usd))
        self.volume_24h = np.array([volume_24h])
        self.slippage = np.array([slippage])

    def sell(self, stop, **fill):
        price, at = lab.sell(self, np.array([0]), np.array([stop]), lab.Fill(**fill))
        return price[0], at[0]


def test_an_ordinary_stop_sells_at_the_stop_less_slippage():
    book = Book([(101, 101, 99.9, 100)])
    price, at = book.sell(100.0, wick=0.0)
    assert (price, at) == (pytest.approx(99.9), 0)


def test_a_gap_past_the_stop_sells_at_the_open():
    book = Book([(99.8, 99.9, 99.7, 99.8)])
    price, _ = book.sell(100.0, wick=0.0)
    assert price == pytest.approx(99.8 * 0.999)


def test_a_jump_past_the_limit_rests_until_a_trade_goes_above_it():
    book = Book([(97, 97, 97, 97), (98, 98.4, 97, 98), (99, 99.7, 99, 99), (99,) * 4])
    price, at = book.sell(100.0, buffer=0.004)
    assert (price, at) == (pytest.approx(99.6), 2)
    # A wider limit takes the first price instead.
    price, at = book.sell(100.0, buffer=0.05)
    assert (price, at) == (pytest.approx(97 * 0.999), 0)


def test_touching_the_limit_is_not_a_fill():
    book = Book([(97, 97, 97, 97), (99, 99.6, 99, 99), (98, 98, 95, 95)])
    price, at = book.sell(100.0, buffer=0.004)
    assert at == book.horizon
    assert price == pytest.approx(95 * 0.999)


def test_a_strict_resting_order_waits_until_its_own_size_has_traded():
    above, under = (99, 99.7, 99, 99), (98, 98, 97, 98)
    book = Book([(97,) * 4, above, under, above, above], minute_usd=1_000)
    assert book.sell(100.0, buffer=0.004) == (pytest.approx(99.6), 1)
    # $1,000 is not $1,800, and the minute under the limit adds nothing.
    assert book.sell(100.0, buffer=0.004, queue=True) == (pytest.approx(99.6), 3)


def test_what_a_strict_resting_order_never_sold_goes_at_the_end():
    book = Book([(97,) * 4, (99, 99.7, 99, 99), (95,) * 4], minute_usd=450)
    price, at = book.sell(100.0, buffer=0.004, queue=True)
    assert at == book.horizon
    assert price == pytest.approx(0.25 * 99.6 + 0.75 * 95 * 0.999)
    # Fired in the last candle: nothing is left to wait for.
    price, at = Book([(97,) * 4]).sell(100.0, buffer=0.004, queue=True)
    assert (price, at) == (pytest.approx(97 * 0.999), 1)


def test_a_bigger_order_in_a_quiet_minute_sells_nearer_the_low():
    candle = [(101, 101, 98, 99)]
    busy = Book(candle, minute_usd=1e9).sell(100.0, buffer=0.05)[0]
    middle = Book(candle, minute_usd=18_000).sell(100.0, buffer=0.05)[0]
    quiet = Book(candle, minute_usd=100).sell(100.0, buffer=0.05)[0]
    assert busy == pytest.approx(99.9, abs=0.01)
    assert middle == pytest.approx(99 * 0.999)
    assert quiet == pytest.approx(98 * 0.999)


def test_a_wider_buffer_never_waits_longer():
    waits = []
    for buffer in lab.BUFFERS:
        rows = [
            lab.replay(
                lab.fixture_positions("thin_wicks", seed),
                lab.POLICIES["current"],
                {"x": lab.Fill(buffer)},
            )["x"][lab.FIELDS.index("delay"), 0]
            for seed in range(20)
        ]
        waits.append(rows)
    # Compared as they are: an order that never sells waits forever in both.
    assert all(
        np.less_equal(wide, narrow).all() for narrow, wide in zip(waits, waits[1:])
    )
    assert np.max(waits[0]) > lab.STRANDED_MINUTES >= np.max(waits[-1])


# --- scoring ---------------------------------------------------------------


def _stage(gross, hold, path, days, **extra):
    """A stage of hand-made trades, one per position, keyed ``x|live``."""
    n = len(gross)
    rows = np.full((len(lab.FIELDS), n), 0.0)
    given = {"gross": gross, "hold": hold, **extra}
    for name, values in given.items():
        rows[lab.FIELDS.index(name)] = values
    part = {
        "ts": np.asarray(days) * DAY,
        "volume": np.full(n, 5e6),
        "run": np.full(n, 0.10),
        "trails": np.ones(n, dtype=bool),
        "path": np.asarray(path, dtype=float),
        "rows": {"x|live": rows},
    }
    return lab.Stage([("X-USD", part)], 0, 7 * DAY)


def test_net_and_capture_charge_both_fees():
    stage = _stage([0.05, -0.02], [10, 5], np.zeros((2, 168)), [0, 1])
    row = lab.summary(stage, "x|live", np.ones(2, bool))
    net = [1.05 * 0.994 / 1.006 - 1, 0.98 * 0.994 / 1.006 - 1]
    assert row["net_60"] == pytest.approx(1800 * np.mean(net))
    assert row["capture_60"] == pytest.approx(sum(net) / 0.20)
    assert row["net_30"] > row["net_60"]


def test_the_worst_1_in_200_is_the_average_of_the_tail():
    gross = np.r_[np.full(398, 0.01), -0.5, -0.3]
    stage = _stage(gross, np.full(400, 5), np.zeros((400, 168)), np.arange(400) % 7)
    row = lab.summary(stage, "x|live", np.ones(400, bool))
    net = np.array([0.5, 0.7]) * 0.994 / 1.006 - 1
    assert row["worst_200_60"] == pytest.approx(1800 * net.mean())


def test_the_worst_givebacks_are_split_by_whether_the_order_sold():
    tail = {"giveback": [10, 900, 800, 5], "delay": [0, np.inf, 3, 0]}
    stage = _stage(np.zeros(4), np.ones(4), np.zeros((4, 168)), np.zeros(4), **tail)
    worst = lab.worst_givebacks(stage, "x|live", top=2)
    assert worst == {"looked_at": 2, "never_sold": 1}


@pytest.mark.parametrize("back_to, regained", [(110, 1), (109, 0)])
def test_giveback_whipsaw_and_rebound_by_hand(back_to, regained):
    minutes = [(100, 100, 100, 100)] * (lab.WARMUP_H * 60 + 1)
    minutes += [(100, 110, 100, 110), (110, 110, 99, 99)]
    minutes += [(99, 104, 99, 104)] * 60 + [(104, back_to, 104, back_to)]
    minutes += [(back_to,) * 4] * (8 * 1440)
    rows = [(60 * i, *candle, 1e6) for i, candle in enumerate(minutes)]
    tape = lab.grid(rows, 60)
    hours = lab.hour_state(lab.grid(lab.hour_rows(tape), HOUR))
    p = lab.Positions(tape, hours, np.array([lab.WARMUP_H * 60]))
    p.fast = np.full_like(p.fast, 5.0)  # the tight stop trails $5 under the high
    row = lab.replay(p, lab.POLICIES["tight"], {"x": lab.Fill(wick=0.0)})["x"][:, 0]
    got = dict(zip(lab.FIELDS, row))
    sale = 105 * 0.999
    assert got["gross"] == pytest.approx(sale / 100 - 1, rel=1e-5)
    assert got["giveback"] == pytest.approx(1800 * (110 - sale) / 100, rel=1e-5)
    assert (got["fired"], got["regained"]) == (1, regained)
    assert got["rebound"] == pytest.approx(back_to / 105 - 1, rel=1e-5)
    assert got["delay"] == 0
    assert got["hold"] == pytest.approx(2.5 / 60)  # inside the third minute
    assert got["distance"] == pytest.approx(0.05)


def test_the_48h_atr_is_counted_at_the_start_only():
    _, p = positions()
    p.slow[0, 0] = np.nan
    trails = lab.outcomes(p, {"x": lab.Fill()})["trails"]
    assert trails.tolist() == [False, True, True]


def test_drift_earns_no_timing_value():
    """Leaving a steady market early or late is worth nothing in itself."""
    path = np.tile(-0.001 * np.arange(169), (40, 1))
    hold = np.tile([5, 20.25, 90.5, 168], 10)
    stage = _stage(-0.001 * hold, hold, path, np.arange(40) % 28)
    totals, paths = stage.totals("x|live", np.ones(40, bool)), stage.paths(slice(None))
    value = lab.timing_value(np.ones((1, stage.blocks)), totals, paths)
    assert value[0] == pytest.approx(0, abs=1e-12)


@pytest.mark.parametrize("step", [60, HOUR], ids=["minutes", "hours"])
@pytest.mark.parametrize("at_open", [False, True], ids=["inside a candle", "at open"])
def test_a_sale_is_judged_by_the_market_at_its_own_moment(step, at_open):
    """In a perfectly steady fall no stop can be well timed, whenever it sells."""
    size = (lab.WARMUP_H + 9 * 24) * HOUR // step
    price = 100 * 0.999 ** (np.arange(size + 1) * step / HOUR)
    open_, close = price[:-1], price[1:]
    ts = lab.FIXTURE_START + np.arange(size) * step
    tape = lab.grid(np.column_stack([ts, open_, open_, close, close, open_]), step)
    hourly = tape if step == HOUR else lab.grid(lab.hour_rows(tape), HOUR)
    bars = np.full(60, lab.WARMUP_H * HOUR // step)
    p = lab.Positions(tape, lab.hour_state(hourly), bars)
    p.slippage[:] = 0
    if at_open:  # out of reach for five hours, then right at the high
        p.fast = np.where(np.arange(p.horizon) < 5 * HOUR // step, 50.0, 0.0)[None, :]
    else:  # sixty stops, hit a minute apart in the sixth hour
        due = 5 + (np.arange(60) + 0.5) / 60
        p.fast = (p.entry * (1 - 0.999**due))[:, None]
    fill = {"x": lab.Fill(buffer=1.0, wick=0.0)}
    sold = dict(zip(lab.FIELDS, lab.replay(p, lab.POLICIES["tight"], fill)["x"]))
    assert sold["fired"].all() and sold["gross"].mean() < -0.0049
    stage = _stage(sold["gross"], sold["hold"], p.path - 1, np.zeros(60))
    every = np.ones(60, dtype=bool)
    totals, paths = stage.totals("x|live", every), stage.paths(every)
    value = lab.timing_value(np.ones((1, stage.blocks)), totals, paths)
    assert value[0] == pytest.approx(0, abs=1e-6)


def test_selling_at_each_high_has_timing_value():
    state = np.random.RandomState(5)
    path = np.cumsum(state.normal(0, 0.01, (200, 168)), axis=1)
    path = np.hstack([np.zeros((200, 1)), path])
    hold = path.argmax(axis=1)
    stage = _stage(path.max(axis=1), hold, path, np.arange(200) % 56)
    base = _stage(path[:, 84], np.full(200, 84), path, np.arange(200) % 56)
    every = np.ones(200, bool)
    paths = stage.paths(every)
    row = lab.timing_gap(
        stage.totals("x|live", every), base.totals("x|live", every), paths
    )
    assert row["gap"] > 0.05 and row["ci"][0] > 0


def _tuning_stage(gains):
    """Two rival settings whose edge per two-week block is given."""
    blocks = lab.TUNE_BLOCKS
    ts = np.repeat(np.arange(blocks), 10) * lab.TUNE_BLOCK
    rows = {}
    for name in ("current", "rival"):
        cells = np.zeros((len(lab.FIELDS), len(ts)))
        cells[lab.FIELDS.index("hold")] = 24
        edge = np.repeat(gains, 10) if name == "rival" else 0
        wobble = np.tile([-0.001, 0.001], len(ts) // 2)
        cells[lab.FIELDS.index("gross")] = edge + wobble
        rows[f"{name}|live"] = cells
    part = {
        "ts": ts,
        "volume": np.full(len(ts), 5e6),
        "run": np.zeros(len(ts)),
        "trails": np.ones(len(ts), dtype=bool),
        "path": np.zeros((len(ts), 169)),
        "rows": rows,
    }
    return lab.Stage([("X-USD", part)], 0, lab.TUNE_BLOCK, blocks)


def test_each_fold_is_tuned_only_on_its_past():
    # The rival is worse until block 14, then much better.
    gains = np.where(np.arange(lab.TUNE_BLOCKS) < 14, -0.01, 0.05)
    stage = _tuning_stage(gains)
    row = lab.walk_forward(stage, slice(None), ("current", "rival"), "current")
    assert row["picks"] == ["current", "current", "current", "rival"]
    assert row["final"] == "rival"
    # Only the last fold used the rival, so its gain is a quarter of the total.
    assert row["gap"] == pytest.approx(0.05 / 4)


def test_the_fortnight_beside_a_test_fold_is_not_used():
    gains = np.zeros(lab.TUNE_BLOCKS)
    gains[: lab.FOLDS[0].start - 1] = -0.01
    gains[lab.FOLDS[0].start - 1] = 5.0  # inside the purge, so invisible to fold 1
    row = lab.walk_forward(
        _tuning_stage(gains), slice(None), ("current", "rival"), "current"
    )
    assert row["picks"][0] == "current" and row["picks"][1] == "rival"


@pytest.mark.parametrize(
    "tuned,later,adopt",
    [(0.02, 0.02, True), (0.02, -0.02, False), (-0.02, 0.02, False)],
)
def test_a_setting_changes_only_if_it_wins_twice(monkeypatch, tuned, later, adopt):
    monkeypatch.setattr(lab, "FAMILIES", {"width": ("current", "rival")})
    tune = _tuning_stage(np.full(lab.TUNE_BLOCKS, tuned))
    check = {"current": {"gap": 0.0}, "rival": {"gap": later}}
    row = lab.decide(tune, slice(None), check)["width"]
    assert row["adopt"] is adopt


def test_the_smallest_buffer_that_fills_is_chosen():
    rows = {"0.004": {"filled_fast": 0.9}, "0.01": {"filled_fast": 0.95}}
    assert lab.buffer_choice({**rows, "0.05": {"filled_fast": 1.0}}) == 0.01
    assert lab.buffer_choice({"0.004": rows["0.004"]}) == max(lab.BUFFERS)


# --- synthetic regimes -----------------------------------------------------


@pytest.fixture(scope="module")
def regimes():
    return lab.fixture_study(range(12))


@pytest.mark.parametrize("regime", lab.REGIMES)
def test_fixtures_are_repeatable(regime):
    first, again, other = (lab.fixture(regime, seed) for seed in (3, 3, 4))
    for name in ("open", "high", "low", "close", "volume", "traded"):
        assert np.array_equal(getattr(first, name), getattr(again, name))
    assert not np.array_equal(first.close, other.close)
    assert (first.low <= np.minimum(first.open, first.close)).all()
    assert (first.high >= np.maximum(first.open, first.close)).all()


def test_each_regime_lands_in_its_book_size():
    volume = {r: lab.fixture_positions(r).volume_24h[0] for r in lab.REGIMES}
    assert volume["pump_and_revert"] > 5e7
    assert 1e7 < volume["choppy_bleed"] < 5e7
    assert 1e6 < volume["steady_climb"] < 1e7
    assert volume["thin_wicks"] < 1e5


def test_pump_the_ratchet_keeps_more_than_the_current_rule(regimes):
    rows = regimes["pump_and_revert"]
    assert (
        rows["ratchet"]["net_60"] > rows["current"]["net_60"] > rows["deep"]["net_60"]
    )
    assert rows["ratchet"]["giveback_max"] < rows["current"]["giveback_max"]


def test_bleed_the_deep_floor_loses_most(regimes):
    rows = regimes["choppy_bleed"]
    assert rows["deep"]["net_60"] < min(
        rows["tight"]["net_60"], rows["current"]["net_60"]
    )


def test_thin_wicks_a_tiered_buffer_leaves_fewer_orders_waiting(regimes):
    rows = regimes["thin_wicks"]
    assert rows["tiered"]["filled_fast"] > rows["current"]["filled_fast"]


def test_steady_climb_punishes_tight_stops(regimes):
    rows = regimes["steady_climb"]
    assert rows["tight"]["net_60"] < rows["current"]["net_60"] < rows["deep"]["net_60"]


# --- the whole study on a small archive ------------------------------------


@pytest.fixture(scope="module")
def archive(tmp_path_factory):
    """Two products: a year of hours, then 24 days of minutes with one hole."""
    path = tmp_path_factory.mktemp("candles") / "candles.sqlite"
    split = lab.FIXTURE_START + 335 * DAY
    end = split + 24 * DAY
    hole = (split + 10 * DAY + 5 * HOUR, split + 10 * DAY + 20 * HOUR)
    db = sqlite3.connect(path)
    db.executescript(
        "CREATE TABLE candles(product_id TEXT, granularity INT, ts INT, open REAL,"
        " high REAL, low REAL, close REAL, volume REAL,"
        " PRIMARY KEY(product_id, granularity, ts));"
        "CREATE TABLE fetched_windows(product_id TEXT, granularity INT,"
        " window_start INT, window_end INT, status TEXT);"
    )
    for seed, product in enumerate(("ZEC-USD", "LMTS-USD"), start=1):
        minutes = walk(24 * 1440, 60, seed, split, sigma=0.0009)
        hours = walk(335 * 24, HOUR, seed, sigma=0.006)
        minutes[:, 1:5] *= hours[-1, 4] / 100
        rebuilt = lab.hour_rows(lab.grid(minutes, 60))
        minutes = minutes[(minutes[:, 0] < hole[0]) | (minutes[:, 0] >= hole[1])]
        for step, rows in ((HOUR, np.vstack([hours, rebuilt])), (60, minutes)):
            db.executemany(
                "INSERT INTO candles VALUES(?,?,?,?,?,?,?,?)",
                [(product, step, int(r[0]), *map(float, r[1:])) for r in rows],
            )
        db.executemany(
            "INSERT INTO fetched_windows VALUES(?,?,?,?,?)",
            [
                (product, HOUR, lab.FIXTURE_START, end - HOUR, "ok"),
                (product, 60, split, hole[0] - 60, "ok"),
                (product, 60, hole[1], end - 60, "ok"),
            ],
        )
    db.commit()
    db.close()
    return path


@pytest.fixture(scope="module")
def results(archive):
    return lab.run([archive], seeds=range(2))


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_archive_is_never_written(archive):
    before, names = _digest(archive), sorted(p.name for p in archive.parent.iterdir())
    lab.load([archive], "ZEC-USD", 60)
    lab.products_in([archive])
    assert _digest(archive) == before
    assert sorted(p.name for p in archive.parent.iterdir()) == names
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        lab.open_archive(archive).execute("DELETE FROM candles")


def test_an_unfetched_stretch_splits_the_coverage(archive):
    rows, spans = lab.load([archive], "ZEC-USD", 60)
    assert len(spans) == 2
    assert spans[1][0] - spans[0][1] == 15 * HOUR
    assert len(rows) == (24 * 24 - 15) * 60


def test_the_study_runs_end_to_end(results):
    data = results["data"]
    assert data["tune"]["products"] == data["check"]["products"] == 2
    assert data["tune"]["positions"] == 2 * lab.TUNE_BLOCK * lab.TUNE_BLOCKS // DAY
    assert data["rebuilt_hours_equal"] == data["rebuilt_hours_compared"] > 0
    assert data["rebuilt_atr_gap"]["p95"] == pytest.approx(0, abs=1e-6)
    assert sum(row["positions"] for row in data["trails"].values()) == (
        data["check"]["positions"]
    )
    for book in results["buffers"].values():
        for cost in book["cost"].values():
            assert cost["0.004"]["gap"] in (
                0,
                None,
            )  # the buffer others are set against
    # Tuning outcomes end before the first position of the check opens.
    assert data["tune"]["last"] + lab.OUTCOME_S < data["check"]["first"]
    assert set(results["policies"]["all"]) == set(lab.HEADLINE)
    assert set(results["coins"]) == {"ZEC-USD", "LMTS-USD"}
    json.dumps(results, allow_nan=False)


def test_the_same_candles_give_the_same_results(archive, results):
    assert lab.run([archive], seeds=range(2)) == results


def test_the_report_tables_fill_their_markers(results):
    page = "Prose.\n<!-- lab:policies -->\nSTALE\n<!-- /lab:policies -->\nMore."
    once = lab.refresh_report(page, results)
    assert once.startswith("Prose.\n<!-- lab:policies -->\n| Policy |")
    assert once.endswith("<!-- /lab:policies -->\nMore.") and "STALE" not in once
    assert lab.refresh_report(once, results) == once
    tables = lab.report_tables(results)
    assert all("| --- |" in table and "nan" not in table for table in tables.values())
    never_sold = next(
        row for row in tables["policies"].splitlines() if "No stop" in row
    )
    assert never_sold.startswith("| No stop, sold after 7 days | - | 0% | 168h |")


def test_report_labels():
    assert lab._picks("ratchet", ["ratchet"] * 4) == "1.5x to 1.2x in all 4"
    assert lab._picks("width", ["current", "width_5.0"]) == "2.5x, 5.0x"
    assert [lab._volume(v) for v in (18_880, 112_070_000)] == ["$19K", "$112.1M"]


@pytest.mark.skipif(not RESULTS.exists(), reason="the study has not been run yet")
def test_the_published_report_matches_the_published_results():
    page = REPORT.read_text("utf-8")
    results = json.loads(RESULTS.read_text("utf-8"))
    assert lab.refresh_report(page, results) == page
