"""Synthetic checks for the slow spot rule replay. No market data, no network."""

import hashlib
import importlib.util
import json
import math
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = "scripts/scoring_experiment/slow_spot_trend_20261217.py"
spec = importlib.util.spec_from_file_location("slow_spot", ROOT / SCRIPT)
ss = importlib.util.module_from_spec(spec)
sys.modules["slow_spot"] = ss
spec.loader.exec_module(ss)

DAY, HOUR, H4 = ss.DAY, ss.HOUR, ss.H4
ZERO = (0.0, 0.0)
TAKER = ss.COSTS["taker"]


def walk(days, seed, drift=0.0005, vol=0.012):
    """A random hourly walk and the daily bars built from it."""
    rng, price, hourly = random.Random(seed), 100.0, []
    for i in range(days * 24):
        open_ = price
        price *= math.exp(rng.gauss(drift / 24, vol))
        high = max(open_, price) * (1 + rng.random() * 0.004)
        low = min(open_, price) * (1 - rng.random() * 0.004)
        hourly.append(ss.Bar(i * HOUR, open_, high, low, price))
    daily = []
    for i in range(days):
        day = hourly[i * 24 : (i + 1) * 24]
        daily.append(
            ss.Bar(
                i * DAY,
                day[0].open,
                max(b.high for b in day),
                min(b.low for b in day),
                day[-1].close,
            )
        )
    return daily, hourly


def flat(n, price=100.0, step=DAY):
    return [ss.Bar(i * step, price, price, price, price) for i in range(n)]


def put(bars, i, **changes):
    bars[i] = bars[i]._replace(**changes)


def replay(bars, entries, exits=(), *, rule="R1_trend", cost=ZERO, start=0, **kw):
    """One coin, or a dict of coins sharing the same signals."""
    step = H4 if rule == "R3_pullback" else DAY
    coins = bars if isinstance(bars, dict) else {"BTC-USD": bars}
    signals = {p: ss.Signals(dict(entries), frozenset(exits)) for p in coins}
    series = {p: (b, step) for p, b in coins.items()}
    end = max(b[-1].ts for b in coins.values()) + step
    return ss.simulate(rule, series, signals, (start, end), cost, **kw)


# Indicators and signals


def test_rsi_matches_a_direct_wilder_calculation():
    closes = [b.close for b in walk(3, 4)[1]]
    got = ss.rsi(closes)
    assert got[13] is None
    changes = [b - a for a, b in zip(closes, closes[1:])]
    gain = sum(max(c, 0) for c in changes[:14]) / 14
    loss = sum(max(-c, 0) for c in changes[:14]) / 14
    assert got[14] == pytest.approx(100 * gain / (gain + loss))
    for c in changes[14:30]:
        gain, loss = (gain * 13 + max(c, 0)) / 14, (loss * 13 + max(-c, 0)) / 14
    assert got[30] == pytest.approx(100 * gain / (gain + loss))


def test_stop_is_never_tighter_than_ten_percent():
    assert ss.stop_fractions(flat(30))[25] == 0.10
    wide = [b._replace(high=110.0, low=90.0) for b in flat(30)]
    assert ss.stop_fractions(wide)[25] == pytest.approx(0.40)
    assert ss.stop_fractions(wide)[18] is None


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_daily_signals_match_a_naive_restatement(seed):
    daily, hourly = walk(500, seed)
    trend, breakout = ss.r1_trend(daily, hourly), ss.r2_breakout(daily, hourly)
    closes = [b.close for b in daily]

    def average(i):
        return sum(closes[i - 199 : i + 1]) / 200

    crosses, below, highs, lows = set(), set(), set(), set()
    for i in range(199, len(daily)):
        known = (i + 1) * DAY
        if i >= 200 and closes[i] > average(i) and closes[i - 1] <= average(i - 1):
            crosses.add(known)
        if i >= 200 and closes[i] < average(i):
            below.add(known)
        if closes[i] > max(b.high for b in daily[i - 55 : i]):
            highs.add(known)
        if closes[i] < min(b.low for b in daily[i - 20 : i]):
            lows.add(known)
    assert set(trend.entries) == crosses and trend.exits == below
    assert set(breakout.entries) == highs and breakout.exits == lows
    assert crosses and highs


def test_pullback_needs_the_daily_uptrend_and_an_rsi_recross():
    daily, hourly = walk(500, 5)
    bars = ss.to_4h(hourly)
    strength = ss.rsi([b.close for b in bars])
    got = ss.r3_pullback(daily, hourly).entries
    expected = set()
    for i in range(15, len(bars)):
        known = bars[i].ts + H4
        closed = [b.close for b in daily if b.ts + DAY <= known]
        uptrend = len(closed) >= 200 and closed[-1] > sum(closed[-200:]) / 200
        if uptrend and strength[i - 1] < 30 <= strength[i]:
            expected.add(known)
    assert set(got) == expected and expected
    assert set(got.values()) == {0.10}


