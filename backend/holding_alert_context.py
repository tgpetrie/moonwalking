"""Real context for a holdings alert, its Telegram buttons, and snoozes.

Replaces the old "Why this alert" FAQ (tier rules, where levels come from)
with up to three short lines that change from alert to alert:

1. **Structure**: how the coin's support zone behaved over the cached hourly
   candles (:func:`zone_touches`, the hourly cousin of
   :mod:`chart_structure`'s 2% daily touch bands): "tested 3 times in 50 h,
   held each time".
2. **Trend vs BTC**: the coin's move over 1 h and 24 h next to BTC's, with a
   plain read (weaker, in line, stronger).
3. **Catalyst**: the newest verified or corroborated report naming the coin in
   the last hour (:mod:`context_enrichment`), or a line saying there is none.
   Unverified claims never reach Telegram.

Candles come from the backend's level cache through :data:`candle_source`,
which ``app.py`` sets; the watch never fetches candles itself. A missing input
drops its line rather than guessing.

Buttons: **Open** goes to ``/app/portfolio?focus=SYMBOL``; **Snooze 1h / 4h**
mute that coin's alerts. A snooze never mutes a stop hit or a halted pair, and
only the owner's chat can press it (see :mod:`telegram_delivery`). Alerts are
messages only: nothing here places, prepares or suggests an order.
"""

from __future__ import annotations

import json
import math
import re
import time
from contextlib import closing
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import quote

import holdings_brief as hb

# Set by app.py: symbol -> cached 1h candles [[ts, low, high, open, close, vol]].
candle_source: Callable[[str], list | None] | None = None

SNOOZE_CHOICES = (3600, 4 * 3600)
NEVER_SNOOZED = ("stop_hit", "pair_halted")
CATALYST_WINDOW_SECONDS = 3600
_CALLBACK_RE = re.compile(r"snz:([A-Z0-9]{1,20}):([0-9]{1,6})")


def focus_url(symbol: str) -> str:
    return f"{hb.app_url()}?focus={quote(str(symbol).upper(), safe='')}"


# --- buttons and snoozes ------------------------------------------------------


def buttons(event: dict[str, Any]) -> dict[str, Any] | None:
    symbol = str(event.get("symbol") or "").upper()
    if not symbol or not _CALLBACK_RE.fullmatch(f"snz:{symbol}:1"):
        return None
    row = [{"text": f"Open {symbol}", "url": focus_url(symbol)}]
    if event.get("kind") not in NEVER_SNOOZED:
        row += [
            {"text": f"Snooze {s // 3600}h", "callback_data": f"snz:{symbol}:{s}"}
            for s in SNOOZE_CHOICES
        ]
    return {"inline_keyboard": [row]}


def _ensure(db) -> None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS holding_snoozes ("
        "symbol TEXT PRIMARY KEY, until_ts INTEGER NOT NULL, set_ts INTEGER NOT NULL)"
    )


def snooze(store, symbol: str, seconds: int, now: float) -> float:
    until = now + seconds
    with closing(store._connect()) as db, db:
        _ensure(db)
        db.execute(
            "INSERT INTO holding_snoozes VALUES(?,?,?) ON CONFLICT(symbol) DO UPDATE "
            "SET until_ts=excluded.until_ts, set_ts=excluded.set_ts",
            (symbol, int(until), int(now)),
        )
    return until


def snoozed_until(store, symbol: str, now: float) -> float | None:
    with closing(store._connect()) as db, db:
        _ensure(db)
        row = db.execute(
            "SELECT until_ts FROM holding_snoozes WHERE symbol=? AND until_ts>?",
            (symbol, int(now)),
        ).fetchone()
    return float(row[0]) if row else None


def active_snoozes(store, now: float) -> dict[str, int]:
    with closing(store._connect()) as db, db:
        _ensure(db)
        return {
            r[0]: r[1]
            for r in db.execute(
                "SELECT symbol, until_ts FROM holding_snoozes WHERE until_ts>?",
                (int(now),),
            )
        }


def handle_callback(store, data: str, now: float | None = None) -> str:
    """Apply a button press already checked to come from the owner's chat."""
    now = time.time() if now is None else now
    match = _CALLBACK_RE.fullmatch(str(data or ""))
    if not match or int(match.group(2)) not in SNOOZE_CHOICES:
        return "Unknown button."
    symbol, seconds = match.group(1), int(match.group(2))
    until = snooze(store, symbol, seconds, now)
    stamp = datetime.fromtimestamp(until, timezone.utc).strftime("%H:%M UTC")
    return f"{symbol} snoozed until {stamp}. Stop hits still come through."


# --- context lines ------------------------------------------------------------


def _candles(symbol):
    if candle_source is None:
        return None
    try:
        return candle_source(symbol)
    except Exception:
        return None


