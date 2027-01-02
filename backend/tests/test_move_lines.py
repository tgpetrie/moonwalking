"""A move is judged against the coin that made it.

The percentages in the engine's threshold table are floors. An ordinary coin is
judged by them as before, a coin that always jumps needs a bigger jump, and a
thin or unknown coin gets the stricter line.
"""

from __future__ import annotations

import time

import pytest

import alerts_engine as engine
import holdings_watch
import move_lines
from alert_events import build_event_evolution, notification_candidates

ORDINARY = {"volatility_before_pct_hour": 0.8, "volume_24h_usd": 5_000_000}
# Normal moves of 3% an hour: 1m lines of 1.16 and 2.71, 3m lines of 2.01 and 4.70.
JUMPY = {**ORDINARY, "volatility_before_pct_hour": 3.0}
TABLE = engine.DEFAULT_THRESHOLDS
COIN = "AAA-USD"


def row(pct_1m=0.0, pct_3m=0.0, facts=ORDINARY):
    return {"price": 10.0, "pct_1m": pct_1m, "pct_3m": pct_3m, "pct_1h": 0.0, **facts}


def fired(coin_row):
    alerts, _, _ = engine.compute_alerts(
        price_snapshot={COIN: coin_row},
        volume_snapshot={},
        minute_volumes={},
        state=engine.AlertEngineState(),
        thresholds={"min_volume_24h_usd": 1_000_000},
    )
    return {alert["type"]: alert for alert in alerts}


def test_both_kinds_of_alert_share_one_function():
    assert holdings_watch.move_threshold is move_lines.move_threshold
    assert engine.move_threshold is move_lines.move_threshold


# ---------------------------------------------------------------- the lines


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize(
    "pct_1m, pct_3m, expected",
    [
        (0.54, 0.0, None),
        (0.56, 0.0, "breakout"),
        (0.99, 0.0, "breakout"),
        (1.01, 0.0, "moonshot"),
        (0.0, 1.89, None),
        (0.0, 1.91, "breakout"),
        (0.0, 2.59, "breakout"),
        (0.0, 2.61, "moonshot"),
    ],
)
def test_an_ordinary_coin_keeps_the_lines_it_had(pct_1m, pct_3m, expected, sign):
    kinds = {"breakout", "moonshot", "dump", "crater"}
    if sign < 0:
        expected = {"breakout": "dump", "moonshot": "crater"}.get(expected)
    found = kinds & set(fired(row(sign * pct_1m, sign * pct_3m)))
    assert found == ({expected} if expected else set())


@pytest.mark.parametrize(
    "pct_1m, pct_3m, expected",
    [
        (1.15, 0.0, set()),
        (1.17, 0.0, {"breakout"}),
        (2.71, 0.0, {"breakout"}),
        (2.72, 0.0, {"moonshot"}),
        (0.0, 2.01, set()),
        (0.0, 2.02, {"breakout"}),
        (0.0, 4.69, {"breakout"}),
        (0.0, 4.70, {"moonshot"}),
    ],
)
def test_a_coin_that_always_jumps_needs_a_bigger_jump(pct_1m, pct_3m, expected):
    assert {"breakout", "moonshot"} & set(fired(row(pct_1m, pct_3m, JUMPY))) == expected


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize(
    "pct_1m, pct_3m, kind, window",
    [
        (1.5, 2.2, "moonshot", "1m"),  # only the minute is extreme
        (0.7, 2.7, "moonshot", "3m"),  # only the three minutes are
        (1.5, 2.7, "moonshot", "3m"),  # both are, so the larger move speaks
        (0.7, 2.2, "breakout", "3m"),  # neither is
        (0.7, 0.9, "breakout", "1m"),  # 0.9 in three minutes crosses no line
    ],
)
def test_the_window_that_reaches_the_higher_level_speaks(
    pct_1m, pct_3m, kind, window, sign
):
    alerts = fired(row(sign * pct_1m, sign * pct_3m))
    if sign < 0:
        kind = {"moonshot": "crater", "breakout": "dump"}[kind]
    assert {"moonshot", "breakout", "crater", "dump"} & set(alerts) == {kind}
    change = sign * (pct_1m if window == "1m" else pct_3m)
    assert alerts[kind]["window"] == window
    assert alerts[kind]["evidence"]["pct"] == change
    assert alerts[kind]["message"] == f"{COIN} moved {change:+.2f}% in {window}"


@pytest.mark.parametrize("unknown", [None, 0, "", float("nan")])
def test_a_coin_nobody_measured_gets_the_stricter_line(unknown):
    facts = {**ORDINARY, "volatility_before_pct_hour": unknown}
    assert not fired(row(0.82, facts=facts))
    assert "breakout" in fired(row(0.83, facts=facts))
    assert "breakout" in fired(row(1.49, facts=facts))
    assert "moonshot" in fired(row(1.51, facts=facts))


