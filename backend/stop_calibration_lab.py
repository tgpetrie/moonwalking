"""Offline lab for the sell stop: trail width, profit ratchet and limit buffer.

Replays $1,800 test positions over cached Coinbase candles and seeded synthetic
tapes. The app never imports it, and candle archives are opened read-only.

    python backend/stop_calibration_lab.py --candles HOURS.sqlite MINUTES.sqlite \\
        --results docs/research/results/stop_calibration_20261224/RESULTS.json \\
        --report docs/STOP_CALIBRATION_REPORT.md

No lookahead: a position opens at the first trade after a fixed hour, and the stop
in force during a candle uses only earlier candles and hours that had closed.

Two stages. Hourly candles tune the trail walk-forward. Minute candles, all of them
later, then check the choice, compare the policies and price the limit buffer.
Every rule and constant was fixed before any outcome was computed. The ``queue``
fills and some report columns were added after the first full run. Review then found
three mistakes: the drift control judged a sale up to an hour late, an armed ratchet
let go once its spike was six hours old, and support looked back 49 hours, not 49
candles. All three are corrected. No constant changed.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sqlite3
import zlib

import numpy as np

HOUR = 3600
DAY = 24 * HOUR

# The test position.
ORDER_USD = 1_800.0
HORIZON_H = 168  # closed at the last price after 7 days if the stop never fired
REBOUND_H = 24
OUTCOME_S = (HORIZON_H + REBOUND_H) * HOUR
MAX_ORDER_SHARE = 0.20  # skip days when the order is over a fifth of 24h volume
MIN_ATR = 0.001  # skip pegged coins
FEES = {"30": 0.003, "60": 0.006}  # per side
BIG_RUN = 0.05  # capture is measured where the 7 days offered at least this

# The stop rules. holding_defense.py and sell_side_intelligence.py are the source
# of the live numbers; test_stop_calibration_lab.py checks they still agree.
SUPPORT_CANDLES = 49  # completed ones; the app asks for 50 and one is still forming
CAP_PCT, CAP_USD = 0.08, 120.0
FAST_SHARE = 0.8  # the 14h ATR gets 2.0 when the 48h ATR gets 2.5
SEED_SHARE = 1.2  # and 3.0 for the first stop when 48 clean hours are missing
DEEP = (0.18, 0.22)
WIDTHS = (1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0)
# (x 14h ATR when armed, x at twice that rise, rise in 48h ATR to arm, rise in %)
RATCHETS = {
    "ratchet": (1.5, 1.2, 4.0, 0.06),
    "ratchet_loose": (2.0, 1.5, 4.0, 0.06),
    "ratchet_late": (1.5, 1.2, 6.0, 0.09),
}
SPIKE_H = 6

# Execution on minute candles.
BASE_SLIPPAGE = 0.001
PARTICIPATION = 0.20  # an order this share of the minute's volume gets its low
DAILY_VOL_PER_ATR = math.sqrt(24 * math.pi / 8)  # daily sigma from a mean hourly range
FLAT_BUFFER = 0.004
BUFFERS = (0.002, 0.004, 0.0075, 0.01, 0.015, 0.02, 0.03, 0.05)
FILL_MINUTES, FILL_SHARE = 5, 0.95
STRANDED_MINUTES = 60

TIERS = {"liquid": (1e6, math.inf), "mid": (250e3, 1e6), "thin": (0.0, 250e3)}
BOOKS = {
    "over $1M": (1e6, math.inf),
    "$250K-$1M": (250e3, 1e6),
    "$100K-$250K": (100e3, 250e3),
    "under $100K": (0.0, 100e3),
}
COINS = ("ZEC-USD", "META-USD", "QNT-USD", "LMTS-USD", "COTI-USD")

# Walk-forward on hours: 23 two-week blocks, the last 16 tested in 4 folds, each
# tuned on everything before it except the two weeks next to it.
TUNE_BLOCK, TUNE_BLOCKS = 14 * DAY, 23
FOLDS = tuple(range(start, start + 4) for start in (7, 11, 15, 19))
CHECK_BLOCK = 7 * DAY
DRAWS = 2_000
CLIP = 1.0  # one coin that more than doubles must not decide a setting


# --- candles ---------------------------------------------------------------


@dataclass(frozen=True)
class Tape:
    """Candles on a gapless grid. A slot with no trade repeats the last close."""

    step: int
    start: int
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    traded: np.ndarray


def grid(rows, step, end=None):
    """Lay (ts, open, high, low, close, volume) rows on a grid up to ``end``."""
    rows = np.asarray(rows, dtype=float).reshape(-1, 6)
    start = int(rows[0, 0])
    end = max(int(rows[-1, 0]) + step, end or 0)
    slot = ((rows[:, 0] - start) // step).astype(int)
    size = (end - start) // step
    traded = np.zeros(size, dtype=bool)
    traded[slot] = True
    cells = np.zeros((size, 5))
    cells[slot] = rows[:, 1:]
    last = np.maximum.accumulate(np.where(traded, np.arange(size), 0))
    price = np.where(traded[:, None], cells[:, :4], cells[last, 3][:, None])
    return Tape(step, start, *price.T, cells[:, 4], traded)


def hour_rows(minutes):
    """Hourly candles rebuilt from a minute tape."""
    slot = np.flatnonzero(minutes.traded)
    hour = (minutes.start + slot * minutes.step) // HOUR
    first = np.flatnonzero(np.r_[True, np.diff(hour) > 0])
    last = np.r_[first[1:], len(slot)] - 1
    return np.column_stack(
        [
            hour[first] * HOUR,
            minutes.open[slot][first],
            np.maximum.reduceat(minutes.high[slot], first),
            np.minimum.reduceat(minutes.low[slot], first),
            minutes.close[slot][last],
            np.add.reduceat(minutes.volume[slot], first),
        ]
    )


def open_archive(path):
    """Read-only. A finished archive is opened immutable, so no lock file changes."""
    path = Path(path).resolve()
    wal = Path(f"{path}-wal")
    being_written = wal.exists() and wal.stat().st_size > 0
    mode = "mode=ro" if being_written else "mode=ro&immutable=1"
    return sqlite3.connect(f"{path.as_uri()}?{mode}", uri=True)


def load(paths, product, step):
    """Candle rows and the unbroken stretches of time that were really fetched."""
    rows, windows = [], []
    for path in paths:
        with closing(open_archive(path)) as db:
            rows += db.execute(
                "SELECT ts,open,high,low,close,volume FROM candles"
                " WHERE product_id=? AND granularity=? ORDER BY ts",
                (product, step),
            )
            windows += db.execute(
                "SELECT window_start,window_end FROM fetched_windows"
                " WHERE product_id=? AND granularity=? AND status='ok'",
                (product, step),
            )
    rows = np.asarray(sorted(rows), dtype=float).reshape(-1, 6)
    _, open_, high, low, close, volume = rows.T
    sane = (
        np.isfinite(rows).all(axis=1)
        & (low > 0)
        & (volume >= 0)
        & (low <= np.minimum(open_, close))
        & (np.maximum(open_, close) <= high)
    )
    spans = []
    for start, end in sorted(windows):
        if spans and start <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], end + step)
        else:
            spans.append([start, end + step])
    return rows[sane], spans


# --- what was known when each hour closed ----------------------------------


@dataclass(frozen=True)
class Hours:
    start: int
    fast: np.ndarray  # 14h ATR
    slow: np.ndarray  # 48h ATR, missing unless the last 49 hours all traded
    patient: np.ndarray  # 48h ATR that allows empty hours
    support: np.ndarray
    recent_low: np.ndarray
    dollars: np.ndarray  # traded in the last 24 hours


def _windows(values, size, reduce):
    out = np.full(len(values), np.nan)
    if len(values) >= size:
        view = np.lib.stride_tricks.sliding_window_view(values, size)
        out[size - 1 :] = reduce(view, axis=-1)
    return out


def hour_state(hours):
    """The live brief's inputs, as they stood at each hour's close."""
    rows = np.flatnonzero(hours.traded)
    high, low, close = hours.high[rows], hours.low[rows], hours.close[rows]
    before = np.r_[np.nan, close[:-1]]
    ranges = np.maximum(high - low, np.maximum(abs(high - before), abs(low - before)))
    fast = _windows(ranges, 14, np.mean)
    slow = _windows(ranges, 48, np.mean)
    span = np.full(len(rows), np.inf)
    span[48:] = rows[48:] - rows[:-48]
    # Like the app: the newest candles there are, however far back they reach.
    lowest = _windows(low, SUPPORT_CANDLES, np.min)
    lowest = np.where(np.isnan(lowest), np.minimum.accumulate(low), lowest)
    slots = np.arange(len(hours.close))
    now = np.searchsorted(rows, slots, side="right") - 1
    return Hours(
        start=hours.start,
        fast=fast[now],
        slow=np.where(hours.traded & (span[now] == 48), slow[now], np.nan),
        patient=np.where(span[now] <= 96, slow[now], np.nan),
        # Missing for a tape's first two days, so no position opens there.
        support=np.where(slots >= SUPPORT_CANDLES - 1, lowest[now], np.nan),
        recent_low=_windows(hours.low, SPIKE_H, np.min),
        dollars=_windows(hours.volume * hours.close, 24, np.sum),
    )


# --- test positions --------------------------------------------------------


def entry_bars(tape, hours, spans, product, first, last):
    """One position a day, opened at the first trade after a fixed hour."""
    clock = zlib.crc32(product.encode()) % 24 * HOUR
    times = np.arange(first // DAY, last // DAY + 1) * DAY + clock
    covered = np.zeros(len(times), dtype=bool)
    for start, end in spans:
        covered |= (times >= start) & (times + HOUR + OUTCOME_S <= end)
    times = times[covered & (times >= first) & (times < last)]
    trades = np.flatnonzero(tape.traded)
    nearest = np.searchsorted(trades, (times - tape.start) // tape.step)
    times, nearest = times[nearest < len(trades)], nearest[nearest < len(trades)]
    bars = trades[nearest]
    known = (times - hours.start) // HOUR - 1
    ok = (known >= 0) & (tape.start + bars * tape.step < times + HOUR)
    bars, known = bars[ok], known[ok]
    price, fast = tape.open[bars], hours.fast[known]
    ok = (
        np.isfinite(hours.support[known])
        & (fast >= MIN_ATR * price)
        & (hours.dollars[known] * MAX_ORDER_SHARE >= ORDER_USD)
    )
    return bars[ok]


class Positions:
    """Every candle each test position lives through, one position per row."""

    def __init__(self, tape, hours, bars):
        self.step = tape.step
        per_hour = HOUR // tape.step
        self.horizon = HORIZON_H * per_hour
        self.rebound = REBOUND_H * per_hour
        slots = bars[:, None] + np.arange(self.horizon + self.rebound)
        self.high = tape.high[slots]
        held = slots[:, : self.horizon]
        self.open, self.low, self.close = (
            tape.open[held],
            tape.low[held],
            tape.close[held],
        )
        self.dollars = tape.volume[held] * self.close
        self.traded = tape.traded[held]
        self.entry = self.open[:, 0]
        self.ts = tape.start + bars * tape.step

        # Known before each candle: the last close, the high so far, closed hours.
        first = self.entry[:, None]
        self.spot = np.hstack([first, self.close[:, :-1]])
        self.peak = np.maximum.accumulate(
            np.hstack([first, self.high[:, : self.horizon - 1]]), axis=1
        )
        known = (tape.start + held * tape.step - hours.start) // HOUR - 1
        self.fast = hours.fast[known]
        self.slow = hours.slow[known]
        self.patient = hours.patient[known]
        self.support = hours.support[known]
        self.recent_low = hours.recent_low[known]
        self.volume_24h = hours.dollars[known[:, 0]]

        atr = np.where(np.isfinite(self.slow), self.slow, self.fast)[:, 0]
        impact = DAILY_VOL_PER_ATR * atr / self.entry
        self.slippage = np.maximum(
            BASE_SLIPPAGE, impact * np.sqrt(ORDER_USD / self.volume_24h)
        )
        self.top = self.high[:, : self.horizon].max(axis=1)
        # The price at the entry and at the end of each hour, over the entry.
        self.path = np.hstack([first, self.close[:, per_hour - 1 :: per_hour]]) / first


# --- stop rules ------------------------------------------------------------


@dataclass(frozen=True)
class Policy:
    """Where the stop goes. The defaults are the live rule for a Large bag."""

    kind: str = "trail"  # trail, deep, tight or hold
    width: float = 2.5  # x 48h ATR
    cap: bool = True  # at most $120 or 8% under the price
    ratchet: tuple[float, float, float, float] | None = None
    patient: bool = False  # trail on the ATR that allows empty hours


POLICIES = {
    "hold": Policy("hold"),
    "deep": Policy("deep"),
    "tight": Policy("tight"),
    "current": Policy(),
    **{name: Policy(ratchet=rule) for name, rule in RATCHETS.items()},
    **{f"width_{w}": Policy(width=w) for w in WIDTHS if w != 2.5},
    "no_cap": Policy(cap=False),
    "patient": Policy(patient=True),
}
WIDTH_NAMES = {w: "current" if w == 2.5 else f"width_{w}" for w in WIDTHS}


def structural_floor(spot, support, atr):
    """The brief's structural stop (sell_side_intelligence.build_sell_plan)."""
    base = np.where(support < spot, support, spot - atr)
    under = np.maximum(base - np.maximum(atr, 0.0015 * spot), 0.01 * spot)
    return np.minimum(under, np.maximum(spot - atr, 0.01 * spot))


