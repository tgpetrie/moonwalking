"""Does a stop that follows its coin up beat one that is left alone, per tier?

The same positions and first stops as resting_tiers.py. The moving stop follows the
rule of backend/moving_stops.py, which was fixed before this was run: once an hour
has closed at a new high it goes to its first distance under that high, when that
is a fifth of the distance further up. Both stops sell the same way, at the stop or
at the open of an hour that starts under it, less slippage and fees.

"Timing" is the fair comparison: what a sale made over selling the same positions
at a random moment, so nothing is earned for merely being out of a falling market.
docs/PORTFOLIO_MODE.md has the result.

    python scripts/calibration/moving_tiers.py CANDLE_ARCHIVE.sqlite --workers 6
"""

import argparse
from concurrent.futures import ProcessPoolExecutor

import numpy as np

import resting_tiers  # noqa: F401  (puts backend/ on the path)
import holding_defense
import moving_stops
import stop_calibration_lab as lab

LEAST = float(holding_defense.LIMIT_BUFFER)
SHARE = float(moving_stops.MOVE_SHARE)


def follow(entry, close, opens, first_stop):
    """The stop in force during each hour, for positions x hours of prices."""
    gap = np.maximum(1 - first_stop / entry, LEAST)
    stop, high = first_stop.copy(), entry.copy()
    path = np.empty_like(close)
    for hour in range(close.shape[1]):
        path[:, hour] = stop
        if hour + 1 == close.shape[1]:
            break
        price = opens[:, hour + 1]
        high = np.maximum(high, close[:, hour])
        worth = stop * (1 + gap * SHARE) / (1 - gap)
        # Price is back where the stop would go, so it counts from there.
        fell = (high >= worth) & (price - high * (1 - gap) < LEAST * price)
        high = np.where(fell, price, high)
        stop = np.where(high >= worth, high * (1 - gap), stop)
    return path


def moves_made(p, path):
    """How often each stop had moved when it sold, or by the end of the week."""
    hit = p.traded & (p.low <= path)
    last = np.where(hit.any(axis=1), hit.argmax(axis=1), p.horizon - 1)
    moves = np.cumsum(np.diff(path, axis=1, prepend=path[:, :1]) > 0, axis=1)
    return moves[np.arange(len(last)), last]


def study(job):
    p = resting_tiers.positions(*job)
    if p is None:
        return None
    rows, moves = {}, []
    never = np.full(len(p.entry), np.inf)
    for tier, first in zip(holding_defense.STOP_TIERS, resting_tiers.new_stops(p)):
        still = np.repeat(first[:, None], p.horizon, axis=1)
        path = follow(p.entry, p.close, p.open, first)
        moves.append(moves_made(p, path))
        for name, stop in (("still", still), ("moved", path)):
            sold = lab.replay_stops(p, stop, never, lab.HOURLY_FILLS)
            rows[f"{tier}|{name}"] = sold["live"]
    return job[1], lab.outcomes(p, rows=rows), np.array(moves)


def main():
    options = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    options.add_argument("archive")
    options.add_argument("--workers", type=int, default=4)
    args = options.parse_args()
    jobs = [(args.archive, product) for product in lab.products_in([args.archive])[0]]
    with ProcessPoolExecutor(args.workers) as pool:
        parts = [part for part in pool.map(study, jobs, chunksize=4) if part]
    moves = np.concatenate([part[2] for part in parts], axis=1)
    parts = [part[:2] for part in parts]
    start = min(part["ts"].min() for _, part in parts)
    stage = lab.Stage(parts, start, lab.CHECK_BLOCK)
    everyone = np.ones(len(stage.ts), dtype=bool)
    half = stage.block < stage.blocks / 2
    groups = {
        "over $1M a day": stage.volume >= 1e6,
        "$250K to $1M": (stage.volume >= 250e3) & (stage.volume < 1e6),
        "under $250K": stage.volume < 250e3,
        "first half": half,
        "second half": ~half,
    }

    print(f"{len(parts)} coins, {len(stage.ts)} positions, {stage.blocks} weeks\n")
    heads = ["Tier", "Hit", "Regained", "Gain locked in", "Moves", "Over 5", "Over 10"]
    _row(heads + ["Per $1,800", "Timing"], head=True)
    for tier, count in zip(holding_defense.STOP_TIERS, moves):
        pairs = [_shares(stage, f"{tier}|{name}") for name in ("still", "moved")]
        shares = [" / ".join(f"{share:.0%}" for share in both) for both in zip(*pairs)]
        money = lab.mean_gap(stage, f"{tier}|moved", f"{tier}|still", everyone)
        dollars = "{:+.2f} ({:+.2f} to {:+.2f})".format(money["gap"], *money["ci"])
        moved = [f"{count.mean():.1f}", *(f"{(count > n).mean():.1%}" for n in (5, 10))]
        _row([tier, *shares, *moved, dollars, _timing(stage, tier, everyone)])

    print()
    _row(["Timing", *holding_defense.STOP_TIERS], head=True)
    for name, mask in groups.items():
        _row([name, *(_timing(stage, t, mask) for t in holding_defense.STOP_TIERS)])


def _shares(stage, key):
    """Hit within a week, of those back above the high in a day, sold at a gain."""
    fee = lab.FEES["60"]
    fired = stage.field(key, "fired").astype(bool)
    kept = (1 + stage.field(key, "gross")) * (1 - fee) / (1 + fee)
    return (
        fired.mean(),
        stage.field(key, "regained")[fired].mean(),
        (fired & (kept > 1)).mean(),
    )


def _timing(stage, tier, mask):
    moved, still = (stage.totals(f"{tier}|{name}", mask) for name in ("moved", "still"))
    gap = lab.timing_gap(moved, still, stage.paths(mask))
    return "{:+.2%} ({:+.2%} to {:+.2%})".format(gap["gap"], *gap["ci"])


def _row(cells, head=False):
    print(f"| {' | '.join(cells)} |" + (f"\n{'|---' * len(cells)}|" if head else ""))


if __name__ == "__main__":
    main()
