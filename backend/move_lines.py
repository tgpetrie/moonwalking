"""How far a coin must move before the move counts, measured against the coin.

Shared by the holdings alerts (holdings_watch) and the market signals
(alerts_engine), so both judge a move in the same way.
"""

from __future__ import annotations

import math


def move_threshold(
    rule: dict[str, float], atr_pct: float | None, window: int, sens: float
) -> float:
    """The coin's alert line for a move over ``window`` seconds, in percent.

    Hourly ATR scaled by sqrt(time) gives the coin's normal move over the
    window; the line is a multiple of that, never below a fixed floor, so a
    sleepy coin does not alert on ordinary noise.
    """
    floor = rule[f"move_floor_{window}"]
    if atr_pct and atr_pct > 0:
        line = max(floor, rule["move_atr_k"] * atr_pct * math.sqrt(window / 3600.0))
    else:
        line = floor * 1.5
    return line / sens