def stop_path(policy, p):
    """Stop in force during each candle, and the candle that armed the ratchet."""
    never = np.full(len(p.entry), p.horizon)
    if policy.kind == "hold":
        return np.zeros_like(p.spot), never
    if policy.kind == "tight":
        return np.maximum.accumulate(p.peak - p.fast, axis=1), never
    floor = structural_floor(p.spot, p.support, p.fast)
    if policy.kind == "deep":
        near, far = DEEP
        floor = np.clip(floor, (1 - far) * p.spot, (1 - near) * p.spot)
        return np.maximum.accumulate(floor, axis=1), never

    slow = p.patient if policy.patient else p.slow
    clean = np.isfinite(slow)
    room = policy.width * np.fmax(FAST_SHARE * p.fast, slow)
    trail = np.where(clean, p.peak - room, 0.0)
    # Without 48 clean hours the live rule sets a first stop, then stops trailing.
    seed = p.entry - SEED_SHARE * policy.width * p.fast[:, 0]
    trail[:, 0] = np.where(clean[:, 0], trail[:, 0], seed)
    stop = np.maximum(floor, trail)
    if policy.cap:
        per_coin = (CAP_USD / ORDER_USD * p.entry)[:, None]
        stop = np.maximum(stop, p.spot - np.minimum(CAP_PCT * p.spot, per_coin))
    armed_at = never
    if policy.ratchet:
        loose, tight, rise_atr, rise_pct = policy.ratchet
        rise = p.spot - p.recent_low
        steep = rise / np.where(clean, slow, p.fast)
        multiple = np.interp(steep, (rise_atr, 2 * rise_atr), (loose, tight))
        lock = p.peak - multiple * p.fast
        fee = max(FEES.values())
        breakeven = (p.entry * (1 + fee) / (1 - fee))[:, None]
        armed = (
            (steep >= rise_atr)
            & (rise >= rise_pct * p.recent_low)
            & (lock >= breakeven)
        )
        # Once armed it trails tightly until the sale, however old the spike gets.
        held = np.logical_or.accumulate(armed, axis=1)
        stop = np.where(held, np.maximum(stop, lock), stop)
        armed_at = np.where(armed.any(axis=1), armed.argmax(axis=1), never)
    return np.maximum.accumulate(stop, axis=1), armed_at


