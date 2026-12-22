"""Clean-zone scanner: buy setups at well-tested support on liquid Coinbase books.

Read-only. Every 30 minutes by default it scans Coinbase spot USD books (USDC
books only where a coin has no USD book), skips the coins the owner already
holds, and looks for two setups on 15-minute candles:

``support_spring``
    Price undercuts a support zone that held at least three times, then
    closes back inside it on volume at least 1.5x the recent median. The
    undercut must stay within 1.5 ATR; deeper is a breakdown, not a spring.

``clean_retest``
    The daily trend is up (close above a rising 20-day EMA, the same rule as
    :func:`chart_structure.trend_state`) and price is back at a support zone
    that held at least three times with no 15-minute close below it.

Filters, before any candle is read:

- status ``online`` and none of trading disabled, cancel-only, limit-only,
  post-only, view-only or auction mode;
- not a stablecoin or a held coin;
- 24-hour USD volume of at least ``MW_CLEAN_ZONE_MIN_VOLUME_USD`` ($2M; on a
  quiet day about 25 Coinbase USD books clear it, about 14 clear $5M);
- bid-ask spread of at most ``MW_CLEAN_ZONE_MAX_SPREAD_BPS`` (25 bps).

A coin with a negative catalyst in the last 24 hours (exploit, hack, delisting,
lawsuit, depeg, outage, halt, "crowd blow-off" badge; matched by category or
keyword in :mod:`context_enrichment`'s event log, verified or not) is dropped.

Each setup returns ``buy_zone``, ``stop`` (below the zone or the spring low,
padded by ATR), ``trim_1`` and ``trim_2`` (the next 15-minute swing highs,
or 2R and 3R when there are none), ``reward_risk`` to ``trim_1`` from the
middle of the buy zone, a grade and plain-English ``why`` lines.

Alerts default to ``web_only``: results only appear on
``/api/clean-zone-springs``. ``MW_CLEAN_ZONE_ALERTS=digest`` sends at most
``MW_CLEAN_ZONE_DIGEST_MAX_PER_DAY`` (2) A+ setups a day in one Telegram
message per scan, each coin at most once per 24 hours.

These are chart setups, not proven to predict anything. Nothing here places,
prepares or sizes an order.
"""

from __future__ import annotations

import html
import logging
import math
import os
import re
import statistics
import threading
import time
from contextlib import closing
from typing import Any, Callable, Iterable

STABLECOINS = {
    "USDC",
    "USDT",
    "DAI",
    "PYUSD",
    "EURC",
    "GUSD",
    "PAX",
    "USDP",
    "TUSD",
    "BUSD",
    "FDUSD",
    "USDS",
    "RLUSD",
    "USD1",
    "GYEN",
    "WBTC",
    "CBBTC",
    "CBETH",
    "WETH",
    "LSETH",
}
BAD_FLAGS = (
    "trading_disabled",
    "is_disabled",
    "cancel_only",
    "limit_only",
    "post_only",
    "view_only",
    "auction_mode",
)
NEGATIVE_CATEGORIES = {"EXPLOIT", "DEPEG"}
NEGATIVE_WORDS = re.compile(
    r"exploit|hack|breach|drain|delist|lawsuit|sued|charges|investigat|outage|"
    r"halt|suspend|rug|depeg|insolven|bankrupt|CROWD_BLOWOFF_RISK",
    re.I,
)

GRANULARITY = 900
CANDLE_COUNT = 300  # about three days of 15-minute bars
DAILY_COUNT = 60
PIVOT_SPAN = 3
MIN_TOUCHES = 3
SPRING_BARS = 8  # the undercut and reclaim happen inside the last two hours
SPRING_MAX_ATR = 1.5
SPRING_VOLUME_X = 1.5
RETEST_NEAR_ATR = 0.5
MIN_REWARD_RISK = 1.5


def _env_float(name, default, lo, hi):
    try:
        value = float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default
    return min(hi, max(lo, value)) if math.isfinite(value) else default


