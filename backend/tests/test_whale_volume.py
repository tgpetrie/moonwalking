"""Whale alerts compare a minute's volume with the coin's usual minute."""

import math

import pytest

import alerts_engine
from interpretation_engine import add_interpretation

USUAL = 10_000.0
# Log volumes 0.25 either side of the usual minute, so the MAD is 0.25 too.
SPREAD = 1.4826 * 0.25
CALM = [USUAL * math.exp(0.25 if i % 2 else -0.25) for i in range(60)]


def volume_at(z):
    """The dollar volume that scores z against a calm hour."""
    return USUAL * math.exp(z * SPREAD)


def whales(volumes, move=1.0):
    """Alerts for one candle per volume, oldest first. The newest moves `move`%."""
    rows = [
        {
            "ts": 60 * i,
            "vol": volume,
            "quote_vol": volume,
            "open": 1.0,
            "close": 1.0 + (move / 100 if i == len(volumes) - 1 else 0),
        }
        for i, volume in enumerate(volumes)
    ]
    return alerts_engine._detect_whale_alerts(
        {"AAA-USD": {"price": 1.0}},
        {"AAA-USD": {}},
        {"AAA-USD": rows[::-1]},  # newest first, as the live cache keeps them
        alerts_engine.AlertEngineState(),
        alerts_engine.DEFAULT_THRESHOLDS,
    )


@pytest.mark.parametrize(
    "z, move, severity",
    [
        (2.99, 1.0, None),
        (3.01, 1.0, "high"),
        (3.01, 0.29, None),
        (4.99, 0.5, "high"),
        (5.01, 0.5, "critical"),
    ],
)
def test_a_minute_far_above_the_usual_one_is_a_whale(z, move, severity):
    found = whales(CALM + [volume_at(z)], move)
    assert [alert["severity"] for alert in found] == ([severity] if severity else [])
    if found:
        evidence = found[0]["evidence"]
        assert evidence["z_vol"] == pytest.approx(z, abs=0.01)
        assert evidence["median_vol"] == pytest.approx(USUAL, abs=0.01)
        assert evidence["vol_ratio"] == pytest.approx(math.exp(z * SPREAD), abs=0.01)


def test_one_huge_minute_does_not_hide_the_next():
    hour = list(CALM)
    hour[30] = 100 * USUAL
    # Against a mean of $27,000 and a deviation of $126,000 this was nothing.
    assert len(whales(hour + [6 * USUAL])) == 1


def test_a_wobble_is_not_a_whale_when_every_minute_is_alike():
    alike = [2 * USUAL] * 60  # the MAD is zero
    assert not whales(alike + [3 * USUAL])
    assert len(whales(alike + [6 * USUAL])) == 1


def test_minutes_without_trades_say_nothing_about_the_usual_minute():
    quiet = [volume for minute in CALM[:30] for volume in (minute, 0.0)]
    (alert,) = whales(quiet + [volume_at(3.01)])
    assert alert["evidence"]["z_vol"] == pytest.approx(3.01, abs=0.01)


@pytest.mark.parametrize("hour", [CALM, [0.0] * 60])
def test_a_newest_minute_without_trades_raises_nothing(hour):
    assert not whales(hour + [0.0])


def test_ten_traded_minutes_are_needed_besides_the_one_on_trial():
    empty = [0.0] * 10
    assert not whales(empty + CALM[:9] + [volume_at(4)])
    assert len(whales(empty + CALM[:10] + [volume_at(4)])) == 1


@pytest.mark.parametrize("z, count", [(2.48, 0), (2.52, 1)])
def test_a_cluster_is_judged_by_the_hour_before_it(z, count):
    """With its own candles in the baseline, this cluster scores under 1."""
    found = whales(CALM + [volume_at(z)] * 3)
    assert len(found) == count
    if found:
        assert found[0]["evidence"]["cluster_z"] == pytest.approx(z, abs=0.01)
        assert found[0]["evidence"]["z_vol"] < 1


@pytest.mark.parametrize(
    "minutes, window, flow, read",
    [
        # Any one of these three minutes alone is nothing special.
        (
            [2.9, 2.9, 2.5],
            "3m",
            "vol 2.8x median over 3 traded minutes (2.8\u03c3)",
            "2.8\u03c3 over 3 traded minutes",
        ),
        ([0.0, 0.0, 3.1], "1m", "vol 3.2x median (3.1\u03c3)", "3.1\u03c3"),
    ],
)
def test_an_alert_quotes_the_minutes_that_earned_it(minutes, window, flow, read):
    (alert,) = whales(CALM + [volume_at(z) for z in minutes])
    assert alert["window"] == alert["evidence"]["window"] == window
    assert alert["message"] == f"AAA-USD +1.00% in 1m, {flow}"
    assert (
        f"volume surge ({read})"
        in add_interpretation(alert)["interpretation"]["summary"]
    )


@pytest.mark.parametrize(
    "before, pulses",
    [
        ([volume_at(1.95), *CALM[:4]], None),
        ([volume_at(2.05), *CALM[:4]], 2),
        ([volume_at(2.05)] * 5, 6),
    ],
)
def test_absorption_counts_pulses_against_the_hour_before_them(before, pulses):
    found = whales(CALM + before + [10 * USUAL], move=0.05)
    assert [alert["direction"] for alert in found] == ["absorption"] * bool(pulses)
    if found:
        assert found[0]["severity"] == "medium"
        assert found[0]["evidence"]["absorption_pulses"] == pulses
