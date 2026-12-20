"""Slow long-only spot rules on BTC, ETH and SOL: fetch, lookahead check, score.

Protocol: docs/research/SLOW_SPOT_TREND_PROTOCOL_20261217.md (committed first).
Standard library only. Reads public candles; never places or previews an order.

    python slow_spot_trend_20261217.py fetch --data DIR
    python slow_spot_trend_20261217.py score --data DIR --period historical
    python slow_spot_trend_20261217.py score --data DIR --period holdout
    python slow_spot_trend_20261217.py recheck --data DIR

``historical`` drops every candle at or after the holdout start on load.
``holdout`` refuses to run before the historical result exists, with a changed
script, or a second time.

``recheck`` (added after scoring, for three review findings) repeats the
lookahead check with exit signals included and recomputes the comparison figures
with corrected code. It confirms the saved trades are unchanged, writes
RECHECK_20261219.json beside them and never touches the saved results.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import statistics
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from multiprocessing import Pool
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "docs/research/results/slow_spot_trend_20261217"
PANEL = Path.home() / ".moonwalking/data/daily_panel_2022_2026"
PRODUCTS = ("BTC-USD", "ETH-USD", "SOL-USD")
HOUR, H4, DAY = 3600, 14400, 86400


def utc(*parts):
    return int(datetime(*parts, tzinfo=timezone.utc).timestamp())


HISTORY_START = utc(2017, 1, 1)
HOLDOUT_START = utc(2025, 12, 17)
DATA_END = utc(2026, 12, 17)
PERIODS = {
    "historical": (HISTORY_START, HOLDOUT_START),
    "holdout": (HOLDOUT_START, DATA_END),
}
COSTS = {"taker": (0.009, 0.001), "maker": (0.005, 0.001), "zero": (0.0, 0.0)}

EQUITY, R_USD, MAX_ORDER = 1000.0, 10.0, 250.0
MAX_OPEN, MAX_DAILY_LOSS_R = 4, 2.0
SMA_DAYS, BREAKOUT, BREAKDOWN, ATR_DAYS = 200, 55, 20, 20
MIN_STOP, ATR_MULTIPLE = 0.10, 2.0
RSI_PERIOD, RSI_LEVEL, TARGET, MAX_HOLD = 14, 30.0, 0.20, 30 * DAY
RULES = ("R1_trend", "R2_breakout", "R3_pullback")
VERDICT_LEVEL, MIN_TRADES = 1 - 0.05 / 3, 30


class Bar(NamedTuple):
    ts: int  # open time, unix seconds UTC
    open: float
    high: float
    low: float
    close: float


class Signals(NamedTuple):
    """Everything a rule knows, keyed by the close time it became known."""

    entries: dict  # close time -> stop distance as a fraction of the fill
    exits: frozenset  # close times at which a held position should be sold


# Data ------------------------------------------------------------------------


def fetch(data):
    data.mkdir(parents=True, exist_ok=True)
    manifest = {"source": "api.exchange.coinbase.com", "data_end": DATA_END}
    for product in PRODUCTS:
        for step, start in ((DAY, utc(2016, 1, 1)), (HOUR, utc(2016, 12, 1))):
            rows, at = {}, start
            while at < DATA_END:
                last = min(at + 299 * step, DATA_END - step)
                for row in _request(product, step, at, last):
                    if start <= row[0] and row[0] + step <= DATA_END:
                        rows[row[0]] = row
                at = last + step
                time.sleep(0.25)
            body = json.dumps([rows[k] for k in sorted(rows)]).encode()
            name = f"{product}-{step}.json"
            (data / name).write_bytes(body)
            first = min(rows)
            manifest[name] = {
                "rows": len(rows),
                "first": iso(first),
                "last": iso(max(rows)),
                "missing": (max(rows) - first) // step + 1 - len(rows),
                "sha256": hashlib.sha256(body).hexdigest(),
            }
            print(name, manifest[name], flush=True)
    (data / "MANIFEST.json").write_text(json.dumps(manifest, indent=1))


def _request(product, step, start, end):
    query = urllib.parse.urlencode(
        {"granularity": step, "start": iso(start), "end": iso(end)}
    )
    url = f"https://api.exchange.coinbase.com/products/{product}/candles?{query}"
    request = urllib.request.Request(url, headers={"User-Agent": "candle-research"})
    for attempt in range(6):
        try:
            with urllib.request.urlopen(request, timeout=20) as reply:
                return json.load(reply)
        except OSError:
            time.sleep(2 * (attempt + 1))
    raise SystemExit(f"candle request failed: {product} {step} {iso(start)}")


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_bars(rows):
    """Coinbase ``[ts, low, high, open, close, volume]`` rows, validated."""
    bars = []
    for ts, low, high, open_, close, *_ in rows:
        if not 0 < low <= min(open_, close) <= max(open_, close) <= high:
            raise ValueError(f"invalid candle at {iso(ts)}")
        if bars and ts <= bars[-1].ts:
            raise ValueError("candles must be unique and ascending")
        bars.append(Bar(ts, open_, high, low, close))
    return bars


def load(data, end):
    """Daily and 1h bars per product that had closed by ``end``."""
    manifest = json.loads((data / "MANIFEST.json").read_text())
    out = {}
    for product in PRODUCTS:
        series = []
        for step in (DAY, HOUR):
            name = f"{product}-{step}.json"
            body = (data / name).read_bytes()
            if hashlib.sha256(body).hexdigest() != manifest[name]["sha256"]:
                raise SystemExit(f"{name} does not match its manifest")
            rows = [r for r in json.loads(body) if r[0] + step <= end]
            series.append(to_bars(rows))
        out[product] = tuple(series)
    return out, manifest


def panel_check(candles):
    """Compare daily closes with the preserved panel; stop on a mismatch."""
    report = {}
    for product, (daily, _) in candles.items():
        saved = json.loads((PANEL / "raw" / f"{product}.json").read_text())
        panel = {r[0]: r[4] for w in saved["windows"] for r in w["response"]}
        # The panel's final bar was still forming when it was fetched.
        panel.pop(max(panel))
        pairs = [(b, panel[b.ts]) for b in daily if b.ts in panel]
        worst = max((abs(b.close / p - 1) for b, p in pairs), default=0.0)
        if not pairs or worst > 0.001:
            raise SystemExit(f"{product}: panel mismatch, worst {worst:.4%}")
        report[product] = {"days": len(pairs), "worst_close_difference": worst}
    return report


def to_4h(hourly):
    out = []
    for b in hourly:
        ts = b.ts - b.ts % H4
        if out and out[-1].ts == ts:
            p = out[-1]
            out[-1] = Bar(ts, p.open, max(p.high, b.high), min(p.low, b.low), b.close)
        else:
            out.append(Bar(ts, b.open, b.high, b.low, b.close))
    return out


# Rules -----------------------------------------------------------------------


def sma(values, n):
    out, total = [None] * len(values), 0.0
    for i, value in enumerate(values):
        total += value - (values[i - n] if i >= n else 0.0)
        if i >= n - 1:
            out[i] = total / n
    return out


def stop_fractions(daily):
    ranges = [daily[0].high - daily[0].low] if daily else []
    for prior, b in zip(daily, daily[1:]):
        ranges.append(max(b.high, prior.close) - min(b.low, prior.close))
    return [
        None if atr is None else max(MIN_STOP, ATR_MULTIPLE * atr / b.close)
        for atr, b in zip(sma(ranges, ATR_DAYS), daily)
    ]


def rsi(closes, n=RSI_PERIOD):
    out, gain, loss = [None] * len(closes), 0.0, 0.0
    for i in range(1, len(closes)):
        change = closes[i] - closes[i - 1]
        up, down = max(change, 0.0), max(-change, 0.0)
        if i <= n:
            gain, loss = gain + up / n, loss + down / n
        else:
            gain = (gain * (n - 1) + up) / n
            loss = (loss * (n - 1) + down) / n
        if i >= n:
            out[i] = 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)
    return out


def r1_trend(daily, hourly):
    average = sma([b.close for b in daily], SMA_DAYS)
    stops, entries, exits = stop_fractions(daily), {}, set()
    for i in range(SMA_DAYS, len(daily)):
        known = daily[i].ts + DAY
        if daily[i].close < average[i]:
            exits.add(known)
        elif daily[i].close > average[i] and daily[i - 1].close <= average[i - 1]:
            entries[known] = stops[i]
    return Signals(entries, frozenset(exits))


def r2_breakout(daily, hourly):
    stops, entries, exits = stop_fractions(daily), {}, set()
    for i in range(SMA_DAYS - 1, len(daily)):
        known = daily[i].ts + DAY
        if daily[i].close > max(b.high for b in daily[i - BREAKOUT : i]):
            entries[known] = stops[i]
        if daily[i].close < min(b.low for b in daily[i - BREAKDOWN : i]):
            exits.add(known)
    return Signals(entries, frozenset(exits))


def r3_pullback(daily, hourly):
    average = sma([b.close for b in daily], SMA_DAYS)
    bars = to_4h(hourly)
    strength = rsi([b.close for b in bars])
    entries, day = {}, -1
    for i in range(RSI_PERIOD + 1, len(bars)):
        known = bars[i].ts + H4
        while day + 1 < len(daily) and daily[day + 1].ts + DAY <= known:
            day += 1
        if day < 0 or average[day] is None or daily[day].close <= average[day]:
            continue
        if strength[i - 1] < RSI_LEVEL <= strength[i]:
            entries[known] = MIN_STOP
    return Signals(entries, frozenset())


RULE_FUNCTIONS = dict(zip(RULES, (r1_trend, r2_breakout, r3_pullback)))


def bars_for(rule, daily, hourly):
    return (to_4h(hourly), H4) if rule == "R3_pullback" else (daily, DAY)


# Lookahead check -------------------------------------------------------------


def corrupt_after(bars, step, cut, rng, surge):
    """Replace every bar that had not closed by ``cut`` with false prices.

    ``surge`` picks a false rally (rising bars at 2 to 5 times the price) or a
    false crash (falling bars at 0.2 to 0.5 times). Checking both matters: a
    rule that peeks at a future rise would survive a rally unchanged.
    """
    low, high = (2.0, 5.0) if surge else (0.2, 0.5)
    out = []
    for b in bars:
        if b.ts + step > cut:
            prices = sorted(b.close * rng.uniform(low, high) for _ in range(4))
            first, last = (1, 2) if surge else (2, 1)
            b = Bar(b.ts, prices[first], prices[3], prices[0], prices[last])
        out.append(b)
    return out


def known_by(signals, cut):
    return (
        {t: d for t, d in signals.entries.items() if t <= cut},
        {t for t in signals.exits if t <= cut},
    )


def lookahead_failures(function, daily, hourly, *, random_cuts=200, seed=1):
    """Signal times, plus random hours, whose known signals change when the
    future is corrupted. Returns ``(cuts checked, failing cuts)``."""
    rng = random.Random(seed)
    base = function(daily, hourly)
    span = range(daily[0].ts + DAY, daily[-1].ts + DAY, HOUR)
    cuts = set(base.entries) | set(base.exits)
    cuts |= {rng.choice(span) for _ in range(random_cuts)}
    failing = []
    for cut in sorted(cuts):
        for surge in (True, False):
            changed = function(
                corrupt_after(daily, DAY, cut, rng, surge),
                corrupt_after(hourly, HOUR, cut, rng, surge),
            )
            if known_by(changed, cut) != known_by(base, cut):
                failing.append(cut)
                break
    return len(cuts), failing


def _lookahead_job(job):
    rule, product, daily, hourly = job
    return rule, product, *lookahead_failures(RULE_FUNCTIONS[rule], daily, hourly)


# Account replay --------------------------------------------------------------


def simulate(rule, series, signals, period, cost, *, caps=True):
    """Replay one rule's account. ``series`` maps product to ``(bars, step)``."""
    start, end = period
    fee, slip = cost
    step = next(iter(series.values()))[1]
    index = {p: {b.ts: b for b in bars} for p, (bars, _) in series.items()}
    prior = {
        p: {b.ts: a.ts + step for a, b in zip(bars, bars[1:])}
        for p, (bars, _) in series.items()
    }
    times = sorted({t for ix in index.values() for t in ix if start <= t < end})
    held, last_close, trades, blocked = {}, {}, [], {}
    realized = 0.0
    by_day, equity, exposure = {}, [], {p: 0.0 for p in series}

    def close(product, price, when, why):
        nonlocal realized
        pos = held.pop(product)
        exit_price = price * (1 - slip)
        gross = pos["size"] * (exit_price - pos["fill"])
        net = gross - fee * pos["size"] * (exit_price + pos["fill"])
        realized += net
        by_day[when // DAY] = by_day.get(when // DAY, 0.0) + net
        trades.append(
            {
                "product": product,
                "entry": pos["ts"],
                "exit": when,
                "why": why,
                "stop": pos["distance"],
                "notional": pos["size"] * pos["fill"],
                "net_usd": net,
                "r": net / R_USD,
            }
        )

    for ts in times:
        bars = {p: index[p][ts] for p in series if ts in index[p]}
        signalled = {p: prior[p].get(ts) for p in bars}
        for p, b in bars.items():
            if p not in held:
                continue
            if signalled[p] in signals[p].exits:
                close(p, b.open, ts, "signal")
            elif held[p]["expires"] is not None and ts >= held[p]["expires"]:
                close(p, b.open, ts, "time")
            elif b.open <= held[p]["stop"]:
                close(p, b.open, ts, "stop_gap")
        for p, b in bars.items():
            distance = signals[p].entries.get(signalled[p])
            if distance is None or signalled[p] < start or p in held:
                continue
            if caps:
                worst = by_day.get(ts // DAY, 0.0) - R_USD * (len(held) + 1)
                reason = (
                    "max_open"
                    if len(held) >= MAX_OPEN
                    else (
                        "daily_2r" if worst < -MAX_DAILY_LOSS_R * R_USD - 1e-9 else None
                    )
                )
                if reason:
                    blocked[reason] = blocked.get(reason, 0) + 1
                    continue
            fill = b.open * (1 + slip)
            notional = min(R_USD / distance, MAX_ORDER)
            pullback = rule == "R3_pullback"
            held[p] = {
                "ts": ts,
                "fill": fill,
                "size": notional / fill,
                "distance": distance,
                "stop": fill * (1 - distance),
                "target": fill * (1 + TARGET) if pullback else None,
                "expires": ts + MAX_HOLD if pullback else None,
            }
        for p, b in bars.items():
            last_close[p] = b.close
            if p not in held:
                continue
            exposure[p] += held[p]["size"] * b.open
            if b.low <= held[p]["stop"]:
                # The last second of the bar: the loss belongs to that UTC day.
                close(p, held[p]["stop"], ts + step - 1, "stop")
            elif held[p]["target"] and b.high >= held[p]["target"]:
                close(p, held[p]["target"], ts + step - 1, "target")
        if ts == times[-1]:
            for p in list(held):
                close(p, last_close[p], ts + step - 1, "period_end")
        if (ts + step) % DAY == 0 or ts == times[-1]:
            marked = sum(
                pos["size"] * (last_close[p] - pos["fill"])
                - fee * pos["size"] * pos["fill"]
                for p, pos in held.items()
            )
            equity.append((ts // DAY * DAY, EQUITY + realized + marked))
    return {
        "trades": trades,
        "blocked": blocked,
        "equity": equity,
        "exposure_sum": exposure,
        "bars_per_day": DAY // step,
    }


# Statistics ------------------------------------------------------------------


def t_quantile(p, df):
    """Student t quantile for ``p`` > 0.5, by bisection on a Simpson integral."""
    scale = math.exp(math.lgamma((df + 1) / 2) - math.lgamma(df / 2))
    scale /= math.sqrt(df * math.pi)

    def cdf(x, n=2000):
        h = x / n
        total = sum(
            (1 if k in (0, n) else 4 if k % 2 else 2)
            * (1 + (k * h) ** 2 / df) ** (-(df + 1) / 2)
            for k in range(n + 1)
        )
        return 0.5 + scale * total * h / 3

    low, high = 0.0, 100.0
    for _ in range(50):
        mid = (low + high) / 2
        low, high = (mid, high) if cdf(mid) < p else (low, mid)
    return (low + high) / 2


def intervals(trades, level, *, draws=10000, seed=20261217):
    """Entry-month cluster bootstrap and Student t intervals for mean net R."""
    values = [t["r"] for t in trades]
    if len(values) < 2:
        return {"bootstrap": None, "t": None}
    mean = statistics.mean(values)
    half = t_quantile((1 + level) / 2, len(values) - 1)
    half *= statistics.stdev(values) / math.sqrt(len(values))
    months = {}
    for t in trades:
        total, n = months.get(iso(t["entry"])[:7], (0.0, 0))
        months[iso(t["entry"])[:7]] = (total + t["r"], n + 1)
    clusters = list(months.values())
    boot = None
    if len(clusters) >= 2:
        rng, means = random.Random(seed), []
        for _ in range(draws):
            pick = rng.choices(clusters, k=len(clusters))
            means.append(sum(c[0] for c in pick) / sum(c[1] for c in pick))
        means.sort()
        tail = (1 - level) / 2
        boot = [means[int(tail * draws)], means[math.ceil((1 - tail) * draws) - 1]]
    return {"bootstrap": boot, "t": [mean - half, mean + half]}


def drawdown(values):
    peak, worst = values[0], (0.0, 0.0)
    for value in values:
        peak = max(peak, value)
        worst = max(worst, ((peak - value) / peak, peak - value))
    return {"fraction": worst[0], "usd": worst[1]}


def describe(trades):
    if not trades:
        return {"trades": 0}
    r = [t["r"] for t in trades]
    top = sorted(r, reverse=True)[3:]
    return {
        "trades": len(r),
        "mean_r": statistics.mean(r),
        "total_r": sum(r),
        "win_rate": sum(x > 0 for x in r) / len(r),
        "mean_r_without_best_3": statistics.mean(top) if top else None,
        "ci95": intervals(trades, 0.95),
    }


# Comparisons -----------------------------------------------------------------


def quarter(ts):
    d = datetime.fromtimestamp(ts, timezone.utc)
    return f"{d.year}Q{(d.month - 1) // 3 + 1}"


def regimes(btc_daily):
    closes = {}
    for b in btc_daily:
        closes[quarter(b.ts)] = b.close
    names = sorted(closes)
    out = {}
    for before, name in zip(names, names[1:]):
        change = closes[name] / closes[before] - 1
        kind = "bull" if change > 0.15 else "bear" if change < -0.15 else "sideways"
        out[name] = (kind, change)
    return out


def eligible_days(daily, period):
    """Days in the period a rule could have held this coin, with daily returns.

    The first day's return runs from its own open, so no move from before the
    period is counted.
    """
    start, end = period
    days = [
        (i, b) for i, b in enumerate(daily) if i >= SMA_DAYS and start <= b.ts < end
    ]
    return [
        (b, b.close / (daily[i - 1].close if k else b.open) - 1)
        for k, (i, b) in enumerate(days)
    ]


def buy_and_hold(candles, products, period, cost):
    fee, slip = cost
    legs = []
    for p in products:
        days = [b for b, _ in eligible_days(candles[p][0], period)]
        units = EQUITY / len(products) / (days[0].open * (1 + slip) * (1 + fee))
        legs.append({b.ts: units * b.close for b in days})
    days = sorted(set.intersection(*(set(leg) for leg in legs)))
    curve = [(d, sum(leg[d] for leg in legs)) for d in days]
    final = curve[-1][1] * (1 - slip) * (1 - fee)
    # The last point is after the closing sale, so the curve reconciles with
    # the total return and the regime split includes the exit costs.
    curve[-1] = (curve[-1][0], final)
    values = [EQUITY] + [v for _, v in curve]
    return {
        "from": iso(days[0])[:10],
        "return": final / EQUITY - 1,
        "max_drawdown": drawdown(values)["fraction"],
        "curve": curve,
    }


def split_by_regime(result, hold_curve, matched_daily, labels):
    out = {}
    for kind in ("bull", "bear", "sideways"):
        pnl, matched, growth, days = 0.0, 0.0, 1.0, 0
        before = EQUITY
        for ts, value in result["equity"]:
            if labels[quarter(ts)][0] == kind:
                pnl += value - before
                matched += matched_daily.get(ts, 0.0)
                days += 1
            before = value
        before = EQUITY
        for ts, value in hold_curve:
            if labels[quarter(ts)][0] == kind:
                growth *= value / before
            before = value
        chosen = [t for t in result["trades"] if labels[quarter(t["entry"])][0] == kind]
        out[kind] = {
            "days": days,
            **describe(chosen),
            "account_usd": pnl,
            "matched_holding_usd_before_costs": matched,
            "buy_and_hold_return": growth - 1,
        }
    return out


def score_rule(rule, candles, signals, period, scenario, hold, labels, *, caps=True):
    cost = COSTS[scenario]
    series = {p: bars_for(rule, *candles[p]) for p in candles}
    result = simulate(rule, series, signals, period, cost, caps=caps)
    matched_usd, matched_daily, average = 0.0, {}, {}
    for p in candles:
        days = eligible_days(candles[p][0], period)
        dollars = result["exposure_sum"][p] / (len(days) * result["bars_per_day"])
        average[p] = dollars
        for b, change in days:
            matched_daily[b.ts] = matched_daily.get(b.ts, 0.0) + dollars * change
            matched_usd += dollars * change
        matched_usd -= dollars * 2 * sum(cost)
    trades = result["trades"]
    net = sum(t["net_usd"] for t in trades)
    reasons, years = {}, {}
    for t in trades:
        reasons[t["why"]] = reasons.get(t["why"], 0) + 1
        years.setdefault(iso(t["entry"])[:4], []).append(t["r"])
    return {
        **describe(trades),
        "ci_verdict_level": intervals(trades, VERDICT_LEVEL),
        "net_usd": net,
        "account_return": net / EQUITY,
        "max_drawdown": drawdown([EQUITY] + [v for _, v in result["equity"]]),
        "average_invested_usd": average,
        "matched_holding_usd": matched_usd,
        "beats_matched_holding": net > matched_usd,
        "median_stop": statistics.median(t["stop"] for t in trades) if trades else None,
        "median_days_held": (
            statistics.median((t["exit"] - t["entry"]) / DAY for t in trades)
            if trades
            else None
        ),
        "blocked": result["blocked"],
        "exits": reasons,
        "by_year": {y: {"trades": len(v), "total_r": sum(v)} for y, v in years.items()},
        "by_product": {
            p: describe([t for t in trades if t["product"] == p]) for p in candles
        },
        "by_regime": split_by_regime(result, hold["curve"], matched_daily, labels),
        "trade_list": trades,
    }


def historical_checks(row):
    ci = row.get("ci_verdict_level") or {}
    lows = [ci[k][0] if ci.get(k) else -math.inf for k in ("bootstrap", "t")]
    return {
        "1_at_least_30_trades": row["trades"] >= MIN_TRADES,
        "2_historical_interval_above_zero": min(lows) > 0,
        "3_historical_beats_matched_holding": row["beats_matched_holding"],
    }


def holdout_checks(row):
    return {
        "4_holdout_mean_above_zero": row.get("mean_r", 0.0) > 0,
        "5_holdout_beats_matched_holding": row["beats_matched_holding"],
    }


def score(data, name):
    script = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    output = RESULTS / f"{name.upper()}.json"
    if output.exists():
        raise SystemExit(f"{output.name} already exists; a period is scored once")
    earlier = None
    if name == "holdout":
        path = RESULTS / "HISTORICAL.json"
        if not path.exists():
            raise SystemExit("score the historical period first")
        earlier = json.loads(path.read_text())
        if earlier["script_sha256"] != script:
            raise SystemExit("the script changed after the historical result")
    period = PERIODS[name]
    candles, manifest = load(data, period[1])
    panel = panel_check(candles)
    jobs = [(rule, p, *candles[p]) for rule in RULES for p in PRODUCTS]
    with Pool() as pool:
        checked = pool.map(_lookahead_job, jobs, chunksize=1)
    lookahead = {f"{r} {p}": {"cuts": n, "failures": len(f)} for r, p, n, f in checked}
    if any(f for *_, f in checked):
        raise SystemExit(f"lookahead check failed, nothing scored: {lookahead}")
    start_coins = [
        p
        for p in PRODUCTS
        if eligible_days(candles[p][0], period)[0][0].ts <= period[0] + DAY
    ]
    labels = regimes(candles["BTC-USD"][0])
    inside = {quarter(b.ts) for b, _ in eligible_days(candles["BTC-USD"][0], period)}
    hold = buy_and_hold(candles, start_coins, period, COSTS["taker"])
    coins = {p: buy_and_hold(candles, [p], period, COSTS["taker"]) for p in PRODUCTS}
    for row in coins.values():
        row.pop("curve")
    rules = {}
    for rule in RULES:
        signals = {p: RULE_FUNCTIONS[rule](*candles[p]) for p in PRODUCTS}
        args = (rule, candles, signals, period)
        rules[rule] = {s: score_rule(*args, s, hold, labels) for s in COSTS}
        free = score_rule(*args, "taker", hold, labels, caps=False)
        free.pop("trade_list")
        rules[rule]["taker_without_cross_coin_caps"] = free
        main = rules[rule]["taker"]
        checks = historical_checks(main) if earlier is None else holdout_checks(main)
        if earlier:
            checks = {**earlier["rules"][rule]["checks"], **checks}
            rules[rule]["passes"] = all(checks.values())
        rules[rule]["checks"] = checks
    commit = ["git", "-C", str(ROOT), "rev-parse", "HEAD"]
    hold.pop("curve")
    payload = {
        "period": [iso(t) for t in period],
        "commit": subprocess.check_output(commit, text=True).strip(),
        "script_sha256": script,
        "data": manifest,
        "panel_check": panel,
        "lookahead_check": lookahead,
        "regime_quarters": {q: v for q, v in labels.items() if q in inside},
        "buy_and_hold_basket": {"products": start_coins, **hold},
        "buy_and_hold_by_coin": coins,
        "rules": rules,
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=1) + "\n")
    print(f"wrote {output}")


def _same_trades(saved, fresh):
    def key(trades):
        return [
            (t["product"], t["entry"], t["exit"], t["why"], round(t["r"], 9))
            for t in trades
        ]

    return key(saved) == key(fresh)


def recheck(data):
    """Rerun the lookahead check with exits and recompute comparisons only."""
    output = RESULTS / "RECHECK_20261219.json"
    if output.exists():
        raise SystemExit(f"{output.name} already exists")
    saved = {
        n: json.loads((RESULTS / f"{n.upper()}.json").read_text()) for n in PERIODS
    }
    report, checks = {}, {}
    for name, period in PERIODS.items():
        candles, _ = load(data, period[1])
        jobs = [(rule, p, *candles[p]) for rule in RULES for p in PRODUCTS]
        with Pool() as pool:
            checked = pool.map(_lookahead_job, jobs, chunksize=1)
        start_coins = saved[name]["buy_and_hold_basket"]["products"]
        labels = regimes(candles["BTC-USD"][0])
        hold = buy_and_hold(candles, start_coins, period, COSTS["taker"])
        rules = {}
        for rule in RULES:
            signals = {p: RULE_FUNCTIONS[rule](*candles[p]) for p in PRODUCTS}
            rows = {}
            for scenario in COSTS:
                old = saved[name]["rules"][rule][scenario]
                new = score_rule(rule, candles, signals, period, scenario, hold, labels)
                if not _same_trades(old["trade_list"], new["trade_list"]):
                    raise SystemExit(f"{name} {rule} {scenario}: trades changed")
                rows[scenario] = {
                    "trades_unchanged": True,
                    "matched_holding_usd": [
                        old["matched_holding_usd"],
                        new["matched_holding_usd"],
                    ],
                    "beats_matched_holding": [
                        old["beats_matched_holding"],
                        new["beats_matched_holding"],
                    ],
                    "by_regime": {
                        k: {
                            f: [old["by_regime"][k][f], new["by_regime"][k][f]]
                            for f in (
                                "matched_holding_usd_before_costs",
                                "buy_and_hold_return",
                            )
                        }
                        for k in new["by_regime"]
                    },
                }
                if scenario == "taker":
                    main = new
            found = (
                historical_checks(main)
                if name == "historical"
                else holdout_checks(main)
            )
            checks.setdefault(rule, {}).update(found)
            rules[rule] = rows
        report[name] = {
            "lookahead_check_with_exits": {
                f"{r} {p}": {"cuts": n, "failures": len(f)} for r, p, n, f in checked
            },
            "rules": rules,
        }
    verdicts = {
        rule: {
            "checks": found,
            "passes": all(found.values()),
            "saved_passes": saved["holdout"]["rules"][rule]["passes"],
        }
        for rule, found in checks.items()
    }
    payload = {
        "note": "Pairs are [saved, corrected]. Trades are confirmed unchanged.",
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "verdicts": verdicts,
        **report,
    }
    output.write_text(json.dumps(payload, indent=1) + "\n")
    print(json.dumps(verdicts, indent=1))
    failures = [
        k
        for n in PERIODS
        for k, v in report[n]["lookahead_check_with_exits"].items()
        if v["failures"]
    ]
    print("lookahead failures:", failures or "none")
    print(f"wrote {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("fetch", "score", "recheck"))
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--period", choices=tuple(PERIODS))
    args = parser.parse_args()
    if args.command == "fetch":
        fetch(args.data)
    elif args.command == "recheck":
        recheck(args.data)
    elif args.period:
        score(args.data, args.period)
    else:
        parser.error("score needs --period")


if __name__ == "__main__":
    main()
