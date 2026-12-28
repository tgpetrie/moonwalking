"""What the slider says about a coin's past prices. No request leaves here."""

import random

import pytest

import stop_history as history

HOUR = history.HOUR
NOW = 500_000 * HOUR + 1200


def candles(bars, now=NOW):
    """[(low, high, close)] as Coinbase returns them, newest first, the last of
    them closed just before ``now``."""
    first = int(now // HOUR) - len(bars)
    rows = [
        [(first + number) * HOUR, low, high, close, close, 1]
        for number, (low, high, close) in enumerate(bars)
    ]
    return rows[::-1]


def flat(hours, price=100.0):
    return [(price, price, price)] * hours


def walk(seed, hours=400, step=0.012):
    rng, price, bars = random.Random(seed), 50.0, []
    for _ in range(hours):
        close = price * (1 + rng.gauss(0, step))
        low = min(price, close) * (1 - abs(rng.gauss(0, step / 2)))
        high = max(price, close) * (1 + abs(rng.gauss(0, step / 2)))
        bars.append((low, high, close))
        price = close
    return bars


def replayed(bars, under_pct):
    """The definition, spelled out: (starts, hits, came back)."""
    starts, hits, backs = len(bars) - 32, 0, 0
    for start in range(starts):
        price = bars[start][2]
        for hour in range(start + 1, start + 9):
            if bars[hour][0] <= price * (1 - under_pct / 100):
                hits += 1
                backs += max(bar[1] for bar in bars[hour + 1 : hour + 25]) >= price
                break
    return starts, hits, backs


@pytest.mark.parametrize("seed", range(6))
def test_the_shares_are_what_replaying_every_stop_finds(seed):
    bars = walk(seed, step=0.004 * (seed + 1))
    hit_pct, back_pct = history.dip_shares(bars)
    assert len(hit_pct) == len(back_pct) > 5
    for number in range(1, history.STEPS + 1):
        starts, hits, backs = replayed(bars, number * history.STEP_PCT)
        if number > len(hit_pct):
            assert hits == 0
            continue
        assert hit_pct[number - 1] == round(hits / starts * 100, 1)
        expected = round(backs / hits * 100) if hits >= 16 else None
        assert back_pct[number - 1] == expected
    assert hit_pct == sorted(hit_pct, reverse=True)


def test_one_dip_is_seen_from_the_eight_hours_before_it():
    bars = flat(300)
    bars[150] = (95.0, 100.0, 100.0)
    hit_pct, back_pct = history.dip_shares(bars)
    # 5% is 20 steps, and the stop exactly there is hit too.
    assert hit_pct == [round(8 / 268 * 100, 1)] * 20
    # A single dip does not say how often price comes back.
    assert back_pct == [None] * 20


def test_a_dip_counts_however_deep_it_was():
    bars = flat(300)
    bars[150] = (40.0, 100.0, 100.0)
    hit_pct, _back_pct = history.dip_shares(bars)
    assert hit_pct == [round(8 / 268 * 100, 1)] * int(60 / history.STEP_PCT)


@pytest.mark.parametrize("recovers, share", [(True, 100), (False, 0)])
def test_price_coming_back_within_a_day_is_counted(recovers, share):
    bars = flat(200) + [(90.0, 100.0, 90.0)]
    level = 100.0 if recovers else 90.0
    bars += [(90.0, 90.0, 90.0)] * 20 + flat(200, level)
    bars[100:103] = [(90.0, 100.0, 100.0)] * 3 if recovers else flat(3)
    for _ in range(3):
        bars += bars
    _, back_pct = history.dip_shares(bars)
    if recovers:
        assert back_pct[0] == share
    else:
        # Every repeat starts at 100 again, just later than a day.
        assert back_pct[30] == share


def test_hours_without_a_trade_stay_at_the_last_price():
    rows = candles(flat(3) + [(97.0, 99.0, 98.0)] + flat(2, 98.0) + [(98, 103, 103)])
    del rows[1:3]  # newest first: the two quiet hours
    first, bars = history.hourly_bars(rows, NOW)
    assert first == rows[-1][0]
    assert bars[3:] == [(97.0, 99.0, 98.0), (98.0,) * 3, (98.0,) * 3, (98, 103, 103)]


def test_the_running_hour_and_broken_rows_are_left_out():
    rows = candles(flat(5))
    running = [rows[0][0] + HOUR, 50, 100, 100, 100, 1]
    broken = [None, [], ["x"] * 6, [rows[2][0], 0, 100, 100, 100, 1]]
    first, bars = history.hourly_bars([running, *broken, *rows], NOW)
    assert bars == flat(5) and first == rows[-1][0]
    assert history.hourly_bars([], NOW) == (0, [])
    # A coin nobody traded since stays at its last price up to now.
    assert len(history.hourly_bars(rows[3:], NOW)[1]) == 5


def test_a_week_is_the_least_it_speaks_about():
    assert history.study(candles(walk(1, 199)), NOW) is None
    found = history.study(candles(walk(1, 200)), NOW)
    assert found["days"] == 8 and found["hit_pct"]
    assert history.study([], NOW) is None


def test_the_chart_is_the_last_week():
    bars = walk(3, 600)
    chart = history.study(candles(bars), NOW)["chart"]
    assert len(chart["low"]) == len(chart["high"]) == len(chart["close"]) == 168
    assert (chart["low"][-1], chart["high"][-1], chart["close"][-1]) == bars[-1]
    assert chart["start"] == (NOW // HOUR - 168) * HOUR


# --- kept for a while -------------------------------------------------------


@pytest.fixture
def desk(monkeypatch):
    """A clock, a cache of its own and a count of the requests."""

    class Desk:
        now, asked, rows = NOW, [], candles(walk(2, 600))

        def candles(self, symbol, pages):
            self.asked.append((symbol, pages))
            return self.rows

    desk = Desk()
    desk.asked = []
    monkeypatch.setattr(history, "_KEPT", {})
    monkeypatch.setattr(history.time, "time", lambda: desk.now)
    return desk


def test_a_coin_is_asked_for_once_in_three_hours(desk):
    first = history.of("BTC", desk.candles)
    assert first["available"] is True and first["days"] == 25
    assert history.of("BTC", desk.candles) == first
    assert desk.asked == [("BTC", 2)]
    desk.now += 3 * HOUR + 1
    history.of("BTC", desk.candles)
    assert len(desk.asked) == 2


def test_a_failed_request_is_not_kept(desk):
    rows, desk.rows = desk.rows, None
    assert history.of("BTC", desk.candles)["available"] is False
    desk.rows = rows
    assert history.of("BTC", desk.candles)["available"] is True


def test_a_new_coin_says_so_and_is_not_asked_for_again(desk):
    desk.rows = desk.rows[:50]
    for _ in range(2):
        found = history.of("NEW", desk.candles)
        assert found == {
            "available": False,
            "reason": "Too new for a price history.",
        }
    assert len(desk.asked) == 1


def test_old_coins_leave_the_cache(desk, monkeypatch):
    monkeypatch.setattr(history, "KEEP_COINS", 3)
    for name in "ABCDEF":
        history.of(name, desk.candles)
        assert len(history._KEPT) <= 3
    desk.now += 4 * HOUR
    history.of("G", desk.candles)
    assert set(history._KEPT) == {"G"}
