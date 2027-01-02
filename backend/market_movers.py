"""Market-wide mover alerts: any coin tradable on Coinbase that is popping off.

The holdings watch (:mod:`holdings_watch`) only looks at coins the owner
holds. This scanner looks at every live ``-USD`` / ``-USDC`` spot pair. Every
2.5 minutes it reads Coinbase's public product list (one request) and sends a
Telegram alert for:

- a 24-hour breakout: Coinbase's own 24h change clears +30%, +50%, +80% or +120%
- a 1-hour burst: up 15% or more against this scanner's own price an hour ago

Pairs that cannot be traded, stablecoins, fiat pairs and coins under a 24h
dollar-volume floor never alert.

One message per tier
--------------------
Each coin remembers the highest 24h tier it was alerted at.

- A higher tier always alerts. The same or a lower tier does not.
- 12 hours after the coin's last alert the remembered tier steps down to where
  the coin is now, so a fall and a second run alerts again, but a coin that is
  simply still up does not.
- 24 hours after it, the tier is forgotten: by then a 24h gain is a new gain.
- A 1-hour burst alerts only when the coin had no alert in the last 12 hours.

The lines are fixed thresholds, not a forecast. Nothing here trades.
"""

from __future__ import annotations

import html
import json
import logging
import math
import os
import sqlite3
import threading
from collections import deque
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Iterable

import holdings_brief as hb
from holding_alert_context import focus_url
from macro_industry_scanner import STABLECOINS
from telegram_delivery import TelegramSender

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "market_movers.sqlite"

TIERS_24H = (30, 50, 80, 120)
BURST_1H_PCT = 15.0
COOLDOWN_SECONDS = 12 * 3600
TIER_MEMORY_SECONDS = 24 * 3600
HOUR = 3600
# How much older than an hour a price may be and still count as "an hour ago".
REFERENCE_SLACK_SECONDS = 900
MAX_NETWORK_ATTEMPTS = 3

QUOTES = ("USD", "USDC")
FIAT = frozenset({"USD", "EUR", "GBP", "JPY", "CAD", "AUD", "CHF", "SGD", "BRL", "TRY"})
BLOCKING_FLAGS = (
    "trading_disabled",
    "is_disabled",
    "cancel_only",
    "view_only",
    "auction_mode",
)


def min_volume_usd() -> float:
    return hb.env_float("MW_MOVER_MIN_VOLUME_USD", 1_000_000, 0, 1e12)


def interval_seconds() -> int:
    return hb.env_int("MW_MOVER_INTERVAL_SECONDS", 150, 60, 900)


# ------------------------------------------------------------------- products


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _coin(row: Any) -> dict[str, Any] | None:
    """One tradable coin from a Coinbase product row, or None."""
    if not isinstance(row, dict) or any(row.get(flag) for flag in BLOCKING_FLAGS):
        return None
    if str(row.get("status") or "online").lower() != "online":
        return None
    pair = str(row.get("product_id") or "").upper()
    symbol, _, quote = pair.rpartition("-")
    if not symbol or quote not in QUOTES or symbol in STABLECOINS or symbol in FIAT:
        return None
    price = _number(row.get("price"))
    if not price or price <= 0:
        return None
    volume = _number(row.get("approximate_quote_24h_volume"))
    if volume is None:
        volume = (_number(row.get("volume_24h")) or 0.0) * price
    return {
        "symbol": symbol,
        "pair": pair,
        "price": price,
        "pct_24h": _number(row.get("price_percentage_change_24h")),
        "volume_usd": volume,
        "limit_only": bool(row.get("limit_only")),
    }


def _reports_volume(row: Any) -> bool:
    """Whether Coinbase said what this pair traded. Zero is an answer."""
    return isinstance(row, dict) and any(
        _number(row.get(field)) is not None
        for field in ("approximate_quote_24h_volume", "volume_24h")
    )


def tradable_coins(products: Iterable[Any], floor: float) -> dict[str, dict[str, Any]]:
    """One entry per coin. A pair over the volume floor wins, then ``-USD``.

    Coins under the floor are kept (with ``liquid`` False) so their price
    history and tier memory stay current if volume arrives later.
    """
    best: dict[str, tuple[tuple[bool, bool], dict[str, Any]]] = {}
    for row in products:
        coin = _coin(row)
        if coin is None:
            continue
        coin["liquid"] = coin["volume_usd"] >= floor
        rank = (coin["liquid"], coin["pair"].endswith("-USD"))
        kept = best.get(coin["symbol"])
        if kept is None or rank > kept[0]:
            best[coin["symbol"]] = (rank, coin)
    return {symbol: coin for symbol, (_, coin) in best.items()}