def min_volume_usd() -> float:
    return _env_float("MW_CLEAN_ZONE_MIN_VOLUME_USD", 2_000_000, 0, 1e12)


def max_spread_bps() -> float:
    return _env_float("MW_CLEAN_ZONE_MAX_SPREAD_BPS", 25, 1, 500)


def interval_seconds() -> int:
    return int(_env_float("MW_CLEAN_ZONE_INTERVAL_SECONDS", 1800, 900, 3600))


def max_candidates() -> int:
    return int(_env_float("MW_CLEAN_ZONE_MAX_CANDIDATES", 40, 1, 200))


def alert_mode() -> str:
    mode = str(os.getenv("MW_CLEAN_ZONE_ALERTS", "web_only")).strip().lower()
    return mode if mode in ("web_only", "digest") else "web_only"


def digest_max_per_day() -> int:
    return int(_env_float("MW_CLEAN_ZONE_DIGEST_MAX_PER_DAY", 2, 0, 10))


COIN_COOLDOWN_SECONDS = 86_400


# --- universe -----------------------------------------------------------------


def _num(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def universe(products: Iterable[dict[str, Any]], held: set[str]) -> list[dict]:
    """Online, unrestricted USD/USDC spot books, one per coin, liquid enough.

    ``products`` are rows from Coinbase's public ``market/products`` listing.
    Returns ``{symbol, product_id, price, volume_24h_usd}`` sorted by volume.
    """
    best: dict[str, dict[str, Any]] = {}
    floor = min_volume_usd()
    for row in products or []:
        if not isinstance(row, dict):
            continue
        pid = str(row.get("product_id") or row.get("id") or "")
        base, _, quote = pid.partition("-")
        if quote not in ("USD", "USDC") or not base:
            continue
        if str(row.get("product_type") or "SPOT").upper() != "SPOT":
            continue
        if str(row.get("status") or "").lower() != "online":
            continue
        if any(row.get(flag) for flag in BAD_FLAGS):
            continue
        if base in STABLECOINS or base in held:
            continue
        price = _num(row.get("price"))
        volume = _num(row.get("approximate_quote_24h_volume"))
        if volume is None:
            base_volume = _num(row.get("volume_24h"))
            volume = base_volume * price if base_volume and price else None
        if not price or price <= 0 or volume is None or volume < floor:
            continue
        item = dict(
            symbol=base,
            product_id=pid,
            price=price,
            volume_24h_usd=volume,
            base_increment=row.get("base_increment"),
            price_increment=row.get("quote_increment") or row.get("price_increment"),
        )
        prior = best.get(base)
        if prior is None or (quote == "USD" and prior["product_id"].endswith("USDC")):
            best[base] = item
    return sorted(best.values(), key=lambda r: -r["volume_24h_usd"])


def spread_bps(bid, ask) -> float | None:
    bid, ask = _num(bid), _num(ask)
    if not bid or not ask or ask < bid:
        return None
    return (ask - bid) / ((ask + bid) / 2) * 10_000


# --- candles and structure ------------------------------------------------------


def _rows(candles) -> list[tuple[float, float, float, float, float, float]]:
    """``[ts, low, high, open, close, volume]`` rows, oldest first, valid only."""
    out = {}
    for bar in candles or []:
        if not isinstance(bar, (list, tuple)) or len(bar) < 6:
            continue
        values = [_num(v) for v in bar[:6]]
        if any(v is None for v in values):
            continue
        ts, low, high, opening, close, volume = values
        if low <= 0 or not low <= min(opening, close) <= max(opening, close) <= high:
            continue
        out[ts] = (ts, low, high, opening, close, volume)
    return [out[t] for t in sorted(out)]


def atr(rows, period=14) -> float | None:
    if len(rows) < period + 1:
        return None
    ranges = []
    for prev, bar in zip(rows[-period - 1 : -1], rows[-period:]):
        ranges.append(
            max(bar[2] - bar[1], abs(bar[2] - prev[4]), abs(bar[1] - prev[4]))
        )
    return sum(ranges) / period


def pivots(rows, kind, span=PIVOT_SPAN) -> list[tuple[int, float]]:
    """Swing lows (``kind='low'``) or highs as (index, price)."""
    col = 1 if kind == "low" else 2
    out = []
    for i in range(span, len(rows) - span):
        window = [r[col] for r in rows[i - span : i + span + 1]]
        value = rows[i][col]
        if (kind == "low" and value == min(window)) or (
            kind == "high" and value == max(window)
        ):
            if not out or out[-1][0] < i - span:
                out.append((i, value))
    return out


def support_zones(rows, unit) -> list[dict[str, Any]]:
    """Clusters of at least three swing lows within ``unit`` of each other."""
    lows = sorted(pivots(rows, "low"), key=lambda p: p[1])
    zones, group = [], []
    for point in lows:
        if group and point[1] - group[0][1] > unit:
            zones.append(group)
            group = []
        group.append(point)
    if group:
        zones.append(group)
    out = []
    for group in zones:
        if len(group) < MIN_TOUCHES:
            continue
        out.append(
            dict(
                low=min(p[1] for p in group),
                high=max(p[1] for p in group),
                touches=len(group),
                first_index=min(p[0] for p in group),
                last_index=max(p[0] for p in group),
            )
        )
    return out


def daily_trend(daily) -> str:
    try:
        import chart_structure

        return chart_structure.trend_state(daily)
    except Exception:
        return "unknown"


def _targets(rows, entry, risk, start_index):
    # Swing highs at least 1R away: a wiggle just above entry is not a target.
    highs = sorted(
        {
            round(h, 12)
            for i, h in pivots(rows, "high")
            if h >= entry + risk and i >= start_index
        }
    )
    trim_1 = highs[0] if highs else entry + 2 * risk
    later = [h for h in highs if h > trim_1 * 1.002]
    trim_2 = later[0] if later else max(trim_1 + risk, entry + 3 * risk)
    basis = "swing highs" if highs else "2R and 3R (no swing high above)"
    return trim_1, trim_2, basis


def _fmt(price) -> str:
    if price >= 100:
        return f"{price:,.2f}"
    if price >= 1:
        return f"{price:.4f}"
    return f"{price:.6g}"


def detect(rows, daily=None) -> list[dict[str, Any]]:
    """Spring and clean-retest setups on 15-minute ``rows`` (oldest first)."""
    rows = _rows(rows)
    if len(rows) < 60:
        return []
    unit_atr = atr(rows)
    if not unit_atr:
        return []
    price = rows[-1][4]
    unit = max(0.35 * unit_atr, price * 0.004)
    trend = daily_trend(daily) if daily else "unknown"
    history = rows[:-SPRING_BARS]
    zones = support_zones(history, unit)
    out = []
    recent = rows[-SPRING_BARS:]
    volumes = [r[5] for r in rows[-SPRING_BARS - 20 : -SPRING_BARS]]
    median_volume = statistics.median(volumes) if volumes else 0
    for zone in sorted(zones, key=lambda z: -z["high"]):
        if zone["high"] < price * 0.85:
            continue
        low, high = zone["low"], zone["high"]
        swept = min(r[1] for r in recent)
        closes_below = [i for i, r in enumerate(rows) if r[4] < low]
        # (a) spring: undercut then reclaim on volume, inside the last 2 hours
        reclaim = None
        if low - SPRING_MAX_ATR * unit_atr <= swept < low - 0.1 * unit_atr:
            sweep_at = min(i for i, r in enumerate(recent) if r[1] == swept)
            after = recent[sweep_at:]
            reclaim = next((r for r in after if r[4] >= low), None)
        if reclaim and price >= low and median_volume > 0:
            # Volume on the sweep and the two bars after it: the spring's push.
            ratio = max(r[5] for r in after[:3]) / median_volume
            if ratio >= SPRING_VOLUME_X:
                stop = swept - max(0.5 * unit_atr, price * 0.0015)
                entry_low, entry_high = low, max(
                    low, min(high, price + 0.25 * unit_atr)
                )
                entry = (entry_low + entry_high) / 2
                risk = entry - stop
                if risk > 0:
                    trim_1, trim_2, basis = _targets(
                        rows, entry_high, risk, zone["first_index"]
                    )
                    out.append(
                        _setup(
                            "support_spring",
                            zone,
                            entry_low,
                            entry_high,
                            stop,
                            trim_1,
                            trim_2,
                            basis,
                            trend,
                            [
                                f"Support {_fmt(low)}–{_fmt(high)} held {zone['touches']} times on the 15-minute chart.",
                                f"Price dipped to {_fmt(swept)} ({(low - swept) / unit_atr:.1f} ATR under it) and closed back inside on {ratio:.1f}x normal volume.",
                                f"Stop {_fmt(stop)} sits under the spring low, padded by half an ATR.",
                            ],
                            dict(volume_x=round(ratio, 2), swept_low=swept),
                        )
                    )
                continue
        # (b) clean retest in a daily uptrend: no close under the zone since it formed
        if trend != "up":
            continue
        if any(i >= zone["first_index"] for i in closes_below):
            continue
        touched = min(r[1] for r in rows[-4:]) <= high + RETEST_NEAR_ATR * unit_atr
        if not touched or price < low or price > high + 1.5 * unit_atr:
            continue
        stop = low - max(1.0 * unit_atr, price * 0.002)
        entry = (low + high) / 2
        risk = entry - stop
        if risk <= 0:
            continue
        trim_1, trim_2, basis = _targets(rows, high, risk, zone["first_index"])
        out.append(
            _setup(
                "clean_retest",
                zone,
                low,
                high,
                stop,
                trim_1,
                trim_2,
                basis,
                trend,
                [
                    "Daily trend is up (close above a rising 20-day EMA).",
                    f"Support {_fmt(low)}–{_fmt(high)} held {zone['touches']} times with no 15-minute close below it.",
                    f"Price is back at the zone; stop {_fmt(stop)} is one ATR under it.",
                ],
                {},
            )
        )
    return out


def _setup(kind, zone, low, high, stop, trim_1, trim_2, basis, trend, why, extra):
    entry = (low + high) / 2
    reward_risk = (trim_1 - entry) / (entry - stop)
    grade = "B"
    if reward_risk >= 2.0:
        grade = "A"
    strong = zone["touches"] >= 4 and (
        kind == "clean_retest" or extra.get("volume_x", 0) >= 2.0 or trend == "up"
    )
    if reward_risk >= 2.5 and strong:
        grade = "A+"
    return dict(
        setup=kind,
        grade=grade,
        buy_zone=dict(low=low, high=high),
        stop=stop,
        trim_1=trim_1,
        trim_2=trim_2,
        reward_risk=round(reward_risk, 2),
        support=dict(low=zone["low"], high=zone["high"], touches=zone["touches"]),
        daily_trend=trend,
        why=why
        + [
            f"First trim {_fmt(trim_1)}, second {_fmt(trim_2)} ({basis}); {reward_risk:.1f}R to the first."
        ],
        **extra,
    )


SETUP_LABELS = {"support_spring": "Support Spring", "clean_retest": "Uptrend Retest"}


def cockpit_fields(setup: dict[str, Any]) -> dict[str, Any]:
    """Flat aliases the /app/portfolio cockpit reads (PR 73's CleanZoneRadar)."""
    return dict(
        setup_type=SETUP_LABELS.get(setup["setup"], setup["setup"]),
        type="retest" if setup["setup"] == "clean_retest" else "spring",
        invalidation_stop=setup["stop"],
        touches=setup["support"]["touches"],
        support_touches=setup["support"]["touches"],
    )


# --- catalysts -----------------------------------------------------------------


def negative_flags(store, symbol, now) -> list[str]:
    """Negative events naming ``symbol`` in the last 24 h, verified or not."""
    if store is None:
        return []
    import json

    try:
        with closing(store._connect()) as db:
            rows = db.execute(
                """SELECT category, headline, verification_status, affected_symbols_json
                FROM market_event_clusters WHERE first_seen_ms>=?""",
                (int((now - 86_400) * 1000),),
            ).fetchall()
    except Exception:
        return []
    out = []
    for category, headline, status, symbols in rows:
        try:
            if symbol not in json.loads(symbols or "[]"):
                continue
        except ValueError:
            continue
        if category in NEGATIVE_CATEGORIES or NEGATIVE_WORDS.search(str(headline)):
            out.append(f"{category}: {str(headline)[:120]} ({str(status).lower()})")
    return out


# --- scan --------------------------------------------------------------------


class Fetcher:
    """Network access the scanner needs; app.py supplies the real one."""

    def __init__(self, products, ticker, candles, pause=0.3):
        self.products = products  # () -> list of market/products rows
        self.ticker = ticker  # product_id -> {"bid", "ask"}
        self.candles = candles  # (product_id, granularity, count) -> rows
        self.pause = pause


def scan(
    fetcher: Fetcher,
    *,
    held: set[str],
    watchlist: set[str] | None = None,
    store=None,
    now: float | None = None,
) -> dict[str, Any]:
    now = time.time() if now is None else now
    watchlist = watchlist or set()
    started = time.time()
    rows = universe(fetcher.products() or [], {s.upper() for s in held})
    checked, skipped, setups = 0, {}, []

    def skip(reason):
        skipped[reason] = skipped.get(reason, 0) + 1

    for coin in rows[: max_candidates()]:
        pid = coin["product_id"]
        try:
            book = fetcher.ticker(pid) or {}
        except Exception:
            skip("ticker_unavailable")
            continue
        spread = spread_bps(book.get("bid"), book.get("ask"))
        if spread is None:
            skip("no_book")
            continue
        if spread > max_spread_bps():
            skip("wide_spread")
            continue
        try:
            bars = fetcher.candles(pid, GRANULARITY, CANDLE_COUNT)
            time.sleep(fetcher.pause)
            daily = fetcher.candles(pid, 86_400, DAILY_COUNT)
            time.sleep(fetcher.pause)
        except Exception:
            skip("candles_unavailable")
            continue
        checked += 1
        found = detect(bars, daily)
        if not found:
            continue
        flags = negative_flags(store, coin["symbol"], now)
        if flags:
            skip("negative_catalyst")
            continue
        for setup in found:
            if setup["reward_risk"] < MIN_REWARD_RISK:
                skip("low_reward_risk")
                continue
            setups.append(
                dict(
                    symbol=coin["symbol"],
                    product_id=pid,
                    price=coin["price"],
                    volume_24h_usd=round(coin["volume_24h_usd"]),
                    spread_bps=round(spread, 1),
                    on_watchlist=coin["symbol"] in watchlist,
                    detected_ts=int(now),
                    base_increment=coin.get("base_increment"),
                    price_increment=coin.get("price_increment"),
                    **setup,
                    **cockpit_fields(setup),
                )
            )
    order = {"A+": 0, "A": 1, "B": 2}
    setups.sort(key=lambda s: (order[s["grade"]], -s["reward_risk"]))
    return dict(
        status="ok",
        scanned_ts=int(now),
        took_seconds=round(time.time() - started, 1),
        universe=len(rows),
        checked=checked,
        skipped=skipped,
        setups=setups,
        filters=dict(
            min_volume_usd=min_volume_usd(),
            max_spread_bps=max_spread_bps(),
            max_candidates=max_candidates(),
            held_excluded=sorted(held),
        ),
        alerts=dict(mode=alert_mode(), digest_max_per_day=digest_max_per_day()),
    )


# --- alerts ------------------------------------------------------------------


def _ensure(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS clean_zone_alerts ("
        "symbol TEXT NOT NULL, setup TEXT NOT NULL, ts INTEGER NOT NULL)"
    )


def pick_for_digest(store, setups, now) -> list[dict[str, Any]]:
    """A+ setups allowed by the daily cap and the 24 h per-coin cooldown."""
    if alert_mode() != "digest" or store is None:
        return []
    with closing(store._connect()) as db, db:
        _ensure(db)
        sent_today = db.execute(
            "SELECT count(*) FROM clean_zone_alerts WHERE ts>=?", (int(now - 86_400),)
        ).fetchone()[0]
        recent = {
            r[0]
            for r in db.execute(
                "SELECT symbol FROM clean_zone_alerts WHERE ts>=?",
                (int(now - COIN_COOLDOWN_SECONDS),),
            )
        }
    room = max(0, digest_max_per_day() - sent_today)
    picked = []
    for setup in setups:
        if len(picked) >= room:
            break
        if setup["grade"] == "A+" and setup["symbol"] not in recent:
            picked.append(setup)
            recent.add(setup["symbol"])
    return picked


def format_digest(picked) -> str:
    lines = [f"<b>🟢 Clean-zone setups · {len(picked)}</b>", ""]
    for s in picked:
        name = "Support spring" if s["setup"] == "support_spring" else "Clean retest"
        lines += [
            f"<b>{html.escape(s['symbol'])}</b> · {name} · {s['grade']} · {s['reward_risk']:.1f}R",
            html.escape(
                f"Buy {_fmt(s['buy_zone']['low'])}–{_fmt(s['buy_zone']['high'])} · "
                f"stop {_fmt(s['stop'])} · trims {_fmt(s['trim_1'])} / {_fmt(s['trim_2'])}"
            ),
            "• " + html.escape(s["why"][1] if len(s["why"]) > 1 else s["why"][0]),
            "",
        ]
    lines.append(
        "<i>Chart setups, not proven to predict. Not held, not an order. "
        "Each coin at most once a day.</i>"
    )
    return "\n".join(lines)


def send_digest(store, sender, picked, now) -> str | None:
    if not picked:
        return None
    if not sender.configured():
        return "skipped:not_configured"
    text = format_digest(picked)
    if hasattr(sender, "dispatch"):
        ok, detail = sender.dispatch(text, "DIGEST")
    else:
        ok, detail = sender.send_html(text)
    if not ok:
        return f"failed:{detail}"
    with closing(store._connect()) as db, db:
        _ensure(db)
        db.executemany(
            "INSERT INTO clean_zone_alerts VALUES(?,?,?)",
            [(s["symbol"], s["setup"], int(now)) for s in picked],
        )
    return "sent"


# --- background runner ---------------------------------------------------------

_latest: dict[str, Any] = {"status": "pending", "setups": []}
_lock = threading.Lock()


def latest() -> dict[str, Any]:
    with _lock:
        return dict(_latest)


def run_once(fetcher, *, held, watchlist, store, sender, now=None) -> dict[str, Any]:
    now = time.time() if now is None else now
    try:
        result = scan(fetcher, held=held, watchlist=watchlist, store=store, now=now)
        picked = pick_for_digest(store, result["setups"], now)
        result["alerts"]["sent"] = send_digest(store, sender, picked, now)
        result["alerts"]["picked"] = [s["symbol"] for s in picked]
    except Exception as exc:
        logging.exception("Clean-zone scan failed")
        result = dict(
            status="error", error=type(exc).__name__, scanned_ts=int(now), setups=[]
        )
    with _lock:
        _latest.clear()
        _latest.update(result)
    return result


def loop(stop_event, make_inputs: Callable[[], dict[str, Any]]) -> None:
    """Scan every :func:`interval_seconds` until ``stop_event`` is set.

    ``make_inputs()`` returns the ``fetcher``, ``held``, ``watchlist``,
    ``store`` and ``sender`` for one run.
    """
    if stop_event.wait(180):  # let prices and the brief warm up first
        return
    while not stop_event.is_set():
        try:
            run_once(**make_inputs())
        except Exception:
            logging.exception("Clean-zone inputs unavailable")
        stop_event.wait(interval_seconds())