def change_since(candles, price, now, seconds) -> float | None:
    """Percent change from the close of the last bar that ended ``seconds`` ago."""
    if not candles or not price:
        return None
    best = None
    for bar in candles:
        try:
            ts, close = float(bar[0]), float(bar[4])
        except (TypeError, ValueError, IndexError):
            continue
        if ts + 3600 <= now - seconds and close > 0 and (not best or ts > best[0]):
            best = (ts, close)
    if not best or best[0] + 3600 < now - seconds - 3 * 3600:
        return None
    return (price / best[1] - 1.0) * 100.0


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def zone_touches(
    candles: list[list[Any]] | None, low: float | None, high: float | None
) -> dict[str, Any] | None:
    """How a support zone behaved over the supplied candles.

    The intraday cousin of the 2% daily bands in
    :func:`chart_structure.multi_year_context`:
    a *touch* is a run of consecutive bars whose low reached the zone
    (``low <= high``); it *held* when the run's last close stayed at or above
    ``low``. ``closes_below`` counts bars that closed under the zone. Rows are
    ``[ts, low, high, open, close, volume]`` in any order.
    """
    if not low or not high or low <= 0 or high < low:
        return None
    rows = []
    for bar in candles or []:
        if not isinstance(bar, (list, tuple)) or len(bar) < 5:
            continue
        values = [_num(v) for v in bar[:5]]
        if any(v is None for v in values):
            continue
        rows.append(values)
    if not rows:
        return None
    rows.sort(key=lambda r: r[0])
    touches = held = below = 0
    in_run = False
    last_close = None
    for ts, bar_low, _bar_high, _open, close in rows:
        reached = bar_low <= high
        if reached and not in_run:
            touches += 1
        if not reached and in_run and last_close is not None and last_close >= low:
            held += 1
        in_run, last_close = reached, close
        if close < low:
            below += 1
    if in_run and last_close is not None and last_close >= low:
        held += 1
    hours = (rows[-1][0] - rows[0][0]) / 3600.0 + 1 if len(rows) > 1 else 1.0
    return {
        "touches": touches,
        "held": held,
        "closes_below": below,
        "hours": round(hours),
        "method": "consecutive bars reaching the zone count as one touch; held when the run's last close stays at or above the zone low",
    }


def structure_line(event, candles) -> str | None:
    low, high = event.get("support_low"), event.get("support_high")
    read = zone_touches(candles, low, high)
    if not read or not read["touches"]:
        return None
    zone = f"Support {hb.fmt_price(low)}–{hb.fmt_price(high)}"
    times = "once" if read["touches"] == 1 else f"{read['touches']} times"
    held = read["held"]
    if held >= read["touches"]:
        verdict = "held each time" if read["touches"] > 1 else "held"
    else:
        verdict = f"held {held} of {read['touches']}"
    tail = ""
    price = event.get("price") or 0
    if price and low and price < low:
        tail = "; price is below it now"
    return f"{zone} tested {times} in {read['hours']} h, {verdict}{tail}."


def trend_line(event, candles, market, now) -> str | None:
    price = event.get("price")
    coin = {
        w: change_since(candles, price, now, s)
        for w, s in (("1h", 3600), ("24h", 86400))
    }
    if event.get("symbol") == "BTC":
        return None
    btc = (market or {}).get("BTC") or {}
    btc_price = btc.get("price")
    btc_candles = _candles("BTC")
    ref = {
        w: change_since(btc_candles, btc_price, now, s)
        for w, s in (("1h", 3600), ("24h", 86400))
    }
    if ref["1h"] is None and btc.get("1h") is not None:
        ref["1h"] = btc["1h"]
    parts = []
    for w in ("1h", "24h"):
        if coin[w] is None:
            continue
        part = f"{w} {coin[w]:+.1f}%"
        if ref[w] is not None:
            part += f" vs BTC {ref[w]:+.1f}%"
        parts.append(part)
    if not parts:
        return None
    gap = None
    for w in ("24h", "1h"):
        if coin[w] is not None and ref[w] is not None:
            gap = coin[w] - ref[w]
            break
    if gap is None:
        read = ""
    elif gap <= -2.0:
        read = ": weaker than BTC"
    elif gap >= 2.0:
        read = ": stronger than BTC"
    else:
        read = ": in line with BTC"
    return " · ".join(parts) + read + "."


def catalyst_line(store, symbol, now) -> str:
    since = int((now - CATALYST_WINDOW_SECONDS) * 1000)
    try:
        with closing(store._connect()) as db:
            rows = db.execute(
                """SELECT headline, verification_status, first_seen_ms,
                affected_symbols_json, stream_origin FROM market_event_clusters
                WHERE first_seen_ms>=? AND verification_status!='UNVERIFIED'
                ORDER BY first_seen_ms DESC LIMIT 50""",
                (since,),
            ).fetchall()
    except Exception:
        return "Catalyst check unavailable."
    for headline, status, seen_ms, symbols_json, origin in rows:
        try:
            symbols = json.loads(symbols_json or "[]")
        except ValueError:
            continue
        if symbol in symbols:
            minutes = max(0, int((now * 1000 - seen_ms) / 60000))
            kind = "social" if origin == "SOCIAL" else "report"
            return (
                f"Catalyst ({kind}, {str(status).lower()}, {minutes} min ago): "
                f"{str(headline)[:140]}"
            )
    return "No verified news or vetted social catalyst in the last hour."


def lines(store, event, market=None, now=None) -> list[str]:
    """Up to three context lines for this alert. Never raises."""
    now = time.time() if now is None else now
    out = []
    symbol = event.get("symbol")
    if not symbol or event.get("kind") == "pair_halted":
        return out
    candles = _candles(symbol)
    for build in (
        lambda: structure_line(event, candles),
        lambda: trend_line(event, candles, market, now),
        lambda: catalyst_line(store, symbol, now) if store is not None else None,
    ):
        try:
            line = build()
        except Exception:
            line = None
        if line:
            out.append(line)
    return out