def test_a_thin_coin_never_gets_an_easier_line_than_its_own_moves_call_for():
    thin_and_jumpy = {**JUMPY, "volume_24h_usd": 1_000}
    assert engine._move_line(thin_and_jumpy, 0.55, "1m", TABLE) == pytest.approx(
        engine._move_line(JUMPY, 0.55, "1m", TABLE)
    )


@pytest.mark.parametrize(
    "facts",
    [
        # Between its few trades a thin coin looks calm, so its own number is no help.
        {"volatility_before_pct_hour": 0.05, "volume_24h_usd": 40_000},
        {"volatility_before_pct_hour": None, "volume_24h_usd": 40_000},
        {"volatility_before_pct_hour": 0.8, "volume_24h_usd": 999_999},
        {"volatility_before_pct_hour": 0.8, "volume_24h_usd": None},
        {},
    ],
)
@pytest.mark.parametrize("pct_1m", [1.05, -1.05])
def test_a_small_jump_on_a_thin_coin_is_no_moonshot_and_notifies_nobody(facts, pct_1m):
    alerts = fired(row(pct_1m, facts=facts))

    assert alerts  # it still shows in the app
    assert not {"moonshot", "crater"} & set(alerts)
    assert "critical" not in {alert["severity"] for alert in alerts.values()}

    # Even with a second source and every point there is, nobody is told.
    now_ms = int(time.time() * 1000)
    other = {
        "id": "other",
        "symbol": COIN,
        "type": "open_interest_surge",
        "type_key": "open_interest_surge",
        "severity": "critical",
        "direction": "up" if pct_1m > 0 else "down",
        "event_ts_ms": now_ms - 1000,
    }
    (event,) = build_event_evolution([other, *alerts.values()], now_ms=now_ms + 5000)
    assert event["evidence"]["independent_families"] == 2
    assert event["notify_eligible"] is False
    assert notification_candidates([event], priority_symbols=["AAA"]) == []


def test_the_same_jump_on_a_coin_people_trade_is_still_a_moonshot():
    alert = fired(row(1.05))["moonshot"]
    assert alert["severity"] == "critical"
    assert alert["evidence"]["volume_floor_met"] is True


# ------------------------------------------------------- what each alert says


@pytest.mark.parametrize(
    "volume, met",
    [(1_000_000, True), (999_999, False), (0, False), (None, None), ("", None)],
)
def test_every_alert_says_what_its_coin_was_like(volume, met):
    (alert, *_) = fired(row(5.0, 5.0, {**ORDINARY, "volume_24h_usd": volume})).values()
    evidence = alert["evidence"]
    assert evidence["volume_floor_met"] is met
    assert evidence["volume_24h_usd"] == (volume if met is not None else None)
    assert evidence["volatility_before_pct_hour"] == 0.8
    assert evidence["pct_1m"] == 5.0  # what was there before stays


# -------------------------------------------- every rule about a price move


def state_with_streak(direction):
    state = engine.AlertEngineState()
    state.coin_persistence_streaks[COIN] = (5, direction)
    return state


def exhaustion(coin_row):
    direction = "up" if coin_row["pct_3m"] > 0 else "down"
    return engine._detect_coin_exhaustion_alerts(
        {COIN: coin_row}, {}, state_with_streak(direction), TABLE, {COIN}
    )


def persistence(coin_row):
    state, alerts = engine.AlertEngineState(), []
    for _ in range(3):
        alerts = engine._detect_coin_persistence_alerts({COIN: coin_row}, state, TABLE)
    return alerts


def squeeze(coin_row):
    """An hour and a half of ordinary trading, 19 quiet minutes, then the move."""
    state = engine.AlertEngineState()
    start = 1_700_000_000
    moves = [(0.4, -0.35, 0.3, -0.45)[i % 4] for i in range(90)]
    moves += [0.02 if i % 2 else -0.02 for i in range(19)]
    for i, move in enumerate([*moves, coin_row["pct_1m"]]):
        last = {COIN: {**coin_row, "pct_1m": move, "sample_ts": start + 60 * i}}
        engine._warm_return_hist(state, last, TABLE)
    return engine._detect_coin_squeeze_break_alerts(last, state, TABLE)


def mood(breadth, others):
    """The coin among others that all moved ``others`` percent in three minutes."""

    def run(coin_row):
        prices = {COIN: coin_row, "B-USD": row(0.0, others), "C-USD": row(0.0, others)}
        pressure = engine.MarketPressure(
            index=90,
            components={"breadth": breadth, "persistence": 0.5, "vol_regime": 0.5},
        )
        state = engine.AlertEngineState()
        now = time.time()
        state.market_pressure_index_hist[:] = [(now - 90, 60.0), (now, 90.0)]
        alerts = engine._detect_coin_mood_alerts(
            prices,
            {COIN: {"volume_1h_now": 2.5, "volume_1h_prev": 1.0}},
            pressure,
            state,
            TABLE,
        )
        return [alert for alert in alerts if alert["symbol"] == COIN]

    return run


def plain(detector, *extra):
    return lambda coin_row: detector(
        {COIN: coin_row}, *extra, engine.AlertEngineState(), TABLE
    )


