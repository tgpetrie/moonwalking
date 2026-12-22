"""News, macro and social-buzz alerts to the owner's Telegram chat.

Separate from the holdings alerts (:mod:`holdings_watch`): its own switch,
its own caps and its own table. It reads public feeds only, needs no API key
and never trades.

What it watches
---------------
Headlines, polled every couple of minutes:

- the Federal Reserve's monetary-policy press feed (FOMC statements, rate
  decisions, discount-rate actions): the one authoritative source here
- Watcher.Guru and Wu Blockchain public Telegram channels (fast breaking lines)
- CNBC top news, BBC World and NPR Politics (mainstream macro, war, Washington)
- CoinTelegraph, Decrypt and CoinDesk (crypto news)

Each headline is sorted into a category (Fed / rates, Washington / policy,
war / geopolitics, crypto regulation, crypto shock, macro data / markets) by
keyword rules, scored, and merged with the same story from other outlets. A
story alerts once, when its score clears the line; a story that later gets
much bigger (more outlets, urgent) gets one follow-up.

Buzz (what people are excited about):

- a topic (Trump, the Fed, tariffs, Iran, ETFs, Coinbase, ...) suddenly covered
  by many outlets at once, well above its normal rate
- a coin jumping to the top of CoinGecko's trending list with a big move
- the Fear & Greed index entering an extreme or swinging hard in a day

Not spammy
----------
Only fresh items count (90 minutes by default) and the first poll after a
restart only learns what is already out. Caps: a daily cap for ordinary
alerts, a separate hourly ceiling for urgent ones, a daily cap for buzz, and a
per-category cooldown. Optional quiet hours hold ordinary alerts overnight;
urgent ones still go out.

The keyword rules are a filter, not a forecast: nothing here is
outcome-tested, and an alert is a headline to check, not advice.
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import deque
from contextlib import contextmanager
from functools import lru_cache
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

import catalyst_sentiment as cs
from telegram_delivery import TelegramSender

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "news_watch.sqlite"
HTTP_TIMEOUT_S = 8
STORY_KEEP_SECONDS = 6 * 3600
TOPIC_HISTORY_SECONDS = 12 * 3600


# --------------------------------------------------------------------- settings


def _env(name: str) -> str:
    return str(os.getenv(name, "") or "").strip()


def env_float(name: str, default: float, minimum: float, maximum: float) -> float:
    try:
        value = float(_env(name))
    except ValueError:
        return default
    if value != value:  # NaN
        return default
    return max(minimum, min(value, maximum))


def env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(_env(name))
    except ValueError:
        return default
    return max(minimum, min(value, maximum))


def sensitivity() -> float:
    """Above 1 alerts more, below 1 alerts less."""
    return env_float("MW_NEWS_SENSITIVITY", 1.0, 0.25, 4.0)


def alert_line() -> float:
    return 3.0 / sensitivity()


def urgent_line() -> float:
    return 4.6 / sensitivity()


def max_age_seconds() -> int:
    return env_int("MW_NEWS_MAX_AGE_SECONDS", 5400, 600, 86_400)


def max_minor_per_day() -> int:
    return env_int("MW_NEWS_MAX_PER_DAY", 12, 0, 200)


def max_urgent_per_hour() -> int:
    return env_int("MW_NEWS_MAX_URGENT_PER_HOUR", 6, 1, 60)


def max_buzz_per_day() -> int:
    return env_int("MW_NEWS_MAX_BUZZ_PER_DAY", 4, 0, 50)


def category_cooldown_seconds() -> int:
    return env_int("MW_NEWS_CATEGORY_COOLDOWN_SECONDS", 1200, 0, 86_400)


def quiet_hours() -> tuple[int, int] | None:
    """``MW_NEWS_QUIET_HOURS=23-7`` (server local time) holds ordinary alerts."""
    match = re.fullmatch(r"(\d{1,2})-(\d{1,2})", _env("MW_NEWS_QUIET_HOURS"))
    if not match:
        return None
    start, end = int(match.group(1)), int(match.group(2))
    if start > 23 or end > 23 or start == end:
        return None
    return start, end


def in_quiet_hours(now: float, window: tuple[int, int] | None = None) -> bool:
    window = window if window is not None else quiet_hours()
    if not window:
        return False
    hour = datetime.fromtimestamp(now).hour
    start, end = window
    return start <= hour < end if start < end else hour >= start or hour < end


# ---------------------------------------------------------------------- sources


@dataclass(frozen=True)
class Source:
    key: str
    name: str
    kind: str  # "rss" or "telegram"
    url: str
    weight: float
    ttl: int
    authority: str | None = None


SOURCES: tuple[Source, ...] = (
    Source(
        "fed",
        "Federal Reserve",
        "rss",
        "https://www.federalreserve.gov/feeds/press_monetary.xml",
        weight=1.5,
        ttl=180,
        authority="fed",
    ),
    Source("watcherguru", "Watcher.Guru", "telegram", "WatcherGuru", 1.2, 90),
    Source(
        "wublockchain", "Wu Blockchain", "telegram", "wublockchainenglish", 0.85, 180
    ),
    Source(
        "cnbc",
        "CNBC",
        "rss",
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
        1.0,
        180,
    ),
    Source(
        "bbc_world",
        "BBC World",
        "rss",
        "https://feeds.bbci.co.uk/news/world/rss.xml",
        1.0,
        240,
    ),
    Source(
        "npr_politics",
        "NPR Politics",
        "rss",
        "https://feeds.npr.org/1014/rss.xml",
        0.9,
        300,
    ),
    Source(
        "cointelegraph",
        "CoinTelegraph",
        "rss",
        "https://cointelegraph.com/rss",
        0.85,
        240,
    ),
    Source("decrypt", "Decrypt", "rss", "https://decrypt.co/feed", 0.85, 300),
    Source(
        "coindesk",
        "CoinDesk",
        "rss",
        "https://www.coindesk.com/arc/outboundfeeds/rss/",
        0.85,
        300,
    ),
)
TRENDING_TTL = 600
FEAR_GREED_TTL = 1800


# ------------------------------------------------------------------- classifier

_CRYPTO_CONTEXT = re.compile(
    r"\b(crypto\w*|bitcoin|btc|ether(eum)?|eth|solana|xrp|stablecoins?|tokens?|"
    r"coinbase|binance|kraken|okx|bybit|defi|blockchain|wallets?|exchange|altcoins?|"
    r"memecoins?|nft|tether|usdc|usdt)\b|\$[A-Z]{2,6}\b",
    re.I,
)

# (pattern, points). The strongest match per category counts.
CATEGORY_RULES: dict[str, dict[str, Any]] = {
    "fed": {
        "label": "Fed / rates",
        "icon": "🏛️",
        "crypto_only": False,
        "why": "Rate moves shift the dollar and liquidity; crypto usually reacts within minutes.",
        "rules": (
            (
                r"fomc statement|federal reserve issues fomc|discount rate (action|cut|increase|approved)|emergency (rate|meeting|cut)",
                3.2,
            ),
            (
                r"\b(fed|federal reserve|fomc|powell)\b.{0,50}\b(cuts?|raises?|hikes?|holds?|keeps?|leaves?|lowers?)\b"
                r".{0,30}\b(rates?|interest|borrowing)",
                3.0,
            ),
            (
                r"\brate (cut|hike)s?\b.{0,30}\b(announced|delivered|approved|surprise)",
                3.0,
            ),
            (
                r"\b(fires?|ousts?|replaces?|removes?)\b.{0,30}\b(powell|fed chair)\b",
                3.0,
            ),
            (r"\bpowell\b|\bfomc\b|\bfed (chair|governor)s?\b|discount rate", 1.8),
            (r"\bthe fed\b|\bfederal reserve\b|\binterest rates?\b", 1.0),
        ),
    },
    "war": {
        "label": "War / geopolitics",
        "icon": "⚠️",
        "crypto_only": False,
        "why": "Shocks like this usually push money out of risk assets first, crypto included.",
        "rules": (
            (
                r"declares? war|\binva(des|ded|ding|sion)\b|nuclear (strike|attack|test|weapons? (used|launched))|"
                r"martial law|article 5|missiles? (hit|hits|strike|struck|launched at)|act of war",
                3.2,
            ),
            (
                r"ceasefire (collapses|ends|agreed|deal|signed)|peace (deal|agreement) (signed|reached)",
                2.6,
            ),
            (
                r"\b(air ?strikes?|strikes?|struck|attack(s|ed|ing)?|drone attacks?|shelling|troops|bomb(s|ing|ed)?)\b",
                2.0,
            ),
            (r"\b(war|military|missiles?|conflict)\b", 1.0),
        ),
    },
    "policy": {
        "label": "Washington / policy",
        "icon": "🇺🇸",
        "crypto_only": False,
        "why": "Big policy surprises move the dollar, stocks and crypto together.",
        "rules": (
            (
                r"signed into law|signs? (an )?executive order|(senate|house|congress) (passes|approves|votes to)|"
                r"passes (the )?(senate|house)|government shutdown|imposes? (new )?tariffs?|"
                r"tariffs? of \d+%|\d+% tariffs?|impeach",
                2.8,
            ),
            (
                r"\btrump\b.{0,40}\b(fires|threatens|orders|bans|declares|announces|signs|pauses|suspends)\b",
                2.6,
            ),
            (
                r"\b(tariffs?|sanctions?|executive order|supreme court (rules|strikes))\b",
                1.8,
            ),
            (r"\b(trump|white house|congress|senate)\b", 0.8),
        ),
    },
    "crypto_policy": {
        "label": "Crypto regulation",
        "icon": "⚖️",
        "crypto_only": True,
        "why": "Regulation news reprices the whole sector quickly.",
        "rules": (
            (
                r"\b(sec|cftc|doj|treasury)\b.{0,50}\b(approves?|approved|rejects?|sues|sued|charges?|charged|"
                r"drops?|dismiss\w*|bans?)\b|"
                r"\betfs?\b.{0,20}\b(approved|approval|approves|launch(es)?|rejected)\b|"
                r"\b(bill|act)\b.{0,40}\b(passes|passed|signed|becomes law|approved)\b|"
                r"strategic bitcoin reserve|bans? (crypto|bitcoin)",
                3.0,
            ),
            (
                r"\b(sec|cftc|stablecoin bill|market structure|clarity act|genius act|crypto tax)\b",
                1.8,
            ),
        ),
    },
    "crypto_shock": {
        "label": "Crypto shock",
        "icon": "🚨",
        "crypto_only": True,
        "why": "Hacks and failures can spill over to prices and to exchanges you use.",
        "rules": (
            (
                r"\b(hack(s|ed)?|exploit(s|ed)?|drained|stolen|security (incident|breach)|breach(ed)?|"
                r"halts? withdrawals|pauses? withdrawals|insolven\w*|bankrupt\w*|de-?peg\w*|"
                r"outage)\b",
                3.0,
            ),
            (r"\bdelist\w*\b", 2.0),
            (r"\bliquidat\w+\b.{0,30}\$[\d.,]+\s?(m|b|million|billion)", 2.2),
        ),
    },
    "macro": {
        "label": "Macro data / markets",
        "icon": "📊",
        "crypto_only": False,
        "why": "Macro surprises change rate expectations, which drive crypto liquidity.",
        "rules": (
            (
                r"\bcpi\b|inflation (rate|report|data|rises|falls|jumps|cools)|jobs report|nonfarm|payrolls|"
                r"recession|gdp (shrinks|contracts|falls)|circuit breaker|bank (run|collapse|failure)|"
                r"(stocks?|s&p|dow|nasdaq|markets?)\b.{0,30}\b(crash|plunge|tumble|freefall|meltdown)|"
                r"(treasury )?yields? (spike|surge|soar)",
                2.8,
            ),
            (
                r"\$[\d.]+ trillion (wiped|erased|lost)|oil (prices? )?(spike|surge|soar|plunge)|dollar (surges|plunges|tumbles)",
                2.0,
            ),
            (r"\$[\d.]+ trillion added|\byields?\b|\boil prices?\b", 1.2),
        ),
    },
}

_COMPILED = {
    category: tuple(
        (re.compile(pattern, re.I), points) for pattern, points in spec["rules"]
    )
    for category, spec in CATEGORY_RULES.items()
}

INTENSITY = (
    (
        re.compile(r"\b(emergency|surprise|unexpected(ly)?|shock(s|ed|ing)?)\b", re.I),
        0.8,
    ),
    (
        re.compile(
            r"\b(crash\w*|plunge\w*|collapse\w*|soar\w*|wiped|freefall)\b", re.I
        ),
        0.5,
    ),
    (re.compile(r"\b(historic|record|largest|biggest|first[- ]ever)\b", re.I), 0.4),
    (re.compile(r"\bbreaking\b", re.I), 0.3),
)
COINBASE_RE = re.compile(r"\bcoinbase\b", re.I)


@lru_cache(maxsize=32)
def _held_universe(held: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
    return cs.build_universe(held)


def classify(title: str, held_symbols: Iterable[str] = ()) -> dict[str, Any] | None:
    """Best category and raw points for a headline, or ``None``."""
    text = title or ""
    crypto = bool(_CRYPTO_CONTEXT.search(text))
    best: tuple[str, float] | None = None
    for category, rules in _COMPILED.items():
        if CATEGORY_RULES[category]["crypto_only"] and not crypto:
            continue
        points = max((pts for regex, pts in rules if regex.search(text)), default=0.0)
        if points and (best is None or points > best[1]):
            best = (category, points)
    if best is None:
        return None
    category, points = best
    boost = sum(pts for regex, pts in INTENSITY if regex.search(text))
    held_set = {str(s).upper() for s in held_symbols if s}
    held = [
        s
        for s in held_set
        if re.search(r"(?<![A-Za-z0-9])\$?" + re.escape(s) + r"(?![A-Za-z0-9])", text)
    ]
    if held_set:  # names too: "Solana exchange hacked" is about SOL
        named = cs.match_symbols(text, _held_universe(tuple(sorted(held_set))))
        held = sorted(set(held) | (named & held_set))
    if COINBASE_RE.search(text):
        boost += 0.8
    if held:
        boost += 1.0
    return {"category": category, "points": points + boost, "held": held[:3]}


# ---------------------------------------------------------------------- stories

_STOP = set(
    """a an the and or of to in on at for by with from as is are was were be been it its this that
    after over into amid says say said new just than more most up down out about against will
    would could may might has have had not no us u.s says warns report reports""".split()
)
_WORD_RE = re.compile(r"[a-z0-9$%]+")


def tokens(title: str) -> frozenset[str]:
    text = re.sub(r"@\w+", " ", (title or "").lower())
    text = re.sub(r"(just in|breaking|source: wg news terminal)", " ", text)
    return frozenset(w for w in _WORD_RE.findall(text) if len(w) > 2 and w not in _STOP)


def same_story(a: frozenset[str], b: frozenset[str]) -> bool:
    if not a or not b:
        return False
    if _conflict(a, b):
        return False
    shared = len(a & b)
    jaccard = shared / len(a | b)
    return (shared >= 4 and jaccard >= 0.3) or jaccard >= 0.45


# Opposite decisions, and different coins, are different stories even when the
# rest of the headline matches ("SEC approves ... ETF" vs "SEC rejects ... ETF").
_ACTIONS = (
    {"approves", "approved", "approve", "approval"},
    {"rejects", "rejected", "reject", "denies", "denied"},
    {"cuts", "cut", "lowers", "lowered"},
    {"hikes", "hike", "raises", "raised"},
    {"holds", "keeps", "leaves", "pauses"},
)
_COINS = frozenset(
    "bitcoin btc ether ethereum eth solana sol xrp cardano ada dogecoin doge litecoin ltc "
    "avalanche avax chainlink link polkadot dot tron trx toncoin ton sui aptos".split()
)
_COIN_GROUPS = (
    {"bitcoin", "btc"},
    {"ether", "ethereum", "eth"},
    {"solana", "sol"},
    {"cardano", "ada"},
    {"dogecoin", "doge"},
    {"litecoin", "ltc"},
    {"avalanche", "avax"},
    {"chainlink", "link"},
    {"polkadot", "dot"},
    {"tron", "trx"},
    {"toncoin", "ton"},
)


def _groups(words: frozenset[str], groups) -> set[int]:
    return {i for i, group in enumerate(groups) if words & group}


def _conflict(a: frozenset[str], b: frozenset[str]) -> bool:
    for groups in (_ACTIONS, _COIN_GROUPS):
        ga, gb = _groups(a, groups), _groups(b, groups)
        if ga and gb and not (ga & gb):
            return True
    ca, cb = a & _COINS, b & _COINS
    singles = {w for g in _COIN_GROUPS for w in g}
    if ca - singles and cb - singles and not (ca & cb):
        return True
    return False


@dataclass
class Story:
    key: str
    title: str
    url: str | None
    category: str
    points: float
    first_ts: float
    last_ts: float
    words: frozenset[str]
    outlets: dict[str, float]  # source key -> weight
    held: list[str]
    alerted_score: float | None = None
    alerted_urgent: bool = False
    followed_up: bool = False
    authority: str | None = None
    seen_at: dict[str, float] = field(default_factory=dict)  # source key -> newest ts
    failures: int = 0

    def fresh_outlets(self, now: float | None = None) -> dict[str, float]:
        """Outlets whose report is still inside the freshness window."""
        if now is None or not self.seen_at:
            return dict(self.outlets)
        limit = max_age_seconds()
        return {
            k: w
            for k, w in self.outlets.items()
            if now - self.seen_at.get(k, self.last_ts) <= limit
        }

    def score(self, now: float | None = None) -> float:
        weights = sorted(self.fresh_outlets(now).values(), reverse=True)
        if not weights:
            return 0.0
        extra = min(len(weights) - 1, 3) * 0.8
        return round(self.points * weights[0] + extra, 2)


TOPICS: dict[str, str] = {
    "Trump": r"\btrump\b",
    "the Fed": r"\b(fed|federal reserve|fomc|powell)\b",
    "tariffs": r"\btariffs?\b",
    "China": r"\b(china|chinese|beijing|xi)\b",
    "Russia / Ukraine": r"\b(russia\w*|ukrain\w*|putin|kremlin|kyiv)\b",
    "Iran": r"\b(iran\w*|tehran|houthis?)\b",
    "Israel / Gaza": r"\b(israel\w*|gaza|hamas|hezbollah)\b",
    "oil": r"\b(oil|opec|crude|hormuz)\b",
    "crypto ETFs": r"\betfs?\b",
    "stablecoins": r"\bstablecoins?\b",
    "Coinbase": r"\bcoinbase\b",
    "Binance": r"\bbinance\b",
    "a crypto hack": r"\b(hack\w*|exploit\w*|drained)\b",
    "recession fears": r"\b(recession|layoffs|unemployment)\b",
}


def _extra_topics() -> dict[str, str]:
    out = {}
    for name in _env("MW_NEWS_EXTRA_TOPICS").split(","):
        name = name.strip()
        if 2 <= len(name) <= 40:
            out[name] = r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])"
    return out


# ------------------------------------------------------------------------ store


class NewsAlertStore:
    """Sent and held alerts, in their own SQLite file."""

    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path or _env("MW_NEWS_WATCH_DB") or DEFAULT_DB_PATH)
        self._lock = threading.Lock()
        self._ready = False

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        if not self._ready:
            with self._lock:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS news_alerts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts INTEGER NOT NULL,
                        kind TEXT NOT NULL,
                        category TEXT NOT NULL,
                        urgent INTEGER NOT NULL,
                        score REAL NOT NULL,
                        title TEXT NOT NULL,
                        outlets TEXT NOT NULL,
                        url TEXT,
                        delivery TEXT NOT NULL,
                        delivered INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS idx_news_alerts_ts ON news_alerts (ts);
                    """
                )
                self._ready = True
        return conn

    @contextmanager
    def _conn(self):
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def record(
        self,
        *,
        now: float,
        kind: str,
        category: str,
        urgent: bool,
        score: float,
        title: str,
        outlets: list[str],
        url: str | None,
        delivery: str,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO news_alerts (ts, kind, category, urgent, score, title, outlets, url,"
                " delivery, delivered) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    int(now),
                    kind,
                    category,
                    int(bool(urgent)),
                    float(score),
                    title[:300],
                    json.dumps(outlets),
                    url,
                    delivery,
                    int(delivery == "sent"),
                ),
            )

    def sent_since(
        self, since_ts: float, *, urgent: bool | None = None, kind: str | None = None
    ) -> int:
        sql = "SELECT COUNT(*) FROM news_alerts WHERE delivered = 1 AND ts >= ?"
        try:  # MW_ALERT_CAP_RESET_TS restarts every Telegram cap, these included
            from holdings_brief import cap_since

            since_ts = cap_since(since_ts)
        except Exception:
            pass
        args: list[Any] = [int(since_ts)]
        if urgent is not None:
            sql += " AND urgent = ?"
            args.append(int(urgent))
        if kind is not None:
            sql += " AND kind = ?"
            args.append(kind)
        with self._conn() as conn:
            return int(conn.execute(sql, args).fetchone()[0])

    def last_sent_ts(self, category: str) -> float | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT MAX(ts) FROM news_alerts WHERE delivered = 1 AND category = ? AND urgent = 0",
                (category,),
            ).fetchone()
        return float(row[0]) if row and row[0] is not None else None

    def recent(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT ts, kind, category, urgent, score, title, outlets, url, delivery"
                " FROM news_alerts ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [
            {
                **dict(row),
                "urgent": bool(row["urgent"]),
                "outlets": json.loads(row["outlets"] or "[]"),
            }
            for row in rows
        ]

    def recent_sent(self, since_ts: float) -> list[dict[str, Any]]:
        """Delivered story alerts, for deduplication after a restart."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT title, kind, urgent FROM news_alerts WHERE ts >= ? AND delivered = 1"
                " AND kind IN ('news', 'follow_up')",
                (int(since_ts),),
            ).fetchall()
        return [
            {"title": row[0], "kind": row[1], "urgent": bool(row[2])} for row in rows
        ]


_STORE: NewsAlertStore | None = None
_STORE_LOCK = threading.Lock()


def get_store() -> NewsAlertStore:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = NewsAlertStore()
        return _STORE


# --------------------------------------------------------------------- messages


def _ago(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 90:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    return f"{seconds // 3600} h ago"


def _source_name(key: str) -> str:
    return next((s.name for s in SOURCES if s.key == key), key)


def format_story(
    story: Story, *, urgent: bool, now: float, follow_up: bool = False
) -> str:
    spec = CATEGORY_RULES[story.category]
    level = "URGENT" if urgent else "Heads up"
    head = f"{spec['icon']} <b>{level} · {html.escape(spec['label'])}</b>"
    if follow_up:
        head += " · update"
    names = [
        _source_name(k) for k in sorted(story.outlets, key=lambda k: -story.outlets[k])
    ]
    where = html.escape(names[0]) + " · " + _ago(now - story.first_ts)
    if len(names) > 1:
        where += " · also " + html.escape(", ".join(names[1:4]))
    lines = [head, "", f"<b>{html.escape(story.title[:280])}</b>", where]
    if story.held:
        lines.append("Mentions your holdings: " + html.escape(", ".join(story.held)))
    lines += ["", html.escape(spec["why"])]
    if story.url and story.url.startswith("https://"):
        lines.append(
            f'<a href="{html.escape(story.url, quote=True)}">Read the source</a>'
        )
    lines += ["", "<i>Headline alert, not advice. Check the source before acting.</i>"]
    return "\n".join(lines)


def format_buzz(title: str, lines: list[str]) -> str:
    body = "\n".join("• " + html.escape(line[:200]) for line in lines[:4])
    return (
        f"🔥 <b>Buzz · {html.escape(title)}</b>\n\n{body}\n\n"
        "<i>Attention is not direction. Check the chart before acting.</i>"
    )


# ---------------------------------------------------------------------- watcher


def _default_get(url: str) -> tuple[int | None, bytes]:
    import requests

    try:
        response = requests.get(
            url, headers={"User-Agent": cs.USER_AGENT}, timeout=HTTP_TIMEOUT_S
        )
        return response.status_code, response.content
    except Exception as exc:
        logger.debug("news fetch failed: %s", type(exc).__name__)
        return None, b""


class NewsWatcher:
    """Polls sources, scores stories and sends alerts. One instance per process."""

    def __init__(
        self,
        *,
        http_get: Callable[[str], tuple[int | None, bytes]] | None = None,
        clock: Callable[[], float] = time.time,
        sources: Iterable[Source] = SOURCES,
    ):
        self._get = http_get or _default_get
        self._clock = clock
        self.sources = tuple(sources)
        self._lock = threading.Lock()
        self.stories: list[Story] = []
        self.seen_ids: set[str] = set()
        self.health: dict[str, dict[str, Any]] = {}
        self.topic_hits: dict[str, deque[tuple[float, str, str]]] = {}
        self.topic_alerted: dict[str, float] = {}
        self.trending_prev: list[dict[str, Any]] | None = None
        self.trending_alerted: dict[str, float] = {}
        self.fear_greed_prev: dict[str, Any] | None = None
        self.started_ts: float | None = None
        self.primed: set[str] = set()
        self._next_fetch: dict[str, float] = {}

    # -- fetching ---------------------------------------------------------

    def _due(self, key: str, now: float) -> bool:
        return now >= self._next_fetch.get(key, 0.0)

    def _mark(
        self,
        key: str,
        now: float,
        ttl: int,
        ok: bool,
        detail: str,
        newest: float | None = None,
    ) -> None:
        h = self.health.setdefault(key, {"failures": 0})
        h["last_try_ts"] = int(now)
        h["detail"] = detail
        if ok:
            h["failures"] = 0
            h["last_ok_ts"] = int(now)
            if newest:
                h["newest_item_ts"] = int(newest)
            self._next_fetch[key] = now + ttl
        else:
            h["failures"] += 1
            self._next_fetch[key] = now + min(ttl * (2 ** min(h["failures"], 4)), 1800)

    def _fetch_source(self, source: Source, now: float) -> list[dict[str, Any]] | None:
        url = source.url if source.kind == "rss" else f"https://t.me/s/{source.url}"
        status, body = self._get(url)
        if status != 200 or not body:
            self._mark(source.key, now, source.ttl, False, f"http{status}")
            return None
        try:
            text = body.decode("utf-8-sig", errors="replace")
            items = (
                cs.parse_rss(text, source.key)
                if source.kind == "rss"
                else cs.parse_telegram_html(text, source.key)
            )
        except Exception as exc:
            self._mark(
                source.key, now, source.ttl, False, f"parse:{type(exc).__name__}"
            )
            return None
        newest = max((i["ts"] for i in items if i.get("ts")), default=None)
        self._mark(source.key, now, source.ttl, True, f"{len(items)} items", newest)
        return items

    def _fetch_json(self, key: str, url: str, now: float, ttl: int) -> Any:
        status, body = self._get(url)
        if status != 200 or not body:
            self._mark(key, now, ttl, False, f"http{status}")
            return None
        try:
            payload = json.loads(body.decode("utf-8-sig"))
        except Exception as exc:
            self._mark(key, now, ttl, False, f"parse:{type(exc).__name__}")
            return None
        self._mark(key, now, ttl, True, "ok")
        return payload

    # -- headlines --------------------------------------------------------

    def _ingest(
        self, source: Source, items: list[dict[str, Any]], now: float, held: list[str]
    ) -> None:
        first_time = source.key not in self.primed
        self.primed.add(source.key)
        for item in items:
            title = str(item.get("title") or "").strip()
            base_id = f"{source.key}:{item.get('id') or title}"
            # A revised headline at the same URL is classified again, but
            # counted once for topic bursts.
            item_id = f"{base_id}:{hash(title)}"
            if item_id in self.seen_ids:
                continue
            self.seen_ids.add(item_id)
            new_item = base_id not in self.seen_ids
            self.seen_ids.add(base_id)
            ts = float(item.get("ts") or now)
            fresh = now - ts <= max_age_seconds()
            if not title or not fresh:
                continue
            if new_item:
                self._count_topics(title, source.key, ts)
            verdict = classify(title, held)
            if not verdict:
                continue
            if (
                source.authority == "fed"
                and verdict["category"] == "fed"
                and verdict["points"] >= 3.0
            ):
                verdict["points"] = max(
                    verdict["points"], urgent_line() / source.weight + 0.01
                )
            story = self._merge(source, item, title, ts, verdict)
            if first_time and story.alerted_score is None:
                # Only learn what is already out: later copies of this story
                # from other outlets stay quiet too.
                story.alerted_score = story.score(now)
                story.alerted_urgent = True
                story.followed_up = True

    def _merge(
        self,
        source: Source,
        item: dict[str, Any],
        title: str,
        ts: float,
        verdict: dict[str, Any],
    ) -> "Story":
        words = tokens(title)
        for story in self.stories:
            if same_story(story.words, words):
                if story.first_ts < ts - max_age_seconds():
                    # the old report expired: lead with the fresh one
                    story.title, story.url, story.first_ts = title, item.get("url"), ts
                story.outlets[source.key] = max(
                    story.outlets.get(source.key, 0.0), source.weight
                )
                story.seen_at[source.key] = max(story.seen_at.get(source.key, 0.0), ts)
                story.last_ts = max(story.last_ts, ts)
                if verdict["points"] > story.points:
                    story.points = verdict["points"]
                    story.category = verdict["category"]
                story.held = sorted(set(story.held) | set(verdict["held"]))
                story.authority = story.authority or source.authority
                return story
        self.stories.append(
            Story(
                key=item.get("id") or title,
                title=title,
                url=item.get("url"),
                category=verdict["category"],
                points=verdict["points"],
                first_ts=ts,
                last_ts=ts,
                words=words,
                outlets={source.key: source.weight},
                held=list(verdict["held"]),
                authority=source.authority,
                seen_at={source.key: ts},
            )
        )
        return self.stories[-1]

    def _count_topics(self, title: str, source_key: str, ts: float) -> None:
        for name, pattern in {**TOPICS, **_extra_topics()}.items():
            if re.search(pattern, title, re.I):
                hits = self.topic_hits.setdefault(name, deque())
                hits.append((ts, source_key, title))

    # -- decisions --------------------------------------------------------

    def _allowed(
        self, store: NewsAlertStore, *, urgent: bool, category: str, now: float
    ) -> str | None:
        if urgent:
            if store.sent_since(now - 3600, urgent=True) >= max_urgent_per_hour():
                return "held:urgent_hourly_cap"
            return None
        if in_quiet_hours(now):
            return "held:quiet_hours"
        day = now - 86_400
        sent = store.sent_since(day, urgent=False, kind="news") + store.sent_since(
            day, urgent=False, kind="follow_up"
        )
        if sent >= max_minor_per_day():
            return "held:daily_cap"
        last = store.last_sent_ts(category)
        if last is not None and now - last < category_cooldown_seconds():
            return "held:category_cooldown"
        return None

    def _send(
        self,
        store: NewsAlertStore,
        sender: Any,
        *,
        now: float,
        kind: str,
        category: str,
        urgent: bool,
        score: float,
        title: str,
        outlets: list[str],
        url: str | None,
        text: str,
        dry_run: bool,
    ) -> str:
        if dry_run:
            delivery = "dry_run"
        elif sender is None or not sender.configured():
            delivery = "not_configured"
        else:
            ok, detail = sender.send_html(text)
            delivery = "sent" if ok else f"failed:{detail}"
        store.record(
            now=now,
            kind=kind,
            category=category,
            urgent=urgent,
            score=score,
            title=title,
            outlets=outlets,
            url=url,
            delivery=delivery,
        )
        return delivery

    def _decide_stories(
        self, store: NewsAlertStore, sender: Any, now: float, dry_run: bool
    ) -> list[dict[str, Any]]:
        out = []
        recent_sent = [
            (tokens(row["title"]), row) for row in store.recent_sent(now - 86_400)
        ]
        for story in sorted(self.stories, key=lambda s: -s.score(now)):
            score = story.score(now)
            urgent = score >= urgent_line()
            if story.alerted_score is None:
                if score < alert_line():
                    continue
                prior = [
                    row for words, row in recent_sent if same_story(story.words, words)
                ]
                if prior:  # sent before a restart: carry what was already delivered
                    story.alerted_score = score
                    story.alerted_urgent = any(row["urgent"] for row in prior)
                    story.followed_up = any(row["kind"] == "follow_up" for row in prior)
            if story.alerted_score is None:
                kind, follow_up = "news", False
            elif urgent and not story.alerted_urgent and not story.followed_up:
                kind, follow_up = "follow_up", True
            else:
                continue
            reason = self._allowed(
                store, urgent=urgent, category=story.category, now=now
            )
            outlets = [_source_name(k) for k in story.outlets]
            if reason:
                delivery = reason
                store.record(
                    now=now,
                    kind=kind,
                    category=story.category,
                    urgent=urgent,
                    score=score,
                    title=story.title,
                    outlets=outlets,
                    url=story.url,
                    delivery=reason,
                )
            else:
                delivery = self._send(
                    store,
                    sender,
                    now=now,
                    kind=kind,
                    category=story.category,
                    urgent=urgent,
                    score=score,
                    title=story.title,
                    outlets=outlets,
                    url=story.url,
                    text=format_story(
                        story, urgent=urgent, now=now, follow_up=follow_up
                    ),
                    dry_run=dry_run,
                )
            if delivery.startswith(("failed", "not_configured")):
                # Nothing reached the chat: try again next poll, a few times,
                # while the story is fresh.
                story.failures += 1
                if story.failures < 3:
                    out.append(
                        {
                            "title": story.title,
                            "score": score,
                            "urgent": urgent,
                            "delivery": delivery,
                        }
                    )
                    continue
            story.alerted_score = score
            story.alerted_urgent = story.alerted_urgent or urgent
            story.followed_up = story.followed_up or follow_up
            out.append(
                {
                    "title": story.title,
                    "score": score,
                    "urgent": urgent,
                    "delivery": delivery,
                }
            )
        return out

    def _buzz_allowed(self, store: NewsAlertStore, now: float) -> str | None:
        if in_quiet_hours(now):
            return "held:quiet_hours"
        if store.sent_since(now - 86_400, kind="buzz") >= max_buzz_per_day():
            return "held:buzz_daily_cap"
        return None

    def _emit_buzz(
        self, store, sender, now, dry_run, *, category, title, lines, score
    ) -> str:
        reason = self._buzz_allowed(store, now)
        if reason:
            store.record(
                now=now,
                kind="buzz",
                category=category,
                urgent=False,
                score=score,
                title=title,
                outlets=[],
                url=None,
                delivery=reason,
            )
            return reason
        return self._send(
            store,
            sender,
            now=now,
            kind="buzz",
            category=category,
            urgent=False,
            score=score,
            title=title,
            outlets=[],
            url=None,
            text=format_buzz(title, lines),
            dry_run=dry_run,
        )

    def _decide_topics(self, store, sender, now, dry_run) -> list[dict[str, Any]]:
        out = []
        observed = now - (self.started_ts or now)
        for name, hits in self.topic_hits.items():
            while hits and hits[0][0] < now - TOPIC_HISTORY_SECONDS:
                hits.popleft()
            last_hour = [h for h in hits if h[0] >= now - 3600]
            outlets = {h[1] for h in last_hour}
            if len(outlets) < env_int("MW_NEWS_BUZZ_MIN_OUTLETS", 4, 2, 9):
                continue
            if observed < 3 * 3600:
                continue  # learn the normal rate first
            earlier = [h for h in hits if h[0] < now - 3600]
            hours = max(1.0, min(observed, TOPIC_HISTORY_SECONDS) / 3600 - 1)
            baseline = len(earlier) / hours
            if len(last_hour) < max(4, 2.0 * baseline):
                continue
            if now - self.topic_alerted.get(name, 0) < 6 * 3600:
                continue
            self.topic_alerted[name] = now
            title = f"everyone is talking about {name}"
            lines = [
                f"{len(last_hour)} headlines from {len(outlets)} outlets in the last hour (normal: about {baseline:.0f} an hour)"
            ]
            seen: list[frozenset[str]] = []
            for _ts, _src, headline in sorted(last_hour, key=lambda h: -h[0]):
                words = tokens(headline)
                if any(same_story(words, w) for w in seen):
                    continue
                seen.append(words)
                lines.append(headline)
            delivery = self._emit_buzz(
                store,
                sender,
                now,
                dry_run,
                category="buzz_topic",
                title=title,
                lines=lines,
                score=len(last_hour),
            )
            out.append({"title": title, "delivery": delivery})
        return out

    def _decide_trending(
        self, store, sender, now, dry_run, rows
    ) -> list[dict[str, Any]]:
        out = []
        prev = self.trending_prev
        self.trending_prev = rows
        if prev is None:
            return out
        prev_top = {r["symbol"] for r in prev[:3]}
        min_move = env_float("MW_NEWS_TRENDING_MIN_MOVE_PCT", 20.0, 0.0, 500.0)
        for row in rows[:3]:
            symbol = row["symbol"]
            change = row.get("change_24h_pct")
            if symbol in prev_top or change is None or abs(change) < min_move:
                continue
            if now - self.trending_alerted.get(symbol, 0) < 86_400:
                continue
            self.trending_alerted[symbol] = now
            title = f"{symbol} jumps to #{row['rank']} on CoinGecko trending"
            lines = [
                f"{row.get('name') or symbol}: {change:+.1f}% in 24h",
                "Rank by market cap: "
                + (
                    str(row["market_cap_rank"])
                    if row.get("market_cap_rank")
                    else "unranked"
                ),
            ]
            delivery = self._emit_buzz(
                store,
                sender,
                now,
                dry_run,
                category="buzz_trending",
                title=title,
                lines=lines,
                score=abs(change),
            )
            out.append({"title": title, "delivery": delivery})
        return out

    def _decide_fear_greed(
        self, store, sender, now, dry_run, reading
    ) -> list[dict[str, Any]]:
        prev = self.fear_greed_prev
        if prev is None or (reading.get("ts") and prev.get("ts") == reading.get("ts")):
            self.fear_greed_prev = prev or reading
            return []
        self.fear_greed_prev = reading
        value, before = reading["value"], prev["value"]
        low = env_int("MW_NEWS_FEAR_EXTREME", 15, 1, 49)
        high = 100 - low
        title = None
        if value <= low < before:
            title = f"Fear & Greed drops into extreme fear ({value})"
        elif value >= high > before:
            title = f"Fear & Greed climbs into extreme greed ({value})"
        elif abs(value - before) >= 15:
            title = f"Fear & Greed swings {value - before:+d} to {value} ({reading.get('label')})"
        if not title:
            return []
        lines = [
            f"Was {before} ({prev.get('label')}), now {value} ({reading.get('label')})"
        ]
        delivery = self._emit_buzz(
            store,
            sender,
            now,
            dry_run,
            category="buzz_fear_greed",
            title=title,
            lines=lines,
            score=abs(value - before),
        )
        return [{"title": title, "delivery": delivery}]

    # -- one poll ---------------------------------------------------------

    def tick(
        self,
        *,
        store: NewsAlertStore,
        sender: Any,
        held_symbols: Iterable[str] = (),
        now: float | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        now = float(now if now is not None else self._clock())
        held = sorted({str(s).upper() for s in held_symbols if s and len(str(s)) >= 2})
        with self._lock:
            if self.started_ts is None:
                self.started_ts = now
            fetched = []
            for source in self.sources:
                if not self._due(source.key, now):
                    continue
                items = self._fetch_source(source, now)
                fetched.append(source.key)
                if items:
                    self._ingest(source, items, now, held)
            self.stories = [
                s for s in self.stories if now - s.last_ts <= STORY_KEEP_SECONDS
            ]
            if len(self.seen_ids) > 20_000:
                self.seen_ids = set(list(self.seen_ids)[-10_000:])
            result: dict[str, Any] = {"fetched": fetched}
            result["news"] = self._decide_stories(store, sender, now, dry_run)
            buzz: list[dict[str, Any]] = []
            buzz += self._decide_topics(store, sender, now, dry_run)
            if self._due("coingecko_trending", now):
                payload = self._fetch_json(
                    "coingecko_trending", cs.COINGECKO_TRENDING_URL, now, TRENDING_TTL
                )
                if payload is not None:
                    buzz += self._decide_trending(
                        store,
                        sender,
                        now,
                        dry_run,
                        cs.parse_coingecko_trending(payload),
                    )
            if self._due("fear_greed", now):
                payload = self._fetch_json(
                    "fear_greed", cs.FEAR_GREED_URL, now, FEAR_GREED_TTL
                )
                reading = cs.parse_fear_greed(payload) if payload is not None else None
                if reading:
                    buzz += self._decide_fear_greed(
                        store, sender, now, dry_run, reading
                    )
            result["buzz"] = buzz
            return result

    def status(self, now: float | None = None) -> dict[str, Any]:
        now = float(now if now is not None else self._clock())
        sources = []
        for key, name in [(s.key, s.name) for s in self.sources] + [
            ("coingecko_trending", "CoinGecko trending"),
            ("fear_greed", "Fear & Greed"),
        ]:
            h = self.health.get(key, {})
            newest = h.get("newest_item_ts")
            sources.append(
                {
                    "key": key,
                    "name": name,
                    "ok": bool(h.get("last_ok_ts")) and h.get("failures", 0) == 0,
                    "detail": h.get("detail"),
                    "last_ok_ts": h.get("last_ok_ts"),
                    "newest_item_age_hours": (
                        round((now - newest) / 3600, 1) if newest else None
                    ),
                }
            )
        return {
            "started_ts": int(self.started_ts) if self.started_ts else None,
            "stories_tracked": len(self.stories),
            "sources": sources,
            "settings": {
                "alert_line": round(alert_line(), 2),
                "urgent_line": round(urgent_line(), 2),
                "max_age_seconds": max_age_seconds(),
                "max_per_day": max_minor_per_day(),
                "max_urgent_per_hour": max_urgent_per_hour(),
                "max_buzz_per_day": max_buzz_per_day(),
                "category_cooldown_seconds": category_cooldown_seconds(),
                "quiet_hours": quiet_hours(),
            },
        }


TEST_TEXT = (
    "<b>✅ BHABIT news alerts</b>\n\n"
    "Test message. News and buzz alerts are connected.\n\n"
    "<b>You'll hear from me about:</b>\n"
    "• Fed rate decisions and Powell surprises\n"
    "• big moves out of Washington (tariffs, executive orders, bills passing)\n"
    "• war and geopolitical shocks\n"
    "• crypto regulation and hacks\n"
    "• topics everyone suddenly piles onto, trending coins, Fear & Greed extremes"
)


watcher = NewsWatcher()
news_sender = TelegramSender(
    enabled_env="MW_NEWS_TELEGRAM_ENABLED", test_text=TEST_TEXT, topic="MACRO"
)


def _main() -> None:
    """Score what is out right now without sending: ``python news_watch.py``."""
    import argparse
    import tempfile

    parser = argparse.ArgumentParser(description=_main.__doc__)
    parser.add_argument(
        "--hold", default="", help="comma list of held symbols, e.g. BTC,SOL"
    )
    parser.add_argument(
        "--all", action="store_true", help="also list headlines under the alert line"
    )
    args = parser.parse_args()
    held = [s.strip().upper() for s in args.hold.split(",") if s.strip()]
    probe = NewsWatcher()
    now = time.time()
    for source in probe.sources:
        items = probe._fetch_source(source, now) or []
        h = probe.health.get(source.key, {})
        newest = h.get("newest_item_ts")
        age = f"{(now - newest) / 3600:.1f} h" if newest else "?"
        print(f"{source.name:16} {h.get('detail'):>12}  newest {age}")
        probe.primed.add(source.key)
        probe._ingest(source, items, now, held)
    print()
    rows = sorted(probe.stories, key=lambda s: -s.score())
    for story in rows:
        score = story.score()
        if score < alert_line() and not args.all:
            continue
        flag = (
            "URGENT"
            if score >= urgent_line()
            else ("ALERT " if score >= alert_line() else "      ")
        )
        print(
            f"{flag} {score:4.1f} {story.category:13} {'+'.join(story.outlets):28} {story.title[:110]}"
        )
    with tempfile.TemporaryDirectory() as tmp:
        store = NewsAlertStore(Path(tmp) / "dry.sqlite")
        probe.trending_prev = []
        probe.fear_greed_prev = None
        result = probe.tick(
            store=store, sender=None, held_symbols=held, now=now + 1, dry_run=True
        )
        print("\nbuzz:", result.get("buzz"))


if __name__ == "__main__":
    _main()