def test_four_hour_bars_align_to_utc_and_skip_missing_hours():
    _, hourly = walk(2, 6)
    bars = ss.to_4h([b for b in hourly if b.ts not in (5 * HOUR, 8 * HOUR)])
    assert [b.ts for b in bars] == [i * H4 for i in range(12)]
    assert bars[1].open == hourly[4].open and bars[1].close == hourly[7].close
    assert bars[2].open == hourly[9].open
    assert bars[1].high == max(hourly[i].high for i in (4, 6, 7))


# Lookahead


@pytest.mark.parametrize("rule", ss.RULES)
def test_rules_do_not_change_when_the_future_is_corrupted(rule):
    daily, hourly = walk(450, 7)
    cuts, failing = ss.lookahead_failures(
        ss.RULE_FUNCTIONS[rule], daily, hourly, random_cuts=15
    )
    assert cuts >= 15 and failing == []


def test_the_lookahead_check_catches_leaky_rules():
    daily, hourly = walk(450, 7)

    def next_close(daily, hourly):
        return ss.Signals(
            {
                a.ts + DAY: 0.1
                for a, b in zip(daily[200:], daily[201:])
                if b.close > a.close
            },
            frozenset(),
        )

    def early_daily_close(daily, hourly):
        # Reads the daily bar at its open time, 24 hours before it closes.
        return ss.Signals(
            {b.ts: 0.1 for b in daily[200:] if b.close > b.open}, frozenset()
        )

    for leaky in (next_close, early_daily_close):
        cuts, failing = ss.lookahead_failures(leaky, daily, hourly, random_cuts=5)
        assert len(failing) > cuts * 0.9


def test_the_lookahead_check_covers_exit_signals():
    """An exit that reads the next close must be caught at its own time."""
    daily, hourly = walk(450, 7)

    def leaky_exit(daily, hourly):
        return ss.Signals(
            {},
            frozenset(
                a.ts + DAY
                for a, b in zip(daily[200:], daily[201:])
                if b.close < a.close
            ),
        )

    cuts, failing = ss.lookahead_failures(leaky_exit, daily, hourly, random_cuts=0)
    assert cuts > 100 and len(failing) > cuts * 0.9


def test_past_trades_survive_a_corrupted_future():
    daily, hourly = walk(700, 8)
    cut = 600 * DAY
    changed = ss.corrupt_after(daily, DAY, cut, random.Random(1), surge=False)
    trades = []
    for bars in (daily, changed):
        signals = {"BTC-USD": ss.r2_breakout(bars, hourly)}
        result = ss.simulate(
            "R2_breakout", {"BTC-USD": (bars, DAY)}, signals, (0, 700 * DAY), TAKER
        )
        trades.append([t for t in result["trades"] if t["exit"] < cut])
    assert trades[0] == trades[1] and trades[0]


# Fills, costs and limits


def test_entry_is_the_next_open_and_costs_match_hand_arithmetic():
    bars = flat(10)
    put(bars, 3, open=104.0, high=104.0)
    put(bars, 6, open=120.0, high=120.0)
    result = replay(bars, {3 * DAY: 0.10}, {6 * DAY}, cost=TAKER)
    (trade,) = result["trades"]
    fill, exit_price = 104 * 1.001, 120 * 0.999
    size = 100 / fill
    net = size * (exit_price - fill) - 0.009 * size * (exit_price + fill)
    assert trade["entry"] == 3 * DAY and trade["exit"] == 6 * DAY
    assert trade["net_usd"] == pytest.approx(net)
    assert trade["r"] == pytest.approx(net / 10)
    assert result["equity"][-1][1] == pytest.approx(1000 + net)


def test_a_flat_round_trip_costs_about_a_fifth_of_r():
    (trade,) = replay(flat(10), {3 * DAY: 0.10}, {6 * DAY}, cost=TAKER)["trades"]
    assert trade["r"] == pytest.approx(-0.20, abs=0.002)


def test_stop_fills_at_the_stop_or_at_a_lower_open():
    bars = flat(10)
    put(bars, 5, low=80.0)
    (trade,) = replay(bars, {3 * DAY: 0.10})["trades"]
    assert trade["why"] == "stop" and trade["r"] == pytest.approx(-1.0)
    bars = flat(10)
    put(bars, 5, open=80.0, low=80.0)
    (trade,) = replay(bars, {3 * DAY: 0.10})["trades"]
    assert trade["why"] == "stop_gap" and trade["r"] == pytest.approx(-2.0)


