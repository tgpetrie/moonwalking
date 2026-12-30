"""
Shared pytest fixtures and backend import bootstrap.
"""

import os
import sys
import pytest
import json
from datetime import datetime, timedelta
from unittest.mock import Mock, AsyncMock, patch


BACKEND_DIR = os.path.dirname(os.path.dirname(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)


@pytest.fixture(autouse=True)
def _held_prices_start_empty(monkeypatch):
    """No test sees a price another one remembered, or that a loop another one
    left running just fetched from Coinbase."""
    import threading

    import holding_feed

    remember = holding_feed.remember

    def from_this_test(*args):
        if threading.current_thread() is threading.main_thread():
            remember(*args)

    monkeypatch.setenv("MW_HELD_PRICE_REFRESH_ENABLED", "0")
    monkeypatch.setattr(holding_feed, "remember", from_this_test)
    monkeypatch.setattr(holding_feed, "spot", {})
    monkeypatch.setattr(holding_feed, "no_market", {})


@pytest.fixture(autouse=True)
def real_startup(monkeypatch):
    """No request from a test starts the app's real loops. They never stop, so the
    first route test left one writing live Coinbase prices every 8 seconds into
    the prices and caches of every test after it. Returns the real startup, for
    the tests that are about it."""
    backend_app = sys.modules.get("app")  # slow to import: only if a test did
    if backend_app is None:
        return None
    startup = backend_app._mw_ensure_background_started
    monkeypatch.setattr(backend_app, "_mw_ensure_background_started", lambda: None)
    return startup


@pytest.fixture(autouse=True)
def _live_orders_off(monkeypatch):
    """No test inherits live-order settings from the developer's environment."""
    monkeypatch.delenv("ENABLE_LIVE_COINBASE_ORDERS", raising=False)
    monkeypatch.delenv("ACCOUNT_OWNER_EMAIL", raising=False)


@pytest.fixture(autouse=True)
def _market_movers_off(monkeypatch):
    """A route test that boots the background threads never scans Coinbase or
    messages the real chat."""
    monkeypatch.setenv("MW_MARKET_MOVERS_ENABLED", "0")


@pytest.fixture(autouse=True)
def _disk_watch_off(monkeypatch):
    """Nor does it warn the real chat about the developer's own disk."""
    monkeypatch.setenv("MW_DISK_WATCH_ENABLED", "0")


@pytest.fixture(autouse=True)
def _moving_stops_off(monkeypatch):
    """Nor does it look at the developer's own stops."""
    monkeypatch.setenv("MW_MOVING_STOPS_ENABLED", "0")


@pytest.fixture
def macro_scan_state(monkeypatch):
    import app as backend_app

    state = {
        "payload": None,
        "computed_at": 0.0,
        "day": None,
        "products": (),
        "running": False,
        "supplements": {},
        "supplement_day": None,
        "supplement_at": 0.0,
        "retry_after": 0.0,
    }
    monkeypatch.setattr(backend_app, "_MACRO_SCAN_STATE", state)
    monkeypatch.setattr(backend_app, "_MACRO_ATLAS", None)
    monkeypatch.setattr(
        backend_app,
        "_MACRO_ATLAS_PRIORITY",
        {
            "held": (),
            "watchlist": (),
            "paper": (),
            "saved_watchlist": (),
            "reload": (),
            "requested": (),
        },
    )
    monkeypatch.setattr(backend_app, "cache", {"data": None, "timestamp": 0, "ttl": 60})
    monkeypatch.setattr(backend_app, "PRODUCT_IDS", set())
    monkeypatch.setattr(backend_app, "_load_product_ids", lambda **kwargs: None)
    monkeypatch.setattr(backend_app, "MACRO_SCAN_EXTRA_INTERVAL_SECONDS", 0)
    monkeypatch.delenv("COINBASE_PORTFOLIO_OWNER_EMAIL", raising=False)
    return state


# ============================================================================
# Mock Data Fixtures
# ============================================================================


@pytest.fixture
def mock_fear_greed_response():
    """Mock Fear & Greed Index API response."""
    return {
        "name": "Fear and Greed Index",
        "data": [
            {
                "value": "65",
                "value_classification": "Greed",
                "timestamp": "1703232000",
                "time_until_update": "43200",
            }
        ],
        "metadata": {"error": None},
    }


@pytest.fixture
def mock_coingecko_btc_response():
    """Mock CoinGecko API response for BTC."""
    return {
        "id": "bitcoin",
        "symbol": "btc",
        "name": "Bitcoin",
        "market_data": {
            "current_price": {"usd": 43250.50},
            "price_change_percentage_24h": 3.2,
            "price_change_percentage_7d": 8.5,
            "total_volume": {"usd": 25000000000},
            "market_cap": {"usd": 845000000000},
        },
        "community_data": {
            "facebook_likes": None,
            "twitter_followers": 5234567,
            "reddit_average_posts_48h": 145.2,
            "reddit_average_comments_48h": 892.5,
            "reddit_subscribers": 4567890,
            "reddit_accounts_active_48h": 12345,
        },
        "developer_data": {
            "forks": 35678,
            "stars": 67890,
            "subscribers": 3456,
            "total_issues": 12345,
            "closed_issues": 11234,
            "pull_requests_merged": 23456,
            "pull_request_contributors": 789,
            "commit_count_4_weeks": 234,
        },
        "sentiment_votes_up_percentage": 72.5,
        "sentiment_votes_down_percentage": 27.5,
    }


@pytest.fixture
def mock_rss_feed_response():
    """Mock RSS feed response."""
    return {
        "feed": {"title": "CoinDesk", "link": "https://www.coindesk.com"},
        "entries": [
            {
                "title": "Bitcoin ETF Approval Sends Crypto Market Soaring",
                "link": "https://www.coindesk.com/article1",
                "published": "Wed, 22 Dec 2025 10:00:00 GMT",
                "summary": "The SEC approved the first Bitcoin spot ETF, causing bullish sentiment.",
            },
            {
                "title": "Ethereum Upgrade Faces Unexpected Delay",
                "link": "https://www.coindesk.com/article2",
                "published": "Wed, 22 Dec 2025 09:00:00 GMT",
                "summary": "Developers postpone the upgrade due to security concerns.",
            },
            {
                "title": "Major Exchange Launches New Trading Features",
                "link": "https://www.coindesk.com/article3",
                "published": "Wed, 22 Dec 2025 08:00:00 GMT",
                "summary": "Binance announces innovative trading tools for institutional investors.",
            },
        ],
    }


@pytest.fixture
def mock_reddit_response():
    """Mock Reddit API response."""
    return [
        Mock(
            title="Bitcoin just hit new all-time high! 🚀",
            selftext="This is amazing news for the crypto community",
            score=1250,
            num_comments=345,
            created_utc=datetime.now().timestamp() - 3600,
            url="https://reddit.com/r/cryptocurrency/post1",
        ),
        Mock(
            title="Concerns about upcoming regulation",
            selftext="The new crypto regulations might impact the market negatively",
            score=890,
            num_comments=234,
            created_utc=datetime.now().timestamp() - 7200,
            url="https://reddit.com/r/cryptocurrency/post2",
        ),
        Mock(
            title="ETH staking rewards increasing",
            selftext="Great time to stake your Ethereum holdings",
            score=567,
            num_comments=123,
            created_utc=datetime.now().timestamp() - 10800,
            url="https://reddit.com/r/cryptocurrency/post3",
        ),
    ]


@pytest.fixture
def mock_vader_scores():
    """Mock VADER sentiment scores."""
    return {
        "positive": {"neg": 0.0, "neu": 0.25, "pos": 0.75, "compound": 0.78},
        "negative": {"neg": 0.70, "neu": 0.25, "pos": 0.05, "compound": -0.65},
        "neutral": {"neg": 0.10, "neu": 0.80, "pos": 0.10, "compound": 0.0},
    }


# ============================================================================
# Configuration Fixtures
# ============================================================================


@pytest.fixture
def mock_sentiment_config():
    """Mock sentiment configuration."""
    return {
        "sentiment": {
            "cache_ttl_seconds": 300,
            "max_rss_items": 25,
            "max_reddit_posts": 40,
            "tier_weights": {
                "tier1": 0.85,
                "tier2": 0.70,
                "tier3": 0.50,
                "fringe": 0.30,
            },
            "divergence_threshold": 0.12,
        },
        "sources": {
            "fear_greed": {"enabled": True},
            "coingecko": {"enabled": True},
            "rss": {"enabled": True},
            "reddit_global": {"enabled": True},
            "reddit_symbol": {"enabled": True},
        },
        "rss_feeds": [
            {
                "name": "CoinDesk",
                "url": "https://www.coindesk.com/arc/outboundfeeds/rss/",
                "tier": 2,
                "weight": 0.80,
            }
        ],
        "reddit_subreddits": ["CryptoCurrency", "Bitcoin", "ethereum"],
        "lexicon": {
            "bullish": 2.0,
            "bearish": -2.0,
            "moon": 2.2,
            "dump": -2.2,
            "rug": -2.5,
            "scam": -2.5,
            "hack": -2.0,
            "fud": -1.5,
        },
    }


# ============================================================================
# Cache Fixtures
# ============================================================================


@pytest.fixture
def mock_cache():
    """Mock in-memory cache."""
    cache_data = {}

    def get(key):
        entry = cache_data.get(key)
        if entry and entry["expires_at"] > datetime.now():
            return entry["data"]
        return None

    def set(key, data, ttl=300):
        cache_data[key] = {
            "data": data,
            "expires_at": datetime.now() + timedelta(seconds=ttl),
        }

    def clear():
        cache_data.clear()

    mock = Mock()
    mock.get = get
    mock.set = set
    mock.clear = clear
    return mock


# ============================================================================
# Symbol Fixtures
# ============================================================================


@pytest.fixture
def common_symbols():
    """Common cryptocurrency symbols for testing."""
    return ["BTC", "ETH", "USDT", "BNB", "SOL", "XRP", "ADA", "DOGE"]


@pytest.fixture
def edge_case_symbols():
    """Edge case symbols for testing normalization."""
    return [
        "BTC/USD",  # With slash
        "BTC-USD",  # With hyphen
        "btc",  # Lowercase
        "  BTC  ",  # With whitespace
        "UNKNOWN_COIN_2025",  # Unknown symbol
    ]


# ============================================================================
# Async Fixtures
# ============================================================================


@pytest.fixture
async def mock_aiohttp_session():
    """Mock aiohttp ClientSession."""
    session = AsyncMock()

    async def mock_get(url, *args, **kwargs):
        response = AsyncMock()
        response.status = 200
        response.json = AsyncMock(return_value={})
        response.text = AsyncMock(return_value="")
        return response

    session.get = mock_get
    return session


# ============================================================================
# Error Simulation Fixtures
# ============================================================================


@pytest.fixture
def simulate_network_error():
    """Simulate network connectivity issues."""

    def _simulate(exception_type=Exception, message="Network error"):
        return exception_type(message)

    return _simulate


@pytest.fixture
def simulate_rate_limit():
    """Simulate API rate limiting."""

    def _simulate():
        error = Exception("429 Too Many Requests")
        error.status_code = 429
        return error

    return _simulate


@pytest.fixture
def simulate_invalid_json():
    """Simulate invalid JSON response."""
    return json.JSONDecodeError("Expecting value", "", 0)


# ============================================================================
# Measurement-gate helpers
# ============================================================================
#
# Publication is fail-closed: it needs the control tables to physically exist
# and a category to clear the evidence gate. Tests that exercise grading
# mechanics — "does a target before a stop count as follow-through?" — are not
# testing the gate and must opt out of it explicitly, so that opting out is
# always visible at the call site and never the default.


@pytest.fixture
def relaxed_evidence_gate(monkeypatch):
    """Shrink the evidence gate to one market period and no span requirement."""
    import signal_outcomes

    monkeypatch.setattr(signal_outcomes, "EVIDENCE_GATE_MARKET_PERIODS", 1)
    monkeypatch.setattr(signal_outcomes, "EVIDENCE_GATE_SPAN_DAYS", 0)
    return True


@pytest.fixture
def enable_controls():
    """Create the control table so `publication_enabled()` can return True.

    Simulates the structure Phase 1 will build. Production code never creates
    this table in Phase 0, which is what makes the gate unbypassable there.
    """

    def _enable(store):
        conn = store._connect()
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS signal_controls (signal_id TEXT)")
            conn.commit()
        finally:
            conn.close()
        return store

    return _enable


# ============================================================================
# Cycle read fixtures
# ============================================================================

CYCLE_FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "fixtures")
CYCLE_LAST_TS = 1794700800  # 2026-11-15 00:00 UTC, the last bar of every series


