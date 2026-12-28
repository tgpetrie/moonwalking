"""How often a stop that is placed once and then left alone gets hit, per tier.

Every stop comes from holding_defense.tier_stops, the rule the app and the stop
sweep use, so this measures what gets placed. The tiers were fixed first: this
describes them and picks none. docs/PORTFOLIO_MODE.md has the result.

    python scripts/calibration/resting_tiers.py CANDLE_ARCHIVE.sqlite --workers 6
"""

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

import holding_defense  # noqa: E402
import stop_calibration_lab as lab  # noqa: E402

HOURS = (8, 24, 72, 168)


def new_stops(p):
    """(tiers, positions) stop prices for a position opened at each entry."""
    fast, slow = p.fast[:, 0], p.slow[:, 0]
    floor = lab.structural_floor(p.entry, p.support[:, 0], fast)
    found = []
    for spot, atr, wide, low in zip(
        *map(np.ndarray.tolist, (p.entry, fast, slow, floor))
    ):
        coin = {
            "active_stop": spot,  # reached already, so the rule starts a new one
            "deep_structure_floor": low,
            "hourly_atr": atr,
            "atr_48h": None if np.isnan(wide) else wide,
            "quantity": lab.ORDER_USD / spot,
            "tier": "large",
        }
        levels = holding_defense.tier_stops(coin, spot)
        found.append([levels[tier][0] for tier in holding_defense.STOP_TIERS])
    return np.array(found).T


def positions(archive, product):
    """One coin's test positions, or None with too little history."""
    rows, spans = lab.load([archive], product, lab.HOUR)
    if len(rows) < 100 or not spans:
        return None
    tape = lab.grid(rows, lab.HOUR, spans[-1][1])
    hours = lab.hour_state(tape)
    end = tape.start + len(tape.close) * lab.HOUR
    bars = lab.entry_bars(tape, hours, spans, product, tape.start, end)
    return lab.Positions(tape, hours, bars) if len(bars) else None


def study(job):
    """(tiers, measures, positions) for one coin, or None."""
    p = positions(*job)
    if p is None:
        return None
    found = []
    for stop in new_stops(p):
        hit = p.traded & (p.low <= stop[:, None])
        fired, bar = hit.any(axis=1), hit.argmax(axis=1)
        day = bar[:, None] + 1 + np.arange(p.rebound)
        back = np.take_along_axis(p.high, day, axis=1).max(axis=1) >= p.entry
        later = bar + 24
        close = p.close[np.arange(len(bar)), np.minimum(later, p.horizon - 1)]
        found.append(
            [
                1 - stop / p.entry,
                np.where(fired, bar + 0.5, np.inf),  # hours until it was hit
                np.where(fired, back, np.nan),
                np.where(fired & (later < p.horizon), close < stop, np.nan),
            ]
        )
    return np.array(found)


def main():
    options = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    options.add_argument("archive")
    options.add_argument("--workers", type=int, default=4)
    args = options.parse_args()
    jobs = [(args.archive, product) for product in lab.products_in([args.archive])[0]]
    with ProcessPoolExecutor(args.workers) as pool:
        parts = [
            part for part in pool.map(study, jobs, chunksize=4) if part is not None
        ]
    result = np.concatenate(parts, axis=2)
    print(f"{len(parts)} coins, {result.shape[2]} positions\n")
    heads = ["Tier", "Distance", *(f"{h} hours" for h in HOURS), "Back up", "Lower"]
    print(f"| {' | '.join(heads)} |\n{'|---' * len(heads)}|")
    for tier, (under, when, back, lower) in zip(holding_defense.STOP_TIERS, result):
        shares = [np.mean(when <= h) for h in HOURS] + [
            np.nanmean(back),
            np.nanmean(lower),
        ]
        cells = [tier, f"{np.median(under):.1%}", *(f"{share:.0%}" for share in shares)]
        print(f"| {' | '.join(cells)} |")


if __name__ == "__main__":
    main()