def test_stop_is_live_on_the_entry_bar_and_beats_the_target():
    bars = flat(300, step=H4)
    put(bars, 3, low=80.0, high=130.0)
    (trade,) = replay(bars, {3 * H4: 0.10}, rule="R3_pullback")["trades"]
    assert trade["why"] == "stop" and trade["r"] == pytest.approx(-1.0)


def test_target_gap_fills_at_the_target_and_time_stop_is_thirty_days():
    bars = flat(300, step=H4)
    put(bars, 6, open=150.0, high=150.0)
    (trade,) = replay(bars, {3 * H4: 0.10}, rule="R3_pullback")["trades"]
    assert trade["why"] == "target" and trade["r"] == pytest.approx(2.0)
    bars = flat(300, step=H4)
    (trade,) = replay(bars, {3 * H4: 0.10}, rule="R3_pullback")["trades"]
    assert trade["why"] == "time" and trade["exit"] - trade["entry"] == 30 * DAY


def test_open_position_is_closed_and_counted_at_the_period_end():
    (trade,) = replay(flat(10), {3 * DAY: 0.10}, cost=TAKER)["trades"]
    assert trade["why"] == "period_end" and trade["exit"] == 10 * DAY - 1


def test_signals_before_the_period_are_not_filled():
    assert replay(flat(10), {3 * DAY: 0.10}, start=4 * DAY)["trades"] == []
    assert len(replay(flat(10), {4 * DAY: 0.10}, start=4 * DAY)["trades"]) == 1


def test_daily_worst_case_allows_two_positions_not_three():
    coins = {p: flat(10) for p in ss.PRODUCTS}
    capped = replay(coins, {3 * DAY: 0.10})
    assert [t["product"] for t in capped["trades"]] == ["BTC-USD", "ETH-USD"]
    assert capped["blocked"] == {"daily_2r": 1}
    assert len(replay(coins, {3 * DAY: 0.10}, caps=False)["trades"]) == 3


def test_a_loss_realised_today_uses_up_the_daily_cap():
    def account(stopped_bar):
        coins = {p: flat(60, step=H4) for p in ss.PRODUCTS}
        put(coins["BTC-USD"], stopped_bar, low=80.0)
        signals = {
            "BTC-USD": ss.Signals({3 * H4: 0.10}, frozenset()),
            "ETH-USD": ss.Signals({15 * H4: 0.10}, frozenset()),
            "SOL-USD": ss.Signals({15 * H4: 0.10}, frozenset()),
        }
        series = {p: (b, H4) for p, b in coins.items()}
        period = (0, 60 * H4)
        return ss.simulate("R3_pullback", series, signals, period, ZERO)

    # Bar 13 is day 2, like the new entries; bar 11 is the last bar of day 1.
    assert account(13)["blocked"] == {"daily_2r": 1}
    assert account(11)["blocked"] == {}


def test_order_size_stays_under_the_cap():
    daily, hourly = walk(700, 9)
    result = replay(daily, ss.r2_breakout(daily, hourly).entries, {400 * DAY})
    assert result["trades"]
    for trade in result["trades"]:
        assert trade["notional"] <= 100 + 1e-9 <= ss.MAX_ORDER


# Statistics, comparisons and guards


def test_t_quantile_matches_published_values():
    for p, df, value in ((0.975, 10, 2.228), (0.975, 2, 4.303), (0.995, 30, 2.750)):
        assert ss.t_quantile(p, df) == pytest.approx(value, abs=0.001)


def test_intervals_are_repeatable_and_widen_with_confidence():
    rng = random.Random(3)
    trades = [{"r": rng.gauss(0.2, 1), "entry": i * 9 * DAY} for i in range(80)]
    narrow, wide = ss.intervals(trades, 0.95), ss.intervals(trades, 0.9833)
    assert narrow == ss.intervals(trades, 0.95)
    for kind in ("bootstrap", "t"):
        assert wide[kind][0] < narrow[kind][0] < narrow[kind][1] < wide[kind][1]


def test_drawdown_is_peak_to_trough():
    worst = ss.drawdown([1000, 1200, 900, 1300])
    assert worst == {"fraction": 0.25, "usd": 300}