class DollarVolumes:
    """Each coin's 24-hour dollar volume, from the last product list anyone read.

    The list is one request for every coin. Whoever reads it hands it over here,
    and whoever needs a coin's volume asks here, so nothing has to ask Coinbase
    about one coin at a time.
    """

    MAX_AGE_SECONDS = HOUR

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._read_at: float | None = None
        self._volumes: dict[str, float] = {}

    def remember(self, products: Iterable[Any], now: float) -> None:
        # A pair without a volume stays unknown here. The scan reads it as zero.
        reported = [row for row in products if _reports_volume(row)]
        coins = tradable_coins(reported, min_volume_usd())
        if not coins:  # an empty answer says nothing about any coin
            return
        with self._lock:
            self._read_at = now
            self._volumes = {
                symbol: coin["volume_usd"] for symbol, coin in coins.items()
            }

    def age(self, now: float) -> float | None:
        """Seconds since the list was read. None when it never was."""
        with self._lock:
            return None if self._read_at is None else now - self._read_at

    def by_symbol(self, now: float) -> dict[str, float]:
        """Volume by coin. Empty when the last list is too old to speak for today."""
        with self._lock:
            if self._read_at is None or now - self._read_at > self.MAX_AGE_SECONDS:
                return {}
            return dict(self._volumes)


volumes = DollarVolumes()


# ------------------------------------------------------------------ decisions


def tier_for(pct_24h: float | None) -> int:
    """Highest 24h tier cleared, 0 for none."""
    return max(
        (t for t in TIERS_24H if pct_24h is not None and pct_24h >= t), default=0
    )


def remembered_tier(tier: int, last_ts: float, level: int, now: float) -> int:
    """The coin's remembered tier after the 12 h step-down and 24 h expiry."""
    age = now - last_ts
    if age >= TIER_MEMORY_SECONDS:
        return 0
    return min(tier, level) if age >= COOLDOWN_SECONDS else tier


# -------------------------------------------------------------------- message


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:+.1f}%"


def _volume(value: float) -> str:
    for size, unit in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if value >= size:
            return f"${value / size:.1f}{unit}"
    return f"${value:.0f}"


def tag_for(symbol: str, held: set[str] | None, watched: set[str]) -> str:
    if held and symbol in held:
        return "In Portfolio"
    if symbol in watched:
        return "On Watchlist"
    # Never call a coin unheld when the holdings could not be read.
    return "Holdings not checked" if held is None else "Unheld Opportunity"


def format_message(coin: dict[str, Any], tag: str) -> str:
    """Two lines: which coin ran how far, then its price and what was traded."""
    symbol = coin["symbol"]
    minutes = coin.get("window_minutes")
    window = "1 hour" if minutes is None or minutes >= 55 else f"{minutes} min"
    head = f"{symbol} {_pct(coin['pct_24h'])} today"
    facts = (
        f"{_pct(coin['pct_1h'])} in {window} · ${hb.fmt_price(coin['price'])} now"
        f" · {_volume(coin['volume_usd'])} traded"
    )
    if coin["limit_only"]:
        facts += " · limit orders only"
    if tag in ("In Portfolio", "On Watchlist"):
        facts += f" · {tag.lower()}"
    return (
        f'🚀 <a href="{html.escape(focus_url(symbol))}"><b>{html.escape(head)}</b></a>\n'
        f"{html.escape(facts)}"
    )


# ---------------------------------------------------------------------- store


