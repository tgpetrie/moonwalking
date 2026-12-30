import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import alert_scorecard as card

NOW = 1_800_000_000


def _candle(hours_ago, opened, closed):
    return [NOW - hours_ago * 3600, 0, 0, opened, closed, 1]


def test_an_ordinary_hour_counts_rises_falls_and_the_typical_size():
    stats = card.hour_stats(
        [
            _candle(2, 100, 101),
            _candle(3, 100, 98),
            _candle(4, 100, 103),
            _candle(5, 100, 100),
        ],
        NOW,
    )
    assert stats == {"up": 2, "down": 1, "size": 1.5}


def test_the_forming_hour_and_broken_rows_are_left_out():
    rows = [_candle(0.5, 100, 200), ["x"], _candle(2, 0, 1), _candle(2, 100, 99)]
    assert card.hour_stats(rows, NOW) == {"up": 0, "down": 1, "size": 1.0}
    assert card.hour_stats([], NOW) is None
    assert card.hour_stats(None, NOW) is None


def test_coins_are_fetched_behind_the_request_then_kept():
    asked, paced, clock = [], [], [NOW]

    def fetch(symbol):
        asked.append(symbol)
        return [_candle(2, 100, 101)]

    usual = card.UsualHours(fetch, pace=lambda: paced.append(1), clock=lambda: clock[0])
    known, waiting = usual.lookup(["AAA", "BBB"])
    assert waiting in (0, 1, 2)  # the worker may already be done
    usual.wait(5)
    known, waiting = usual.lookup(["AAA", "BBB"])
    assert waiting == 0 and sorted(known) == ["AAA", "BBB"]
    assert sorted(asked) == ["AAA", "BBB"] and len(paced) == 2

    clock[0] += card.FRESH_S - 1
    usual.lookup(["AAA"])
    usual.wait(5)
    assert len(asked) == 2  # still fresh


def test_a_failed_coin_is_not_waited_for_and_a_failed_refresh_keeps_figures():
    clock, answers = [NOW], {"AAA": [_candle(2, 100, 101)], "BBB": None}

    def fetch(symbol):
        if answers[symbol] is None:
            raise OSError("no candles")
        return answers[symbol]

    usual = card.UsualHours(fetch, clock=lambda: clock[0])
    usual.lookup(["AAA", "BBB"])
    usual.wait(5)
    known, waiting = usual.lookup(["AAA", "BBB"])
    usual.wait(5)
    assert list(known) == ["AAA"] and waiting == 0

    answers["AAA"] = None
    clock[0] += card.FRESH_S + 1
    usual.lookup(["AAA"])
    usual.wait(5)
    assert list(usual.lookup(["AAA"])[0]) == ["AAA"]