def test_regime_labels_use_quarter_returns():
    prices = {(2020, 1): 100, (2020, 4): 120, (2020, 7): 90, (2020, 10): 95}
    bars = [ss.Bar(ss.utc(y, m, 1), v, v, v, v) for (y, m), v in prices.items()]
    labels = {q: kind for q, (kind, _) in ss.regimes(bars).items()}
    assert labels == {"2020Q2": "bull", "2020Q3": "bear", "2020Q4": "sideways"}


def test_always_holding_one_coin_earns_the_matched_return():
    """With no timing skill and no costs, the rule and its comparison agree."""
    daily, price = [], 100.0
    for i in range(400):
        after = price * 1.0001
        daily.append(ss.Bar(i * DAY, price, after, price, after))
        price = after
    candles = {"BTC-USD": (daily, [])}
    signals = {"BTC-USD": ss.Signals({200 * DAY: 0.10}, frozenset())}
    period = (200 * DAY, 400 * DAY)
    hold = ss.buy_and_hold(candles, ["BTC-USD"], period, ZERO)
    labels = {ss.quarter(i * DAY): ("bull", 0.2) for i in range(400)}
    row = ss.score_rule("R1_trend", candles, signals, period, "zero", hold, labels)
    assert row["net_usd"] == pytest.approx(row["matched_holding_usd"], rel=1e-6)
    assert hold["return"] == pytest.approx(1.0001**200 - 1)
    assert row["by_regime"]["bull"]["account_usd"] == pytest.approx(row["net_usd"])


def test_matched_holding_ignores_moves_before_the_period():
    daily = flat(300)
    put(daily, 249, close=50.0, low=50.0)
    days = ss.eligible_days(daily, (250 * DAY, 300 * DAY))
    assert days[0][0].ts == 250 * DAY and days[0][1] == 0.0
    assert ss.eligible_days(daily, (0, 300 * DAY))[0][1] == 0.0


def test_buy_and_hold_curve_ends_after_the_exit_costs():
    daily = flat(300)
    candles = {"BTC-USD": (daily, [])}
    hold = ss.buy_and_hold(candles, ["BTC-USD"], (250 * DAY, 300 * DAY), TAKER)
    assert hold["curve"][-1][1] == pytest.approx(1000 * (1 + hold["return"]))
    labels = {ss.quarter(i * DAY): ("bear", -0.2) for i in range(300)}
    result = {"equity": [], "trades": []}
    split = ss.split_by_regime(result, hold["curve"], {}, labels)
    assert split["bear"]["buy_and_hold_return"] == pytest.approx(hold["return"])


def test_verdict_needs_both_intervals_and_enough_trades():
    row = {
        "trades": 30,
        "mean_r": 0.5,
        "ci_verdict_level": {"bootstrap": [0.1, 1.0], "t": [0.1, 1.0]},
        "beats_matched_holding": True,
    }
    assert all(ss.historical_checks(row).values())
    assert all(ss.holdout_checks(row).values())
    weak = {**row, "ci_verdict_level": {"bootstrap": [0.1, 1.0], "t": [-0.1, 1.0]}}
    assert not all(ss.historical_checks(weak).values())
    assert not all(ss.historical_checks({**row, "trades": 29}).values())
    assert not any(
        ss.holdout_checks({"trades": 0, "beats_matched_holding": False}).values()
    )


def test_load_never_returns_a_candle_past_the_period_end(tmp_path):
    manifest = {}
    for product in ss.PRODUCTS:
        for step in (DAY, HOUR):
            rows = [[i * step, 1, 2, 1, 2, 5] for i in range(10 * DAY // step)]
            body = json.dumps(rows).encode()
            name = f"{product}-{step}.json"
            (tmp_path / name).write_bytes(body)
            manifest[name] = {"sha256": hashlib.sha256(body).hexdigest()}
    (tmp_path / "MANIFEST.json").write_text(json.dumps(manifest))
    candles, _ = ss.load(tmp_path, 4 * DAY)
    for daily, hourly in candles.values():
        assert daily[-1].ts + DAY == hourly[-1].ts + HOUR == 4 * DAY
    (tmp_path / "BTC-USD-3600.json").write_text("[]")
    with pytest.raises(SystemExit, match="manifest"):
        ss.load(tmp_path, 4 * DAY)


def test_holdout_guards(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "RESULTS", tmp_path)
    with pytest.raises(SystemExit, match="historical period first"):
        ss.score(tmp_path, "holdout")
    (tmp_path / "HISTORICAL.json").write_text('{"script_sha256": "other"}')
    with pytest.raises(SystemExit, match="script changed"):
        ss.score(tmp_path, "holdout")
    (tmp_path / "HOLDOUT.json").write_text("{}")
    with pytest.raises(SystemExit, match="scored once"):
        ss.score(tmp_path, "holdout")