divergence = plain(engine._detect_divergence_alerts, None)
reversal = plain(engine._detect_coin_reversal_alerts)
fakeout = plain(engine._detect_coin_fakeout_alerts)
calm_market, strong_market, weak_market = mood(0.5, 0.0), mood(0.8, 0.0), mood(0.2, 0.0)


@pytest.mark.parametrize(
    "detect, kind, one_minute, three_minutes, big",
    [
        # Each rule once with only its 1m line in the way of a jumpy coin, and
        # once with only its 3m line. ``big`` clears both on the jumpy coin.
        (divergence, "divergence", 1.0, -2.5, (1.5, -2.5)),
        (divergence, "divergence", 1.5, -1.5, (1.5, -2.5)),
        (divergence, "divergence", -1.0, 2.5, (-1.5, 2.5)),
        (divergence, "divergence", -1.5, 1.5, (-1.5, 2.5)),
        (reversal, "coin_reversal_down", -1.0, 2.5, (-1.5, 2.5)),
        (reversal, "coin_reversal_down", -1.5, 2.005, (-1.5, 2.5)),
        (reversal, "coin_reversal_up", 1.0, -2.5, (1.5, -2.5)),
        (fakeout, "coin_fakeout", -1.0, 2.5, (-1.5, 2.5)),
        (fakeout, "coin_fakeout", -1.5, 1.8, (-1.5, 2.5)),
        (persistence, "coin_persistent_gainer", 0.0, 1.5, (0.0, 2.5)),
        (persistence, "coin_persistent_loser", 0.0, -1.5, (0.0, -2.5)),
        (exhaustion, "coin_exhaustion_top", -1.0, 2.5, (-1.5, 2.5)),
        (exhaustion, "coin_exhaustion_top", -1.5, 1.5, (-1.5, 2.5)),
        (exhaustion, "coin_exhaustion_bottom", 1.0, -2.5, (1.5, -2.5)),
        (exhaustion, "coin_exhaustion_bottom", 1.5, -1.5, (1.5, -2.5)),
        (squeeze, "coin_squeeze_break", 1.0, 0.0, (1.5, 0.0)),
        (calm_market, "coin_fomo", 1.0, 2.5, (1.5, 2.5)),
        (calm_market, "coin_fomo", 1.5, 1.9, (1.5, 2.5)),
        # The same for the two rules that compare the coin with the others.
        (mood(0.8, -1.0), "coin_breadth_thrust", 0.0, 1.5, (0.0, 2.5)),
        (mood(0.8, 1.5), "coin_breadth_thrust", 0.0, 2.5, (0.0, 4.0)),
        (mood(0.2, -1.5), "coin_breadth_failure", 0.0, -1.5, (0.0, -2.5)),
        (mood(0.5, 0.5), "coin_breadth_failure", 0.0, -1.0, (0.0, -2.5)),
    ],
)
def test_every_rule_about_a_move_asks_more_of_a_jumpy_coin(
    detect, kind, one_minute, three_minutes, big
):
    def kinds(pct_1m, pct_3m, facts):
        return {alert["type"] for alert in detect(row(pct_1m, pct_3m, facts))}

    assert kind in kinds(one_minute, three_minutes, ORDINARY)
    assert kind not in kinds(one_minute, three_minutes, JUMPY)
    assert kind in kinds(*big, JUMPY)


@pytest.mark.parametrize(
    "detect, kind, pct_1m, pct_3m, bigger",
    [
        (reversal, "coin_reversal_down", -1.6, 2.5, (-2.8, 2.5)),
        (fakeout, "coin_fakeout", -1.6, 2.5, (-2.8, 2.5)),
        (strong_market, "coin_breadth_thrust", 0.0, 3.0, (0.0, 4.8)),
        (weak_market, "coin_breadth_failure", 0.0, -3.0, (0.0, -4.8)),
    ],
)
def test_high_means_extreme_for_this_coin(detect, kind, pct_1m, pct_3m, bigger):
    def severity(pct_1m, pct_3m, facts):
        alerts = detect(row(pct_1m, pct_3m, facts))
        return next(alert["severity"] for alert in alerts if alert["type"] == kind)

    assert severity(pct_1m, pct_3m, ORDINARY) == "high"
    assert severity(pct_1m, pct_3m, JUMPY) == "medium"
    assert severity(*bigger, JUMPY) == "high"


def test_high_for_a_fast_rise_means_extreme_for_this_coin():
    wild = {**ORDINARY, "volatility_before_pct_hour": 4.0}  # 3m lines of 2.68 and 6.26

    def severity(pct_1m, pct_3m, facts):
        alerts = calm_market(row(pct_1m, pct_3m, facts))
        return next(a["severity"] for a in alerts if a["type"] == "coin_fomo")

    assert severity(1.6, 3.6, ORDINARY) == "high"
    assert severity(1.6, 3.6, wild) == "medium"
    assert severity(2.0, 6.3, wild) == "high"