class MoverStore:
    """Recent prices, tier memory and sent alerts, in their own SQLite file."""

    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path or os.getenv("MW_MOVER_DB") or DEFAULT_DB_PATH)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS mover_prices (
                ts INTEGER PRIMARY KEY, prices_json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS mover_tiers (
                symbol TEXT PRIMARY KEY, tier INTEGER NOT NULL, last_ts INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS mover_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL,
                symbol TEXT NOT NULL, kind TEXT NOT NULL, tier INTEGER NOT NULL,
                pct_24h REAL, pct_1h REAL, price REAL NOT NULL,
                volume_usd REAL NOT NULL, tag TEXT NOT NULL, delivery TEXT NOT NULL);
            """
        )
        return conn

    def load(self, since_ts: float) -> tuple[list, dict[str, tuple[int, float]]]:
        with closing(self._connect()) as db:
            prices = [
                (ts, json.loads(raw))
                for ts, raw in db.execute(
                    "SELECT ts, prices_json FROM mover_prices WHERE ts >= ? ORDER BY ts",
                    (int(since_ts),),
                )
            ]
            tiers = {
                symbol: (tier, ts)
                for symbol, tier, ts in db.execute(
                    "SELECT symbol, tier, last_ts FROM mover_tiers"
                )
            }
        return prices, tiers

    def save_prices(self, ts: float, prices: dict[str, float], keep_from: float):
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO mover_prices VALUES (?, ?)",
                (int(ts), json.dumps(prices)),
            )
            db.execute("DELETE FROM mover_prices WHERE ts < ?", (int(keep_from),))

    def save_tiers(self, tiers: dict[str, tuple[int, float]]):
        with closing(self._connect()) as db, db:
            db.executemany(
                "INSERT OR REPLACE INTO mover_tiers VALUES (?, ?, ?)",
                [(s, tier, int(ts)) for s, (tier, ts) in tiers.items()],
            )

    def record_alert(self, now: float, coin: dict[str, Any], tag: str, delivery: str):
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT INTO mover_alerts (ts, symbol, kind, tier, pct_24h, pct_1h,"
                " price, volume_usd, tag, delivery) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    int(now),
                    coin["symbol"],
                    coin["kind"],
                    coin["tier"],
                    coin["pct_24h"],
                    coin["pct_1h"],
                    coin["price"],
                    coin["volume_usd"],
                    tag,
                    delivery,
                ),
            )

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        """Alerts that were sent, newest first, shaped like holdings alerts.

        Failed sends are left out: each retry records its own row.
        """
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT ts, symbol, kind, pct_24h, pct_1h, delivery FROM mover_alerts"
                " WHERE delivery NOT LIKE 'failed:%' ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "ts": ts,
                "symbol": symbol,
                "kind": "market_mover",
                "tier": None,
                "urgent": False,
                "text": (
                    f"{symbol} is up {pct_24h or 0:.1f}% in 24 hours"
                    if kind == "breakout"
                    else f"{symbol} rose {pct_1h or 0:.1f}% within an hour"
                ),
                "delivery": delivery,
            }
            for ts, symbol, kind, pct_24h, pct_1h, delivery in rows
        ]


# -------------------------------------------------------------------- scanner


class MoverScanner:
    """Memory decides; SQLite only carries it across restarts.

    A failed write therefore never repeats an alert that already went out.
    """

    def __init__(self, store: MoverStore | None = None):
        self.store = store or MoverStore()
        self._lock = threading.Lock()
        self._loaded = False
        self.prices: deque[tuple[float, dict[str, float]]] = deque()
        self.tiers: dict[str, tuple[int, float]] = {}
        self._network_failures: dict[tuple[str, str, int], int] = {}

    def _persist(self, action: Callable[[], Any]) -> None:
        try:
            action()
        except Exception as exc:
            logger.warning("Market movers storage failed: %s", type(exc).__name__)

    def _load(self, now: float) -> None:
        if self._loaded:
            return
        self._loaded = True

        def read():
            prices, tiers = self.store.load(now - HOUR - REFERENCE_SLACK_SECONDS)
            self.prices.extend(prices)
            self.tiers.update(tiers)

        self._persist(read)

    def _change_1h(
        self, symbol: str, price: float, now: float
    ) -> tuple[float | None, int | None]:
        """Percent change against an hour ago, and the minutes it covers.

        With less than an hour of history the oldest price inside the hour is
        used: a 15% rise in 20 minutes is still a rise within the hour.
        """
        reference = None
        for ts, prices in self.prices:
            then = prices.get(symbol)
            if not then or ts < now - HOUR - REFERENCE_SLACK_SECONDS or ts >= now:
                continue
            if ts <= now - HOUR or reference is None:
                reference = (ts, then)
        if reference is None:
            return None, None
        ts, then = reference
        # Rounded so an exact 15% rise is not lost to float error.
        return round((price / then - 1.0) * 100.0, 6), max(1, round((now - ts) / 60))

    def tick(
        self,
        *,
        fetch: Callable[[], Iterable[Any]],
        sender: Any,
        holdings: Callable[[], tuple[set[str] | None, set[str]]],
        now: float,
    ) -> dict[str, Any]:
        """One scan. ``holdings()`` returns (held or None if unknown, watched)."""
        with self._lock:
            self._load(now)
            try:
                coins = tradable_coins(fetch() or (), min_volume_usd())
            except Exception as exc:
                logger.warning("Market movers: Coinbase failed: %s", type(exc).__name__)
                coins = {}
            if not coins:
                return {"skipped": "coinbase_unavailable"}

            triggered = []
            stepped_down = {}
            for symbol, coin in coins.items():
                coin["pct_1h"], coin["window_minutes"] = self._change_1h(
                    symbol, coin["price"], now
                )
                level = tier_for(coin["pct_24h"])
                saved, last_ts = self.tiers.get(symbol, (0, 0.0))
                tier = remembered_tier(saved, last_ts, level, now)
                if tier != saved:
                    stepped_down[symbol] = (tier, last_ts)
                if not coin["liquid"]:
                    continue
                if level > tier:
                    triggered.append({**coin, "kind": "breakout", "tier": level})
                elif (
                    coin["pct_1h"] is not None
                    and coin["pct_1h"] >= BURST_1H_PCT
                    and now - last_ts >= COOLDOWN_SECONDS
                ):
                    triggered.append({**coin, "kind": "burst", "tier": tier})
            if stepped_down:
                self.tiers.update(stepped_down)
                self._persist(lambda: self.store.save_tiers(stepped_down))

            snapshot = {symbol: coin["price"] for symbol, coin in coins.items()}
            keep_from = now - HOUR - REFERENCE_SLACK_SECONDS
            self.prices.append((now, snapshot))
            while self.prices[0][0] < keep_from:
                self.prices.popleft()
            self._persist(lambda: self.store.save_prices(now, snapshot, keep_from))

            result: dict[str, Any] = {"coins": len(coins), "alerts": []}
            if triggered and not sender.configured():
                # Nothing is remembered, so these alert once Telegram is set up.
                result["skipped"] = "telegram_not_configured"
            elif triggered:
                result["alerts"] = self._send(triggered, sender, holdings, now)
            return result

    def _send(self, triggered, sender, holdings, now) -> list[dict[str, Any]]:
        try:
            held, watched = holdings()
        except Exception as exc:
            logger.warning("Market movers: holdings failed: %s", type(exc).__name__)
            held, watched = None, set()
        out = []
        biggest_first = sorted(
            triggered, key=lambda c: -max(c["pct_24h"] or 0, c["pct_1h"] or 0)
        )
        for coin in biggest_first:
            symbol = coin["symbol"]
            tag = tag_for(symbol, held, watched)
            ok, detail = sender.dispatch(
                format_message(coin, tag),
                sender.topic,
                markup={
                    "inline_keyboard": [
                        [{"text": f"Open {symbol}", "url": focus_url(symbol)}]
                    ]
                },
            )
            key = (symbol, coin["kind"], coin["tier"])
            give_up = False
            if not ok and detail.startswith("network:"):
                # A timeout may still have delivered: stop after a few tries.
                self._network_failures[key] = self._network_failures.get(key, 0) + 1
                give_up = self._network_failures[key] >= MAX_NETWORK_ATTEMPTS
            if ok or give_up:
                self._network_failures.pop(key, None)
                self.tiers[symbol] = (coin["tier"], now)
                self._persist(
                    lambda s=symbol: self.store.save_tiers({s: self.tiers[s]})
                )
            delivery = detail if ok else f"failed:{detail}"
            self._persist(
                lambda c=coin, t=tag, d=delivery: self.store.record_alert(now, c, t, d)
            )
            out.append(
                {
                    "symbol": symbol,
                    "kind": coin["kind"],
                    "tier": coin["tier"],
                    "tag": tag,
                    "delivery": delivery,
                }
            )
        return out


scanner = MoverScanner()
# One switch for the scan and its messages: MW_MARKET_MOVERS_ENABLED.
mover_sender = TelegramSender(enabled_env="MW_MARKET_MOVERS_ENABLED", topic="MOVERS")