# --- execution -------------------------------------------------------------


@dataclass(frozen=True)
class Fill:
    """How a fired stop turns into a sale."""

    buffer: float | str = FLAT_BUFFER  # a share of the stop, or "live" / "tiered"
    wick: float | None = None  # 0 fills at the stop, 1 at the minute's low
    impact: bool = True
    queue: bool = False  # a resting order needs $1,800 of trades above its limit


def buffer_for(rule, volume_24h):
    if rule == "live":
        return np.where(volume_24h < 250e3, 0.015, 0.004)
    if rule == "tiered":
        return np.select([volume_24h < 100e3, volume_24h < 250e3], [0.02, 0.015], 0.004)
    return np.full(len(volume_24h), float(rule))


def sell(p, bar, stop, fill):
    """Sale price and candle for a stop-limit that fired during ``bar``.

    The first print at or under the stop starts the order. Selling into it costs
    slippage, and a bigger order in a quieter minute gets closer to that minute's
    low. If the result is under the limit, the order rests there until a later
    trade goes above it. One that never fills is sold at the end of the 7 days.
    With ``queue`` a resting order also needs its own size in dollars traded during
    minutes that went above the limit, and what is left at the end is sold there.
    """
    rows = np.arange(len(bar))
    slippage = p.slippage if fill.impact else np.full(len(bar), BASE_SLIPPAGE)
    limit = stop * (1 - buffer_for(fill.buffer, p.volume_24h))
    first = np.minimum(p.open[rows, bar], stop)
    if fill.wick is None:
        minute = np.maximum(p.dollars[rows, bar], 1e-9)
        wick = np.clip(ORDER_USD / (PARTICIPATION * minute), 0, 1)
    else:
        wick = fill.wick
    got = (first - wick * (first - p.low[rows, bar])) * (1 - slippage)
    price, at = got.copy(), bar.copy()
    for i in np.flatnonzero(got < limit):
        after = slice(bar[i] + 1, p.horizon)
        reached = p.traded[i, after] & (p.high[i, after] > limit[i])
        sold = np.ones(len(reached))
        if fill.queue:
            bought = np.cumsum(reached * p.dollars[i, after])
            sold = np.minimum(bought / ORDER_USD, 1)
        done = reached & (sold >= 1)
        if done.any():
            price[i], at[i] = limit[i], bar[i] + 1 + done.argmax()
        else:
            part = sold[-1] if fill.queue and len(sold) else 0.0
            rest = p.close[i, -1] * (1 - slippage[i])
            price[i], at[i] = part * limit[i] + (1 - part) * rest, p.horizon
    return price, at


FIELDS = (
    "gross",  # sale over entry, slippage in, fees out
    "hold",  # hours from the entry to the sale, at most 168
    "giveback",  # dollars from the high while held to the sale
    "fired",
    "regained",  # traded above that high again within 24h of the stop firing
    "rebound",  # highest trade in those 24h, over the stop
    "delay",  # minutes from firing to sale, infinite if it never filled
    "shortfall",  # sale over stop price
    "armed",  # the ratchet armed before the exit
    "distance",  # first stop, as a share under the entry
)


def replay(p, policy, fills):
    """Outcome of every position under one stop rule, for each way of filling it."""
    return replay_stops(p, *stop_path(policy, p), fills)


def replay_stops(p, stop, armed_at, fills):
    """The same for any stops: ``stop`` has the one in force during each candle."""
    hit = p.traded & (p.low <= stop)
    fired, bar = hit.any(axis=1), hit.argmax(axis=1)
    rows = np.arange(len(bar))
    level = np.where(fired, stop[rows, bar], np.nan)
    peak = np.where(fired, p.peak[rows, bar], p.top)
    # Sold at the candle's open, or at some moment inside it.
    inside = np.where(p.open[rows, bar] <= stop[rows, bar], 0.0, 0.5)
    after = bar[:, None] + 1 + np.arange(p.rebound)
    best_after = np.take_along_axis(p.high, after, axis=1).max(axis=1)
    distance = np.where(stop[:, 0] > 0, 1 - stop[:, 0] / p.entry, np.nan)
    out = {}
    for name, fill in fills.items():
        slippage = p.slippage if fill.impact else BASE_SLIPPAGE
        price, at = sell(p, bar, stop[rows, bar], fill)
        price = np.where(fired, price, p.close[:, -1] * (1 - slippage))
        at = np.where(fired, at, p.horizon)
        waited = np.where(at < p.horizon, (at - bar) * p.step / 60, np.inf)
        moment = (at + np.where(at == bar, inside, 0.5)) * p.step / HOUR
        out[name] = np.vstack(
            [
                price / p.entry - 1,
                np.minimum(moment, HORIZON_H),
                ORDER_USD * (peak - price) / p.entry,
                fired,
                fired & (best_after >= peak),
                np.where(fired, best_after / level - 1, np.nan),
                np.where(fired, waited, np.nan),
                np.where(fired, price / level - 1, np.nan),
                armed_at <= np.where(fired, bar, p.horizon - 1),
                distance,
            ]
        ).astype(np.float32)
    return out