@pytest.fixture
def cycle_fixture():
    """Load a deterministic three-year candle fixture by name (oldest first)."""

    def load(name, full=False):
        path = os.path.join(CYCLE_FIXTURE_DIR, f"{name}.json")
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
        return payload if full else payload["candles"]

    return load


@pytest.fixture
def daily_series():
    """Build synthetic daily candles along straight lines in log price.

    ``legs`` are ``(days, end_price)``. A fixed sine texture gives the bars a
    range; nothing is random. Bars are oldest first and end at CYCLE_LAST_TS.
    """
    import math

    def build(start, legs, texture=0.008, wick=0.012):
        closes, price = [], start
        for days, end in legs:
            for step in range(1, days + 1):
                closes.append(price * (end / price) ** (step / days))
            price = end
        shaped = [
            close * (1 + texture * (math.sin(i * 0.9) + 0.6 * math.sin(i * 0.23 + 1)))
            for i, close in enumerate(closes)
        ]
        out = []
        for i, close in enumerate(shaped):
            open_ = shaped[i - 1] if i else close / 1.002
            out.append(
                [
                    CYCLE_LAST_TS - (len(shaped) - 1 - i) * 86400,
                    min(open_, close) * (1 - wick),
                    max(open_, close) * (1 + wick),
                    open_,
                    close,
                    1_000_000.0,
                ]
            )
        return out

    return build
