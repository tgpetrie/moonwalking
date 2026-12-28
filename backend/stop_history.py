"""What a coin's own prices say about a stop at each distance.

For every hour of the last weeks: had a stop been put that far under the price
as the hour closed, would it have been hit within 8 hours, and was price back up
within a day of that? This is what happened, not what will.

Plain Python on purpose: the live server has no numpy.
"""

from __future__ import annotations

import math
import threading
import time
from typing import Any, Callable

HOUR = 3600
WINDOW_H = 8
REBOUND_H = 24
STEP_PCT = 0.25
STEPS = 400  # up to 100% under the price, so no stop is ever further away
# With less than a week behind it a share says little.
MIN_HOURS = 7 * 24
# One dip is seen from up to 8 hours in a row. Fewer hits than this are at most two
# dips, too few to say how often price came back.
MIN_HITS = 16
CHART_HOURS = 7 * 24

PAGES = 2  # of 300 hourly candles, so about 25 days
KEEP_SECONDS = 3 * HOUR
KEEP_COINS = 200


def hourly_bars(candles: list, now: float) -> tuple[int, list[tuple]]:
    """(start of the first hour, [(low, high, close)]), one for each closed hour.
    An hour without a trade stays at the last price."""
    rows = {}
    for row in candles:
        try:
            start, low, high, close = int(row[0]), *map(float, (row[1], row[2], row[4]))
        except (TypeError, ValueError, IndexError):
            continue
        if start + HOUR <= now and 0 < low <= close <= high < math.inf:
            rows[start] = (low, high, close)
    if not rows:
        return 0, []
    first, bars = min(rows), []
    for start in range(first, int(now // HOUR) * HOUR, HOUR):
        last = bars[-1][2] if bars else None
        bars.append(rows.get(start) or (last, last, last))
    return first, bars


def dip_shares(bars: list[tuple]) -> tuple[list[float], list[float | None]]:
    """For a stop at 1, 2, 3, ... x STEP_PCT under the price: how many percent were
    hit within WINDOW_H, and of those how many percent saw price back at its start
    within REBOUND_H of the hit. The lists end where nothing was ever hit."""
    starts = len(bars) - WINDOW_H - REBOUND_H
    if starts < MIN_HOURS:
        return [], []
    # Changes from one step to the next; added up at the end.
    hits, backs = [0] * (STEPS + 2), [0] * (STEPS + 2)
    highs = [high for _, high, _ in bars]
    after = [max(highs[i + 1 : i + 1 + REBOUND_H], default=0) for i in range(len(bars))]
    for start in range(starts):
        price, reached = bars[start][2], 0
        for hour in range(start + 1, start + 1 + WINDOW_H):
            under = (1 - bars[hour][0] / price) * 100
            step = min(STEPS, int(under / STEP_PCT + 1e-9))
            if step > reached:  # this hour hits every stop in between
                came_back = after[hour] >= price
                hits[reached + 1] += 1
                hits[step + 1] -= 1
                backs[reached + 1] += came_back
                backs[step + 1] -= came_back
                reached = step
    hit_pct, back_pct, hit, back = [], [], 0, 0
    for step in range(1, STEPS + 1):
        hit, back = hit + hits[step], back + backs[step]
        if not hit:
            break
        hit_pct.append(round(hit / starts * 100, 1))
        back_pct.append(round(back / hit * 100) if hit >= MIN_HITS else None)
    return hit_pct, back_pct


def study(candles: list, now: float) -> dict[str, Any] | None:
    """Everything the slider shows about one coin's past, or None without enough."""
    first, bars = hourly_bars(candles, now)
    if len(bars) < MIN_HOURS + WINDOW_H + REBOUND_H:
        return None
    hit_pct, back_pct = dip_shares(bars)
    shown = bars[-CHART_HOURS:]
    return {
        "days": round(len(bars) / 24),
        "step_pct": STEP_PCT,
        "hit_pct": hit_pct,
        "back_pct": back_pct,
        "chart": {
            "start": first + (len(bars) - len(shown)) * HOUR,
            "low": [low for low, _, _ in shown],
            "high": [high for _, high, _ in shown],
            "close": [close for _, _, close in shown],
        },
    }


# --- kept for a while -------------------------------------------------------

_LOCK = threading.Lock()
_KEPT: dict[str, tuple[float, dict[str, Any] | None]] = {}


def of(symbol: str, candles: Callable[[str, int], list | None]) -> dict[str, Any]:
    """``study`` of one coin, at most a few hours old. ``candles(symbol, pages)``
    returns None when Coinbase did not answer."""
    now = time.time()
    with _LOCK:
        for name in [n for n, (at, _) in _KEPT.items() if now - at > KEEP_SECONDS]:
            del _KEPT[name]
        kept = _KEPT.get(symbol)
    if kept is None:
        rows = candles(symbol, PAGES)
        if rows is None:
            return {"available": False, "reason": "Its past prices did not load."}
        kept = now, study(rows, now)
        with _LOCK:
            if len(_KEPT) >= KEEP_COINS:
                _KEPT.clear()
            _KEPT[symbol] = kept
    if kept[1] is None:
        return {"available": False, "reason": "Too new for a price history."}
    return {"available": True, **kept[1]}