# --- one product -----------------------------------------------------------

# "live" is the limit the app shipped when the study ran: 0.4%, or 1.5% under
# $250K a day.
HOURLY_FILLS = {"live": Fill(buffer=1.0, wick=0.0)}  # hours cannot price a limit
BOTH = {"flat": Fill(), "live": Fill("live")}
# How each buffer is priced: the central case, its two extremes, and "queue", a
# stricter resting order that was added after the first full run.
FILL_CASES = {
    "central": ("", {}),
    "at_stop": ("_at_stop", {"wick": 0.0}),
    "at_low": ("_at_low", {"wick": 1.0}),
    "queue": ("_queue", {"queue": True}),
}
_EDGES = {
    **BOTH,
    "flat_at_stop": Fill(wick=0.0),
    "flat_at_low": Fill(wick=1.0),
    "flat_no_impact": Fill(impact=False),
    "flat_queue": Fill(queue=True),
}
MINUTE_FILLS = {
    "deep": _EDGES,
    "tight": _EDGES,
    "current": {
        **_EDGES,
        "tiered": Fill("tiered"),
        "tiered_queue": Fill("tiered", queue=True),
        **{
            f"b{b}{suffix}": Fill(b, **assumption)
            for b in BUFFERS
            for suffix, assumption in FILL_CASES.values()
        },
    },
    "ratchet": {**_EDGES, "tiered": Fill("tiered")},
}


def replay_all(p, fills=None):
    """Every policy over the same positions, keyed ``policy|fill``."""
    out = {}
    for name, policy in POLICIES.items():
        chosen = fills or MINUTE_FILLS.get(name, BOTH)
        for fill, rows in replay(p, policy, chosen).items():
            out[f"{name}|{fill}"] = rows
    return out


def outcomes(p, fills=None, rows=None):
    return {
        "ts": p.ts,
        "volume": p.volume_24h,
        "run": p.top / p.entry - 1,
        "trails": np.isfinite(p.slow[:, 0]),  # 48 clean hours behind the first stop
        # What selling at once, or at the end of each hour, would have returned.
        "path": (p.path * (1 - p.slippage[:, None]) - 1).astype(np.float32),
        "rows": rows or replay_all(p, fills),
    }


def _stage(tape, hours, spans, product, first, last, fills=None):
    bars = entry_bars(tape, hours, spans, product, first, last)
    return outcomes(Positions(tape, hours, bars), fills) if len(bars) else None


def study_product(job):
    paths, product, split = job
    minutes, minute_spans = load(paths, product, 60)
    hourly, hourly_spans = load(paths, product, HOUR)
    out = {"product": product, "tune": None, "check": None, "rebuilt": (0, 0, [])}
    archived = None
    if len(hourly) and hourly_spans:
        tape = grid(hourly, HOUR, hourly_spans[-1][1])
        archived = hour_state(tape)
        end = split - OUTCOME_S
        out["tune"] = _stage(
            tape,
            archived,
            [[start, min(stop, split)] for start, stop in hourly_spans],
            product,
            end - TUNE_BLOCK * TUNE_BLOCKS,
            end,
            HOURLY_FILLS,
        )
    if len(minutes) and minute_spans:
        tape = grid(minutes, 60, minute_spans[-1][1])
        rebuilt = hour_rows(tape)
        # The archive's own hours warm up the ATR and fill any unfetched stretch.
        others = hourly[~np.isin(hourly[:, 0], rebuilt[:, 0])]
        joined = np.vstack([others, rebuilt])
        joined = joined[np.argsort(joined[:, 0])]
        state = hour_state(grid(joined, HOUR, minute_spans[-1][1]))
        out["check"] = _stage(
            tape,
            state,
            minute_spans,
            product,
            split,
            minute_spans[-1][1],
        )
        shared, a, b = np.intersect1d(hourly[:, 0], rebuilt[:, 0], return_indices=True)
        same = np.isclose(hourly[a, 1:5], rebuilt[b, 1:5], rtol=1e-9).all(axis=1)
        out["rebuilt"] = (int(same.sum()), len(same), _atr_gap(archived, state, shared))
    return out


