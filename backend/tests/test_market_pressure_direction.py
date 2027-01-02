"""Market pressure says which way the market is leaning, and how hard.

Direction decides the side. Volume, the size of the move and volatility may
push a reading further out, but never across the middle.
"""

from __future__ import annotations

import random

import pytest

try:
    from alerts_engine import AlertEngineState, compute_market_pressure
except Exception:  # pragma: no cover - fallback import path
    from backend.alerts_engine import AlertEngineState, compute_market_pressure


RISK_OFF = {"Fear", "Cautious"}
RISK_ON = {"Risk-On", "Euphoria"}


def _tape(moves_3m):
    """One coin per 3-minute move; the 1-minute and 1-hour moves agree with it."""
    return {
        f"C{i}-USD": {"price": 1.0, "pct_1m": m / 2, "pct_3m": m, "pct_1h": m * 2}
        for i, m in enumerate(moves_3m)
    }


def _volume(times, coins=100):
    return {
        f"C{i}-USD": {"volume_1h_now": 1000.0 * times, "volume_1h_prev": 1000.0}
        for i in range(coins)
    }


def _read(moves_3m, volume=1.0, state=None):
    return compute_market_pressure(
        _tape(moves_3m), _volume(volume), state=state or AlertEngineState()
    )


@pytest.mark.parametrize("move", [0.3, 1.0, 3.0])
def test_everything_falling_on_heavy_volume_reads_risk_off(move):
    pressure = _read([-move] * 100, volume=5)
    assert pressure.label in RISK_OFF
    assert pressure.bias == "down"


@pytest.mark.parametrize("move", [0.3, 1.0, 3.0])
def test_everything_rising_on_heavy_volume_reads_risk_on(move):
    pressure = _read([move] * 100, volume=5)
    assert pressure.label in RISK_ON
    assert pressure.bias == "up"


@pytest.mark.parametrize("volume", [0.2, 1, 5, 50])
@pytest.mark.parametrize("drift", [0.0, 0.02, -0.02])
def test_a_dead_quiet_market_reads_neutral(drift, volume):
    """Also when every coin drifts the same way by a few hundredths of a percent."""
    pressure = _read([drift] * 100, volume=volume)
    assert (pressure.label, pressure.bias) == ("Neutral", "neutral")


@pytest.mark.parametrize("volume", [1, 5, 50])
def test_a_balanced_market_reads_neutral(volume):
    pressure = _read([2.5, -2.5] * 50, volume=volume)
    assert (pressure.index, pressure.label) == (50, "Neutral")


def test_no_data_stays_neutral():
    assert compute_market_pressure({}, {}).label == "Neutral"
    # Prices and heavy volume, but no move known for any coin yet.
    unknown = {f"C{i}-USD": {"price": 1.0} for i in range(100)}
    pressure = compute_market_pressure(unknown, _volume(5), state=AlertEngineState())
    assert (pressure.index, pressure.label) == (50, "Neutral")


def test_a_coin_votes_with_its_three_minutes_before_its_last_one():
    tape = _tape([1.0] * 100)
    for coin in tape.values():
        coin["pct_1m"] = -1.0
    pressure = compute_market_pressure(tape, {}, state=AlertEngineState())
    assert pressure.bias == "up"


@pytest.mark.parametrize("way", [1, -1])
def test_the_first_coins_with_a_three_minute_move_do_not_speak_for_all(way):
    """After a restart most coins know only their last minute for a while."""
    tape = _tape([way * 1.0] * 100)
    for coin in tape.values():
        coin["pct_3m"] = None
    tape["C0-USD"]["pct_3m"] = -way * 5.0
    pressure = compute_market_pressure(tape, _volume(1), state=AlertEngineState())
    assert pressure.bias == ("up" if way > 0 else "down")


@pytest.mark.parametrize("seed", range(5))
def test_volume_only_pushes_a_reading_further_out(seed):
    rng = random.Random(seed)
    lean = 0.4 if seed % 2 else -0.4
    moves = [rng.gauss(lean, 1.0) for _ in range(100)]
    distance = [_read(moves, volume=v).score01 - 0.5 for v in (1, 2, 5)]
    if lean < 0:
        distance = [-d for d in distance]
    assert 0 < distance[0] < distance[1] < distance[2]


@pytest.mark.parametrize("seed", range(5))
def test_an_upside_down_market_gives_the_mirrored_reading(seed):
    rng = random.Random(seed)
    moves = [rng.gauss(1.0, 1.5) for _ in range(100)]
    there = _read(moves, volume=3).score01
    back = _read([-m for m in moves], volume=3).score01
    assert there + back == pytest.approx(1.0, abs=2e-4)
    assert there > 0.6


def test_a_turn_from_up_to_down_shows_within_about_a_minute():
    """The number is a running average, one step per scan of about 8 seconds."""
    state = AlertEngineState()
    for _ in range(60):
        before = _read([2.5] * 100, volume=5, state=state)
    assert before.label in RISK_ON

    after = [_read([-2.5] * 100, volume=5, state=state) for _ in range(40)]

    scores = [p.score01 for p in after]
    assert scores == sorted(scores, reverse=True)
    assert after[0].label in RISK_ON  # one scan is not enough to turn it
    assert after[3].bias != "up"  # about half a minute
    assert after[7].label in RISK_OFF  # about a minute
    assert after[-1].label == "Fear"

    # Without the earlier rise to work off, the same market reads Fear at once.
    assert _read([-2.5] * 100, volume=5).label == "Fear"