def _atr_gap(archived, rebuilt, hours):
    """How far the rebuilt hours move the 48h ATR, at each hour both can give one."""
    if archived is None or not len(hours):
        return []
    a, b = (
        s.slow[((hours - s.start) // HOUR).astype(int)] for s in (archived, rebuilt)
    )
    gap = np.abs(b / a - 1)
    return gap[np.isfinite(gap)].astype(np.float32)


# --- statistics ------------------------------------------------------------


class Stage:
    """Positions of all products, with time blocks for the bootstrap."""

    def __init__(self, parts, start, width, blocks=None):
        self.product = np.repeat(
            [name for name, _ in parts], [len(part["ts"]) for _, part in parts]
        )
        self.ts, self.volume, self.run, self.trails, path = (
            np.concatenate([part[key] for _, part in parts])
            for key in ("ts", "volume", "run", "trails", "path")
        )
        self.path = np.minimum(path, CLIP)
        self.rows = {
            key: np.concatenate([part["rows"][key] for _, part in parts], axis=1)
            for key in parts[0][1]["rows"]
        }
        self.block = ((self.ts - start) // width).astype(int)
        self.blocks = blocks or int(self.block.max()) + 1

    def between(self, bounds):
        return (self.volume >= bounds[0]) & (self.volume < bounds[1])

    def field(self, key, name):
        return self.rows[key][FIELDS.index(name)]

    def totals(self, key, mask):
        """Per-block count, summed return and holding times.

        A sale between two hour ends counts partly towards each, so that it is
        compared with the market at its own moment and not up to an hour later.
        """
        block, hold = self.block[mask], self.field(key, "hold")[mask].astype(float)
        gross = np.minimum(self.field(key, "gross")[mask], CLIP)
        hour = hold.astype(int)
        held = np.zeros((self.blocks, HORIZON_H + 1))
        np.add.at(held, (block, hour), hour + 1 - hold)
        np.add.at(held, (block, np.minimum(hour + 1, HORIZON_H)), hold - hour)
        return (
            np.bincount(block, minlength=self.blocks).astype(float),
            np.bincount(block, weights=gross, minlength=self.blocks),
            held,
        )

    def paths(self, mask):
        block, path = self.block[mask], self.path[mask]
        return np.stack(
            [path[block == b].sum(axis=0, dtype=float) for b in range(self.blocks)]
        )


def timing_value(draws, totals, paths):
    """Mean return minus leaving the same positions at a random moment.

    The random moment comes from the policy's own holding times, so a stop earns
    nothing for merely being out of the market while everything fell.
    """
    count, gross, held = totals
    n = draws @ count
    with np.errstate(divide="ignore", invalid="ignore"):
        random_exit = ((draws @ held) * (draws @ paths)).sum(axis=-1) / n**2
        return (draws @ gross) / n - random_exit


def resamples(blocks):
    state = np.random.RandomState(20261224)
    return state.multinomial(blocks, np.full(blocks, 1 / blocks), DRAWS).astype(float)


def interval(values):
    values = values[np.isfinite(values)]
    if not len(values):
        return None
    return [float(v) for v in np.percentile(values, (2.5, 97.5))]


def timing_gap(new, old, paths):
    """Difference in timing value between two policies, with a 95% interval."""
    blocks = len(paths)
    whole, draws = np.ones((1, blocks)), resamples(blocks)
    gap = timing_value(whole, new, paths) - timing_value(whole, old, paths)
    spread = timing_value(draws, new, paths) - timing_value(draws, old, paths)
    return {"gap": float(gap[0]), "ci": interval(spread)}


def walk_forward(stage, mask, names, base):
    """Pick on the past, score on the next eight weeks, four times over."""
    paths = stage.paths(mask)
    totals = {name: stage.totals(f"{name}|live", mask) for name in names}

    def best(blocks):
        weights = np.zeros((1, stage.blocks))
        weights[0, blocks] = 1
        scores = {n: timing_value(weights, totals[n], paths)[0] for n in names}
        return max(names, key=lambda n: np.nan_to_num(scores[n], nan=-np.inf))

    picks = [best(range(fold.start - 1)) for fold in FOLDS]
    tested = range(FOLDS[0].start, stage.blocks)
    chosen = tuple(
        np.concatenate([totals[pick][i][fold] for pick, fold in zip(picks, FOLDS)])
        for i in range(3)
    )
    before = tuple(part[tested] for part in totals[base])
    return {
        "picks": picks,
        "final": best(range(stage.blocks)),
        **timing_gap(chosen, before, paths[tested]),
    }


def _rate(values):
    return float(np.mean(values)) if len(values) else None


def summary(stage, key, mask):
    """The report's numbers for one policy on one group of positions."""
    if not mask.any():
        return None

    def get(name):
        return stage.field(key, name)[mask].astype(float)

    gross, fired, run = get("gross"), get("fired") > 0, stage.run[mask]
    big, distance = run >= BIG_RUN, float(np.median(get("distance")))
    out = {
        "positions": len(gross),
        "first_stop": distance if math.isfinite(distance) else None,
        "stopped": _rate(fired),
        "hold_h": float(np.median(get("hold"))),
        "giveback_max": get("giveback").max(),
        "giveback_p95": float(np.percentile(get("giveback"), 95)),
        "whipsaw": _rate(get("regained")[fired]),
        "rebound": float(np.median(get("rebound")[fired])) if fired.any() else None,
    }
    for label, fee in FEES.items():
        net = (1 + gross) * (1 - fee) / (1 + fee) - 1
        worst = np.sort(net)[: max(1, len(net) // 200)]
        out[f"net_{label}"] = float(ORDER_USD * net.mean())
        out[f"worst_200_{label}"] = float(ORDER_USD * worst.mean())
        out[f"capture_{label}"] = (
            float(net[big].sum() / run[big].sum()) if big.any() else None
        )
    delay = get("delay")[fired]
    shortfall = get("shortfall")[fired]
    if fired.any():
        out |= {
            "filled_fast": _rate(delay <= FILL_MINUTES),
            "stranded": _rate(delay > STRANDED_MINUTES),
            "never": _rate(np.isinf(delay)),
            "shortfall": float(shortfall.mean()),
        }
    return out


# --- the study -------------------------------------------------------------

FAMILIES = {
    "width": tuple(WIDTH_NAMES.values()),
    "ratchet": ("current", *RATCHETS),
}
SECONDARY = ("no_cap", "patient")
HEADLINE = {
    "deep": "deep|flat",
    "tight": "tight|flat",
    "current": "current|flat",
    "ratchet": "ratchet|flat",
    "tiered": "current|tiered",
    "ratchet_tiered": "ratchet|tiered",
    "hold": "hold|flat",
}


def decide(stage, mask, later):
    """Keep the live setting unless a rival wins out of sample, then again later.

    ``later`` holds each setting's gap to the live one in the later check.
    """
    out = {}
    for family, names in FAMILIES.items():
        row = walk_forward(stage, mask, names, "current")
        row["check"] = later[row["final"]]
        won = row["ci"] is not None and row["ci"][0] > 0
        row["adopt"] = bool(won and row["check"]["gap"] > 0)
        out[family] = row
    return out


def mean_gap(stage, new, old, mask):
    """Average dollar difference per position, with a 95% interval."""
    new, old = (stage.field(key, "gross")[mask].astype(float) for key in (new, old))
    block = stage.block[mask]
    fee = FEES["60"]
    gap = ORDER_USD * (new - old) * (1 - fee) / (1 + fee)
    count = np.bincount(block, minlength=stage.blocks).astype(float)
    total = np.bincount(block, weights=gap, minlength=stage.blocks)
    draws = resamples(stage.blocks)
    with np.errstate(divide="ignore", invalid="ignore"):
        spread = (draws @ total) / (draws @ count)
    return {
        "positions": int(len(gap)),
        "gap": float(gap.mean()) if len(gap) else None,
        "ci": interval(spread),
    }


def worst_givebacks(stage, key, top=20):
    """Of the largest givebacks, how many were stops that fired and never sold."""
    worst = np.argsort(-stage.field(key, "giveback"), kind="stable")[:top]
    unsold = np.isinf(stage.field(key, "delay")[worst])
    return {"looked_at": len(worst), "never_sold": int(unsold.sum())}


def buffer_choice(rows):
    """Smallest buffer that fills 95% of fired stops within five minutes."""
    for buffer, row in rows.items():
        if row and (row.get("filled_fast") or 0) >= FILL_SHARE:
            return float(buffer)
    return max(BUFFERS)


def buffer_study(check):
    out = {}
    for book, bounds in BOOKS.items():
        mask = check.between(bounds)
        tables, cost = {}, {}
        for case, (suffix, _) in FILL_CASES.items():
            keys = {b: f"current|b{b}{suffix}" for b in BUFFERS}
            tables[case] = {str(b): summary(check, k, mask) for b, k in keys.items()}
            cost[case] = {
                str(b): mean_gap(check, k, keys[FLAT_BUFFER], mask)
                for b, k in keys.items()
            }
        out[book] = {
            "tables": tables,
            "cost": cost,
            "choice": {case: buffer_choice(rows) for case, rows in tables.items()},
        }
    return out


def curve(stage, names, mask):
    """Timing value of each setting, with its gap to the live one."""
    paths, whole = stage.paths(mask), np.ones((1, stage.blocks))
    base = stage.totals("current|live", mask)
    out = {}
    for name in names:
        totals = stage.totals(f"{name}|live", mask)
        out[name] = {
            "value": float(timing_value(whole, totals, paths)[0]),
            **timing_gap(totals, base, paths),
        }
    return out


def analyse(parts, split):
    tune = Stage(
        [(p["product"], p["tune"]) for p in parts if p["tune"]],
        split - OUTCOME_S - TUNE_BLOCK * TUNE_BLOCKS,
        TUNE_BLOCK,
        TUNE_BLOCKS,
    )
    check = Stage(
        [(p["product"], p["check"]) for p in parts if p["check"]], split, CHECK_BLOCK
    )
    groups = {"all": (0.0, math.inf), **TIERS}
    names = [n for n in POLICIES if n != "hold"]
    ratcheted = check.field("ratchet|flat", "armed") > 0
    same, compared = np.sum([p["rebuilt"][:2] for p in parts], axis=0)
    atr_gap = np.concatenate([p["rebuilt"][2] for p in parts])
    timing = {
        stage_name: {
            group: curve(stage, names, stage.between(bounds))
            for group, bounds in groups.items()
        }
        for stage_name, stage in (("tune", tune), ("check", check))
    }
    return {
        "data": {
            stage_name: {
                "products": int(len(np.unique(stage.product))),
                "positions": int(len(stage.ts)),
                "first": int(stage.ts.min()),
                "last": int(stage.ts.max()),
                "by_tier": {t: int(stage.between(b).sum()) for t, b in TIERS.items()},
            }
            for stage_name, stage in (("tune", tune), ("check", check))
        }
        | {
            "rebuilt_hours_equal": int(same),
            "rebuilt_hours_compared": int(compared),
            "rebuilt_atr_gap": {
                f"p{q}": float(np.percentile(atr_gap, q)) if len(atr_gap) else None
                for q in (50, 95)
            },
            "trails": {
                book: {"positions": len(clean), "share": _rate(clean)}
                for book, clean in (
                    (book, check.trails[check.between(bounds)])
                    for book, bounds in BOOKS.items()
                )
            },
        },
        "policies": {
            group: {
                name: summary(check, key, check.between(bounds))
                for name, key in HEADLINE.items()
            }
            for group, bounds in groups.items()
        },
        "policies_hourly": {
            group: {
                name: summary(tune, f"{name}|live", tune.between(bounds))
                for name in ("deep", "tight", "current", "ratchet", "hold")
            }
            for group, bounds in groups.items()
        },
        "against_current": {
            group: {
                name: mean_gap(check, key, "current|flat", check.between(bounds))
                for name, key in HEADLINE.items()
                if name != "current"
            }
            for group, bounds in groups.items()
        },
        "timing": timing,
        "decisions": {
            tier: decide(tune, tune.between(bounds), timing["check"][tier])
            for tier, bounds in TIERS.items()
        },
        "ratchet_armed": {
            group: {
                "share": _rate(ratcheted[check.between(bounds)]),
                **mean_gap(
                    check,
                    "ratchet|flat",
                    "current|flat",
                    check.between(bounds) & ratcheted,
                ),
                "ratchet": summary(
                    check, "ratchet|flat", check.between(bounds) & ratcheted
                ),
                "current": summary(
                    check, "current|flat", check.between(bounds) & ratcheted
                ),
            }
            for group, bounds in groups.items()
        },
        "worst_givebacks": worst_givebacks(check, HEADLINE["current"]),
        "buffers": buffer_study(check),
        "edges": {
            edge: {
                name: summary(check, f"{name}|{edge}", np.ones(len(check.ts), bool))
                for name in ("deep", "tight", "current", "ratchet")
            }
            for edge in _EDGES
        },
        "coins": {
            coin: {
                "volume": float(np.median(check.volume[check.product == coin])),
                **{
                    name: summary(check, key, check.product == coin)
                    for name, key in HEADLINE.items()
                },
            }
            for coin in COINS
            if (check.product == coin).any()
        },
    }


# --- synthetic tapes -------------------------------------------------------

REGIMES = ("pump_and_revert", "choppy_bleed", "thin_wicks", "steady_climb")
FIXTURE_START = 1_800_000_000 - 1_800_000_000 % DAY
WARMUP_H = 72


def fixture(regime, seed=0):
    """A seeded minute tape: three calm days, then the regime for eight more.

    pump_and_revert  climbs about 35% in 8 hours, then loses most of it in 20
    choppy_bleed     swings a few percent around a falling line
    thin_wicks       few trades, brief air pockets and one break that lasts
    steady_climb     the control: rises with ordinary noise, so tight stops cost

    Events start soon after the position opens, before noise alone would stop it.
    """
    # RandomState's stream is frozen, so these tapes are the same on every numpy.
    state = np.random.RandomState(1_000 * REGIMES.index(regime) + seed)
    size = (WARMUP_H + HORIZON_H + REBOUND_H + 1) * 60
    minute = np.arange(size)
    since = (minute - WARMUP_H * 60) / 60.0  # hours after the position opens
    noise = state.normal(0, 0.0008, size)
    dollars, active = 70_000.0, np.ones(size, dtype=bool)
    shape = np.zeros(size)
    if regime == "pump_and_revert":
        top = state.uniform(0.28, 0.36)
        begin = state.uniform(1, 4)
        up = np.clip((since - begin) / 8, 0, 1)
        down = np.clip((since - begin - 9) / 20, 0, 1)
        shape = top * up - 0.75 * top * down
    elif regime == "choppy_bleed":
        dollars = 14_000.0
        phase = state.uniform(0, 2 * math.pi)
        shape = 0.025 * np.sin(2 * math.pi * since / 9 + phase)
        shape -= 0.012 * np.clip(since, 0, None) / 24
    elif regime == "steady_climb":
        dollars = 3_500.0
        shape = 0.025 * np.clip(since, 0, None) / 24
    else:
        dollars, noise = 350.0, state.normal(0, 0.0012, size)
        active = state.uniform(size=size) < 0.12
        for hour in state.uniform(0.5, 6, 2):
            begin = int((WARMUP_H + hour) * 60)
            active[begin : begin + 3] = True
            fade = np.exp(-np.clip(minute - begin, 0, None) / 10.0)
            shape -= np.where(minute >= begin, state.uniform(0.03, 0.07) * fade, 0)
        lasting = int((WARMUP_H + state.uniform(0.5, 6)) * 60)
        active[lasting] = True
        shape -= np.where(minute >= lasting, state.uniform(0.03, 0.07), 0)
        shape -= 0.01 * np.clip(minute - lasting, 0, None) / 1440
    close = 50.0 * np.exp(np.cumsum(noise) + shape)
    if regime == "thin_wicks":
        open_ = close * np.exp(state.normal(0, 0.0004, size))
    else:
        open_ = np.r_[close[0], close[:-1]]
    reach = np.exp(np.abs(state.normal(0, 0.0004, (2, size))))
    high, low = np.maximum(open_, close) * reach[0], np.minimum(open_, close) / reach[1]
    volume = dollars * np.exp(state.normal(0, 0.6, size)) / close
    active[0] = active[WARMUP_H * 60] = True
    ts = FIXTURE_START + minute * 60
    rows = np.column_stack([ts, open_, high, low, close, volume])[active]
    return grid(rows, 60, FIXTURE_START + size * 60)


def fixture_positions(regime, seed=0):
    tape = fixture(regime, seed)
    hours = hour_state(grid(hour_rows(tape), HOUR))
    return Positions(tape, hours, np.array([WARMUP_H * 60]))


def fixture_study(seeds=range(20)):
    """Average outcome of each headline policy on each synthetic regime."""
    out = {}
    for regime in REGIMES:
        parts = [(regime, outcomes(fixture_positions(regime, s))) for s in seeds]
        stage = Stage(parts, FIXTURE_START, DAY * 30)
        everyone = np.ones(len(stage.ts), dtype=bool)
        out[regime] = {
            name: summary(stage, key, everyone) for name, key in HEADLINE.items()
        }
    return out


# --- report ----------------------------------------------------------------

LABELS = {
    "deep": "1. Deep floor, 18-22% under",
    "tight": "2. Tight, 1.0 x 14h ATR",
    "current": "3. Current, 2.5 x 48h ATR + cap",
    "ratchet": "4. Profit ratchet on 3",
    "tiered": "5. Tiered limit buffer on 3",
    "ratchet_tiered": "4 and 5 together",
    "hold": "No stop, sold after 7 days",
}
TIER_LABELS = {
    "liquid": "Liquid, over $1M a day",
    "mid": "Mid, $250K to $1M",
    "thin": "Thin, under $250K",
}
GROUP_LABELS = {"all": "All coins", **TIER_LABELS}
SETTINGS = {
    **{name: f"{width}x" for width, name in WIDTH_NAMES.items()},
    "ratchet": "1.5x to 1.2x",
    "ratchet_loose": "2.0x to 1.5x",
    "ratchet_late": "1.5x to 1.2x, later",
    "no_cap": "No $120 / 8% cap",
    "patient": "48h ATR that allows empty hours",
}


def _usd(value, digits=0):
    if value is None:
        return "-"
    return f"{'-' if value < 0 else ''}${abs(value):,.{digits}f}"


def _share(value, digits=0, sign=""):
    return "-" if value is None else f"{100 * value:{sign}.{digits}f}%"


def _signed(value):
    return _share(value, 2, "+")


def _gap(row, show=_signed):
    if row["gap"] is None or row["ci"] is None:
        return "-"
    return f"{show(row['gap'])} ({show(row['ci'][0])} to {show(row['ci'][1])})"


def _table(head, rows):
    lines = [head, ["---"] + ["---:"] * (len(head) - 1), *rows]
    return "\n".join(f"| {' | '.join(map(str, line))} |" for line in lines)


def _matrix(corner, rows, columns, cell):
    """A table from two {key: label} maps and a function of both keys."""
    body = [[text, *(cell(row, col) for col in columns)] for row, text in rows.items()]
    return _table([corner, *columns.values()], body)


def _pair(rows, show):
    """The central case and the stricter resting order in one cell."""
    return " / ".join("-" if row is None else show(row) for row in rows)


def _brief(row):
    """Net at 0.60%, whipsaw rate and worst giveback in one cell."""
    if row is None:
        return "-"
    parts = _usd(row["net_60"]), _share(row["whipsaw"]), _usd(row["giveback_max"])
    return " / ".join(parts)


POLICY_COLUMNS = {
    "First stop": lambda r: _share(r["first_stop"], 1),
    "Stopped out": lambda r: _share(r["stopped"]),
    "Median hold": lambda r: f"{r['hold_h']:.0f}h",
    "Net, 0.30% fee": lambda r: _usd(r["net_30"]),
    "Net, 0.60% fee": lambda r: _usd(r["net_60"]),
    "Capture, 0.30%": lambda r: _share(r["capture_30"]),
    "Capture, 0.60%": lambda r: _share(r["capture_60"]),
    "Whipsaw": lambda r: _share(r["whipsaw"]),
    "Median rebound": lambda r: _share(r["rebound"], 1),
    "Giveback, 1 in 20": lambda r: _usd(r["giveback_p95"]),
    "Worst giveback": lambda r: _usd(r["giveback_max"]),
    "Unsold after 1h": lambda r: _share(r.get("stranded"), 1),
}
TIER_CELLS = {
    "tier_net": lambda r: f"{_usd(r['net_30'])} / {_usd(r['net_60'])}",
    "tier_capture": lambda r: f"{_share(r['capture_30'])} / {_share(r['capture_60'])}",
    "tier_whipsaw": lambda r: f"{_share(r['whipsaw'])} / {_share(r['rebound'], 1)}",
    "tier_giveback": lambda r: f"{_usd(r['giveback_p95'])} / {_usd(r['giveback_max'])}",
}
BUFFER_CELLS = {
    "buffer_fast": lambda r: _share(r.get("filled_fast"), 1),
    "buffer_stranded": lambda r: _share(r.get("stranded"), 1),
    "buffer_worst": lambda r: _usd(r["worst_200_60"]),
}


def _columns(corner, rows, columns):
    """A table from {label: summary} and {heading: how to show it}."""
    body = [[label, *(show(r) for show in columns.values())] for label, r in rows]
    return _table([corner, *columns], body)


def report_tables(results):
    """Every generated table, keyed by its marker in the report."""
    policies, timing = results["policies"], results["timing"]
    gaps, books, data = (results[k] for k in ("against_current", "buffers", "data"))
    rivals = {k: v for k, v in LABELS.items() if k != "current"}
    shown = {k: LABELS[k] for k in ("deep", "tight", "current", "ratchet", "tiered")}
    stages = {"tune": "tuning year", "check": "check"}

    def headline(rows):
        found = [(LABELS[name], row) for name, row in rows.items() if row]
        return _columns("Policy", found, POLICY_COLUMNS)

    decisions = [
        [
            TIER_LABELS[tier],
            {"width": "Trail width", "ratchet": "Ratchet"}[family],
            _picks(family, row["picks"]),
            _pick(family, row["final"]),
            _gap(row),
            "-" if row["final"] == "current" else _gap(row["check"]),
            "Change" if row["adopt"] else "Keep live setting",
        ]
        for tier, families in results["decisions"].items()
        for family, row in families.items()
    ]
    armed = [
        [
            GROUP_LABELS[group],
            f"{row['positions']:,} ({_share(row['share'], 1)})",
            _brief(row["current"]),
            _brief(row["ratchet"]),
            _gap(row, _cents),
        ]
        for group, row in results["ratchet_armed"].items()
    ]
    trails = [
        [book, f"{row['positions']:,}", _share(row["share"])]
        for book, row in data["trails"].items()
    ]
    live = buffer_for("live", np.array([low for low, _ in BOOKS.values()]))
    choices = [
        [book, *(_share(value, 2) for value in (today, *row["choice"].values()))]
        for (book, row), today in zip(books.items(), live)
    ]
    widths = {str(b): _share(b, 2) for b in BUFFERS}

    def by_book(part, show):
        def cell(buffer, book):
            study = books[book][part]
            return _pair([study[case][buffer] for case in ("central", "queue")], show)

        return _matrix("Buffer", widths, {book: book for book in books}, cell)

    def by_tier(show):
        def cell(name, group):
            row = policies[group][name]
            return "-" if row is None else show(row)

        return _matrix("Policy", LABELS, GROUP_LABELS, cell)

    coins = {
        coin: f"{coin.removesuffix('-USD')} ({_volume(row['volume'])} a day)"
        for coin, row in results["coins"].items()
    }
    edges = {
        "flat": "As modelled",
        "flat_at_stop": "First trade is at the stop",
        "flat_at_low": "First trade is at the minute's low",
        "flat_no_impact": "Order size costs nothing extra",
        "flat_queue": "A resting order waits for $1,800 of trades",
    }
    facts = {
        "Coins": lambda d: d["products"],
        "Test positions": lambda d: f"{d['positions']:,}",
        "Liquid / mid / thin": lambda d: " / ".join(
            f"{n:,}" for n in d["by_tier"].values()
        ),
        "Opened": lambda d: " to ".join(
            str(np.datetime64(d[k], "s"))[:10] for k in ("first", "last")
        ),
    }
    return {
        "policies": headline(policies["all"]),
        "hourly": headline(results["policies_hourly"]["all"]),
        **{name: by_tier(show) for name, show in TIER_CELLS.items()},
        "timing": _matrix(
            "Stop rule",
            {n: LABELS[n] for n in ("deep", "tight", "current", "ratchet")},
            stages,
            lambda n, s: _signed(timing[s]["all"][n]["value"])
            + ("" if n == "current" else f", gap {_gap(timing[s]['all'][n])}"),
        ),
        "against_current": _matrix(
            "Policy", rivals, GROUP_LABELS, lambda n, g: _gap(gaps[g][n], _cents)
        ),
        "widths": _matrix(
            "Trail, x 48h ATR",
            {name: SETTINGS[name] for name in WIDTH_NAMES.values()},
            {(t, s): f"{t}, {stages[s]}" for t in TIERS for s in stages},
            lambda n, key: _signed(timing[key[1]][key[0]][n]["value"]),
        ),
        "decisions": _table(
            [
                "Tier",
                "Setting",
                "Picked in each fold",
                "Picked on the whole year",
                "Gain out of sample (95% interval)",
                "Gain in the later check",
                "Verdict",
            ],
            decisions,
        ),
        "secondary": _matrix(
            "Change",
            {(t, n): f"{t}: {SETTINGS[n]}" for t in TIERS for n in SECONDARY},
            stages,
            lambda key, s: _gap(timing[s][key[0]][key[1]]),
        ),
        "armed": _table(
            [
                "Coins",
                "Positions where it armed",
                LABELS["current"],
                LABELS["ratchet"],
                "Difference per position (95% interval)",
            ],
            armed,
        ),
        "buffer_choice": _table(
            [
                "24h volume",
                "Live today",
                "Picked by the fixed rule",
                "If the first trade is at the stop",
                "If it is at the minute's low",
                "If a resting order waits for $1,800 of trades",
            ],
            choices,
        ),
        **{name: by_book("tables", show) for name, show in BUFFER_CELLS.items()},
        "buffer_cost": by_book("cost", lambda row: _cents(row["gap"] or 0.0)),
        "edges": _matrix(
            "Execution assumption",
            edges,
            {k: LABELS[k] for k in results["edges"]["flat"]},
            lambda edge, n: _usd(results["edges"][edge][n]["net_60"])
            + " / "
            + _share(results["edges"][edge][n].get("stranded"), 1),
        ),
        "coins": _matrix(
            "Coin", coins, shown, lambda coin, n: _brief(results["coins"][coin][n])
        ),
        "fixtures": _matrix(
            "Synthetic tape",
            {regime: regime.replace("_", " ") for regime in results["fixtures"]},
            shown,
            lambda regime, n: _brief(results["fixtures"][regime][n]),
        ),
        "trails": _table(
            ["24h volume", "Test positions", "48h ATR available at the start"], trails
        ),
        "data": _table(
            ["", "Tuning, hourly candles", "Check, 1-minute candles"],
            [
                [label, *(show(data[stage]) for stage in stages)]
                for label, show in facts.items()
            ],
        ),
    }


def _cents(value):
    return ("+" if value >= 0 else "") + _usd(value, 2)


def _pick(family, name):
    return "none" if (family, name) == ("ratchet", "current") else SETTINGS[name]


def _picks(family, names):
    """Each fold's pick, or the one they all made."""
    shown = [_pick(family, name) for name in names]
    same = len(set(shown)) == 1
    return f"{shown[0]} in all {len(shown)}" if same else ", ".join(shown)


def _volume(value):
    return f"${value / 1e6:,.1f}M" if value >= 1e6 else f"${value / 1e3:,.0f}K"


def refresh_report(text, results):
    """Replace the tables between ``<!-- lab:name -->`` markers, keeping the prose."""
    for name, table in report_tables(results).items():
        start, end = f"<!-- lab:{name} -->", f"<!-- /lab:{name} -->"
        if start in text:
            before, rest = text.split(start, 1)
            text = f"{before}{start}\n{table}\n{end}{rest.split(end, 1)[1]}"
    return text


# --- run -------------------------------------------------------------------


def products_in(paths):
    names, first = set(), []
    for path in paths:
        with closing(open_archive(path)) as db:
            names |= {
                row[0]
                for row in db.execute("SELECT DISTINCT product_id FROM fetched_windows")
            }
            first.append(
                db.execute(
                    "SELECT MIN(window_start) FROM fetched_windows WHERE granularity=60"
                ).fetchone()[0]
            )
    return sorted(names), min(t for t in first if t is not None)


def run(paths, workers=1, products=None, seeds=range(20)):
    names, split = products_in(paths)
    jobs = [(paths, name, split) for name in (products or names)]
    if workers > 1:
        with ProcessPoolExecutor(workers) as pool:
            parts = list(pool.map(study_product, jobs, chunksize=4))
    else:
        parts = [study_product(job) for job in jobs]
    return _tidy(analyse(parts, split) | {"fixtures": fixture_study(seeds)})


def _tidy(value):
    """Plain JSON, five significant digits."""
    if isinstance(value, dict):
        return {str(k): _tidy(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_tidy(v) for v in value]
    if isinstance(value, float):
        return float(f"{value:.5g}") if math.isfinite(value) else None
    return value


def write_text(path, text):
    path.write_text(text, encoding="utf-8", newline="\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "--candles", nargs="+", help="candle archives; omit to re-render"
    )
    parser.add_argument("--results", required=True, help="JSON to write, or to render")
    parser.add_argument("--report", help="Markdown report whose tables to refresh")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args(argv)
    path = Path(args.results)
    if args.candles:
        results = run(args.candles, args.workers)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text(path, json.dumps(results, indent=1) + "\n")
    if args.report:
        report, results = Path(args.report), json.loads(path.read_text("utf-8"))
        write_text(report, refresh_report(report.read_text("utf-8"), results))


if __name__ == "__main__":
    main()
