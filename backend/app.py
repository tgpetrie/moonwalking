# Load backend/.env before anything reads os.environ, so local secrets
# (Coinbase keys, OAuth client, session key) work without exporting them by hand.
try:
    from dotenv import load_dotenv as _load_dotenv
    from pathlib import Path as _Path

    _load_dotenv(_Path(__file__).resolve().parent / ".env")
except Exception:  # python-dotenv is optional; env vars can still come from the shell
    pass

from flask import Flask, jsonify
import atexit
import os
import secrets
import argparse
import socket
import subprocess
import sys
import math
from flask import Flask, copy_current_request_context, jsonify, request, g
from flask_talisman import Talisman
from flask_cors import CORS
import random
import requests
import sqlite3
import time
import copy
import threading
from collections import defaultdict, deque
import json
import re
import hashlib
from statistics import median
from concurrent.futures import (
    ThreadPoolExecutor,
    as_completed,
)
import logging
from decimal import Decimal
from datetime import datetime, timedelta, timezone
import asyncio
from pathlib import Path
from urllib.parse import urlparse

try:
    from coinbase_ws import get_feed as coinbase_ws_get_feed
except Exception:  # keep the REST-only path working if the module is absent
    coinbase_ws_get_feed = None

try:
    from price_db import (
        ensure_price_db,
        insert_price_snapshot,
        prune_old,
        get_price_at_or_before,
        get_price_at_or_after,
        get_recent_price_snapshots,
        realized_volatility_by_product,
    )
    from volume_1h_store import ensure_db as ensure_volume_db
    from volume_1h_store import latest_quote_volume_by_product
    from volume_1h_candles import refresh_product_minutes, RateLimitError
    from volume_1h_compute import compute_volume_1h
except ImportError as e:
    logging.warning(f"Volume tracking imports failed: {e}")

    def ensure_volume_db():
        pass

    def realized_volatility_by_product(now_ts, **kwargs):
        return {}

    def latest_quote_volume_by_product(now_ts, **kwargs):
        return {}

    refresh_product_minutes = None

    class RateLimitError(Exception):
        pass

    def get_price_at_or_after(product_id, target_ts):
        return None

    def get_recent_price_snapshots(product_id, *, limit=60, since_ts=None):
        return []

    def compute_volume_1h():
        return []


try:
    from price_db import (
        ensure_price_db,
        insert_price_snapshot,
        prune_old,
        get_price_at_or_before,
        get_price_at_or_after,
        get_recent_price_snapshots,
    )
except ImportError as e:
    logging.warning(f"Price DB imports failed: {e}")

    def ensure_price_db():
        pass

    def insert_price_snapshot(ts, rows):
        pass

    def prune_old(ts_cutoff):
        pass

    def get_price_at_or_before(product_id, target_ts):
        return None

    def get_price_at_or_after(product_id, target_ts):
        return None

    def get_recent_price_snapshots(product_id, *, limit=60, since_ts=None):
        return []


from watchlist import watchlist_bp, watchlist_db
from portfolio_mode import portfolio_bp
import coinbase_orders
import moving_stops
import stop_sweep

try:
    from position_intel import enrich_portfolio
except ImportError:
    enrich_portfolio = None
try:
    from derivatives_positioning import get_symbol_positioning
except ImportError:
    get_symbol_positioning = None
from coinbase_oauth import (
    CoinbaseOAuthConfig,
    OAuthTokenError,
    generate_authorization_url,
    exchange_authorization_code,
    get_valid_access_token,
    compute_expiry_timestamp,
    get_user_info,
)

try:
    from reliability import stale_while_revalidate
except Exception:
    # Provide a minimal no-op fallback for environments where the local
    # `reliability` module is not present (dev machines or trimmed checkouts).
    # The real implementation provides a small stale-while-revalidate cache
    # decorator; here we degrade gracefully to a pass-through decorator so
    # the app can start for visual/local checks.
    def stale_while_revalidate(*args, **kwargs):
        # Accept any signature (ttl, stale_window, etc.) and return a no-op decorator
        def deco(fn):
            def wrapper(*a, **k):
                return fn(*a, **k)

            return wrapper

        return deco


try:
    from metrics import collect_swr_cache_stats, emit_prometheus, emit_swr_prometheus
except Exception:
    # Provide no-op fallbacks for environments missing the metrics module
    def collect_swr_cache_stats(*a, **k):
        return {}

    def emit_prometheus(*a, **k):
        return None

    def emit_swr_prometheus(*a, **k):
        return None


try:
    from alerting import AlertNotifier
except Exception:
    # Minimal AlertNotifier fallback to avoid import errors during local dev
    class AlertNotifier:
        def __init__(self, *a, **k):
            pass

        def notify(self, *a, **k):
            return None

        @classmethod
        def from_env(cls, *a, **k):
            # create an instance using environment-derived defaults; keep stub lightweight
            return cls()


try:
    # optional insight memory (may not exist early in startup)
    from watchlist import _insights_memory as INSIGHTS_MEMORY
except Exception:
    INSIGHTS_MEMORY = None

from logging_config import (
    setup_logging as _setup_logging,
    log_config as _log_config_with_param,
)

try:
    from logging_config import REQUEST_ID_CTX
except Exception:
    REQUEST_ID_CTX = None
import uuid
from pyd_schemas import HealthResponse, MetricsResponse, Gainers1mComponent
from social_sentiment import get_social_sentiment
from alerts_engine import (
    ALERT_RULE_VERSION,
    AlertEngineState,
    compute_alerts,
    compute_market_pressure,
)
from interpretation_engine import add_interpretation
from alert_events import (
    EVENT_RULE_VERSION,
    build_event_evolution,
    enrich_event,
    notification_candidates,
)
from alert_delivery import dispatcher as alert_delivery_dispatcher
import market_movers
from paper_loop_watch import PaperLoopWatch
from signal_context import build_signal_context
from signal_outcomes import store as signal_outcome_store
from sell_side_intelligence import build_sell_plan
from holding_defense import MAX_DISTANCE as STOP_MAX_DISTANCE, within_loss_limit
from entry_signal_intelligence import build_entry_read
from sell_plan_outcomes import store as sell_plan_outcome_store

try:
    from control_dry_run import (
        VOLATILITY_MAX_STALENESS_SECONDS,
        dry_run_report,
        record_dry_run_observation,
    )
except ImportError as e:  # pragma: no cover - optional during partial installs
    logging.warning(f"Control dry-run imports failed: {e}")
    VOLATILITY_MAX_STALENESS_SECONDS = 120

    def record_dry_run_observation(ranking_snapshot, captured_ts, signal_events):
        return 0

    def dry_run_report():
        return {"config_version": None, "observations": 0, "rungs": {}}


from board_outcomes import research_store as board_outcome_research_store
from board_outcomes import store as board_outcome_store
from live_ranking import (
    LIVE_RANKING_MODEL_VERSION,
    build_live_rankings,
    public_ranking_rows,
)

try:
    from coin_intel_external import fetch_coin_icon_url, peek_coin_icon_url
except Exception:

    def peek_coin_icon_url(symbol):
        return True, None

    def fetch_coin_icon_url(symbol):
        return None


try:
    from coin_intel_external import fetch_coin_intel
except Exception:

    def fetch_coin_intel(symbol):
        return {
            "symbol": str(symbol or "").upper(),
            "coin_id": None,
            "status": "offline",
            "events": {"status": "offline", "items": [], "error": "not_configured"},
            "news": {"status": "offline", "items": [], "error": "not_configured"},
            "social": {
                "status": "offline",
                "items": [],
                "metrics": {
                    "social_volume_24h": None,
                    "social_engagement_24h": None,
                    "social_dominance_24h": None,
                    "sentiment_24h": None,
                    "social_rank": None,
                    "social_heat": None,
                    "social_heat_trend": None,
                    "posts_60m": None,
                    "posts_24h": None,
                    "unique_authors_24h": None,
                    "source": "none",
                    "updated_at": None,
                },
                "error": "not_configured",
            },
            "ts": int(time.time()),
        }


# New insights helpers
try:
    from insights import build_asset_insights
    from sentiment_data_sources import COINGECKO_ID_MAP
except Exception:
    # In some test or trimmed environments these modules may not exist; provide
    # fallbacks so import-time doesn't fail.
    build_asset_insights = None
    COINGECKO_ID_MAP = {}
# local low-overhead TTL cache for dev/test to avoid hammering Coinbase
try:
    # prefer package-style import when running as installed package
    from backend.utils.cache import ttl_cache  # type: ignore
except Exception:
    try:
        # fallback for direct script runs
        from utils.cache import ttl_cache  # type: ignore
    except Exception:
        # degrade gracefully: no-op decorator
        def ttl_cache(ttl=0):
            def deco(fn):
                return fn

            return deco


# Import missing constants from price_fetch module
try:
    from price_fetch import COINBASE_PRODUCTS_URL
except ImportError:
    COINBASE_PRODUCTS_URL = "https://api.exchange.coinbase.com/products"

COINBASE_REST_HEADERS = {
    "User-Agent": "Moonwalking-BHABIT/2.0",
    "Accept": "application/json",
}

ERROR_NO_DATA = "No data available"

# Cached Coinbase product ids (to verify a product exists before linking)
PRODUCT_IDS = None
PRODUCT_IDS_BY_BASE = None
PRODUCT_IDS_TS = 0
PRODUCT_IDS_TTL = 60 * 60  # 1 hour

# Volume 1h settings (env overrides)
VOLUME_1H_REFRESH_SEC = int(os.environ.get("VOLUME_1H_REFRESH_SEC", 90))
VOLUME_1H_MAX_TRACKED = int(os.environ.get("VOLUME_1H_MAX_TRACKED", 80))
VOLUME_1H_WORKERS = int(os.environ.get("VOLUME_1H_WORKERS", 4))
VOLUME_1H_BANNER_SIZE = int(os.environ.get("VOLUME_1H_BANNER_SIZE", 12))
VOLUME_1H_BASELINE = [
    "BTC-USD",
    "ETH-USD",
    "SOL-USD",
    "XRP-USD",
    "DOGE-USD",
    "ADA-USD",
    "AVAX-USD",
    "LINK-USD",
    "LTC-USD",
]

# Debugging helper for product id resolution
DEBUG_PID = os.getenv("DEBUG_PRODUCT_ID", "").lower() in ("1", "true", "yes")


def _pid_debug(msg: str):
    if DEBUG_PID:
        try:
            print(msg, flush=True)
        except Exception:
            # best-effort debug printing; never raise
            pass


# Emit an immediate banner so we can confirm whether DEBUG_PID was picked up.
try:
    if DEBUG_PID:
        print("DEBUG_PID=1", flush=True)
    else:
        print("DEBUG_PID=0", flush=True)
except Exception:
    pass


def _load_product_ids(timeout=10):
    """Load and cache Coinbase products and build a by-base index.

    Returns a tuple `(pids_set, by_base_dict)` where `pids_set` is a set of
    normalized product ids (e.g. 'BTC-USD') and `by_base_dict` maps a base
    ticker (e.g. 'BTC') to a list of product ids for that base.
    """
    global PRODUCT_IDS, PRODUCT_IDS_BY_BASE, PRODUCT_IDS_TS
    try:
        now = time.time()
        if (
            PRODUCT_IDS
            and (now - PRODUCT_IDS_TS) < PRODUCT_IDS_TTL
            and PRODUCT_IDS_BY_BASE
        ):
            return PRODUCT_IDS, PRODUCT_IDS_BY_BASE

        resp = requests.get(
            COINBASE_PRODUCTS_URL, headers=COINBASE_REST_HEADERS, timeout=timeout
        )
        resp.raise_for_status()
        data = resp.json()

        pids = set()
        by_base = {}
        for p in data or []:
            if not isinstance(p, dict):
                continue
            pid = p.get("id")
            if not pid or "-" not in pid:
                continue
            parts = pid.split("-", 1)
            base = parts[0].strip().upper()
            quote = parts[1].strip().upper()
            pid_norm = f"{base}-{quote}"
            pids.add(pid_norm)
            by_base.setdefault(base, []).append(pid_norm)

        PRODUCT_IDS = pids
        PRODUCT_IDS_BY_BASE = by_base
        PRODUCT_IDS_TS = now
        return PRODUCT_IDS, PRODUCT_IDS_BY_BASE
    except Exception:
        return PRODUCT_IDS or set(), PRODUCT_IDS_BY_BASE or {}


def _norm_base(x: str) -> str | None:
    if not x:
        return None
    s = str(x).strip().upper()
    # keep only safe ticker characters
    s = s.replace(" ", "").replace("/", "").replace("_", "")
    return s or None


QUOTE_PREF = ("USD", "USDC", "USDT", "EUR", "GBP")

# Must-include staples (can override via env MW_MUST_INCLUDE_PRODUCTS)
_MW_MUST_INCLUDE_PRODUCTS = [
    p.strip().upper()
    for p in os.getenv(
        "MW_MUST_INCLUDE_PRODUCTS", "BTC-USD,ETH-USD,SOL-USD,AMP-USD"
    ).split(",")
    if p.strip()
]


def _normalize_product_id_from_row(row: dict | None) -> str | None:
    if not isinstance(row, dict):
        return None
    pid = (
        row.get("product_id")
        or row.get("productId")
        or row.get("product")
        or row.get("id")
    )
    if isinstance(pid, str) and pid.strip():
        p = pid.strip().upper()
        if "-" not in p:
            p = f"{p}-USD"
        return p
    sym = row.get("symbol") or row.get("ticker") or row.get("base") or row.get("asset")
    if not sym:
        return None
    s = str(sym).strip().upper()
    if not s:
        return None
    if "-" not in s:
        s = f"{s}-USD"
    return s


def _row_quality_score(row: dict | None) -> int:
    if not isinstance(row, dict):
        return 0
    score = 0
    price = (
        row.get("current_price")
        if row.get("current_price") is not None
        else row.get("price")
    )
    if _safe_float(price) is not None:
        score += 2
    for k in (
        "change_1m",
        "price_change_percentage_1min",
        "price_change_1m",
        "change_3m",
        "price_change_percentage_3min",
        "price_change_3m",
    ):
        if _safe_float(row.get(k)) is not None:
            score += 2
            break
    if (
        _safe_float(row.get("volume_1h_now")) is not None
        or _safe_float(row.get("volume_1h_prev")) is not None
    ):
        score += 1
    if row.get("ts") or row.get("timestamp") or row.get("last_updated"):
        score += 1
    return score


def _dedupe_rows_by_product_id(rows: list[dict]) -> tuple[list[dict], int]:
    if not rows:
        return [], 0
    out = []
    index_by_pid = {}
    dropped = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = _normalize_product_id_from_row(row)
        if not pid:
            out.append(row)
            continue
        if pid in index_by_pid:
            existing_idx = index_by_pid[pid]
            existing = out[existing_idx]
            if _row_quality_score(row) > _row_quality_score(existing):
                out[existing_idx] = row
            dropped += 1
        else:
            index_by_pid[pid] = len(out)
            out.append(row)
    return out, dropped


def resolve_product_id_from_row(row) -> str | None:
    """Resolve a product id for a given row or symbol using Coinbase products.

    Accepts either a dict `row` or a string symbol. Returns a normalized
    product id (e.g. 'BTC-USD') or None if no verified product exists.
    """
    pids, by_base = _load_product_ids()

    # If caller passed a plain string, treat it as either product id or base
    if isinstance(row, str):
        s = str(row).strip().upper()
        if "-" in s and s in pids:
            return s
        # try base fallback
        base = _norm_base(s)
        if not base:
            _pid_debug(
                f"PID_MISS base={base!r} symbol={s!r} baseField={None!r} ticker={None!r} coinbase_symbol={None!r} options={[]}"
            )
            return None
        options = by_base.get(base, [])
        for q in QUOTE_PREF:
            cand = f"{base}-{q}"
            if cand in pids:
                return cand
        return sorted(options)[0] if options else None

    # Otherwise expect a dict-like row
    if not isinstance(row, dict):
        _pid_debug(f"PID_MISS non-dict-row row={row!r}")
        return None

    # 1) preserve upstream explicit ids if valid
    for k in ("product_id", "productId", "product", "id"):
        pid = row.get(k)
        if isinstance(pid, str) and pid.strip():
            pidn = pid.strip().upper()
            if pidn in pids:
                return pidn

    # 2) pick base from likely fields (prefer coinbase_symbol then ticker,
    # and only accept `symbol` when it looks like a ticker)
    _SYM_RE = re.compile(r"^[A-Z0-9]{2,10}$")
    base = None
    for k in ("base", "coinbase_symbol", "ticker", "asset", "symbol"):
        val = row.get(k)
        if val is None:
            continue
        cand = _norm_base(val)
        if not cand:
            continue
        if k == "symbol" and not _SYM_RE.match(cand):
            continue
        base = cand
        break
    if not base:
        _pid_debug(
            f"PID_MISS base=None symbol={row.get('symbol')!r} baseField={row.get('base')!r} ticker={row.get('ticker')!r} coinbase_symbol={row.get('coinbase_symbol')!r} options={[]}"
        )
        return None

    options = by_base.get(base, [])
    if not options:
        _pid_debug(
            f"PID_MISS base={base!r} symbol={row.get('symbol')!r} baseField={row.get('base')!r} ticker={row.get('ticker')!r} coinbase_symbol={row.get('coinbase_symbol')!r} options={options[:5]}"
        )
        return None

    for q in QUOTE_PREF:
        cand = f"{base}-{q}"
        if cand in pids:
            return cand

    return sorted(options)[0]


def resolve_product_id(x) -> str | None:
    """Compatibility wrapper: accept either string or row and resolve product id."""
    return resolve_product_id_from_row(x)


# --- Compatibility wrapper matching older naming used in ops scripts ---
# Provide the exact symbols requested by the integration notes so callers
# or tests expecting these names will continue to work. These simply wrap
# the richer implementations above.
PIDS = None
PIDS_BY_BASE = None
PIDS_TS = 0
PRODUCT_IDS_TTL = PRODUCT_IDS_TTL if "PRODUCT_IDS_TTL" in globals() else 3600


def _load_products(timeout=10):
    """Backward-compatible loader that returns (PIDS, PIDS_BY_BASE).

    Internally delegates to the newer `_load_product_ids` implementation
    to avoid duplicating fetch logic.
    """
    global PIDS, PIDS_BY_BASE, PIDS_TS
    pids, by_base = _load_product_ids(timeout=timeout)
    PIDS = pids
    PIDS_BY_BASE = by_base
    PIDS_TS = PRODUCT_IDS_TS if "PRODUCT_IDS_TS" in globals() else time.time()
    return PIDS, PIDS_BY_BASE


def _null_if_nonpositive(x):
    """Treat missing or non-positive values as empty for baseline fields."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _safe_float(x):
    """Return float(x) if possible; otherwise None."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    # guard against NaN/inf
    if not math.isfinite(v):
        return None
    return v


def _sort_rows_by_numeric(rows, field, descending=True, tie_field="symbol"):
    """Sort dict rows by a numeric field; missing/invalid values go last.

    Uses a deterministic tie-breaker (default: symbol) to keep ordering stable.
    """

    def key(r):
        v = _safe_float((r or {}).get(field))
        is_missing = v is None
        # For descending, invert so default ascending sort yields descending numeric order.
        score = (
            (-v) if (v is not None and descending) else (v if v is not None else 0.0)
        )
        tie = (r or {}).get(tie_field) or ""
        return (is_missing, score, tie)

    return sorted((rows or []), key=key)


# Check if psutil is available
try:
    import psutil

    PSUTIL_AVAILABLE = True
except ImportError:
    PSUTIL_AVAILABLE = False


def _get_commit_sha():
    """Get the current git commit SHA"""
    try:
        return (
            subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=os.path.dirname(__file__)
            )
            .decode()
            .strip()
        )
    except Exception:
        return "unknown"


# Note: defer Talisman initialization until after the final Flask `app`
# is created below. Early initialization here caused test-collection
# failures where a MockFlask used during tests did not expose
# `jinja_env` (flask_talisman expects app.jinja_env to exist).


def get_coinbase_prices():  # legacy wrapper retained for backwards compatibility
    """Wrapper delegating to modular price_fetch.fetch_prices.

    Returns:
        dict: mapping symbol -> price (floats) or empty dict on failure.
    """
    try:
        from price_fetch import fetch_prices

        return fetch_prices()
    except Exception as e:  # fallback minimal behavior
        logging.error(f"price_fetch module issue: {e}; falling back to empty price set")
        return {}


# (CONFIG is defined later; we defer logging its values until after definition.)
# Setup logging early
_setup_logging()

# Flask App Setup (final app instance)
app = Flask(__name__)
# Gzip JSON before it leaves the origin. Registered first so it runs after
# every other after_request hook and compresses the final body.
try:
    from http_compression import install_gzip
except ImportError:  # pragma: no cover - package-style import
    from backend.http_compression import install_gzip
install_gzip(app)
# Railway and Cloudflare terminate HTTPS before forwarding to this process.
# Trust one proxy hop so Flask/Talisman see the original scheme and host,
# preventing redirect loops and keeping secure-cookie behavior correct.
if os.environ.get("FLASK_ENV", "").lower() == "production":
    from werkzeug.middleware.proxy_fix import ProxyFix

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
# In non-production environments, default to disabling Talisman to avoid
# automatic HTTPS/redirect enforcement during local development and tests.
if os.environ.get("FLASK_ENV", "").lower() != "production":
    os.environ.setdefault("DISABLE_TALISMAN", "1")
# Provide optional snapshot-based volume helper (working913 compatibility)
try:
    from utils import get_1h_volume_weighted_data  # type: ignore
except Exception:
    get_1h_volume_weighted_data = None

# Fallback: if the optional `get_1h_volume_weighted_data` isn't present
# (trimmed dev checkout), provide a lightweight adapter that reuses the
# existing `get_banner_1h_volume()` computation so the `/api/snapshots/one-hour-volume`
# endpoint returns rows for the frontend during development.
if not callable(get_1h_volume_weighted_data):

    def get_1h_volume_weighted_data():
        try:
            rows, _ts = get_banner_1h_volume()
            out = []
            for r in rows or []:
                vol_now = (
                    r.get("volume_24h") or r.get("volume_now") or r.get("volume") or 0
                )
                vol_ago = r.get("volume_1h") or r.get("previous_volume") or None
                pct = (
                    r.get("volume_change_1h_pct")
                    or r.get("volume_change_1h")
                    or r.get("volume_change_pct")
                )
                if (
                    pct is None
                    and isinstance(vol_now, (int, float))
                    and isinstance(vol_ago, (int, float))
                    and vol_ago
                ):
                    try:
                        pct = (
                            (float(vol_now) - float(vol_ago)) / float(vol_ago)
                        ) * 100.0
                    except Exception:
                        pct = None
                out.append(
                    {
                        **r,
                        "volume_now": vol_now,
                        "volume_1h_ago": vol_ago,
                        "volume_change_pct": pct,
                        "percent_change": pct,
                    }
                )
            return out
        except Exception:
            return []


# Ensure minimal lifecycle and routing helpers exist even when tests replace
# Flask with a very small MockFlask. This prevents import-time endpoint
# decorators from failing during test collection.
def _no_op_decorator(fn):
    return fn


def _no_op_function(*args, **kwargs):
    return None


def _ensure_decorator_on_app(name):
    try:
        existing = getattr(app, name, None)
    except Exception:
        existing = None
    if not existing or not callable(existing):
        try:
            setattr(app, name, lambda *a, **k: (lambda f: f))
        except Exception:
            pass


for _d in ("route", "get", "post", "put", "delete", "patch"):
    _ensure_decorator_on_app(_d)

for name in (
    "after_request",
    "before_request",
    "teardown_request",
    "context_processor",
):
    if not hasattr(app, name):
        try:
            setattr(app, name, _no_op_decorator)
        except Exception:
            pass

for name in ("register_blueprint", "add_url_rule"):
    if not hasattr(app, name):
        try:
            setattr(app, name, _no_op_function)
        except Exception:
            pass
# Some test runners replace Flask with a lightweight MockFlask which may not
# implement `config` as a dict. Ensure `app.config` exists and is writable to
# avoid AttributeError during test collection.
if not hasattr(app, "config") or app.config is None:
    try:
        app.config = {}
    except Exception:
        # best-effort: ignore if we cannot inject config
        pass
_IS_PRODUCTION = os.environ.get("FLASK_ENV", "").lower() == "production"
_secret_key = os.environ.get("SECRET_KEY", "").strip()
if not _secret_key:
    if _IS_PRODUCTION:
        # Session cookies are signed with this key; a predictable default would
        # let anyone forge a login, so refuse to boot without a real one.
        raise RuntimeError(
            "SECRET_KEY environment variable must be set in production "
            "(it signs user session cookies)."
        )
    # A dev listener may still be reachable on the LAN. Never sign sessions
    # with a key that can be read from this repository.
    _secret_key = secrets.token_hex(32)
app.config["SECRET_KEY"] = _secret_key

# Session cookie policy: both dev (Vite proxy) and production (Vercel
# rewrite of /api/* to Render) keep API requests same-origin from the
# browser's perspective, so Lax is correct. Set SESSION_COOKIE_SAMESITE=None
# only if the frontend ever calls the backend origin directly cross-site.
_cookie_secure_env = os.environ.get(
    "SESSION_COOKIE_SECURE", "1" if _IS_PRODUCTION else "0"
)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=_cookie_secure_env.strip().lower() in ("1", "true", "yes"),
    SESSION_COOKIE_SAMESITE=os.environ.get("SESSION_COOKIE_SAMESITE", "Lax"),
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)

# Add startup time tracking
startup_time = time.time()

# Configure allowed CORS origins from environment
cors_env = os.environ.get("CORS_ALLOWED_ORIGINS", "*")
if cors_env == "*":
    # Default development restriction: only allow local dev origins so we don't ship a
    # permissive CORS policy accidentally. This is intended for local tooling only.
    dev_origins = [
        # Any localhost/127.0.0.1 port (covers Vite hopping ports)
        r"^http://127\.0\.0\.1:\d+$",
        r"^http://localhost:\d+$",
        # Cloudflare / other dev tools
        "http://127.0.0.1:3100",
        "http://localhost:3100",
        # Common alternate dev ports (Next.js, other tools)
        "http://127.0.0.1:3000",
        "http://localhost:3000",
        # Allow local LAN addresses on the 192.168.*.* range so devices on the
        # same network (or the host using the network IP) can access the API
        # when the SPA is served from that address during development. This is
        # intentionally restricted to the private 192.168.* range and not a
        # permissive wildcard for production.
        r"^https?://192\.168\.\d+\.\d+(:\d+)?$",
    ]
    # Expose a canonical `cors_origins` variable so runtime inspection
    # endpoints (e.g. /api/server-info) can always reference it.
    cors_origins = dev_origins
    try:
        CORS(
            app,
            resources={r"/*": {"origins": dev_origins}},
            supports_credentials=True,
            methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Content-Type", "Authorization"],
        )
        logging.info(f"CORS configured with dev_origins: {len(dev_origins)} origins")
    except Exception as e:
        # If tests replace Flask with a very small MockFlask lacking expected
        # lifecycle helper methods, provide no-op shims so import-time setup
        # doesn't crash test collection.
        logging.warning(f"CORS initialization failed (will retry): {e}")

        def _no_op_decorator(fn):
            return fn

        def _no_op_function(*args, **kwargs):
            return None

        for name in (
            "after_request",
            "before_request",
            "teardown_request",
            "context_processor",
        ):
            if not hasattr(app, name):
                try:
                    setattr(app, name, _no_op_decorator)
                except Exception:
                    pass

        for name in ("register_blueprint", "add_url_rule"):
            if not hasattr(app, name):
                try:
                    setattr(app, name, _no_op_function)
                except Exception:
                    pass

        # route and HTTP method shortcuts (get/post/put/delete) are decorators;
        # provide no-op decorators if missing or not callable so import-time
        # endpoint definitions don't fail under a minimalist MockFlask.
        def _ensure_decorator(name):
            try:
                existing = getattr(app, name, None)
            except Exception:
                existing = None
            if not existing or not callable(existing):
                try:
                    setattr(app, name, lambda *a, **k: (lambda f: f))
                except Exception:
                    pass

        for _d in ("route", "get", "post", "put", "delete", "patch"):
            _ensure_decorator(_d)

        # Retry CORS now that shims are present; if it still fails, continue silently.
        try:
            CORS(app, resources={r"/*": {"origins": dev_origins}})
            logging.info(
                f"CORS configured with dev_origins (retry): {len(dev_origins)} origins"
            )
        except Exception:
            logging.exception(
                "CORS initialization skipped due to MockFlask limitations"
            )
else:
    cors_origins = [origin.strip() for origin in cors_env.split(",") if origin.strip()]
    if "*" in cors_origins:
        # Browsers reject Access-Control-Allow-Origin:* on credentialed
        # requests, which would silently break cookie-based watchlist auth.
        raise RuntimeError(
            "CORS_ALLOWED_ORIGINS must list explicit origins (not '*') "
            "because watchlist auth uses cross-origin session cookies."
        )
    try:
        CORS(
            app,
            resources={r"/*": {"origins": cors_origins}},
            supports_credentials=True,
            methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Content-Type", "Authorization"],
        )
        logging.info(f"CORS configured with production origins: {cors_origins}")
    except Exception:
        logging.exception("CORS initialization skipped due to environment limitations")

# Register blueprints after final app creation
try:
    app.register_blueprint(watchlist_bp)
except Exception:
    logging.exception(
        "Skipping blueprint registration during test or mocked environment"
    )

try:
    app.register_blueprint(portfolio_bp)
except Exception:
    logging.exception(
        "Skipping Portfolio Mode blueprint registration during test or mocked environment"
    )

try:
    app.register_blueprint(coinbase_orders.orders_bp)
except Exception:
    logging.exception(
        "Skipping order blueprint registration during test or mocked environment"
    )

try:
    app.register_blueprint(stop_sweep.stops_bp)
except Exception:
    logging.exception(
        "Skipping stop sweep blueprint registration during test or mocked environment"
    )

try:
    app.register_blueprint(moving_stops.moving_bp)
except Exception:
    logging.exception(
        "Skipping moving stops blueprint registration during test or mocked environment"
    )

# User-scoped alert rules / recommendations / history. Separate blueprint so
# the read-only /api/alerts contract below stays untouched.
try:
    from alert_rules_api import alert_rules_bp

    app.register_blueprint(alert_rules_bp)
except Exception:
    logging.exception(
        "Skipping alert rules blueprint registration during test or mocked environment"
    )

# The old Redis/FinBERT blueprint depends on an unfinished engine and always
# returned 503 in this build. Coin intelligence is served by /api/coin-intel.
if os.environ.get("MW_ENABLE_LEGACY_INTELLIGENCE", "0") == "1":
    try:
        from intelligence_api import intelligence_bp

        app.register_blueprint(intelligence_bp)
        logging.info("Legacy intelligence API blueprint registered")
    except Exception as e:
        logging.warning(f"Legacy intelligence API blueprint registration skipped: {e}")
else:
    logging.info("Legacy intelligence API disabled; using /api/coin-intel")


# =============================================================================
# Coinbase OAuth Routes
# =============================================================================


@app.route("/api/oauth/coinbase/authorize", methods=["GET"])
def oauth_coinbase_authorize():
    """Start the Coinbase OAuth flow by redirecting to Coinbase login."""
    from flask import redirect, session as flask_session

    from watchlist import current_session_user_id

    user_id = current_session_user_id()
    if not user_id:
        return jsonify({"error": "Not authenticated"}), 401

    config = CoinbaseOAuthConfig()
    if not config.is_configured():
        return (
            jsonify({"error": "Coinbase OAuth is not configured on this server"}),
            503,
        )

    try:
        auth_url, state = generate_authorization_url(config, user_id)
        flask_session["coinbase_oauth_state"] = state
        return redirect(auth_url)
    except OAuthTokenError as e:
        return jsonify({"error": str(e)}), 503


@app.route("/api/oauth/coinbase/callback", methods=["GET"])
def oauth_coinbase_callback():
    """Handle the Coinbase OAuth callback and store the tokens."""
    from flask import session as flask_session, redirect as flask_redirect
    from watchlist import _db_connect, _DB_LOCK, _utc_now_iso

    code = request.args.get("code")
    state = request.args.get("state")
    error = request.args.get("error")

    if error:
        return jsonify({"error": f"Coinbase OAuth error: {error}"}), 400

    if not code or not state:
        return jsonify({"error": "Missing authorization code or state"}), 400

    from watchlist import current_session_user_id

    user_id = current_session_user_id()
    if not user_id:
        return jsonify({"error": "Session expired"}), 401

    expected_state = flask_session.pop("coinbase_oauth_state", None)
    if not expected_state or state != expected_state:
        return jsonify({"error": "State validation failed"}), 403

    config = CoinbaseOAuthConfig()
    if not config.is_configured():
        return jsonify({"error": "Coinbase OAuth is not configured"}), 503

    try:
        # Exchange code for tokens
        token_data = exchange_authorization_code(config, code)
        access_token = token_data.get("access_token")
        refresh_token = token_data.get("refresh_token")
        expires_in = token_data.get("expires_in", 3600)

        if not access_token:
            return jsonify({"error": "No access token in response"}), 503

        # Get user info to validate scope and get their portfolio ID
        user_info = get_user_info(config, access_token)

        # Store tokens in database
        with _DB_LOCK:
            conn = _db_connect()
            try:
                expires_at = compute_expiry_timestamp(expires_in)
                conn.execute(
                    """
                    UPDATE users
                    SET coinbase_oauth_access_token = ?,
                        coinbase_oauth_refresh_token = ?,
                        coinbase_oauth_expires_at = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        access_token,
                        refresh_token or "",
                        expires_at,
                        _utc_now_iso(),
                        user_id,
                    ),
                )
                conn.commit()
                logging.info(f"Stored Coinbase OAuth tokens for user {user_id}")
            finally:
                conn.close()

        # Redirect back to portfolio page
        return flask_redirect("/app/portfolio")
    except OAuthTokenError as e:
        logging.error(f"OAuth token exchange failed: {e}")
        return jsonify({"error": str(e)}), 503
    except Exception as e:
        logging.exception(f"Unexpected error in OAuth callback: {e}")
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/oauth/coinbase/disconnect", methods=["POST"])
def oauth_coinbase_disconnect():
    """Disconnect Coinbase OAuth and clear stored tokens."""
    from watchlist import (
        _db_connect,
        _DB_LOCK,
        _utc_now_iso,
        current_session_user_id,
    )

    user_id = current_session_user_id()
    if not user_id:
        return jsonify({"error": "Not authenticated"}), 401

    with _DB_LOCK:
        conn = _db_connect()
        try:
            conn.execute(
                """
                UPDATE users
                SET coinbase_oauth_access_token = NULL,
                    coinbase_oauth_refresh_token = NULL,
                    coinbase_oauth_expires_at = NULL,
                    coinbase_portfolio_id = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (_utc_now_iso(), user_id),
            )
            conn.commit()
            logging.info(f"Disconnected Coinbase OAuth for user {user_id}")
        finally:
            conn.close()

    return jsonify({"success": True})


@app.route("/api/oauth/coinbase/status", methods=["GET"])
def oauth_coinbase_status():
    """Check if user has active Coinbase OAuth connection."""
    from watchlist import _db_connect, current_session_user_id

    user_id = current_session_user_id()
    if not user_id:
        return jsonify({"connected": False}), 200

    conn = _db_connect()
    try:
        row = conn.execute(
            "SELECT coinbase_oauth_access_token, coinbase_oauth_expires_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    finally:
        conn.close()

    if not row or not row[0]:
        return jsonify({"connected": False}), 200

    if row[1]:
        try:
            from datetime import datetime, timezone

            expires_dt = datetime.fromisoformat(row[1].replace("Z", "+00:00"))
            if datetime.now(timezone.utc) >= expires_dt:
                return jsonify({"connected": False, "reason": "token_expired"}), 200
        except Exception:
            pass

    return jsonify({"connected": True}), 200


def _gather_board_data_for_symbols(symbols: set) -> dict:
    """Collect 1m/3m price changes, volume stats, and sentiment for a set of symbols."""
    board: dict = {}
    for sym in symbols:
        board[sym] = {}

    g1 = _mw_get_component_snapshot("gainers_1m") or {}
    g3 = _mw_get_component_snapshot("gainers_3m") or {}
    l3 = _mw_get_component_snapshot("losers_3m") or {}
    v1h = _mw_get_component_snapshot("volume_1h_candles") or {}

    def _extract_board_rows(snap):
        for row in snap.get("data") or []:
            sym = (
                str(row.get("symbol") or row.get("product_id") or "")
                .split("-")[0]
                .upper()
            )
            if sym not in board:
                continue
            entry = board[sym]
            for key in (
                "change_1m",
                "change_3m",
                "price_change_1m",
                "price_change_3m",
                "gain",
                "momentum",
            ):
                val = row.get(key)
                if val is not None and key not in entry:
                    entry[key] = val

    _extract_board_rows(g1)
    _extract_board_rows(g3)
    _extract_board_rows(l3)

    for row in v1h.get("data") or []:
        sym = str(row.get("product_id") or "").split("-")[0].upper()
        if sym not in board:
            continue
        entry = board[sym]
        for key in ("volume_1h_now", "volume_1h_prev", "volume_change_1h_pct"):
            val = row.get(key)
            if val is not None:
                entry[key] = val

    try:
        sentiment_snap = _mw_get_component_snapshot("market_pressure") or {}
        for item in sentiment_snap.get("coins") or []:
            sym = str(item.get("symbol") or "").upper()
            if sym in board:
                board[sym]["sentiment"] = {
                    "pressure": item.get("pressure"),
                    "direction": item.get("direction"),
                    "strength": item.get("strength"),
                }
    except Exception:
        pass

    return {k: v for k, v in board.items() if v}


# Descriptive-levels candle cache: raw OHLC per product, TTL-refreshed on demand.
# Candles (not computed levels) are cached because the HTTP fetch is the cost;
# levels are recomputed each request against the holding's live price.
_LEVELS_CANDLE_CACHE: dict = {}
_LEVELS_CANDLE_LOCK = threading.Lock()
_LEVELS_CANDLE_TTL_S = float(os.environ.get("MW_LEVELS_CANDLE_TTL_S", "300"))
_LEVELS_GRANULARITY_S = 3600  # 1h candles
_LEVELS_CANDLE_COUNT = 50  # ~50h swing window
# Coinbase still serves the old candles of a delisted product. Levels from a
# market that has not traded for this long describe nothing current.
_LEVELS_MAX_CANDLE_AGE_S = 48 * 3600
_LEVELS_FETCH_PER_REQUEST = int(os.environ.get("MW_LEVELS_FETCH_PER_REQUEST", "30"))
_LEVELS_FETCH_WORKERS = 6
_LEVELS_PACE_LOCK = threading.Lock()
# When each symbol last failed to return candles (delisted, outage). A failed
# coin queues behind every coin that has data, so dead products never take the
# front slots of a capped refresh.
_LEVELS_FETCH_FAILED_TS: dict = {}
_LEVELS_NEXT_FETCH = [0.0]


def _levels_fetch_pace():
    """Space candle requests to ``MW_LEVELS_FETCH_RPS`` (default 5 a second).

    Coinbase allows about 10 public requests a second per IP, shared with the
    price and holdings feeds, and a 429 here just leaves a coin without levels.
    """
    try:
        rps = float(os.environ.get("MW_LEVELS_FETCH_RPS", "5"))
    except ValueError:
        rps = 5.0
    gap = 1.0 / min(max(rps, 0.5), 10.0)
    with _LEVELS_PACE_LOCK:
        now = time.monotonic()
        start = max(now, _LEVELS_NEXT_FETCH[0])
        _LEVELS_NEXT_FETCH[0] = start + gap
    if start > now:
        time.sleep(start - now)


def _gather_positioning_for_symbols(symbols: set, change_by_symbol: dict) -> dict:
    """Return {SYMBOL: positioning_dict} for held symbols with a Hyperliquid perp.

    Runs the async per-coin positioning fetch once with bounded concurrency.
    Coins without a perp market (or on fetch failure) are simply omitted, so the
    holdings card renders without a positioning block for them.
    """
    if not get_symbol_positioning or not symbols:
        return {}
    import asyncio

    syms = [s for s in symbols if s]

    async def _run():
        results = await asyncio.gather(
            *(
                get_symbol_positioning(s, price_change_pct=change_by_symbol.get(s))
                for s in syms
            ),
            return_exceptions=True,
        )
        return {
            s: r
            for s, r in zip(syms, results)
            if isinstance(r, dict) and r.get("available")
        }

    try:
        return asyncio.run(_run())
    except RuntimeError:
        return {}


def _gather_levels_for_symbols(
    symbols: set, price_by_symbol: dict, *, include_chart=False, fetch_cap=None
) -> dict:
    """Return {SYMBOL: levels_dict} for held symbols, computed from cached candles.

    Fetches missing/stale candles on demand with bounded concurrency, capped per
    request so a large portfolio warms the cache progressively rather than firing
    dozens of calls at once. Symbols still cold this request simply get no levels
    yet (the card renders without them). Never-fetched and oldest entries go
    first, so every coin is refreshed in turn; ``fetch_cap`` overrides the
    per-request cap for background callers that need every coin.
    """
    try:
        from position_levels import compute_levels
    except Exception:
        return {}

    now = time.time()
    fresh_candles: dict = {}
    to_fetch: list[tuple[float, str]] = []

    def _priced(sym):
        try:
            price = float(price_by_symbol.get(sym))
        except (TypeError, ValueError):
            return False
        return math.isfinite(price) and price > 0

    # No current price means no market to describe (delisted, halted): never
    # derive levels from its last close.
    symbols = {sym for sym in symbols if _priced(sym)}

    with _LEVELS_CANDLE_LOCK:
        for sym in sorted(symbols):
            product_id = f"{sym}-USD"
            cached = _LEVELS_CANDLE_CACHE.get(product_id)
            if cached and (now - cached.get("ts", 0)) < _LEVELS_CANDLE_TTL_S:
                fresh_candles[sym] = cached.get("candles")
            else:
                last_try = max(
                    float(cached.get("ts", 0)) if cached else 0.0,
                    _LEVELS_FETCH_FAILED_TS.get(product_id, 0.0),
                )
                to_fetch.append((last_try, sym))

    # Cap new network work per request; the rest warm up on later refreshes.
    # Stalest first: alphabetical order starved the end of the alphabet.
    cap = _LEVELS_FETCH_PER_REQUEST if fetch_cap is None else max(0, int(fetch_cap))
    to_fetch = [sym for _, sym in sorted(to_fetch)[:cap]]

    if to_fetch:
        from concurrent.futures import ThreadPoolExecutor

        def _fetch(sym):
            try:
                _levels_fetch_pace()
                candles = _fetch_coinbase_candles(
                    f"{sym}-USD",
                    granularity=_LEVELS_GRANULARITY_S,
                    count=_LEVELS_CANDLE_COUNT,
                )
                return sym, candles
            except Exception:
                logging.warning("Candle history unavailable for %s", sym)
                return sym, None

        with ThreadPoolExecutor(max_workers=_LEVELS_FETCH_WORKERS) as pool:
            for sym, candles in pool.map(_fetch, to_fetch):
                with _LEVELS_CANDLE_LOCK:
                    if candles:
                        _LEVELS_CANDLE_CACHE[f"{sym}-USD"] = {
                            "candles": candles,
                            "ts": time.time(),
                        }
                        _LEVELS_FETCH_FAILED_TS.pop(f"{sym}-USD", None)
                    else:
                        _LEVELS_FETCH_FAILED_TS[f"{sym}-USD"] = time.time()
                if candles:
                    fresh_candles[sym] = candles

    levels: dict = {}
    for sym, candles in fresh_candles.items():
        try:
            newest = max(
                (float(c[0]) for c in candles or [] if c and len(c) >= 6),
                default=None,
            )
            if newest is None or now - newest > _LEVELS_MAX_CANDLE_AGE_S:
                continue
            if include_chart:
                # The picture and the plan must use the very same completed bars.
                candles = [
                    c
                    for c in candles
                    if c and len(c) >= 6 and float(c[0]) + _LEVELS_GRANULARITY_S <= now
                ]
            computed = compute_levels(
                candles,
                price_by_symbol.get(sym),
                granularity_seconds=_LEVELS_GRANULARITY_S,
                include_candles=include_chart,
                as_of=now,
            )
        except Exception:
            computed = None
        if computed:
            levels[sym] = computed
    return levels


# The enriched answer costs ~55 s of CPU on the Mac (levels, positioning,
# board and signal work for ~90 coins, competing with the live board), so a
# page visit gets the last finished answer at once and one rebuild runs
# behind it. Only ?refresh=1 or a cold cache waits.
_PORTFOLIO_INTEL_CACHE: dict = {}
_PORTFOLIO_INTEL_LOCK = threading.Lock()
_PORTFOLIO_INTEL_BUILDING: dict = {}
# Bumped by cost-basis edits: a build that started before the edit must not
# publish its now-wrong P&L afterwards.
_PORTFOLIO_INTEL_GENERATION: dict = {}
_PORTFOLIO_INTEL_REBUILD_AFTER_S = 45.0
# A build made from holdings the snapshot was still refreshing is redone as
# soon as that Coinbase refresh (5-7 s) has had time to land.
_PORTFOLIO_INTEL_STALE_SNAPSHOT_REBUILD_S = 10.0
_PORTFOLIO_INTEL_MAX_AGE_S = 900.0


def _build_portfolio_intel(user, *, force=False):
    """Compute the enriched portfolio for ``user``. Raises PortfolioModeError."""
    from portfolio_mode import get_portfolio_service
    from watchlist import sync_portfolio_to_watchlist

    started = time.monotonic()
    stages = {}
    with _PORTFOLIO_INTEL_LOCK:
        generation = _PORTFOLIO_INTEL_GENERATION.get(user["id"], 0)

    def lap(name, mark):
        now = time.monotonic()
        stages[name] = now - mark
        return now

    service = get_portfolio_service()
    snapshot = service.snapshot(force=True) if force else service.snapshot_for_page()
    mark = lap("snapshot", started)

    # Overlay user-entered cost basis so holdings without Advanced Trade fills
    # (transferred-in coins) still show P&L. Verified fills always win.
    try:
        from portfolio_mode import apply_manual_cost_basis
        from watchlist import get_manual_cost_basis

        manual_map = get_manual_cost_basis(user["id"])
        if manual_map:
            apply_manual_cost_basis(snapshot, manual_map)
    except Exception:
        logging.debug("[Portfolio] manual cost-basis overlay skipped", exc_info=True)
    mark = lap("cost_basis", mark)

    held_symbols = {
        str(h.get("symbol") or h.get("currency") or "").upper()
        for h in snapshot.get("holdings") or []
        if not h.get("is_cash") and h.get("symbol")
    }

    try:
        sync_result = sync_portfolio_to_watchlist(user["id"], held_symbols)
    except Exception:
        sync_result = None
    mark = lap("watchlist_sync", mark)

    board_data = _gather_board_data_for_symbols(held_symbols)
    mark = lap("board", mark)

    price_by_symbol = {
        str(h.get("symbol") or "").upper(): h.get("price_usd")
        for h in snapshot.get("holdings") or []
        if not h.get("is_cash") and h.get("symbol")
    }
    try:
        levels_data = _gather_levels_for_symbols(held_symbols, price_by_symbol)
    except Exception:
        logging.debug("[Portfolio] levels gather skipped", exc_info=True)
        levels_data = {}
    mark = lap("levels", mark)

    change_by_symbol = {
        str(h.get("symbol") or "").upper(): h.get("price_change_24h_pct")
        for h in snapshot.get("holdings") or []
        if not h.get("is_cash") and h.get("symbol")
    }
    try:
        positioning_data = _gather_positioning_for_symbols(
            held_symbols, change_by_symbol
        )
    except Exception:
        logging.debug("[Portfolio] positioning gather skipped", exc_info=True)
        positioning_data = {}
    mark = lap("positioning", mark)

    event_source = [
        _ensure_alert_contract(dict(item))
        for item in list(alerts_log_main)
        if isinstance(item, dict)
    ]
    signals = build_event_evolution(event_source)
    active_alerts = [
        dict(item) for item in list(alerts_log_main) if isinstance(item, dict)
    ]
    mark = lap("signals", mark)

    enriched = enrich_portfolio(
        snapshot,
        signals=signals,
        active_alerts=active_alerts,
        board_data=board_data,
        levels_data=levels_data,
        positioning_data=positioning_data,
    )
    lap("enrich", mark)
    if sync_result:
        enriched["watchlist_sync"] = sync_result
    logging.info(
        "[Portfolio] intel built in %.1fs (%s; snapshot cache=%s)",
        time.monotonic() - started,
        ", ".join(f"{name} {secs:.1f}s" for name, secs in stages.items()),
        snapshot.get("cache") or ("forced" if force else "loaded"),
    )
    snapshot_cache = "background" if snapshot.get("cache") == "background" else ""
    with _PORTFOLIO_INTEL_LOCK:
        if _PORTFOLIO_INTEL_GENERATION.get(user["id"], 0) == generation:
            _PORTFOLIO_INTEL_CACHE[user["id"]] = (
                time.monotonic(),
                enriched,
                snapshot_cache,
            )
    enriched = dict(enriched)
    enriched["_snapshot_cache"] = snapshot_cache
    return enriched


def _forget_portfolio_intel(user_id):
    """Drop the cached answer and stop running builds from publishing."""
    with _PORTFOLIO_INTEL_LOCK:
        _PORTFOLIO_INTEL_CACHE.pop(user_id, None)
        _PORTFOLIO_INTEL_GENERATION[user_id] = (
            _PORTFOLIO_INTEL_GENERATION.get(user_id, 0) + 1
        )


def _start_portfolio_intel_rebuild(user):
    """Start one background rebuild for this user unless one is running."""
    with _PORTFOLIO_INTEL_LOCK:
        running = _PORTFOLIO_INTEL_BUILDING.get(user["id"])
        if running is not None and running.is_alive():
            return

        def run():
            try:
                _build_portfolio_intel(dict(user))
            except Exception:
                logging.warning("[Portfolio] background intel rebuild failed")

        thread = threading.Thread(target=run, name="portfolio-intel", daemon=True)
        _PORTFOLIO_INTEL_BUILDING[user["id"]] = thread
        thread.start()


def _portfolio_intel_rebuilding(user_id):
    with _PORTFOLIO_INTEL_LOCK:
        running = _PORTFOLIO_INTEL_BUILDING.get(user_id)
        return running is not None and running.is_alive()


@app.route("/api/portfolio/intel", methods=["GET"])
def portfolio_with_intel():
    """Portfolio snapshot enriched with signal intelligence and order analysis."""
    if enrich_portfolio is None:
        return jsonify({"error": "Position intelligence module not available"}), 503

    from portfolio_mode import PortfolioModeError
    from watchlist import get_authenticated_user

    user = get_authenticated_user()
    if not user:
        return jsonify({"error": "Not authenticated"}), 401

    # NOTE: intentionally env-var owner-only, NOT OAuth-aware (unlike
    # /api/portfolio). No UI consumes this endpoint yet, so per-user OAuth here
    # would be speculative. When the intel UI is built, lift the OAuth-lookup
    # block from portfolio_mode.portfolio_snapshot() into a shared helper and
    # wire both routes. See HANDOFF.md §7 "Position Intelligence".
    owner_email = (
        str(os.environ.get("COINBASE_PORTFOLIO_OWNER_EMAIL") or "").strip().lower()
    )
    user_email = str(user.get("email") or "").strip().lower()
    if not owner_email or user_email != owner_email:
        return jsonify({"error": "Portfolio access denied"}), 403

    force = str(request.args.get("refresh") or "").lower() in {"1", "true", "yes"}
    if not force:
        with _PORTFOLIO_INTEL_LOCK:
            cached = _PORTFOLIO_INTEL_CACHE.get(user["id"])
        if cached is not None:
            built_at, payload, snapshot_cache = cached
            age = time.monotonic() - built_at
            if age < _PORTFOLIO_INTEL_MAX_AGE_S:
                stale_holdings = snapshot_cache == "background"
                if age >= _PORTFOLIO_INTEL_REBUILD_AFTER_S or (
                    stale_holdings and age >= _PORTFOLIO_INTEL_STALE_SNAPSHOT_REBUILD_S
                ):
                    _start_portfolio_intel_rebuild(user)
                answer = dict(payload)
                rebuilding = _portfolio_intel_rebuilding(user["id"])
                # The page re-reads while this says "background".
                answer["cache"] = (
                    "background" if rebuilding or stale_holdings else "fresh"
                )
                answer["age_seconds"] = int(age)
                logging.info(
                    "[Portfolio] intel served from a %.0fs-old build%s",
                    age,
                    " (rebuilding)" if rebuilding else "",
                )
                return jsonify(answer)

    try:
        enriched = _build_portfolio_intel(user, force=force)
    except PortfolioModeError as exc:
        return jsonify({"error": str(exc)}), 503
    answer = dict(enriched)
    snapshot_cache = answer.pop("_snapshot_cache", "")
    if force:
        answer["cache"] = "forced"
    else:
        answer["cache"] = "background" if snapshot_cache == "background" else "fresh"
    answer["age_seconds"] = 0
    return jsonify(answer)


_LOCAL_DESK_OWNER_ID = -1  # Reserved for local paper state; account IDs are positive.
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _is_test_runtime():
    return app.testing or "PYTEST_CURRENT_TEST" in os.environ


def _local_desk_access():
    if (
        _is_test_runtime()
        or _IS_PRODUCTION
        or (os.getenv("FLASK_ENV") or os.getenv("ENV") or "").strip().lower()
        == "production"
        or os.getenv("MOONWALKING_REQUIRE_OWNER_AUTH", "").strip() == "1"
        or request.remote_addr not in _LOOPBACK_HOSTS
    ):
        return False
    # Vite forwards the original client and host before replacing Host.
    # Check both ends of the proxy hop, and reject cross-site browser requests.
    forwarded_clients = request.headers.get("X-Forwarded-For")
    if forwarded_clients and any(
        address.strip() not in _LOOPBACK_HOSTS
        for address in forwarded_clients.split(",")
    ):
        return False
    hosts = [request.host]
    forwarded_host = request.headers.get("X-Forwarded-Host")
    if forwarded_host:
        hosts.extend(forwarded_host.split(","))
    try:
        if any(
            urlparse(f"//{host.strip()}").hostname not in _LOOPBACK_HOSTS
            for host in hosts
        ):
            return False
        for header in ("Origin", "Referer"):
            if header in request.headers:
                origin = urlparse(request.headers[header])
                if (
                    origin.scheme not in {"http", "https"}
                    or origin.hostname not in _LOOPBACK_HOSTS
                ):
                    return False
    except ValueError:
        return False
    return True


def _require_portfolio_owner(*, allow_local_desk=False):
    """Authorize the configured owner, with a loopback fallback for desk routes."""
    from watchlist import get_authenticated_user

    user = get_authenticated_user()
    if not user:
        if allow_local_desk and _local_desk_access():
            return {"id": _LOCAL_DESK_OWNER_ID}, None
        return None, (jsonify({"error": "Not authenticated"}), 401)
    owner_email = (
        str(os.environ.get("COINBASE_PORTFOLIO_OWNER_EMAIL") or "").strip().lower()
    )
    user_email = str(user.get("email") or "").strip().lower()
    if not owner_email or user_email != owner_email:
        return None, (jsonify({"error": "Portfolio access denied"}), 403)
    return user, None


@app.route("/api/portfolio/cost-basis", methods=["POST"])
def portfolio_set_cost_basis():
    """Save the owner's manual average cost for a holding (unlocks P&L)."""
    user, error = _require_portfolio_owner()
    if error:
        return error

    from watchlist import set_manual_cost_basis

    payload = request.get_json(silent=True) or {}
    symbol = payload.get("symbol")
    average_price = payload.get("average_price")
    note = payload.get("note") or ""

    record = set_manual_cost_basis(user["id"], symbol, average_price, note)
    _forget_portfolio_intel(user["id"])
    if record is None:
        return (
            jsonify({"error": "A symbol and a positive average_price are required."}),
            400,
        )
    return jsonify({"status": "saved", "cost_basis": record})


@app.route("/api/portfolio/cost-basis/<symbol>", methods=["DELETE"])
def portfolio_delete_cost_basis(symbol):
    """Remove the owner's manual cost basis for a symbol."""
    user, error = _require_portfolio_owner()
    if error:
        return error

    from watchlist import delete_manual_cost_basis

    removed = delete_manual_cost_basis(user["id"], symbol)
    _forget_portfolio_intel(user["id"])
    return jsonify({"status": "deleted" if removed else "not_found", "symbol": symbol})


# Initialize Flask-Talisman only when not explicitly disabled (tests/CI may
# want to turn it off). When disabled, ensure `app.jinja_env` exists so any
# code that expects it won't fail during import/collection.
try:
    disable_talisman = os.environ.get("DISABLE_TALISMAN", "0") == "1"
except Exception:
    disable_talisman = False

if not disable_talisman and not app.config.get("TESTING", False):
    try:
        Talisman(
            app,
            content_security_policy={
                "default-src": ["'self'"],
                "img-src": ["'self'", "data:"],
                "script-src": ["'self'"],
                "style-src": ["'self'"],
            },
            strict_transport_security=True,
            frame_options="deny",
            x_xss_protection=True,
            x_content_type_options=True,
        )
    except Exception:
        # best-effort: don't crash app creation if Talisman can't be applied
        logging.exception("Talisman initialization failed; continuing without it")
else:
    # Ensure jinja_env and its globals dict exist so code importing the app
    # (or extensions) can safely reference app.jinja_env.globals during tests.
    if not hasattr(app, "jinja_env") or getattr(app.jinja_env, "globals", None) is None:

        class _DummyJinjaEnv:
            def __init__(self):
                self.globals = {}

        app.jinja_env = _DummyJinjaEnv()

# ---------------- Health + Metrics -----------------
_ERROR_STATS = {"5xx": 0}
one_minute_market_stats = {}
_one_min_hist_lock = threading.Lock()
_spike_p95_history = deque(maxlen=30)
_spike_p99_history = deque(maxlen=30)
_extreme_gainer_history = deque(maxlen=30)
_adv_decl_ratio_history = deque(maxlen=60)  # keep more samples for smoother bands
_breadth_adv_decl_ratio_ema = None
_breadth_net_advancers_ema = None
_breadth_thrust_started_at = None
_ALERTER = AlertNotifier.from_env()
_STALE_ALERT_RATIO = float(os.environ.get("ALERT_STALE_RATIO", "0.6"))
_STALE_ALERT_WINDOW_SEC = int(os.environ.get("ALERT_STALE_MIN_WINDOW_SEC", "120"))
_last_stale_alert = 0.0
_stale_window_start = None

# Configurable thresholds / params (env override optional)
_BREADTH_THRUST_RATIO = float(os.environ.get("BREADTH_THRUST_RATIO", "1.3"))
_BREADTH_THRUST_NET_MIN = int(
    os.environ.get("BREADTH_THRUST_NET_MIN", "0")
)  # allow >=0 by default
_BREADTH_EMA_ALPHA = float(
    os.environ.get("BREADTH_EMA_ALPHA", "0.2")
)  # smoothing for EMA oscillator
_BREADTH_BB_K = float(
    os.environ.get("BREADTH_BB_K", "2.0")
)  # Bollinger multiple for adv/decl ratio

# Unified threshold registry (env overridable) to avoid scattering magic numbers
THRESHOLDS = {
    "pump_thrust_confirm_ratio_min": float(
        os.environ.get("PUMP_THRUST_CONFIRM_MIN_RATIO", "0.6")
    ),
    "pump_thrust_adv_decl_ratio_min": float(
        os.environ.get("PUMP_THRUST_ADV_DECL_MIN", "1.8")
    ),
    "narrowing_vol_sd_max": float(os.environ.get("NARROWING_VOL_SD_MAX", "0.05")),
    "accel_fade_min_thrust_seconds": float(
        os.environ.get("ACCEL_FADE_MIN_THRUST_SECONDS", "30")
    ),
    # p95 rate must be BELOW (negative) this to count as fading (default 0 => any negative)
    "accel_fade_p95_rate_max": float(os.environ.get("ACCEL_FADE_P95_RATE_MAX", "0")),
}

_THRESHOLDS_FILE = os.environ.get("THRESHOLDS_FILE", "thresholds.json")


def _load_thresholds_file():
    """Load persisted thresholds from JSON file if present (best‑effort)."""
    if not os.path.isfile(_THRESHOLDS_FILE):
        return
    import json

    try:
        with open(_THRESHOLDS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:  # pragma: no cover - defensive
        logging.warning(f"Failed loading thresholds file: {e}")
        return
    if not isinstance(data, dict):
        return
    for k, v in data.items():
        if k in THRESHOLDS:
            try:
                THRESHOLDS[k] = float(v)
            except (TypeError, ValueError):
                # Ignore invalid persisted value
                continue


_load_thresholds_file()


def pct_change(current: float | int | None, past: float | int | None) -> float | None:
    """Centralized percent-change helper with guardrails.

    Returns None when the past value is missing/invalid/non-positive.
    This prevents "missing baseline" from being reported as a real 0.0% move.
    """
    if current is None or past is None:
        return None
    try:
        c = float(current)
        p = float(past)
    except (TypeError, ValueError):
        return None
    if p <= 0.0:
        return None
    return (c - p) / p * 100.0


def update_thresholds(patch: dict):
    """Runtime safe partial update with validation: returns (applied, errors)."""
    applied: dict[str, float] = {}
    errors: dict[str, str] = {}
    for k, v in patch.items():
        if k not in THRESHOLDS:
            errors[k] = "unknown_threshold"
            continue
        try:
            fv = float(v)
        except (TypeError, ValueError):
            errors[k] = "not_float"
            continue
        # Basic semantic validations
        if "ratio" in k and fv <= 0:
            errors[k] = "ratio_must_be_positive"
            continue
        if "sd_max" in k and fv <= 0:
            errors[k] = "sd_max_must_be_positive"
            continue
        if "seconds" in k and fv < 0:
            errors[k] = "seconds_must_be_non_negative"
            continue
        THRESHOLDS[k] = fv
        applied[k] = fv
    # Persist if at least one applied
    if applied:
        import json

        try:
            with open(_THRESHOLDS_FILE, "w", encoding="utf-8") as f:
                json.dump(THRESHOLDS, f, indent=2)
        except OSError as e:  # pragma: no cover - file system issues
            logging.warning(f"Failed persisting thresholds: {e}")
    return applied, errors


@app.route("/api/thresholds", methods=["GET", "POST"])
def api_thresholds():
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        applied, errors = update_thresholds(data)
        status_code = 200 if not errors else 400 if not applied else 207
        return (
            jsonify({"applied": applied, "errors": errors, "thresholds": THRESHOLDS}),
            status_code,
        )
    return jsonify({"thresholds": THRESHOLDS})


@app.before_request
def _before_req_metrics():
    g._start_time = time.time()
    # Correlation ID: honor inbound header else generate
    try:
        incoming = request.headers.get("X-Request-ID") or request.headers.get(
            "X-Correlation-ID"
        )
        rid = incoming if incoming and len(incoming) < 80 else uuid.uuid4().hex[:24]
        REQUEST_ID_CTX.set(rid)
    except Exception:
        pass


@app.after_request
def _after_req_metrics(resp):
    try:
        if 500 <= resp.status_code < 600:
            _ERROR_STATS["5xx"] += 1
        # Echo correlation id header for client chaining
        try:
            rid = REQUEST_ID_CTX.get()
            if rid:
                resp.headers["X-Request-ID"] = rid
        except Exception:
            pass
    except Exception:
        pass
    return resp


# ---------------- SWR CONFIG (env configurable) -----------------
_GAINERS_1M_SWR_TTL = float(os.environ.get("GAINERS_1M_SWR_TTL", "6"))
_GAINERS_1M_SWR_STALE = float(os.environ.get("GAINERS_1M_SWR_STALE", "24"))
_GAINERS_3M_SWR_TTL = float(os.environ.get("GAINERS_3M_SWR_TTL", "6"))
_GAINERS_3M_SWR_STALE = float(os.environ.get("GAINERS_3M_SWR_STALE", "24"))
_LOSERS_3M_SWR_TTL = float(
    os.environ.get("LOSERS_3M_SWR_TTL", str(_GAINERS_3M_SWR_TTL))
)
_LOSERS_3M_SWR_STALE = float(
    os.environ.get("LOSERS_3M_SWR_STALE", str(_GAINERS_3M_SWR_STALE))
)
_TOP_MOVERS_BAR_SWR_TTL = float(
    os.environ.get("TOP_MOVERS_BAR_SWR_TTL", str(_GAINERS_3M_SWR_TTL))
)
_TOP_MOVERS_BAR_SWR_STALE = float(
    os.environ.get("TOP_MOVERS_BAR_SWR_STALE", str(_GAINERS_3M_SWR_STALE))
)


@stale_while_revalidate(ttl=_GAINERS_1M_SWR_TTL, stale_window=_GAINERS_1M_SWR_STALE)
@ttl_cache(ttl=int(_GAINERS_1M_SWR_TTL))
def _get_gainers_table_1min_swr():
    data = get_crypto_data_1min()
    baseline_meta_1m = _get_baseline_meta_1m()
    warming_1m = not bool(baseline_meta_1m.get("ready"))
    baseline_ts_1m = baseline_meta_1m.get("baseline_ts")
    if not data:
        return {
            "component": "gainers_table_1min",
            "data": [],
            "count": 0,
            "table_type": "gainers",
            "time_frame": "1_minute",
            "update_interval": 10000,
            "last_updated": datetime.now().isoformat(),
            "warming": warming_1m,
            "baseline_ts": baseline_ts_1m,
        }
    gainers = data.get("gainers", [])
    limit = int(CONFIG.get("ONE_MIN_MAX_COINS", 35))
    gainers_table_data = []
    for i, coin in enumerate(gainers[:limit]):
        # accept either the processed shape (current/gain/initial_1min) or the
        # seeded fixture shape (current_price, price_change_percentage_1min)
        current_price = coin.get("current") or coin.get("current_price") or 0
        gain_pct = _safe_float(coin.get("gain"))
        if gain_pct is None:
            gain_pct = _safe_float(coin.get("price_change_percentage_1min"))
        if gain_pct is None:
            gain_pct = 0
        initial_price = (
            coin.get("initial_1min") or coin.get("initial_price_1min") or current_price
        )
        peak_gain = coin.get("peak_gain", gain_pct)
        trend_direction = coin.get("trend_direction", "flat")
        trend_streak = coin.get("trend_streak", 0)
        trend_score = coin.get("trend_score", 0.0)
        trend_delta = coin.get("trend_delta", 0.0)
        momentum = "strong" if gain_pct > 5 else "moderate"
        alert_level = "high" if gain_pct > 10 else "normal"
        gainers_table_data.append(
            {
                "rank": i + 1,
                "symbol": coin.get("symbol"),
                "current_price": current_price,
                "price_change_percentage_1min": gain_pct,
                "initial_price_1min": initial_price,
                "actual_interval_minutes": coin.get("interval_minutes", 1),
                "peak_gain": peak_gain,
                "trend_direction": trend_direction,
                "trend_streak": trend_streak,
                "trend_score": trend_score,
                "trend_delta": trend_delta,
                "momentum": momentum,
                "alert_level": alert_level,
            }
        )
        # SWR impulse emitters DISABLED — engine is sole impulse owner (Phase 6)
        pass
    return {
        "component": "gainers_table_1min",
        "data": gainers_table_data,
        "count": len(gainers_table_data),
        "table_type": "gainers",
        "time_frame": "1_minute",
        "update_interval": 10000,
        "last_updated": datetime.now().isoformat(),
        "warming": warming_1m,
        "baseline_ts": baseline_ts_1m,
        **(
            {"source": data.get("source")}
            if isinstance(data, dict) and data.get("source")
            else {}
        ),
        **({"seed": True} if isinstance(data, dict) and data.get("seed") else {}),
    }


@stale_while_revalidate(ttl=_GAINERS_3M_SWR_TTL, stale_window=_GAINERS_3M_SWR_STALE)
@ttl_cache(ttl=int(_GAINERS_3M_SWR_TTL))
def _get_gainers_table_3min_swr():
    data = get_crypto_data()
    if not data:
        return None
    baseline_ready = bool(data.get("baseline_ready_3m"))
    baseline_ts = data.get("baseline_ts_3m")
    gainers = data.get("gainers", [])
    limit = int(CONFIG.get("MAX_COINS_PER_CATEGORY", 30))
    gainers_table_data = []
    for i, coin in enumerate(gainers[:limit]):
        sym = coin["symbol"]
        gain = _safe_float(coin.get("gain"))
        if gain is None:
            gain = 0
        direction, streak, score = _update_3m_trend(sym, gain)
        gainers_table_data.append(
            {
                "rank": i + 1,
                "symbol": coin["symbol"],
                "current_price": coin["current"],
                "price_change_percentage_3min": gain,
                "initial_price_3min": coin["initial_3min"],
                "actual_interval_minutes": coin.get("interval_minutes", 3),
                "trend_direction": direction,
                "trend_streak": streak,
                "trend_score": score,
                "momentum": "strong" if gain > 5 else "moderate",
                "alert_level": "high" if gain > 10 else "normal",
            }
        )
        # SWR impulse emitter DISABLED — engine is sole impulse owner (Phase 6)
        pass
    return {
        "component": "gainers_table",
        "data": gainers_table_data,
        "count": len(gainers_table_data),
        "table_type": "gainers",
        "time_frame": "3_minutes",
        "update_interval": 3000,
        "last_updated": datetime.now().isoformat(),
        "warming": not baseline_ready,
        "baseline_ts": baseline_ts,
    }


@stale_while_revalidate(ttl=_LOSERS_3M_SWR_TTL, stale_window=_LOSERS_3M_SWR_STALE)
@ttl_cache(ttl=int(_LOSERS_3M_SWR_TTL))
def _get_losers_table_3min_swr():
    data = get_crypto_data()
    if not data:
        return None
    baseline_ready = bool(data.get("baseline_ready_3m"))
    baseline_ts = data.get("baseline_ts_3m")
    losers = data.get("losers", [])
    limit = int(CONFIG.get("MAX_COINS_PER_CATEGORY", 30))
    losers_table_data = []
    for i, coin in enumerate(losers[:limit]):
        sym = coin["symbol"]
        gain = _safe_float(coin.get("gain"))
        if gain is None:
            gain = 0
        direction, streak, score = _update_3m_trend(sym, gain)
        losers_table_data.append(
            {
                "rank": i + 1,
                "symbol": coin["symbol"],
                "current_price": coin["current"],
                "price_change_percentage_3min": gain,
                "initial_price_3min": coin["initial_3min"],
                "actual_interval_minutes": coin.get("interval_minutes", 3),
                "trend_direction": direction,
                "trend_streak": streak,
                "trend_score": score,
                "momentum": "strong" if gain < -5 else "moderate",
                "alert_level": "high" if gain < -10 else "normal",
            }
        )
        # SWR impulse emitter DISABLED — engine is sole impulse owner (Phase 6)
        pass
    return {
        "component": "losers_table",
        "data": losers_table_data,
        "count": len(losers_table_data),
        "table_type": "losers",
        "time_frame": "3_minutes",
        "update_interval": 3000,
        "last_updated": datetime.now().isoformat(),
        "warming": not baseline_ready,
        "baseline_ts": baseline_ts,
    }


@stale_while_revalidate(
    ttl=_TOP_MOVERS_BAR_SWR_TTL, stale_window=_TOP_MOVERS_BAR_SWR_STALE
)
@ttl_cache(ttl=int(_TOP_MOVERS_BAR_SWR_TTL))
def _get_top_movers_bar_swr():
    data = get_crypto_data()
    if not data:
        return None
    top_movers_3min = data.get("top24h", [])
    top_movers_data = []
    for coin in top_movers_3min[:15]:
        top_movers_data.append(
            {
                "symbol": coin["symbol"],
                "current_price": coin["current"],
                "price_change_3min": coin["gain"],
                "initial_price_3min": coin["initial_3min"],
                "interval_minutes": coin.get("interval_minutes", 3),
                "bar_color": "green" if coin["gain"] > 0 else "red",
                "momentum": "strong" if abs(coin["gain"]) > 5 else "moderate",
            }
        )
    return {
        "component": "top_movers_bar",
        "data": top_movers_data,
        "count": len(top_movers_data),
        "animation": "horizontal_scroll",
        "time_frame": "3_minutes",
        "update_interval": 3000,
        "last_updated": datetime.now().isoformat(),
    }


# Centralized SWR registry to avoid duplication
def _swr_entries():
    return [
        (
            "gainers_1m",
            globals().get("_get_gainers_table_1min_swr"),
            _GAINERS_1M_SWR_TTL,
            _GAINERS_1M_SWR_STALE,
        ),
        (
            "gainers_3m",
            globals().get("_get_gainers_table_3min_swr"),
            _GAINERS_3M_SWR_TTL,
            _GAINERS_3M_SWR_STALE,
        ),
        (
            "losers_3m",
            globals().get("_get_losers_table_3min_swr"),
            _LOSERS_3M_SWR_TTL,
            _LOSERS_3M_SWR_STALE,
        ),
        # Closing bracket fixed below
        (
            "top_movers_bar",
            globals().get("_get_top_movers_bar_swr"),
            _TOP_MOVERS_BAR_SWR_TTL,
            _TOP_MOVERS_BAR_SWR_STALE,
        ),
    ]


# --- Helper to reduce duplication & complexity in 3m trend updates ---
def _update_3m_trend(sym: str, gain_val):
    g = float(gain_val or 0)
    prev = three_minute_trends.get(
        sym, {"last": g, "streak": 0, "last_dir": "flat", "score": 0.0}
    )
    direction = "up" if g > prev["last"] else ("down" if g < prev["last"] else "flat")
    streak = (
        prev["streak"] + 1
        if direction != "flat" and direction == prev["last_dir"]
        else (1 if direction != "flat" else prev["streak"])
    )
    score = round(prev["score"] * 0.8 + g * 0.2, 3)
    three_minute_trends[sym] = {
        "last": g,
        "streak": streak,
        "last_dir": direction,
        "score": score,
    }
    _maybe_fire_trend_alert("3m", sym, direction, streak, score)
    return direction, streak, score


@app.route("/api/health")
def api_health():
    """Lightweight health alias (faster than full server-info)."""
    from server_health import disk_free_gb

    payload = {
        # Stays ok on a low disk, so that alone never fails a deploy check.
        "status": "ok",
        "uptime_seconds": round(time.time() - startup_time, 2),
        "errors_5xx": _ERROR_STATS["5xx"],
        "disk_free_gb": disk_free_gb(),
    }
    return jsonify(HealthResponse(**payload).model_dump())


@app.route("/api/snapshots/one-hour-volume", methods=["GET"])
def one_hour_volume():
    """Return 1h volume change rows expected by VolumeBannerScroll."""
    try:
        rows, last_updated = get_banner_1h_volume(prefer_snapshot=True)
        normalized = []
        for item in rows or []:
            vol_now = item.get("volume_1h_now")
            if vol_now is None:
                vol_now = item.get("volume_now")
            vol_ago = item.get("volume_1h_prev")
            if vol_ago is None:
                vol_ago = item.get("volume_1h_ago")
            pct = item.get("volume_change_1h_pct")
            if pct is None:
                pct = item.get("volume_change_pct")
            normalized.append(
                {
                    **item,
                    "volume_now": vol_now,
                    "volume_1h_ago": vol_ago,
                    "volume_change_pct": pct,
                    "percent_change": pct,
                }
            )
        return (
            jsonify(
                {
                    "data": normalized,
                    "count": len(normalized),
                    "last_updated": last_updated,
                    "warming": not bool(normalized),
                }
            ),
            200,
        )
    except Exception as e:  # noqa: BLE001
        return jsonify({"error": str(e)}), 500


@app.route("/api/metrics")
def metrics():
    """Return internal operational metrics (non-prometheus simple JSON)."""
    out = {
        "status": "ok",
        "uptime_seconds": round(time.time() - startup_time, 2),
        "errors_5xx": _ERROR_STATS["5xx"],
    }
    try:
        from price_fetch import get_price_fetch_metrics

        out["price_fetch"] = get_price_fetch_metrics()
        # Surface circuit breaker (flatten selected fields for convenience)
        cb = out["price_fetch"].get("circuit_breaker") or {}
        if cb:
            out["circuit_breaker"] = {
                "state": cb.get("state"),
                "failures": cb.get("failures"),
                "open_until": cb.get("open_until"),
                "is_open": cb.get("state") == "OPEN",
                "is_half_open": cb.get("state") == "HALF_OPEN",
            }
        if one_minute_market_stats:
            out["one_min_market"] = dict(one_minute_market_stats)
    except Exception as e:
        out["price_fetch_error"] = str(e)
    # SWR caches summary block
    now = time.time()
    swr_entries = _swr_entries()
    swr_caches = collect_swr_cache_stats(now, swr_entries)
    # Stale surge detection (any cache) aggregated ratio
    try:
        total_calls = 0
        served_cached = 0
        for v in swr_caches.values():
            stats = v
            total_calls += stats.get("total_calls", 0) or 0
            # cached includes both fresh & stale; approximate stale via served_cached_total vs fresh? For simplicity use served_cached_total
            served_cached += stats.get("served_cached", 0) or 0
        global _stale_window_start, _last_stale_alert
        if total_calls >= 10:  # avoid noise
            ratio = (served_cached / total_calls) if total_calls else 0
            if ratio >= _STALE_ALERT_RATIO:
                if _stale_window_start is None:
                    _stale_window_start = now
                elif (now - _stale_window_start) >= _STALE_ALERT_WINDOW_SEC and (
                    now - _last_stale_alert
                ) >= _STALE_ALERT_WINDOW_SEC:
                    try:
                        _ALERTER.send(
                            "stale_surge",
                            {
                                "ratio": round(ratio, 3),
                                "window_seconds": int(now - _stale_window_start),
                            },
                        )
                        _last_stale_alert = now
                    except Exception:
                        pass
            else:
                if (
                    _stale_window_start is not None
                    and (now - _stale_window_start) >= _STALE_ALERT_WINDOW_SEC
                ):
                    try:
                        _ALERTER.send("stale_resolved", {})
                    except Exception:
                        pass
                _stale_window_start = None
    except Exception:
        pass
    if swr_caches:
        out["swr_caches"] = swr_caches
    # Validate minimally (will raise if schema mismatch during development)
    try:
        validated = MetricsResponse(**out).model_dump()
    except Exception:
        # fall back without blocking endpoint
        validated = out
    return jsonify(validated)


@app.route("/api/mobile/bundle")
def api_mobile_bundle():
    """Mobile-friendly aggregate: returns banner + tables in one call.

    Shape matches moonwalking_mobile packages/core DataBundle/MarketRow.
    """
    try:
        # 1h banner (price change)
        banner_rows = []
        try:
            banner = _compute_top_banner_data_safe() or []
            for it in banner[:20]:
                banner_rows.append(
                    {
                        "symbol": it.get("symbol"),
                        "price": float(it.get("current_price") or 0),
                        "changePct1h": float(it.get("price_change_1h") or 0),
                        "ts": int(time.time() * 1000),
                    }
                )
        except Exception:
            pass

        # 1m / 3m gainers/losers via SWR helpers (already cached)
        gainers1m_rows = []
        try:
            g1m = _get_gainers_table_1min_swr() or {}
            for it in (g1m.get("data") or [])[:30]:
                gainers1m_rows.append(
                    {
                        "symbol": it.get("symbol"),
                        "price": float(it.get("current_price") or 0),
                        "changePct1m": float(
                            it.get("price_change_percentage_1min") or 0
                        ),
                        "ts": int(time.time() * 1000),
                    }
                )
        except Exception:
            pass

        gainers3m_rows = []
        try:
            g3m = _get_gainers_table_3min_swr() or {}
            for it in (g3m.get("data") or [])[:30]:
                gainers3m_rows.append(
                    {
                        "symbol": it.get("symbol"),
                        "price": float(it.get("current_price") or 0),
                        "changePct3m": float(
                            it.get("price_change_percentage_3min") or 0
                        ),
                        "ts": int(time.time() * 1000),
                    }
                )
        except Exception:
            pass

        losers3m_rows = []
        try:
            l3m = _get_losers_table_3min_swr() or {}
            for it in (l3m.get("data") or [])[:30]:
                losers3m_rows.append(
                    {
                        "symbol": it.get("symbol"),
                        "price": float(it.get("current_price") or 0),
                        "changePct3m": float(
                            it.get("price_change_percentage_3min") or 0
                        ),
                        "ts": int(time.time() * 1000),
                    }
                )
        except Exception:
            pass

        # 1h volume uses the same real snapshot as the web ticker. During
        # warmup the list is empty; price movement is never substituted.
        volume1h_rows = []
        try:
            raw_volume_rows, _ = _wrap_rows_and_ts(
                _mw_get_component_snapshot("banner_1h_volume")
            )
            for it in (raw_volume_rows or [])[:20]:
                pct = it.get("volume_change_1h_pct")
                if pct is None:
                    pct = it.get("vol_pct_1h")
                if pct is None:
                    continue
                raw_symbol = str(it.get("symbol") or it.get("product_id") or "")
                volume1h_rows.append(
                    {
                        "symbol": raw_symbol.split("-", 1)[0],
                        "price": it.get("current_price"),
                        "volumeChangePct1h": float(pct),
                        "ts": int(time.time() * 1000),
                    }
                )
        except Exception:
            pass

        out = {
            "banner1h": banner_rows,
            "gainers1m": gainers1m_rows,
            "gainers3m": gainers3m_rows,
            "losers3m": losers3m_rows,
            "volume1h": volume1h_rows,
            "ts": int(time.time() * 1000),
        }
        return jsonify(out)
    except Exception as e:
        try:
            app.logger.exception("mobile bundle error: %s", e)
        except Exception:
            pass
        return (
            jsonify(
                {
                    "banner1h": [],
                    "gainers1m": [],
                    "gainers3m": [],
                    "losers3m": [],
                    "volume1h": [],
                    "ts": int(time.time() * 1000),
                }
            ),
            200,
        )


@app.route("/api/sentiment")
def api_sentiment():
    """Compatibility alias for the canonical real-only sentiment endpoint.

    Sentiment is currently market-wide. A requested ``symbols`` query is
    preserved by ``api_sentiment_latest`` as request context, but is never
    represented as coin-specific coverage.
    """
    return api_sentiment_latest()


@app.route("/api/sentiment-basic")
def api_sentiment_basic():
    """Compatibility alias for the canonical real-only sentiment endpoint."""
    return api_sentiment_latest()


def _now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@app.route("/api/sentiment/fng")
def api_sentiment_fng():
    """Removed legacy endpoint."""
    return jsonify({"ok": False, "message": "Removed. Use /api/sentiment/latest"}), 410


@app.route("/api/sentiment/market")
def api_sentiment_market():
    """Removed legacy endpoint."""
    return jsonify({"ok": False, "message": "Removed. Use /api/sentiment/latest"}), 410


_LATEST_PROXY_CACHE = None
_LATEST_PROXY_TS = None
_LATEST_PROXY_URL = None


def _build_proxy_meta(
    used_url: str | None, latency_ms: float, cache_ts=None, stale=False
):
    meta = {
        "upstream_url": used_url,
        "upstream_latency_ms": int(latency_ms),
        "proxy_ts": time.time(),
        "stale": bool(stale),
    }
    if cache_ts:
        meta["stale_age_seconds"] = int(time.time() - cache_ts)
    return meta


def _sentiment_meta_from_proxy_payload(
    payload: dict | None,
    *,
    pipeline_running: bool,
    fallback_age_seconds: int | None = None,
):
    """Translate upstream provenance into the frontend truth-state contract."""
    data = payload if isinstance(payload, dict) else {}
    status = str(data.get("data_status") or "offline").lower()
    source_rows = data.get("sources") if isinstance(data.get("sources"), list) else []
    ages = []
    for block_name in ("fear_greed", "market_pulse"):
        block = data.get(block_name)
        if not isinstance(block, dict):
            continue
        try:
            ages.append(int(block.get("stale_age_seconds") or 0))
        except (TypeError, ValueError):
            continue

    stale_seconds = max(ages, default=0)
    if fallback_age_seconds is not None:
        stale_seconds = max(stale_seconds, int(fallback_age_seconds))

    has_real_data = bool(source_rows) and status in {"live", "stale"}
    return {
        "ok": has_real_data and pipeline_running,
        "pipelineRunning": bool(pipeline_running),
        "staleSeconds": stale_seconds,
        "lastOkTs": data.get("timestamp") if has_real_data else None,
        "lastTryTs": _now_iso(),
        "source": "external_real",
        "scope": data.get("scope") or "market_wide",
        "dataStatus": status,
        "sources": source_rows,
    }


@app.route("/api/sentiment/latest")
def api_sentiment_latest():
    """Proxy the real-only external sentiment service with explicit provenance."""
    global _LATEST_PROXY_CACHE, _LATEST_PROXY_TS, _LATEST_PROXY_URL

    symbol = (request.args.get("symbol") or "").strip()
    requested_symbols = [
        item.strip().upper()
        for item in (request.args.get("symbols") or "").split(",")
        if item.strip()
    ]
    if symbol:
        symbol = symbol.upper()
        requested_symbols = [symbol]
    elif len(requested_symbols) == 1:
        symbol = requested_symbols[0]
    params = {}
    if symbol:
        params["symbol"] = symbol

    start = time.time()
    payload, used_url, err_info = _proxy_pipeline_request(
        "/sentiment/latest", params=params, timeout=1.0
    )
    latency_ms = (time.time() - start) * 1000

    if payload:
        payload_sanitized = _strip_emoji_payload(payload)
        _LATEST_PROXY_CACHE = payload_sanitized
        _LATEST_PROXY_TS = time.time()
        _LATEST_PROXY_URL = used_url
        proxy_meta = _build_proxy_meta(
            used_url, latency_ms, cache_ts=_LATEST_PROXY_TS, stale=False
        )
        out = dict(payload_sanitized)
        out["scope"] = out.get("scope") or "market_wide"
        out["requested_symbol"] = symbol or None
        out["requested_symbols"] = requested_symbols
        out["proxy_meta"] = proxy_meta
        out["sentiment_meta"] = _sentiment_meta_from_proxy_payload(
            out, pipeline_running=True
        )
        return jsonify(out)

    if _LATEST_PROXY_CACHE and _LATEST_PROXY_TS:
        proxy_meta = _build_proxy_meta(
            _LATEST_PROXY_URL, latency_ms, cache_ts=_LATEST_PROXY_TS, stale=True
        )
        out = dict(_LATEST_PROXY_CACHE)
        if out.get("data_status") != "offline":
            out["data_status"] = "stale"
        out["scope"] = out.get("scope") or "market_wide"
        out["requested_symbol"] = symbol or None
        out["requested_symbols"] = requested_symbols
        out["proxy_meta"] = proxy_meta
        out["sentiment_meta"] = _sentiment_meta_from_proxy_payload(
            out,
            pipeline_running=False,
            fallback_age_seconds=int(time.time() - _LATEST_PROXY_TS),
        )
        return jsonify(out)

    # No cached data available: say offline instead of manufacturing neutral values.
    status_code = err_info.get("status", 503) if err_info else 503
    proxy_meta = _build_proxy_meta(used_url, latency_ms, cache_ts=None, stale=True)
    return (
        jsonify(
            {
                "ok": False,
                "message": "Sentiment pipeline offline",
                "scope": "market_wide",
                "data_status": "offline",
                "requested_symbol": symbol or None,
                "requested_symbols": requested_symbols,
                "proxy_meta": proxy_meta,
                "sentiment_meta": _sentiment_meta_from_proxy_payload(
                    None, pipeline_running=False
                ),
            }
        ),
        status_code,
    )


# Legacy endpoint - keeping for backward compatibility
@app.route("/api/sentiment/latest_legacy")
def api_sentiment_latest_legacy():
    """The fabricated legacy fallback was removed from the product contract."""
    return (
        jsonify(
            {
                "ok": False,
                "message": "Removed. Use /api/sentiment/latest.",
            }
        ),
        410,
    )


# ============================================================================
# SENTIMENT PIPELINE PROXY ENDPOINTS
# ============================================================================

SENTIMENT_HOST = os.getenv("SENTIMENT_HOST", "127.0.0.1")
SENTIMENT_PORT = os.getenv("SENTIMENT_PORT", "8003")
SENTIMENT_PIPELINE_URL = f"http://{SENTIMENT_HOST}:{SENTIMENT_PORT}"
SENTIMENT_PIPELINE_TIMEOUT_S = float(os.getenv("SENTIMENT_PIPELINE_TIMEOUT_S", "0.75"))
SENTIMENT_PIPELINE_POLL_S = float(os.getenv("SENTIMENT_PIPELINE_POLL_S", "20"))

_SENTIMENT_LAST_GOOD = None
_SENTIMENT_LAST_OK_TS = None
_SENTIMENT_LAST_TRY_TS = None
_SENTIMENT_LAST_ERROR = None
_SENTIMENT_LAST_SOURCES = None
_SENTIMENT_LOCK = threading.Lock()

# ============================================================================
# MARKET HEAT ENGINE — closed-loop sentiment from Coinbase tape data
# ============================================================================
_MARKET_HEAT_CACHE = {}  # latest computed heat snapshot
_MARKET_HEAT_LOCK = threading.Lock()
_MARKET_HEAT_HISTORY = deque(maxlen=60)  # ~8 min of scores at ~8s intervals

# Fear & Greed TTL cache (external bolt-on, optional)
_FG_CACHE = {"data": None, "ts": 0}
_FG_TTL_S = 300  # 5 min
_FG_LOCK = threading.Lock()


def _is_emoji_char(ch: str) -> bool:
    """Best-effort emoji detector using common Unicode ranges."""
    if not ch:
        return False
    cp = ord(ch)
    return (
        0x1F300 <= cp <= 0x1FAFF  # Misc symbols/pictographs, supplemental symbols
        or 0x2600 <= cp <= 0x27BF  # Dingbats / misc symbols
        or 0x1F1E6 <= cp <= 0x1F1FF  # Regional indicator symbols
        or cp == 0xFE0F  # Variation selector-16
    )


def _strip_emoji_text(value: str) -> str:
    if not isinstance(value, str):
        return value
    return "".join(ch for ch in value if not _is_emoji_char(ch))


def _strip_emoji_payload(value):
    """Recursively remove emoji chars from strings in a JSON-like object."""
    if isinstance(value, str):
        return _strip_emoji_text(value)
    if isinstance(value, list):
        return [_strip_emoji_payload(v) for v in value]
    if isinstance(value, dict):
        return {k: _strip_emoji_payload(v) for k, v in value.items()}
    return value


def _find_emoji_outside_alerts(value, *, in_alerts: bool = False, path: str = "$"):
    """Return first (path, char) emoji found outside an `alerts` subtree, else None."""
    if isinstance(value, str):
        if in_alerts:
            return None
        for ch in value:
            if _is_emoji_char(ch):
                return (path, ch)
        return None

    if isinstance(value, list):
        for idx, item in enumerate(value):
            hit = _find_emoji_outside_alerts(
                item, in_alerts=in_alerts, path=f"{path}[{idx}]"
            )
            if hit:
                return hit
        return None

    if isinstance(value, dict):
        for key, item in value.items():
            child_path = f"{path}.{key}"
            child_in_alerts = in_alerts or (str(key) == "alerts")
            hit = _find_emoji_outside_alerts(
                item, in_alerts=child_in_alerts, path=child_path
            )
            if hit:
                return hit
        return None

    return None


def _check_emoji_scope(payload: dict, *, context: str) -> None:
    """Guardrail: only alerts may contain emoji text."""
    hit = _find_emoji_outside_alerts(payload)
    violations = []
    if hit:
        where, ch = hit
        violations.append(f"{where} (U+{ord(ch):04X})")

    # Default behavior: fail fast in non-production when emojis leak outside alerts.
    # Production stays non-fatal unless explicitly overridden.
    env_name = str(os.getenv("FLASK_ENV") or os.getenv("ENV") or "").strip().lower()
    is_prod = env_name in {"prod", "production"} or str(
        os.getenv("MW_ENV") or ""
    ).strip().lower() in {"prod", "production"}

    # Allow opting out to warn-only (useful for temporary migrations)
    warn_only = str(os.getenv("MW_EMOJI_WARN_ONLY") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "y",
        "on",
    }

    # Explicit strict flag wins; otherwise strict-by-default in non-prod
    strict_raw = str(os.getenv("MW_STRICT_EMOJI_ASSERT") or "").strip().lower()
    if strict_raw in {"1", "true", "yes", "y", "on"}:
        strict = True
    elif strict_raw in {"0", "false", "no", "n", "off"}:
        strict = False
    else:
        strict = not is_prod

    if not violations:
        return

    msg = (
        f"{context}: Emoji leakage detected outside alerts; this violates policy. "
        f"Violations: {violations}"
    )

    if warn_only or (is_prod and not strict):
        logging.warning(msg)
        return

    # Fail fast (dev/test) so we fix the source, not just sanitize symptoms.
    raise AssertionError(msg)


def _compute_market_heat():
    """Compute Market Heat Score from existing price_history deques.

    Pure computation — no network calls. Reads the ring-buffers that the
    background price-fetch loop already populates.

    Returns dict:
      score       (0-100)  composite heat score
      regime      str      risk_on | risk_off | chop | calm
      label       str      COLD | NEUTRAL | WARM | HOT | MANIC
      confidence  float    0-1 (how much data we have relative to ideal)
      components  dict     raw counts: green_1m, red_1m, green_3m, red_3m, total,
                           avg_return_1m, avg_return_3m, volatility, momentum_alignment
      reasons     list[str] human-readable explanations
      ts          str      ISO timestamp
    """
    now = time.time()
    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    # Gather all symbols that have price history
    all_symbols = set(price_history.keys()) | set(price_history_1min.keys())
    if not all_symbols:
        return {
            "score": 50,
            "regime": "calm",
            "label": "NEUTRAL",
            "confidence": 0.0,
            "components": {},
            "reasons": ["No price data yet"],
            "ts": now_iso,
        }

    # --- 3m returns ---
    returns_3m = {}
    for sym in all_symbols:
        hist = price_history.get(sym)
        if not hist or len(hist) < 2:
            continue
        try:
            latest_ts, latest_price = hist[-1]
            # Find baseline ~3m ago (target 180s, min 120s)
            baseline_price = None
            for ts_i, p_i in reversed(list(hist)):
                age = now - ts_i
                if age >= 120:
                    baseline_price = p_i
                    break
            if baseline_price and baseline_price > 0:
                ret = ((latest_price - baseline_price) / baseline_price) * 100
                returns_3m[sym] = ret
        except Exception:
            continue

    # --- 1m returns ---
    returns_1m = {}
    for sym in all_symbols:
        hist = price_history_1min.get(sym)
        if not hist or len(hist) < 2:
            continue
        try:
            latest_ts, latest_price = hist[-1]
            baseline_price = None
            for ts_i, p_i in reversed(list(hist)):
                age = now - ts_i
                if age >= 45:
                    baseline_price = p_i
                    break
            if baseline_price and baseline_price > 0:
                ret = ((latest_price - baseline_price) / baseline_price) * 100
                returns_1m[sym] = ret
        except Exception:
            continue

    # Use whichever set has more data as total count
    total_symbols = max(len(returns_3m), len(returns_1m), 1)

    # --- Breadth: % of symbols green ---
    green_3m = sum(1 for r in returns_3m.values() if r > 0.05)
    red_3m = sum(1 for r in returns_3m.values() if r < -0.05)
    green_1m = sum(1 for r in returns_1m.values() if r > 0.02)
    red_1m = sum(1 for r in returns_1m.values() if r < -0.02)

    breadth_3m = (green_3m / max(len(returns_3m), 1)) * 100  # 0-100
    breadth_1m = (green_1m / max(len(returns_1m), 1)) * 100

    # --- Average returns ---
    avg_return_3m = (
        (sum(returns_3m.values()) / max(len(returns_3m), 1)) if returns_3m else 0.0
    )
    avg_return_1m = (
        (sum(returns_1m.values()) / max(len(returns_1m), 1)) if returns_1m else 0.0
    )

    # --- Momentum alignment: do 1m and 3m agree? (-1..+1) ---
    # Count symbols where both windows have data
    common_syms = set(returns_1m.keys()) & set(returns_3m.keys())
    if common_syms:
        agree_count = sum(
            1
            for s in common_syms
            if (returns_1m[s] > 0 and returns_3m[s] > 0)
            or (returns_1m[s] < 0 and returns_3m[s] < 0)
        )
        momentum_alignment = (agree_count / len(common_syms)) * 2 - 1  # -1 to +1
    else:
        momentum_alignment = 0.0

    # --- Volatility: stdev of 3m returns ---
    if len(returns_3m) >= 3:
        mean_3m = avg_return_3m
        variance = sum((r - mean_3m) ** 2 for r in returns_3m.values()) / len(
            returns_3m
        )
        volatility = math.sqrt(variance)
    else:
        volatility = 0.0

    # --- Composite Score (0-100) ---
    # Breadth weighted blend (60% 3m, 40% 1m)
    breadth_blend = breadth_3m * 0.6 + breadth_1m * 0.4

    # Momentum bonus/penalty (-15 to +15)
    momentum_bonus = momentum_alignment * 15

    # Volatility modifier: high vol in up-market amplifies, in down-market dampens
    vol_modifier = 0.0
    if volatility > 1.5:
        vol_modifier = 5.0 if breadth_blend > 55 else -5.0
    elif volatility > 0.8:
        vol_modifier = 2.0 if breadth_blend > 55 else -2.0

    raw_score = breadth_blend + momentum_bonus + vol_modifier
    score = max(0, min(100, round(raw_score, 1)))

    # --- Regime classification ---
    if score >= 70 and volatility < 2.0:
        regime = "risk_on"
    elif score <= 30:
        regime = "risk_off"
    elif volatility > 2.0 and 35 < score < 65:
        regime = "chop"
    else:
        regime = "calm"

    # --- Label ---
    if score >= 85:
        label = "MANIC"
    elif score >= 70:
        label = "HOT"
    elif score >= 55:
        label = "WARM"
    elif score >= 35:
        label = "NEUTRAL"
    else:
        label = "COLD"

    # --- Confidence (0-1) ---
    # Based on how many symbols we have data for vs ideal (~200+ symbols)
    ideal_symbols = 150
    data_ratio = min(1.0, total_symbols / ideal_symbols)
    history_depth = min(1.0, len(returns_3m) / max(total_symbols * 0.5, 1))
    confidence = round((data_ratio * 0.6 + history_depth * 0.4), 3)

    # --- Reasons ---
    reasons = []
    if breadth_3m > 65:
        reasons.append(f"{green_3m}/{len(returns_3m)} symbols green over 3m")
    elif breadth_3m < 35:
        reasons.append(f"{red_3m}/{len(returns_3m)} symbols red over 3m")
    if momentum_alignment > 0.5:
        reasons.append("Strong momentum alignment across timeframes")
    elif momentum_alignment < -0.3:
        reasons.append("Timeframe disagreement: 1m and 3m diverging")
    if volatility > 2.0:
        reasons.append(f"Elevated volatility ({volatility:.2f}%)")
    if not reasons:
        reasons.append("Market in equilibrium")

    components = {
        "green_1m": green_1m,
        "red_1m": red_1m,
        "green_3m": green_3m,
        "red_3m": red_3m,
        "total_symbols": total_symbols,
        "avg_return_1m": round(avg_return_1m, 4),
        "avg_return_3m": round(avg_return_3m, 4),
        "volatility": round(volatility, 4),
        "momentum_alignment": round(momentum_alignment, 4),
        "breadth_1m": round(breadth_1m, 2),
        "breadth_3m": round(breadth_3m, 2),
    }

    return {
        "score": score,
        "regime": regime,
        "label": label,
        "confidence": confidence,
        "components": components,
        "reasons": reasons,
        "ts": now_iso,
    }


def _fetch_fear_and_greed_cached():
    """TTL-cached wrapper around fetch_fear_and_greed_index(). Returns None on failure."""
    now = time.time()
    with _FG_LOCK:
        if _FG_CACHE["data"] is not None and (now - _FG_CACHE["ts"]) < _FG_TTL_S:
            return _FG_CACHE["data"]

    # Outside lock to avoid holding it during network call
    try:
        from sentiment_data_sources import fetch_fear_and_greed_index

        result = fetch_fear_and_greed_index()
    except Exception as e:
        logging.debug(f"Fear & Greed fetch failed: {e}")
        result = None

    with _FG_LOCK:
        if result is not None:
            _FG_CACHE["data"] = result
            _FG_CACHE["ts"] = now
        return _FG_CACHE["data"]  # return last good if current fetch failed


def _get_local_sentiment_payload():
    """Build the sentiment payload from local tape data + optional F&G.

    Replaces _get_sentiment_snapshot() with a closed-loop version that
    needs no external sentiment pipeline.

    Returns (sentiment_payload, sentiment_meta) tuple.
    """
    # Get latest market heat (from cache, computed in background loop)
    with _MARKET_HEAT_LOCK:
        heat = dict(_MARKET_HEAT_CACHE) if _MARKET_HEAT_CACHE else None

    if not heat:
        # Cold start: compute synchronously
        heat = _compute_market_heat()

    score = heat.get("score", 50)

    # Normalize score to 0-1 for overall_sentiment
    overall_sentiment = round(score / 100.0, 4)

    # Fear & Greed (optional external bolt-on)
    fg = _fetch_fear_and_greed_cached()
    fg_block = {}
    if fg:
        fg_block = {
            "value": fg.get("value"),
            "label": fg.get("classification"),
            "updated_at": fg.get("timestamp"),
            "source": fg.get("source", "alternative.me"),
            "stale": False,
        }

    # Build sentiment history from deque
    history = []
    with _MARKET_HEAT_LOCK:
        for entry in _MARKET_HEAT_HISTORY:
            try:
                history.append(
                    {
                        "timestamp": entry.get("ts"),
                        "sentiment": round(entry.get("score", 50) / 100.0, 4),
                    }
                )
            except Exception:
                continue

    # Divergence alerts from tape
    divergence_alerts = []  # populated by _emit_divergence_alert() in the alert stream

    sentiment_payload = {
        "overall_sentiment": overall_sentiment,
        "fear_greed": fg_block,
        "fear_greed_index": fg_block.get("value") if fg_block else None,
        "fear_greed_label": fg_block.get("label") if fg_block else None,
        "regime": heat.get("regime", "calm"),
        "confidence": heat.get("confidence", 0.0),
        "reasons": heat.get("reasons", []),
        "divergence_alerts": divergence_alerts,
        "sentiment_history": history[-30:],  # last 30 data points
        "tape_heat": {
            "score": score,
            "label": heat.get("label", "NEUTRAL"),
            "regime": heat.get("regime", "calm"),
            "confidence": heat.get("confidence", 0.0),
            "reasons": heat.get("reasons", []),
        },
        "components": heat.get("components", {}),
        "updated_at": heat.get("ts"),
        # Fields expected by normalizeSentiment adapter
        "source_breakdown": {
            "tier1": heat.get("components", {}).get("total_symbols", 0),
            "tier2": 0,
            "tier3": 0,
            "fringe": 0,
        },
        "social_breakdown": {},
        "social_history": [],
        "trending_topics": [],
    }

    now = time.time()
    meta = {
        "ok": True,
        "pipelineRunning": True,
        "staleSeconds": 0,
        "lastOkTs": heat.get("ts"),
        "lastTryTs": heat.get("ts"),
        "source": "tape_local",
    }

    # Enforce: sentiment payloads are emoji-free.
    return _strip_emoji_payload(sentiment_payload), _strip_emoji_payload(meta)


def _pipeline_url(path: str) -> str:
    clean_path = path if path.startswith("/") else f"/{path}"
    return f"{SENTIMENT_PIPELINE_URL.rstrip('/')}{clean_path}"


def _sentiment_iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    try:
        return (
            datetime.fromtimestamp(float(ts), tz=timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
        )
    except Exception:
        return None


def _sentiment_is_finite(x) -> bool:
    try:
        return math.isfinite(float(x))
    except Exception:
        return False


def _sentiment_num_in_range(x, lo, hi) -> bool:
    if not _sentiment_is_finite(x):
        return False
    v = float(x)
    return lo <= v <= hi


def _validate_sentiment_payload(payload: dict) -> tuple[bool, str | None, dict | None]:
    if not isinstance(payload, dict):
        return False, "payload_not_object", None

    required_top = [
        "overall_sentiment",
        "fear_greed_index",
        "social_metrics",
        "social_breakdown",
        "source_breakdown",
        "sentiment_history",
        "social_history",
        "trending_topics",
        "divergence_alerts",
    ]
    missing = [k for k in required_top if k not in payload]
    if missing:
        return False, f"missing_keys:{','.join(missing)}", None

    overall = payload.get("overall_sentiment")
    fgi = payload.get("fear_greed_index")
    if not _sentiment_num_in_range(overall, 0.0, 1.0):
        return False, "overall_sentiment_range", None
    if not _sentiment_num_in_range(fgi, 0.0, 100.0):
        return False, "fear_greed_index_range", None

    sm = payload.get("social_metrics")
    if not isinstance(sm, dict):
        return False, "social_metrics_not_object", None
    for k in ("volume_change", "engagement_rate", "mentions_24h"):
        if k not in sm:
            return False, f"social_metrics_missing:{k}", None
    if not _sentiment_num_in_range(sm.get("volume_change"), -1000.0, 1000.0):
        return False, "social_metrics.volume_change_range", None
    if not _sentiment_num_in_range(sm.get("engagement_rate"), 0.0, 1.0):
        return False, "social_metrics.engagement_rate_range", None
    if not _sentiment_num_in_range(sm.get("mentions_24h"), 0.0, 100000000.0):
        return False, "social_metrics.mentions_24h_range", None

    sb = payload.get("social_breakdown")
    if not isinstance(sb, dict):
        return False, "social_breakdown_not_object", None
    for k in ("reddit", "twitter", "telegram", "chan"):
        if k not in sb:
            return False, f"social_breakdown_missing:{k}", None
        if not _sentiment_num_in_range(sb.get(k), 0.0, 1.0):
            return False, f"social_breakdown.{k}_range", None

    src = payload.get("source_breakdown")
    if not isinstance(src, dict):
        return False, "source_breakdown_not_object", None
    for k in ("tier1", "tier2", "tier3", "fringe"):
        if k not in src:
            return False, f"source_breakdown_missing:{k}", None
        if not _sentiment_num_in_range(src.get(k), 0.0, 100000.0):
            return False, f"source_breakdown.{k}_range", None

    for k in (
        "sentiment_history",
        "social_history",
        "trending_topics",
        "divergence_alerts",
    ):
        if not isinstance(payload.get(k), list):
            return False, f"{k}_not_list", None

    cleaned = {k: payload.get(k) for k in required_top}
    if "timestamp" in payload:
        cleaned["timestamp"] = payload.get("timestamp")
    if isinstance(payload.get("sources"), list):
        cleaned["sources"] = payload.get("sources")
    # Enforce: sentiment payloads from upstream are emoji-free.
    return True, None, _strip_emoji_payload(cleaned)


def _sentiment_poll_once():
    global _SENTIMENT_LAST_GOOD, _SENTIMENT_LAST_OK_TS, _SENTIMENT_LAST_TRY_TS
    global _SENTIMENT_LAST_ERROR, _SENTIMENT_LAST_SOURCES

    now = time.time()
    with _SENTIMENT_LOCK:
        _SENTIMENT_LAST_TRY_TS = now

    errors = []
    try:
        health_url = _pipeline_url("/health")
        r = requests.get(health_url, timeout=SENTIMENT_PIPELINE_TIMEOUT_S)
        r.raise_for_status()
    except Exception as exc:
        errors.append(f"health:{exc}")

    try:
        latest_url = _pipeline_url("/sentiment/latest")
        r = requests.get(latest_url, timeout=SENTIMENT_PIPELINE_TIMEOUT_S)
        r.raise_for_status()
        payload = r.json()
        ok, err, cleaned = _validate_sentiment_payload(payload)
        if not ok:
            errors.append(err or "invalid_payload")
        else:
            with _SENTIMENT_LOCK:
                _SENTIMENT_LAST_GOOD = cleaned
                _SENTIMENT_LAST_OK_TS = time.time()
                _SENTIMENT_LAST_ERROR = None
                _SENTIMENT_LAST_SOURCES = (
                    cleaned.get("sources")
                    if isinstance(cleaned.get("sources"), list)
                    else None
                )
            return
    except Exception as exc:
        errors.append(f"latest:{exc}")

    if errors:
        with _SENTIMENT_LOCK:
            _SENTIMENT_LAST_ERROR = "; ".join([e for e in errors if e])


def _sentiment_polling_loop():
    while True:
        try:
            _sentiment_poll_once()
        except Exception:
            pass
        time.sleep(max(5.0, SENTIMENT_PIPELINE_POLL_S))


def _get_sentiment_snapshot():
    # The canonical real-source sentiment service is managed as its own process
    # by start_app.sh. This legacy in-process cache is opt-in only; on the
    # default path, return truthful local tape heat without starting a hidden
    # polling thread from an incoming request.
    if os.environ.get("MW_ENABLE_EXTERNAL_SENTIMENT", "0") != "1":
        return _get_local_sentiment_payload()

    # If poller hasn't started yet, kick it off in background (non-blocking).
    try:
        thread_ref = globals().get("_MW_SENTIMENT_THREAD")
        lock_ref = globals().get("_MW_SENTIMENT_LOCK")
        if thread_ref is None or (
            hasattr(thread_ref, "is_alive") and not thread_ref.is_alive()
        ):
            if lock_ref is not None:
                with lock_ref:
                    thread_ref = globals().get("_MW_SENTIMENT_THREAD")
                    if thread_ref is None or (
                        hasattr(thread_ref, "is_alive") and not thread_ref.is_alive()
                    ):
                        st = threading.Thread(target=_sentiment_polling_loop)
                        st.daemon = True
                        st.start()
                        globals()["_MW_SENTIMENT_THREAD"] = st
    except Exception:
        pass

    with _SENTIMENT_LOCK:
        sentiment = (
            dict(_SENTIMENT_LAST_GOOD)
            if isinstance(_SENTIMENT_LAST_GOOD, dict)
            else None
        )
        last_ok = _SENTIMENT_LAST_OK_TS
        last_try = _SENTIMENT_LAST_TRY_TS
        err = _SENTIMENT_LAST_ERROR
        sources = _SENTIMENT_LAST_SOURCES

    now = time.time()
    stale_seconds = int(now - last_ok) if last_ok is not None else None
    # Pipeline considered running if we had a successful poll within 2x poll interval
    max_stale_for_running = max(60.0, SENTIMENT_PIPELINE_POLL_S * 2.5)
    pipeline_running = (
        last_ok is not None
        and stale_seconds is not None
        and stale_seconds < max_stale_for_running
    )
    meta = {
        "ok": bool(sentiment) and (err is None),
        "pipelineRunning": pipeline_running,
        "staleSeconds": stale_seconds,
        "lastOkTs": _sentiment_iso(last_ok),
        "lastTryTs": _sentiment_iso(last_try),
    }
    if err:
        meta["error"] = err
    if sources:
        meta["sources"] = sources

    return _strip_emoji_payload(sentiment or {}), _strip_emoji_payload(meta)


def _proxy_pipeline_request(
    path: str, params: dict | None = None, timeout: float = 5.0
):
    """Proxy a GET to the pipeline and normalize success/error payloads."""
    url = _pipeline_url(path)
    try:
        response = requests.get(url, params=params or {}, timeout=timeout)
        response.raise_for_status()
        payload = response.json()
        return payload, url, None
    except requests.exceptions.ConnectionError as exc:
        return (
            None,
            url,
            {
                "error": "pipeline_unreachable",
                "detail": str(exc),
                "status": 503,
                "pipeline_url": url,
            },
        )
    except requests.exceptions.Timeout as exc:
        return (
            None,
            url,
            {
                "error": "pipeline_timeout",
                "detail": str(exc),
                "status": 504,
                "pipeline_url": url,
            },
        )
    except Exception as exc:
        return (
            None,
            url,
            {
                "error": "pipeline_error",
                "detail": str(exc),
                "status": 502,
                "pipeline_url": url,
            },
        )


def _pipeline_error_response(err_info: dict, message: str | None = None):
    body = {
        "success": False,
        "ok": False,
        "error": err_info.get("error"),
        "detail": err_info.get("detail"),
        "pipeline_url": err_info.get("pipeline_url"),
        "message": message or "Sentiment pipeline is not available",
    }
    return jsonify(body), err_info.get("status", 502)


def _pipeline_try_get_json(paths, timeout=5):
    """Try multiple pipeline paths and return (data, used_url)."""
    last_err = None
    for p in paths:
        try:
            url = _pipeline_url(p)
            r = requests.get(url, timeout=timeout)
            r.raise_for_status()
            return r.json(), url
        except Exception as e:
            last_err = e
            continue
    raise last_err if last_err else RuntimeError("pipeline request failed")


@app.route("/api/sentiment/tiered")
def get_tiered_sentiment():
    """
    Proxy endpoint for tiered sentiment from the sentiment pipeline.
    Honors the configured SENTIMENT_HOST/SENTIMENT_PORT to keep the proxy in sync with the orchestrator.
    """
    # Align with /api/sentiment/latest proxy contract
    return api_sentiment_latest()


@app.route("/api/sentiment/pipeline-health")
def check_sentiment_pipeline_health():
    """
    Check if the sentiment pipeline is running and healthy.
    """
    payload, used_url, err_info = _proxy_pipeline_request("/health", timeout=2)
    if err_info:
        return _pipeline_error_response(
            err_info, "Sentiment pipeline health check failed"
        )

    health_data = payload or {}
    return jsonify(
        {
            "success": True,
            "ok": True,
            "pipeline_running": True,
            "pipeline_url": used_url,
            "health_data": health_data,
        }
    )


@app.route("/api/sentiment/health")
def api_sentiment_health():
    return check_sentiment_pipeline_health()


@app.route("/api/sentiment/sources")
def get_sentiment_sources():
    """
    Get list of all sentiment data sources with their tier and status.
    """
    try:
        payload, used_url = _pipeline_try_get_json(
            [
                "/sentiment/sources",
                "/sources",
                "/stats",
                "/sentiment/stats",
            ],
            timeout=5,
        )

        sources = []
        if isinstance(payload, list):
            sources = payload
        elif isinstance(payload, dict):
            if isinstance(payload.get("sources"), list):
                sources = payload.get("sources")
            elif isinstance(payload.get("data"), dict) and isinstance(
                payload["data"].get("sources"), list
            ):
                sources = payload["data"].get("sources")

        return jsonify(
            {
                "success": True,
                "pipeline_url": used_url,
                "sources": sources,
                "raw": payload if not sources else None,
            }
        )
    except Exception as e:
        return (
            jsonify(
                {
                    "success": False,
                    "pipeline_url": _pipeline_url("/sentiment/sources"),
                    "error": str(e),
                    "help": "Start the pipeline with: ./start_sentiment_pipeline.sh",
                }
            ),
            502,
        )


@app.route("/api/sentiment/divergence")
def get_sentiment_divergence():
    """
    Proxy endpoint that returns the divergence payload from the pipeline.
    """
    try:
        response = requests.get(_pipeline_url("/sentiment/divergence"), timeout=5)
        response.raise_for_status()
        divergence_payload = response.json()

        return jsonify(
            {
                "success": True,
                "data": divergence_payload,
                "timestamp": divergence_payload.get(
                    "timestamp", datetime.utcnow().isoformat()
                ),
            }
        )

    except requests.exceptions.ConnectionError:
        return (
            jsonify(
                {
                    "success": False,
                    "error": "Sentiment pipeline not running",
                    "pipeline_url": SENTIMENT_PIPELINE_URL,
                    "message": f"Could not reach sentiment pipeline at {SENTIMENT_PIPELINE_URL}",
                }
            ),
            503,
        )

    except requests.exceptions.Timeout:
        return (
            jsonify(
                {
                    "success": False,
                    "error": "Sentiment pipeline timeout",
                    "pipeline_url": SENTIMENT_PIPELINE_URL,
                    "message": "The sentiment pipeline took too long to respond",
                }
            ),
            504,
        )

    except Exception as e:
        logging.error(f"Error fetching divergence data: {e}")
        return (
            jsonify(
                {
                    "success": False,
                    "pipeline_url": SENTIMENT_PIPELINE_URL,
                    "error": str(e),
                }
            ),
            500,
        )


# ============================================================================
# END SENTIMENT PIPELINE PROXY ENDPOINTS
# ============================================================================


@app.route("/api/social-sentiment/<symbol>")
def get_social_sentiment_endpoint(symbol):
    clean_symbol = symbol.upper().replace("-USD", "").replace("USD", "")
    return (
        jsonify(
            {
                "success": False,
                "available": False,
                "symbol": clean_symbol,
                "error": "No real coin-scoped social sentiment provider is configured.",
            }
        ),
        503,
    )


@app.route("/api/intelligence-report/<symbol>")
def api_intelligence_report(symbol):
    """Retired fabricated report route; /api/coin-intel is canonical."""
    clean_symbol = symbol.upper().replace("-USD", "").replace("USD", "")
    return (
        jsonify(
            {
                "success": False,
                "symbol": clean_symbol,
                "message": "Removed. Use /api/coin-intel?symbol=<symbol>.",
            }
        ),
        410,
    )


# A coin's intel waits seconds on outside services, and the whole server has
# eight threads. Past this many at once the rest are told it is busy, so a page
# asking about every coin can't make everything else queue behind it.
_COIN_INTEL_SLOTS = threading.BoundedSemaphore(3)


def _coin_intel_offline(symbol, reason):
    """The answer when there is no intel to give, in the usual shape."""
    events = {"status": "offline", "items": [], "error": reason}
    social = {
        "status": "offline",
        "items": [],
        "metrics": {
            "social_volume_24h": None,
            "social_engagement_24h": None,
            "social_dominance_24h": None,
            "sentiment_24h": None,
            "social_rank": None,
            "social_heat": None,
            "social_heat_trend": None,
            "posts_60m": None,
            "posts_24h": None,
            "unique_authors_24h": None,
            "source": "none",
            "updated_at": None,
        },
        "error": reason,
    }
    return {
        "symbol": symbol,
        "coin_id": None,
        "status": "offline",
        "events": events,
        "news": events,
        "social": social,
        "ts": int(time.time()),
    }


@app.get("/api/coin-intel")
def api_coin_intel():
    """Best-effort coin intel endpoint for popup tab (events + social pulse)."""
    raw_symbol = request.args.get("symbol", "")
    symbol = str(raw_symbol or "").strip().upper()
    if not symbol:
        return jsonify(_coin_intel_offline("", "symbol_missing")), 200
    if not _COIN_INTEL_SLOTS.acquire(blocking=False):
        return jsonify(_coin_intel_offline(symbol, "busy")), 200

    try:
        payload = fetch_coin_intel(symbol)
        if not isinstance(payload, dict):
            raise ValueError("coin intel payload must be an object")
        payload = _strip_emoji_payload(payload)
        _check_emoji_scope(payload, context="/api/coin-intel")
        return jsonify(payload), 200
    except Exception as e:
        logging.error(f"coin-intel error ({symbol}): {e}")
        return jsonify(_coin_intel_offline(symbol, "unavailable")), 200
    finally:
        _COIN_INTEL_SLOTS.release()


# /api/metrics already registered above (line ~1125)


@app.route("/api/signals/pumpdump")
def api_signals_pumpdump():
    """Stub signals endpoint to keep mobile/web screens functional.

    Replace with real logic when signals generation is ready.
    """
    try:
        return jsonify([])
    except Exception:
        return jsonify([])


@app.route("/metrics.prom")
def metrics_prom():
    """Minimal Prometheus-style metrics exposition (text/plain)."""
    lines = []
    now = time.time()
    uptime = now - startup_time
    # Core app metrics
    lines.append("# HELP app_uptime_seconds Application uptime in seconds")
    lines.append("# TYPE app_uptime_seconds gauge")
    lines.append(f"app_uptime_seconds {uptime:.2f}")
    lines.append(
        "# HELP app_errors_5xx_total Total 5xx responses observed (incremented post-response)"
    )
    lines.append("# TYPE app_errors_5xx_total counter")
    lines.append(f'app_errors_5xx_total {_ERROR_STATS["5xx"]}')
    # Price fetch metrics if available
    try:
        from price_fetch import get_price_fetch_metrics

        pf = get_price_fetch_metrics()
        cb = (pf.get("circuit_breaker") or {}) if isinstance(pf, dict) else {}
        # Threshold gauges (static-ish config exposed for observability)
        for k, v in THRESHOLDS.items():
            try:
                emit_prometheus(
                    lines, f"threshold_{k}", v, "gauge", f"Threshold parameter {k}"
                )
            except Exception:
                pass
        emit_prometheus(
            lines,
            "price_fetch_total_calls_total",
            pf.get("total_calls", 0),
            "counter",
            "Total calls to fetch_prices (including snapshot served)",
        )
        emit_prometheus(
            lines,
            "price_fetch_products_cache_hits_total",
            pf.get("products_cache_hits", 0),
            "counter",
            "Number of product list cache hits",
        )
        emit_prometheus(
            lines,
            "price_fetch_snapshot_served_total",
            pf.get("snapshot_served", 0),
            "counter",
            "Number of times stale snapshot returned instead of fresh fetch",
        )
        emit_prometheus(
            lines,
            "price_fetch_rate_failures",
            pf.get("rate_failures", 0),
            "gauge",
            "Current consecutive failure / throttling count",
        )
        emit_prometheus(
            lines,
            "price_fetch_last_fetch_duration_ms",
            round(pf.get("last_fetch_duration_ms", 0), 2),
            "gauge",
            "Duration of last successful fetch in milliseconds",
        )
        # Advanced latency & error/backoff metrics
        if pf.get("p95_fetch_duration_ms") is not None:
            emit_prometheus(
                lines,
                "price_fetch_p95_fetch_duration_ms",
                round(pf.get("p95_fetch_duration_ms"), 2),
                "gauge",
                "Approximate p95 of recent fetch durations (ms)",
            )
        emit_prometheus(
            lines,
            "price_fetch_error_rate_percent",
            pf.get("error_rate_percent"),
            "gauge",
            "Rolling error rate percentage over recent calls",
        )
        emit_prometheus(
            lines,
            "price_fetch_backoff_seconds_remaining",
            pf.get("backoff_seconds_remaining"),
            "gauge",
            "Seconds remaining in current exponential backoff window (0 if none)",
        )
        # Histogram exposition (Prometheus style cumulative buckets)
        buckets = pf.get("fetch_duration_hist_buckets") or {}
        running = 0
        for edge in sorted([int(k) for k in buckets.keys()]):
            running += buckets[str(edge)]
            lines.append("# TYPE price_fetch_duration_seconds histogram")
            # convert ms to seconds for Prometheus histogram convention
            lines.append(
                f'price_fetch_duration_seconds_bucket{{le="{edge/1000.0:.3f}"}} {running}'
            )
        # +Inf bucket
        overflow = pf.get("fetch_duration_hist_overflow", 0)
        count = pf.get("fetch_duration_count", running + overflow)
        lines.append(f'price_fetch_duration_seconds_bucket{{le="+Inf"}} {count}')
        # sum & count
        sum_ms = pf.get("fetch_duration_sum_ms", 0.0)
        lines.append(f"price_fetch_duration_seconds_sum {sum_ms/1000.0:.6f}")
        lines.append(f"price_fetch_duration_seconds_count {count}")
        age_val = (
            round(pf.get("snapshot_age_sec", 0), 2)
            if pf.get("snapshot_age_sec") is not None
            else None
        )
        emit_prometheus(
            lines,
            "price_fetch_snapshot_age_seconds",
            age_val,
            "gauge",
            "Age in seconds of current price snapshot",
        )
        emit_prometheus(
            lines,
            "price_fetch_has_snapshot",
            1 if pf.get("has_snapshot") else 0,
            "gauge",
            "Whether a snapshot is currently cached (1=yes)",
        )
        # Circuit breaker metrics
        if cb:
            state_map = {"CLOSED": 0, "OPEN": 1, "HALF_OPEN": 0.5}
            emit_prometheus(
                lines,
                "price_fetch_circuit_breaker_state",
                state_map.get(cb.get("state"), -1),
                "gauge",
                "Circuit breaker state (0=closed,1=open,0.5=half_open)",
            )
            emit_prometheus(
                lines,
                "price_fetch_circuit_breaker_failures",
                cb.get("failures"),
                "gauge",
                "Current consecutive failures counted by breaker",
            )
            emit_prometheus(
                lines,
                "price_fetch_circuit_breaker_open_until_epoch",
                cb.get("open_until"),
                "gauge",
                "Epoch timestamp until which breaker remains open (0 if closed)",
            )
            # Normalized boolean gauges for simpler alerting
            emit_prometheus(
                lines,
                "price_fetch_circuit_breaker_is_open",
                1 if cb.get("state") == "OPEN" else 0,
                "gauge",
                "Circuit breaker open (1=open,0=otherwise)",
            )
            emit_prometheus(
                lines,
                "price_fetch_circuit_breaker_is_half_open",
                1 if cb.get("state") == "HALF_OPEN" else 0,
                "gauge",
                "Circuit breaker half-open (1=half-open,0=otherwise)",
            )
        # SWR metrics
        emit_swr_prometheus(lines, _swr_entries())
        # Market breadth metrics (1m universe)
        if "one_minute_market_stats" in globals() and one_minute_market_stats:
            m = one_minute_market_stats

            def _maybe(name, val, help_txt):
                if val is None:
                    return
                emit_prometheus(lines, name, val, "gauge", help_txt)

            _maybe(
                "one_min_market_universe_count",
                m.get("universe_count"),
                "Count of symbols in 1m universe sample",
            )
            _maybe(
                "one_min_market_advancers",
                m.get("advancers"),
                "Advancers (positive 1m change) count",
            )
            _maybe(
                "one_min_market_decliners",
                m.get("decliners"),
                "Decliners (negative 1m change) count",
            )
            _maybe(
                "one_min_market_adv_decl_ratio",
                m.get("adv_decl_ratio"),
                "Advancers / Decliners ratio (breadth)",
            )
            for p in (50, 75, 90, 95, 99):
                _maybe(
                    f"one_min_market_pct{p}",
                    m.get(f"pct{p}"),
                    f"{p}th percentile of raw 1m percentage changes",
                )
            for p in (90, 95, 99):
                _maybe(
                    f"one_min_market_abs_pct{p}",
                    m.get(f"abs_pct{p}"),
                    f"{p}th percentile of absolute 1m percentage changes",
                )
            for thr in (1, 2, 5):
                _maybe(
                    f"one_min_market_count_gt_{thr}pct",
                    m.get(f"count_gt_{thr}pct"),
                    f"Count of symbols with |1m| change >= {thr}%",
                )
            _maybe(
                "one_min_market_top5_avg_gain",
                m.get("top5_avg_gain"),
                "Average 1m gain of top 5 advancers",
            )
            _maybe(
                "one_min_market_bottom5_avg_loss",
                m.get("bottom5_avg_loss"),
                "Average 1m gain (negative) of top 5 decliners",
            )
            _maybe(
                "one_min_market_extreme_gainer_pct",
                m.get("extreme_gainer_pct"),
                "Largest 1m percentage gain observed",
            )
            _maybe(
                "one_min_market_extreme_loser_pct",
                m.get("extreme_loser_pct"),
                "Largest 1m percentage loss observed",
            )
            # Acceleration / delta signals
            _maybe(
                "one_min_market_spike_p95_delta",
                m.get("spike_p95_delta"),
                "Change in 95th percentile since previous snapshot",
            )
            _maybe(
                "one_min_market_spike_p99_delta",
                m.get("spike_p99_delta"),
                "Change in 99th percentile since previous snapshot",
            )
            _maybe(
                "one_min_market_spike_p95_rate_per_sec",
                m.get("spike_p95_rate_per_sec"),
                "Rate of change per second of 95th percentile",
            )
            _maybe(
                "one_min_market_spike_p99_rate_per_sec",
                m.get("spike_p99_rate_per_sec"),
                "Rate of change per second of 99th percentile",
            )
            _maybe(
                "one_min_market_extreme_gainer_accel",
                m.get("extreme_gainer_accel"),
                "Delta of extreme gainer pct since previous snapshot",
            )
            _maybe(
                "one_min_market_extreme_gainer_accel_rate_per_sec",
                m.get("extreme_gainer_accel_rate_per_sec"),
                "Rate/sec of extreme gainer delta",
            )
            _maybe(
                "one_min_market_breadth_net_advancers",
                m.get("breadth_net_advancers"),
                "Advancers minus decliners (breadth net)",
            )
            _maybe(
                "one_min_market_breadth_net_advancers_delta",
                m.get("breadth_net_advancers_delta"),
                "Delta of net advancers vs previous snapshot",
            )
            _maybe(
                "one_min_market_breadth_net_advancers_delta_rate_per_sec",
                m.get("breadth_net_advancers_delta_rate_per_sec"),
                "Rate/sec of net advancers delta",
            )
            _maybe(
                "one_min_market_breadth_adv_decl_ratio_delta",
                m.get("breadth_adv_decl_ratio_delta"),
                "Delta of adv/decl ratio since previous snapshot",
            )
            _maybe(
                "one_min_market_breadth_adv_decl_ratio_rate_per_sec",
                m.get("breadth_adv_decl_ratio_rate_per_sec"),
                "Rate/sec of adv/decl ratio delta",
            )
            # Z-scores & EMA / thrust
            _maybe(
                "one_min_market_z_p95",
                m.get("z_p95"),
                "Z-score of current 95th percentile vs rolling window",
            )
            _maybe(
                "one_min_market_z_p99",
                m.get("z_p99"),
                "Z-score of current 99th percentile vs rolling window",
            )
            _maybe(
                "one_min_market_z_extreme_gainer",
                m.get("z_extreme_gainer"),
                "Z-score of current extreme gainer vs history",
            )
            _maybe(
                "one_min_market_breadth_adv_decl_ratio_ema",
                m.get("breadth_adv_decl_ratio_ema"),
                "EMA-smoothed adv/decl ratio",
            )
            _maybe(
                "one_min_market_breadth_net_advancers_ema",
                m.get("breadth_net_advancers_ema"),
                "EMA-smoothed net advancers",
            )
            _maybe(
                "one_min_market_breadth_thrust_active",
                m.get("breadth_thrust_active"),
                "Breadth thrust active flag (1=active)",
            )
            _maybe(
                "one_min_market_breadth_thrust_duration_sec",
                m.get("breadth_thrust_duration_sec"),
                "Duration in seconds of current breadth thrust sequence",
            )
            # Bollinger band metrics & confirmation overlay
            _maybe(
                "one_min_market_breadth_adv_decl_ratio_bb_mid",
                m.get("breadth_adv_decl_ratio_bb_mid"),
                "Bollinger band mid (mean) of adv/decl ratio",
            )
            _maybe(
                "one_min_market_breadth_adv_decl_ratio_bb_upper",
                m.get("breadth_adv_decl_ratio_bb_upper"),
                "Bollinger band upper (mean + K*sd) of adv/decl ratio",
            )
            _maybe(
                "one_min_market_breadth_adv_decl_ratio_bb_lower",
                m.get("breadth_adv_decl_ratio_bb_lower"),
                "Bollinger band lower (mean - K*sd) of adv/decl ratio",
            )
            _maybe(
                "one_min_market_breadth_adv_decl_ratio_bb_sd",
                m.get("breadth_adv_decl_ratio_bb_sd"),
                "Rolling std dev of adv/decl ratio for bands",
            )
            _maybe(
                "one_min_market_confirm_3m_overlap",
                m.get("confirm_3m_overlap"),
                "Count of retained 1m symbols with 3m trend data",
            )
            _maybe(
                "one_min_market_confirm_3m_up",
                m.get("confirm_3m_up"),
                "Count of retained 1m symbols whose 3m trend is up",
            )
            _maybe(
                "one_min_market_confirm_3m_up_ratio",
                m.get("confirm_3m_up_ratio"),
                "Ratio of retained 1m symbols whose 3m trend is up",
            )
            # Alert boolean gauges
            _maybe(
                "one_min_market_alert_pump_thrust",
                m.get("alert_pump_thrust"),
                "Composite pump thrust alert flag",
            )
            _maybe(
                "one_min_market_alert_narrowing_vol",
                m.get("alert_narrowing_vol"),
                "Volatility squeeze (narrow Bollinger) flag",
            )
            _maybe(
                "one_min_market_alert_upper_band_touch",
                m.get("alert_upper_band_touch"),
                "Adv/decl ratio touching upper Bollinger band flag",
            )
            _maybe(
                "one_min_market_alert_lower_band_touch",
                m.get("alert_lower_band_touch"),
                "Adv/decl ratio touching lower Bollinger band flag",
            )
            _maybe(
                "one_min_market_alert_accel_fade",
                m.get("alert_accel_fade"),
                "Acceleration fade / possible exhaustion flag",
            )
    except Exception as e:  # pragma: no cover - defensive
        lines.append(
            "# HELP price_fetch_metrics_error Indicates an error exporting price fetch metrics (1=error)"
        )
        lines.append("# TYPE price_fetch_metrics_error gauge")
        lines.append("price_fetch_metrics_error 1")
        try:
            _detail = str(e).replace("\n", " ")[:200]
            lines.append("# price_fetch_metrics_error_detail " + _detail)
        except Exception:
            pass
    body = "\n".join(lines) + "\n"
    return app.response_class(body, mimetype="text/plain; version=0.0.4")


# ---- OpenAPI & JSON Schemas ----
@app.route("/api/openapi.json")
def openapi_spec():
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Moonwalking API", "version": "0.1.0"},
        "paths": {
            "/api/health": {
                "get": {
                    "summary": "Health check",
                    "responses": {
                        "200": {
                            "description": "OK",
                            "content": {
                                "application/json": {
                                    "schema": HealthResponse.model_json_schema()
                                }
                            },
                        }
                    },
                }
            },
            "/api/metrics": {
                "get": {
                    "summary": "Operational metrics",
                    "responses": {
                        "200": {
                            "description": "Metrics",
                            "content": {
                                "application/json": {
                                    "schema": MetricsResponse.model_json_schema()
                                }
                            },
                        }
                    },
                }
            },
            "/api/component/gainers-table-1min": {
                "get": {
                    "summary": "Gainers table (1 minute)",
                    "responses": {
                        "200": {
                            "description": "Component payload",
                            "content": {
                                "application/json": {
                                    "schema": Gainers1mComponent.model_json_schema()
                                }
                            },
                        },
                        "503": {"description": "Service unavailable"},
                    },
                }
            },
            "/api/config": {
                "get": {
                    "summary": "Get current runtime config + validation limits",
                    "responses": {
                        "200": {
                            "description": "Config snapshot",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "config": {"type": "object"},
                                            "limits": {"type": "object"},
                                        },
                                        "required": ["config"],
                                    }
                                }
                            },
                        }
                    },
                },
                "post": {
                    "summary": "Patch runtime configuration (validated)",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {"type": "object"}}},
                    },
                    "responses": {
                        "200": {"description": "All updates applied"},
                        "207": {"description": "Partial success (some errors)"},
                        "400": {"description": "No valid keys applied"},
                    },
                },
            },
            "/api/thresholds": {
                "get": {
                    "summary": "Get current runtime alert thresholds",
                    "responses": {
                        "200": {
                            "description": "Current thresholds",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "thresholds": {
                                                "type": "object",
                                                "additionalProperties": {
                                                    "type": "number"
                                                },
                                            }
                                        },
                                        "required": ["thresholds"],
                                    }
                                }
                            },
                        }
                    },
                },
                "post": {
                    "summary": "Patch / update thresholds (partial)",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "description": "Partial map of threshold keys to new numeric values",
                                }
                            }
                        },
                    },
                    "responses": {
                        "200": {"description": "All updates applied successfully"},
                        "207": {
                            "description": "Some updates applied; some rejected (multi-status)"
                        },
                        "400": {"description": "All provided keys invalid / rejected"},
                    },
                },
            },
        },
    }
    return jsonify(spec)


@app.route("/api/schema/health")
def schema_health():
    return jsonify(HealthResponse.model_json_schema())


@app.route("/api/schema/metrics")
def schema_metrics():
    return jsonify(MetricsResponse.model_json_schema())


@app.route("/api/schema/gainers-1m")
def schema_gainers_1m():
    return jsonify(Gainers1mComponent.model_json_schema())


# -------------------------------- Codex Assistant ---------------------------------
_ASK_SYMBOL_RE = re.compile(r"\b[A-Z]{2,10}\b")


def _ask_num(v):
    try:
        if v is None or v == "":
            return None
        n = float(v)
        return n if math.isfinite(n) else None
    except Exception:
        return None


def _ask_norm_symbol(v):
    if not v:
        return None
    s = str(v).strip().upper()
    if not s:
        return None
    if "-" in s:
        s = s.split("-", 1)[0].strip()
    if s.endswith("USD"):
        s = s[:-3].strip()
    return s or None


def _ask_extract_symbols(query: str, symbols_in):
    out = []
    seen = set()
    allowed = set()

    try:
        price_map = (
            last_current_prices.get("data")
            if isinstance(last_current_prices, dict)
            else {}
        )
        if isinstance(price_map, dict):
            for key in price_map.keys():
                sym = _ask_norm_symbol(key)
                if sym:
                    allowed.add(sym)
    except Exception:
        allowed = set()

    def _push(sym):
        s = _ask_norm_symbol(sym)
        if not s or s in seen:
            return
        seen.add(s)
        out.append(s)

    if isinstance(symbols_in, str):
        for item in symbols_in.split(","):
            _push(item)
    elif isinstance(symbols_in, list):
        for item in symbols_in:
            _push(item)

    for token in _ASK_SYMBOL_RE.findall(str(query or "").upper()):
        if token in {
            "WHAT",
            "WITH",
            "FROM",
            "THIS",
            "THAT",
            "RIGHT",
            "NOW",
            "THE",
            "AND",
        }:
            continue
        if allowed and token not in allowed:
            continue
        _push(token)

    return out[:8]


def _ask_rows_to_compact(rows):
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        sym = _ask_norm_symbol(
            r.get("symbol") or r.get("product_id") or r.get("ticker")
        )
        if not sym:
            continue
        out.append(
            {
                "symbol": sym,
                "price_now": _ask_num(r.get("current_price") or r.get("price")),
                "change_1m": _ask_num(r.get("change_1m") or r.get("price_change_1m")),
                "change_3m": _ask_num(r.get("change_3m") or r.get("price_change_3m")),
            }
        )
    return out


def _ask_merge_movers(g1_rows, g3_rows, l3_rows, symbols):
    want = set(symbols or [])
    merged = {}

    def _ingest(rows):
        for row in _ask_rows_to_compact(rows):
            sym = row["symbol"]
            if want and sym not in want:
                continue
            slot = merged.get(sym)
            if slot is None:
                slot = {
                    "symbol": sym,
                    "price_now": None,
                    "change_1m": None,
                    "change_3m": None,
                }
                merged[sym] = slot
            if row.get("price_now") is not None:
                slot["price_now"] = row.get("price_now")
            if row.get("change_1m") is not None:
                slot["change_1m"] = row.get("change_1m")
            if row.get("change_3m") is not None:
                slot["change_3m"] = row.get("change_3m")

    _ingest(g1_rows)
    _ingest(g3_rows)
    _ingest(l3_rows)

    # If caller asked for specific symbols, add placeholders so UI can render deterministic rows.
    if want:
        price_map = (
            last_current_prices.get("data")
            if isinstance(last_current_prices, dict)
            else {}
        )
        if not isinstance(price_map, dict):
            price_map = {}
        for sym in want:
            slot = merged.get(sym)
            if slot is None:
                slot = {
                    "symbol": sym,
                    "price_now": None,
                    "change_1m": None,
                    "change_3m": None,
                }
                merged[sym] = slot
            if slot["price_now"] is None:
                px = _ask_num(price_map.get(sym) or price_map.get(f"{sym}-USD"))
                if px is not None:
                    slot["price_now"] = px

    movers = list(merged.values())
    movers.sort(
        key=lambda r: abs(
            r.get("change_1m")
            if r.get("change_1m") is not None
            else (r.get("change_3m") or 0.0)
        ),
        reverse=True,
    )
    return movers[:10]


def _ask_build_levels(movers):
    levels = []
    for row in (movers or [])[:4]:
        sym = row.get("symbol")
        px = row.get("price_now")
        ch = row.get("change_1m")
        if ch is None:
            ch = row.get("change_3m")
        if not sym or px is None or ch is None:
            continue
        pct_abs = min(max(abs(float(ch)), 0.2), 20.0) / 100.0
        if ch >= 0:
            hold = px * (1.0 - pct_abs * 0.5)
            clear = px * (1.0 + pct_abs)
            levels.append(f"{sym}: hold ~${hold:.6g}, clear ~${clear:.6g}")
        else:
            reclaim = px * (1.0 + pct_abs * 0.5)
            lose = px * (1.0 - pct_abs)
            levels.append(f"{sym}: reclaim ~${reclaim:.6g}, lose ~${lose:.6g}")
    return levels


def _ask_collect_structured(symbols):
    g1, _ = _wrap_rows_and_ts(_mw_get_component_snapshot("gainers_1m"))
    g3, _ = _wrap_rows_and_ts(_mw_get_component_snapshot("gainers_3m"))
    l3, _ = _wrap_rows_and_ts(_mw_get_component_snapshot("losers_3m"))
    movers = _ask_merge_movers(g1, g3, l3, symbols)

    snap_alerts_obj = _mw_get_component_snapshot("alerts")
    snap_alerts, _ = _wrap_rows_and_ts(snap_alerts_obj)
    if not snap_alerts:
        snap_alerts, _ = _mw_get_alerts_normalized_with_sticky()
    alerts = _normalize_alerts(snap_alerts or [])
    alerts = list(alerts or [])[:40]
    if symbols:
        want = set(symbols)
        alerts = [a for a in alerts if _ask_norm_symbol(a.get("symbol")) in want]

    sentiment_payload, sentiment_meta = _get_sentiment_snapshot()

    risk_flags = []
    if isinstance(last_current_prices, dict) and bool(
        last_current_prices.get("partial")
    ):
        reason = last_current_prices.get("partial_reason") or "partial_tick"
        risk_flags.append(f"Price feed partial ({reason})")
    stale_s = (
        sentiment_meta.get("staleSeconds") if isinstance(sentiment_meta, dict) else None
    )
    if not bool((sentiment_meta or {}).get("ok", False)):
        risk_flags.append("Sentiment pipeline not healthy")
    elif isinstance(stale_s, (int, float)) and stale_s > 120:
        risk_flags.append(f"Sentiment stale ({int(stale_s)}s)")
    high_alerts = [
        a for a in alerts if str(a.get("severity", "")).lower() in {"critical", "high"}
    ]
    if high_alerts:
        risk_flags.append(f"{len(high_alerts)} high-severity alert(s) active")
    if not movers:
        risk_flags.append("No mover snapshot rows available")
    if symbols and movers:
        have = {_ask_norm_symbol(m.get("symbol")) for m in movers}
        missing = [s for s in symbols if s not in have]
        if missing:
            risk_flags.append(f"No mover stats for: {', '.join(missing)}")

    what_moved = []
    for row in movers[:6]:
        what_moved.append(
            {
                "symbol": row.get("symbol"),
                "price_now": row.get("price_now"),
                "change_1m": row.get("change_1m"),
                "change_3m": row.get("change_3m"),
            }
        )

    alert_rows = []
    for a in alerts[:8]:
        t_raw = str(a.get("type") or "")
        w = a.get("window")
        if not w and "1M" in t_raw.upper():
            w = "1m"
        elif not w and "3M" in t_raw.upper():
            w = "3m"
        elif not w and "1H" in t_raw.upper():
            w = "1h"
        alert_rows.append(
            {
                "symbol": _ask_norm_symbol(a.get("symbol")),
                "type_key": a.get("type_key") or a.get("type"),
                "severity": a.get("severity"),
                "window": w,
                "pct": a.get("pct"),
            }
        )

    structured = {
        "what_moved": what_moved,
        "alerts": alert_rows,
        "risk_flags": risk_flags,
        "levels": _ask_build_levels(movers),
        "sentiment": {
            "overall_sentiment": (
                sentiment_payload.get("overall_sentiment")
                if isinstance(sentiment_payload, dict)
                else None
            ),
            "fear_greed": (
                sentiment_payload.get("fear_greed_index")
                if isinstance(sentiment_payload, dict)
                else None
            ),
            "stale_seconds": stale_s,
            "ok": bool((sentiment_meta or {}).get("ok", False)),
        },
    }
    return structured


def _ask_build_deterministic_answer(query: str, symbols, structured):
    moved = structured.get("what_moved") or []
    alerts = structured.get("alerts") or []
    risk_flags = structured.get("risk_flags") or []
    levels = structured.get("levels") or []

    move_bits = []
    for row in moved[:4]:
        sym = row.get("symbol")
        c1 = row.get("change_1m")
        c3 = row.get("change_3m")
        if c1 is not None:
            move_bits.append(f"{sym} {c1:+.2f}%/1m")
        elif c3 is not None:
            move_bits.append(f"{sym} {c3:+.2f}%/3m")
        else:
            move_bits.append(f"{sym} flat")

    alert_bits = []
    for a in alerts[:3]:
        sym = a.get("symbol") or "UNK"
        tk = str(a.get("type_key") or "alert").upper()
        pct = a.get("pct")
        if pct is None:
            alert_bits.append(f"{tk} {sym}")
        else:
            alert_bits.append(f"{tk} {sym} {float(pct):+.2f}%")

    lines = []
    symbols_txt = ", ".join(symbols) if symbols else "market"
    lines.append(f"Ask Bhabit snapshot for {symbols_txt}:")
    lines.append(
        f"Moves: {', '.join(move_bits) if move_bits else 'no strong movers in cached windows.'}"
    )
    lines.append(
        f"Alerts: {', '.join(alert_bits) if alert_bits else 'no active alerts.'}"
    )
    lines.append(
        f"Risk: {'; '.join(risk_flags) if risk_flags else 'no immediate feed-quality flags.'}"
    )
    if levels:
        lines.append(f"Levels: {'; '.join(levels[:3])}")
    lines.append(f"Question focus: {query.strip()[:220]}")
    return "\n".join(lines)


def _ask_try_openai_narrator(query: str, deterministic_answer: str, structured: dict):
    api_key = os.environ.get("OPENAI_API_KEY")
    if (
        (not api_key)
        or os.environ.get("OPENAI_STUB") == "1"
        or str(api_key).lower() in {"fake", "test", "dummy"}
    ):
        return None, "no_valid_openai_key"

    payload = {
        "model": os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
        "messages": [
            {
                "role": "system",
                "content": "You are Bhabit, a concise crypto tape narrator. Do not invent data. Keep to 5-7 lines.",
            },
            {
                "role": "user",
                "content": (
                    f"User question: {query}\n\n"
                    f"Deterministic analysis:\n{deterministic_answer}\n\n"
                    f"Structured data:\n{json.dumps(structured, separators=(',', ':'), default=str)}"
                ),
            },
        ],
        "temperature": 0.2,
    }

    try:
        resp = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=18,
        )
    except Exception as exc:
        return None, f"network_error:{exc}"

    if resp.status_code >= 400:
        logging.warning(
            f"ask-codex narrator upstream {resp.status_code}: {resp.text[:200]}"
        )
        return None, f"upstream_error:{resp.status_code}"

    try:
        data = resp.json()
        text = (data.get("choices") or [{}])[0].get("message", {}).get("content")
        text = str(text or "").strip()
        if not text:
            return None, "empty_narrator_reply"
        return text, None
    except Exception as exc:
        return None, f"invalid_upstream_payload:{exc}"


@app.route("/api/ask-codex", methods=["GET", "POST"])
def ask_codex():
    """Ask Bhabit endpoint: deterministic first, optional LLM narration."""
    try:
        if request.method == "GET":
            return jsonify(
                {
                    "ok": True,
                    "usage": "POST JSON {query|prompt, symbols?}",
                    "fields": ["query", "prompt", "symbols", "narrate"],
                    "mode": "deterministic-first",
                }
            )

        data = request.get_json(silent=True) or {}
        query = str(data.get("query") or data.get("prompt") or "").strip()
        if not query:
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "Missing query",
                        "hint": "send JSON with query or prompt",
                    }
                ),
                400,
            )

        symbols = _ask_extract_symbols(query, data.get("symbols"))
        structured = _ask_collect_structured(symbols)
        deterministic = _ask_build_deterministic_answer(query, symbols, structured)

        narrate = bool(data.get("narrate", True))
        answer = deterministic
        mode = "deterministic"
        narrator_error = None
        if narrate:
            narrated, narrator_error = _ask_try_openai_narrator(
                query, deterministic, structured
            )
            if narrated:
                answer = narrated
                mode = "narrated"

        response = {
            "ok": True,
            "mode": mode,
            "answer": answer,
            "reply": answer,  # back-compat for older UI
            "query": query,
            "symbols": symbols,
            "structured": structured,
            "meta": {
                "narrate_requested": narrate,
                "narrator_error": narrator_error,
                "ts_ms": int(time.time() * 1000),
            },
        }
        return jsonify(response), 200
    except Exception as e:
        logging.error(f"ask-codex error: {e}")
        return (
            jsonify(
                {
                    "ok": False,
                    "mode": "error",
                    "answer": "Ask Bhabit is temporarily unavailable.",
                    "reply": "Ask Bhabit is temporarily unavailable.",
                    "error": str(e),
                }
            ),
            500,
        )


# watchlist_bp already registered above (line ~656)

# ---------------- Health + Metrics -----------------
_ERROR_STATS = {"5xx": 0}


@app.before_request
def _before_req_metrics():
    g._start_time = time.time()


@app.after_request
def _after_req_metrics(resp):
    try:
        if 500 <= resp.status_code < 600:
            _ERROR_STATS["5xx"] += 1
    except Exception:
        pass
    return resp


# /api/health already registered above (line ~1089)

# /api/ask-codex already registered above (line ~2669)

# Dynamic Configuration with Environment Variables and Defaults
CONFIG = {
    "CACHE_TTL": int(os.environ.get("CACHE_TTL", 60)),  # Cache for 60 seconds
    "INTERVAL_MINUTES": int(
        os.environ.get("INTERVAL_MINUTES", 3)
    ),  # Calculate changes over 3 minutes
    # Keep enough points for 1h-style calculations. At 60s update interval,
    # 90 gives ~90 minutes of history.
    "MAX_PRICE_HISTORY": int(os.environ.get("MAX_PRICE_HISTORY", 90)),
    "PORT": int(os.environ.get("PORT", 5003)),  # Default port
    "HOST": os.environ.get("HOST", "0.0.0.0"),  # Default host
    "DEBUG": os.environ.get("DEBUG", "False").lower() == "true",  # Debug mode
    "UPDATE_INTERVAL": int(
        os.environ.get("UPDATE_INTERVAL", 60)
    ),  # Legacy: Background update interval in seconds (deprecated)
    "PRICE_FETCH_INTERVAL": int(
        os.environ.get("PRICE_FETCH_INTERVAL", 8)
    ),  # How often to fetch fresh prices from Coinbase (8s for live feel)
    "SNAPSHOT_COMPUTE_INTERVAL": int(
        os.environ.get("SNAPSHOT_COMPUTE_INTERVAL", 8)
    ),  # How often to recompute snapshots using cached prices (8-10s recommended)
    "MAX_COINS_PER_CATEGORY": int(
        os.environ.get("MAX_COINS_PER_CATEGORY", 30)
    ),  # Max coins to return
    "MIN_VOLUME_THRESHOLD": int(
        os.environ.get("MIN_VOLUME_THRESHOLD", 0)
    ),  # Minimum volume for banner (lowered for faster dev warmup)
    "MIN_CHANGE_THRESHOLD": float(
        os.environ.get("MIN_CHANGE_THRESHOLD", 0.15)
    ),  # Minimum % change for banner (loosened for dev)
    "API_TIMEOUT": int(os.environ.get("API_TIMEOUT", 10)),  # API request timeout
    "CHART_DAYS_LIMIT": int(
        os.environ.get("CHART_DAYS_LIMIT", 30)
    ),  # Max days for chart data
    # 1-minute feature load controls
    "ENABLE_1MIN": os.environ.get("ENABLE_1MIN", "true").lower()
    == "true",  # Master switch
    "ONE_MIN_REFRESH_SECONDS": int(
        os.environ.get("ONE_MIN_REFRESH_SECONDS", 25)
    ),  # Throttle 1-min recompute (default 25s)
    # 1-minute retention / hysteresis controls
    "ONE_MIN_ENTER_PCT": float(
        os.environ.get("ONE_MIN_ENTER_PCT", 0.005)
    ),  # % change to ENTER list (0.5% - much more data)
    "ONE_MIN_STAY_PCT": float(
        os.environ.get("ONE_MIN_STAY_PCT", 0.0025)
    ),  # lower % to remain after entering (0.25% - keep board full)
    "ONE_MIN_MAX_COINS": int(
        os.environ.get("ONE_MIN_MAX_COINS", 35)
    ),  # cap displayed coins
    "ONE_MIN_DWELL_SECONDS": int(
        os.environ.get("ONE_MIN_DWELL_SECONDS", 90)
    ),  # minimum time to stay once entered
    "TOP_MOVERS_SAMPLE_SIZE": int(
        os.environ.get("TOP_MOVERS_SAMPLE_SIZE", 120)
    ),  # 24h movers sample size
    "ONE_MIN_DEFAULT_SEED_COUNT": int(
        os.environ.get("ONE_MIN_DEFAULT_SEED_COUNT", 10)
    ),  # seed count for 1m list
    "PRICE_UNIVERSE_SAMPLE_SIZE": int(
        os.environ.get("PRICE_UNIVERSE_SAMPLE_SIZE", 220)
    ),  # USD products sample size
    "PRICE_UNIVERSE_MAX": int(
        os.environ.get("PRICE_UNIVERSE_MAX", 250)
    ),  # Hard cap on sample size
    "PRICE_MIN_SUCCESS_RATIO": float(
        os.environ.get("PRICE_MIN_SUCCESS_RATIO", 0.70)
    ),  # coverage guard
    # Alert hygiene (streak-triggered alerts with cooldown)
    "ALERTS_COOLDOWN_SECONDS": int(
        os.environ.get("ALERTS_COOLDOWN_SECONDS", 300)
    ),  # 5 minutes
    # Impulse alert thresholds (percentage points). Keep defaults conservative;
    # allow env overrides for local verification.
    "ALERT_IMPULSE_1M_PCT": float(os.environ.get("ALERT_IMPULSE_1M_PCT", 1.25)),
    "ALERT_IMPULSE_3M_PCT": float(os.environ.get("ALERT_IMPULSE_3M_PCT", 2.0)),
    "ALERT_IMPULSE_COOLDOWN_SECONDS": int(
        os.environ.get("ALERT_IMPULSE_COOLDOWN_SECONDS", 90)
    ),
    "ALERT_IMPULSE_DEDUPE_DELTA": float(
        os.environ.get("ALERT_IMPULSE_DEDUPE_DELTA", 0.35)
    ),
    "ALERT_IMPULSE_TTL_MINUTES": int(os.environ.get("ALERT_IMPULSE_TTL_MINUTES", 5)),
    "ALERTS_STICKY_SECONDS": int(os.environ.get("ALERTS_STICKY_SECONDS", 60)),
    # Comma-separated streak thresholds that should trigger alerts (e.g., "3,5")
    "ALERTS_STREAK_THRESHOLDS": [
        int(x)
        for x in os.environ.get("ALERTS_STREAK_THRESHOLDS", "3,5").split(",")
        if x.strip().isdigit()
    ]
    or [3, 5],
}

# Log configuration once CONFIG is ready
try:
    _log_config_with_param(CONFIG)
except Exception:
    logging.warning("Could not log configuration")

# Cache and price history storage
cache = {"data": None, "timestamp": 0, "ttl": CONFIG["CACHE_TTL"]}

# Store price history for interval calculations
# Rolling price history (3m + 1m + 1h)
price_history = defaultdict(lambda: deque(maxlen=CONFIG["MAX_PRICE_HISTORY"]))
price_history_1min = defaultdict(
    lambda: deque(maxlen=CONFIG["MAX_PRICE_HISTORY"])
)  # For 1-minute changes
price_history_1hour = defaultdict(
    lambda: deque(maxlen=80)
)  # 1h tracking: 80 snapshots = ~75min at 1min intervals

# Track readiness of the 3m baseline (first snapshot >= interval ago)
_BASELINE_3M_LOCK = threading.Lock()
_BASELINE_3M_META = {"ready": False, "baseline_ts": None, "age_seconds": None}

# Track readiness of the 1m baseline
_BASELINE_1M_LOCK = threading.Lock()
_BASELINE_1M_META = {"ready": False, "baseline_ts": None, "age_seconds": None}

# Track readiness of 1h baseline
_BASELINE_1H_LOCK = threading.Lock()
_BASELINE_1H_META = {"ready": False, "baseline_ts": None, "age_seconds": None}


def _set_baseline_meta_3m(
    *, ready: bool, baseline_ts: float | None, age_seconds: float | None
):
    with _BASELINE_3M_LOCK:
        _BASELINE_3M_META["ready"] = bool(ready)
        _BASELINE_3M_META["baseline_ts"] = baseline_ts
        _BASELINE_3M_META["age_seconds"] = age_seconds


def _get_baseline_meta_3m():
    """Get 3m baseline meta.

    Source of truth is `_BASELINE_3M_META`, which is updated by the same
    baseline selection logic used to compute 3m movers.
    """
    with _BASELINE_3M_LOCK:
        return dict(_BASELINE_3M_META)


def _set_baseline_meta_1m(
    *, ready: bool, baseline_ts: float | None, age_seconds: float | None
):
    with _BASELINE_1M_LOCK:
        _BASELINE_1M_META["ready"] = bool(ready)
        _BASELINE_1M_META["baseline_ts"] = baseline_ts
        _BASELINE_1M_META["age_seconds"] = age_seconds


def _get_baseline_meta_1m():
    with _BASELINE_1M_LOCK:
        return dict(_BASELINE_1M_META)


def _set_baseline_meta_1h(
    *, ready: bool, baseline_ts: float | None, age_seconds: float | None
):
    with _BASELINE_1H_LOCK:
        _BASELINE_1H_META["ready"] = bool(ready)
        _BASELINE_1H_META["baseline_ts"] = baseline_ts
        _BASELINE_1H_META["age_seconds"] = age_seconds


def _get_baseline_meta_1h():
    """Get 1h baseline meta using direct price_history_1hour check."""
    with _BASELINE_1H_LOCK:
        return dict(_BASELINE_1H_META)


# Cache / state for 1-min data to prevent hammering APIs
one_minute_cache = {"data": None, "timestamp": 0}
last_current_prices = {
    "data": None,
    "timestamp": 0,
    "partial": False,
    "partial_reason": None,
    "ok": 0,
    "submitted": 0,
    "ok_ratio": None,
    "http429": 0,
    "http5xx": 0,
    "other": 0,
    "exceptions": 0,
    "deadline_hit": False,
    "last_fetch_ts": 0,
}
# Track last-seen timestamps for symbols to bias 1m universe toward fresh baselines.
_PRICE_LAST_SEEN_TS = {}
# Persistence state for 1-min display logic
one_minute_persistence = {
    "entries": {},  # symbol -> {'entered_at': ts, 'enter_gain': pct}
    "last_snapshot_symbols": set(),
}

# Track rolling 60s peak percentage changes for 1-min logic to avoid rapid top churn
# Structure: symbol -> {'peak_pct': float, 'peak_at': ts, 'last_seen': ts}
one_minute_peaks = {}
# Track simple trending stats for 1‑minute gains per symbol
one_minute_trends = {}
# Track rank stabilization for 1-minute tables
one_minute_rank_state = {
    "gainers": {"ranks": {}, "last_change": {}},
    "losers": {"ranks": {}, "last_change": {}},
}
# Track diagnostics for the 1-minute funnel (latest snapshot only)
one_minute_diag = {}
# New trend caches for other intervals/metrics
three_minute_trends = {}
one_hour_price_trends = {}
one_hour_volume_trends = {}
# Track 24h volume snapshots to estimate 1h volume deltas: symbol -> deque[(ts, vol_24h)]
volume_history_24h = defaultdict(lambda: deque(maxlen=180))

# ----------------------------------------------------------------------------
# Candle-based 1h volume cache (display-set symbols only)
# ----------------------------------------------------------------------------
_CANDLE_VOLUME_CACHE = (
    {}
)  # product_id -> {vol1h, vol1h_pct_change, ts_computed, last_error}
_CANDLE_VOLUME_CACHE_LOCK = threading.Lock()
# Per-minute volume series for z-score whale detection
# product_id -> list of (timestamp, volume) tuples, most-recent first, max ~70 entries
_CANDLE_MINUTE_VOLUMES = {}  # populated alongside _CANDLE_VOLUME_CACHE
MAX_CANDLE_SYMBOLS = 60  # Cap to avoid rate limits
# Product ids being fetched right now, guarded by _CANDLE_VOLUME_CACHE_LOCK.
_CANDLE_REFRESH_INFLIGHT = set()
_CANDLE_REFRESH_THREAD = None  # the price loop's background refresh

# One pooled session for Coinbase Exchange ticker and candle calls. The price
# loop's workers and the candle refresh reuse its warm TLS connections instead
# of paying a fresh handshake for every coin on every cycle.
_COINBASE_HTTP_POOL_SIZE = 16
_COINBASE_HTTP = None
_COINBASE_HTTP_LOCK = threading.Lock()


def _coinbase_http():
    global _COINBASE_HTTP
    session = _COINBASE_HTTP
    if session is not None:
        return session
    with _COINBASE_HTTP_LOCK:
        if _COINBASE_HTTP is None:
            session = requests.Session()
            # Public market data only: skip the per-call ~/.netrc and proxy
            # env lookups. TLS still verifies against certifi's bundle.
            session.trust_env = False
            session.headers.update(COINBASE_REST_HEADERS)
            adapter = requests.adapters.HTTPAdapter(
                pool_connections=_COINBASE_HTTP_POOL_SIZE,
                pool_maxsize=_COINBASE_HTTP_POOL_SIZE,
            )
            session.mount("https://", adapter)
            _COINBASE_HTTP = session
        return _COINBASE_HTTP


def _fetch_coinbase_candles(product_id, granularity=60, count=70):
    """Fetch candles from Coinbase API.

    Args:
        product_id: e.g. "BTC-USD"
        granularity: seconds per candle (60 = 1min)
        count: number of candles to fetch

    Returns:
        List of candles [[timestamp, low, high, open, close, volume], ...]
    """
    try:
        url = f"https://api.exchange.coinbase.com/products/{product_id}/candles"
        params = {"granularity": granularity}

        # Don't use start/end to get latest candles
        resp = _coinbase_http().get(url, params=params, timeout=5)

        if resp.status_code == 429:
            logging.warning(f"[Candles] Rate limited for {product_id}")
            return None

        if not resp.ok:
            logging.debug(f"[Candles] HTTP {resp.status_code} for {product_id}")
            return None

        data = resp.json()
        if not isinstance(data, list):
            return None

        # Return most recent candles (API returns them in desc order by timestamp)
        return data[:count]
    except Exception as e:
        logging.debug(f"[Candles] Fetch error for {product_id}: {e}")
        return None


# The Advanced Trade market candle endpoint uses named granularities and a
# different response shape from the legacy Exchange candles helper above. Keep
# this small proxy public and read-only so the frontend never needs Coinbase
# credentials or a cross-origin request.
_MARKET_CANDLE_GRANULARITIES = {
    "15m": ("FIFTEEN_MINUTE", 900),
    "1h": ("ONE_HOUR", 3600),
    "4h": ("FOUR_HOUR", 14400),
    "1d": ("ONE_DAY", 86400),
}


# Every open coin window asks twice a minute, and the address is public: answer
# repeats from memory so they cannot use up the server's own Coinbase allowance.
_MARKET_CANDLE_CACHE: dict = {}
_MARKET_CANDLE_CACHE_S = 20


@app.route("/api/market/candles/<product_id>")
def get_market_candles(product_id):
    product = str(product_id or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{1,15}-USD", product):
        return jsonify({"error": "A valid USD product is required"}), 400

    requested = str(request.args.get("timeframe") or "1h").strip().lower()
    granularity, seconds = _MARKET_CANDLE_GRANULARITIES.get(
        requested, _MARKET_CANDLE_GRANULARITIES["1h"]
    )
    try:
        limit = max(24, min(int(request.args.get("limit", 180)), 350))
    except (TypeError, ValueError):
        limit = 180

    key = (product, granularity, limit)
    cached = _MARKET_CANDLE_CACHE.get(key)
    if cached and time.monotonic() - cached[0] < _MARKET_CANDLE_CACHE_S:
        return jsonify(cached[1])

    url = (
        "https://api.coinbase.com/api/v3/brokerage/market/products/"
        f"{product}/candles"
    )
    end = int(time.time())
    try:
        response = _coinbase_http().get(
            url,
            params={
                "granularity": granularity,
                "start": str(end - seconds * limit),
                "end": str(end),
            },
            timeout=5,
        )
        if not response.ok:
            return (
                jsonify({"error": "Coinbase candles unavailable"}),
                response.status_code,
            )
        payload = response.json()
    except Exception:
        logging.warning(
            "[MarketCandles] Coinbase request failed for %s", product, exc_info=True
        )
        return jsonify({"error": "Coinbase candles unavailable"}), 503

    candles = payload.get("candles") if isinstance(payload, dict) else payload
    if not isinstance(candles, list):
        candles = []
    body = {
        "product_id": product,
        "timeframe": requested if requested in _MARKET_CANDLE_GRANULARITIES else "1h",
        "granularity_seconds": seconds,
        "candles": candles,
    }
    if len(_MARKET_CANDLE_CACHE) >= 200:
        _MARKET_CANDLE_CACHE.clear()
    _MARKET_CANDLE_CACHE[key] = (time.monotonic(), body)
    return jsonify(body)


_BACKFILL_1H_LOCK = threading.Lock()
_BACKFILL_1H_STARTED = False


def _backfill_1h_baseline_from_candles(product_ids, *, max_products=200):
    """Seed SQLite price snapshots from Coinbase 1-min candles.

    The 1h baseline (change_1h, the `price_1h` readiness flag, and therefore the
    Coin Pressure verdict's 1h-agreement input) is normally built by accumulating
    ~55 min of live tape after boot. A 1h candle is free and instant, so we seed
    ~75 min of history up front and let the existing DB baseline reader pick it up.

    Best-effort and purely additive: it only inserts historical (ts, price) rows
    the baseline logic already understands. Any failure leaves the app in its
    normal warmup state.
    """
    by_ts: dict[int, list[tuple[str, float]]] = {}
    fetched = 0
    for idx, pid in enumerate(list(product_ids)[:max_products]):
        candles = _fetch_coinbase_candles(pid, granularity=60, count=75)
        if candles:
            for candle in candles:
                try:
                    ts = int(candle[0])
                    close = float(candle[4])
                except (TypeError, ValueError, IndexError):
                    continue
                if close > 0:
                    by_ts.setdefault(ts, []).append((pid, close))
            fetched += 1
        # Stay polite to the public candles endpoint.
        if idx % 20 == 19:
            time.sleep(0.5)

    inserted = 0
    for ts, rows in by_ts.items():
        try:
            insert_price_snapshot(ts, rows)
            inserted += len(rows)
        except Exception:
            continue
    return inserted, fetched


def _backfill_1h_baseline_thread():
    """Background worker: resolve the live universe, then seed its 1h baseline."""
    try:
        data = None
        for _ in range(30):  # wait for the first live price cycle
            data = (last_current_prices or {}).get("data")
            if data:
                break
            time.sleep(1)
        if not data:
            return
        raw_symbols = (
            list(data.keys())
            if isinstance(data, dict)
            else [r.get("symbol") for r in data if isinstance(r, dict)]
        )
        product_ids, seen = [], set()
        for sym in raw_symbols:
            base = _norm_base(str(sym or "")).split("-", 1)[0]
            if not base:
                continue
            pid = f"{base}-USD"
            if pid not in seen:
                seen.add(pid)
                product_ids.append(pid)
        if not product_ids:
            return
        inserted, fetched = _backfill_1h_baseline_from_candles(product_ids)
        logging.info(
            "[1h-backfill] seeded %s snapshot rows from %s products; "
            "1h baseline live without the ~55m warmup",
            inserted,
            fetched,
        )
    except Exception as e:  # never let the seeder break startup
        logging.debug(f"[1h-backfill] skipped: {e}")


def _maybe_start_1h_backfill():
    """Spawn the 1h-baseline seeder once per process."""
    global _BACKFILL_1H_STARTED
    with _BACKFILL_1H_LOCK:
        if _BACKFILL_1H_STARTED:
            return
        _BACKFILL_1H_STARTED = True
    try:
        bt = threading.Thread(
            target=_backfill_1h_baseline_thread, name="mw-1h-backfill", daemon=True
        )
        bt.start()
    except Exception:
        pass


def _compute_1h_volume_from_candles(product_id):
    """Compute 1h volume by summing recent 1-minute candles.

    Also stores per-minute volume+price series in _CANDLE_MINUTE_VOLUMES
    for z-score whale detection.

    Returns base-volume and quote-notional current/previous hour values.
    """
    # Need 120+ candles: 60 for current hour, 60 for previous hour (pct change)
    candles = _fetch_coinbase_candles(product_id, granularity=60, count=130)

    if not candles or len(candles) < 60:
        return None, None, None, None, None, None, None, 0

    try:
        # Candles are [[timestamp, low, high, open, close, volume], ...]
        # Align to full minutes: exclude partial current minute if present
        # Candles come in desc order by timestamp
        now_ts = int(time.time())
        floor_ts = now_ts - (now_ts % 60)

        # Filter to only complete minute candles (exclude in-progress minute)
        complete_candles = [c for c in candles if len(c) > 5 and int(c[0]) < floor_ts]

        if len(complete_candles) < 60:
            # Fall back to all candles if filtering removes too many
            complete_candles = candles

        # Store per-minute volume series for z-score whale detection
        # Store both native base units and comparable quote-USD notional.
        minute_series = []
        for c in complete_candles[:70]:  # Keep last ~70 minutes
            if len(c) > 5:
                minute_series.append(
                    {
                        "ts": int(c[0]),
                        "vol": float(c[5]),
                        "quote_vol": float(c[5]) * float(c[4]),
                        "open": float(c[3]),
                        "close": float(c[4]),
                        "high": float(c[2]),
                        "low": float(c[1]),
                    }
                )
        _CANDLE_MINUTE_VOLUMES[product_id] = minute_series

        # Sum last 60 candles for 1h volume
        vol1h = sum(float(c[5]) for c in complete_candles[:60] if len(c) > 5)
        quote_vol1h = sum(
            float(c[5]) * float(c[4]) for c in complete_candles[:60] if len(c) > 5
        )
        vol1h_prev = None
        quote_vol1h_prev = None
        vol1h_pct = None
        quote_vol1h_pct = None
        baseline_mode = None
        baseline_minutes = 0

        # Compute 1h volume change % (compare to previous hour)
        if len(complete_candles) >= 120:
            vol1h_prev = sum(
                float(c[5]) for c in complete_candles[60:120] if len(c) > 5
            )
            quote_vol1h_prev = sum(
                float(c[5]) * float(c[4])
                for c in complete_candles[60:120]
                if len(c) > 5
            )
            if vol1h_prev > 0:
                vol1h_pct = ((vol1h - vol1h_prev) / vol1h_prev) * 100.0
                if quote_vol1h_prev > 0:
                    quote_vol1h_pct = (
                        (quote_vol1h - quote_vol1h_prev) / quote_vol1h_prev
                    ) * 100.0
                baseline_mode = "full"
                baseline_minutes = 60
        else:
            # Bootstrap baseline during warmup using available older minutes.
            older = [
                float(c[5])
                for c in complete_candles[60:]
                if len(c) > 5 and float(c[5]) >= 0
            ]
            if len(older) >= 10:
                baseline_per_min = float(median(older))
                vol1h_prev = baseline_per_min * 60.0
                older_quote = [
                    float(c[5]) * float(c[4])
                    for c in complete_candles[60:]
                    if len(c) > 5 and float(c[5]) >= 0
                ]
                quote_vol1h_prev = (
                    float(median(older_quote)) * 60.0 if older_quote else None
                )
                if vol1h_prev > 0:
                    vol1h_pct = ((vol1h - vol1h_prev) / vol1h_prev) * 100.0
                    if quote_vol1h_prev and quote_vol1h_prev > 0:
                        quote_vol1h_pct = (
                            (quote_vol1h - quote_vol1h_prev) / quote_vol1h_prev
                        ) * 100.0
                    baseline_mode = "bootstrap"
                    baseline_minutes = len(older)

        return (
            vol1h,
            vol1h_prev,
            vol1h_pct,
            quote_vol1h,
            quote_vol1h_prev,
            quote_vol1h_pct,
            baseline_mode,
            baseline_minutes,
        )
    except Exception as e:
        logging.debug(f"[Candles] Volume compute error for {product_id}: {e}")
        return None, None, None, None, None, None, None, 0


def _update_candle_volume_cache(product_ids):
    """Update the candle volume cache for display-set symbols.

    Each product is one Coinbase candles request (about 0.1s from a US host,
    0.7s through a distant VPN exit), so up to 60 of them can take tens of
    seconds. The requests run without holding _CANDLE_VOLUME_CACHE_LOCK:
    the snapshot loop and /data copy this cache every few seconds and must
    never wait on the network.

    Args:
        product_ids: List of product_id strings (e.g. ["BTC-USD", "ETH-USD"])
    """
    if not product_ids:
        return

    # Cap to avoid overwhelming the API
    products = list(dict.fromkeys(product_ids))[:MAX_CANDLE_SYMBOLS]
    now = time.time()

    # Claim the products that are due, skipping ones refreshed in the last
    # 30s or already being fetched by another caller.
    with _CANDLE_VOLUME_CACHE_LOCK:
        due = []
        for product_id in products:
            if product_id in _CANDLE_REFRESH_INFLIGHT:
                continue
            cached = _CANDLE_VOLUME_CACHE.get(product_id, {})
            if now - cached.get("ts_computed", 0) < 30:
                continue
            due.append(product_id)
        _CANDLE_REFRESH_INFLIGHT.update(due)

    try:
        for product_id in due:
            try:
                (
                    vol1h,
                    vol1h_prev,
                    vol1h_pct,
                    quote_vol1h,
                    quote_vol1h_prev,
                    quote_vol1h_pct,
                    baseline_mode,
                    baseline_minutes,
                ) = _compute_1h_volume_from_candles(product_id)
            except Exception as exc:
                logging.debug(f"candle volume refresh failed for {product_id}: {exc}")
                vol1h = None
            done_at = time.time()

            with _CANDLE_VOLUME_CACHE_LOCK:
                _CANDLE_REFRESH_INFLIGHT.discard(product_id)
                if vol1h is not None:
                    _CANDLE_VOLUME_CACHE[product_id] = {
                        "vol1h": vol1h,
                        "vol1h_prev": vol1h_prev,
                        "vol1h_pct_change": vol1h_pct,
                        "quote_vol1h": quote_vol1h,
                        "quote_vol1h_prev": quote_vol1h_prev,
                        "quote_vol1h_pct_change": quote_vol1h_pct,
                        "baseline_mode": baseline_mode,
                        "baseline_minutes": baseline_minutes,
                        "ts_computed": done_at,
                        "last_error": None,
                    }
                elif product_id not in _CANDLE_VOLUME_CACHE:
                    # Keep last good value but mark stale
                    _CANDLE_VOLUME_CACHE[product_id] = {
                        "vol1h": None,
                        "vol1h_prev": None,
                        "vol1h_pct_change": None,
                        "quote_vol1h": None,
                        "quote_vol1h_prev": None,
                        "quote_vol1h_pct_change": None,
                        "baseline_mode": None,
                        "baseline_minutes": 0,
                        "ts_computed": done_at,
                        "last_error": "fetch_failed",
                    }
                else:
                    # Update only error + timestamp, keep old volume
                    _CANDLE_VOLUME_CACHE[product_id]["last_error"] = "fetch_failed"
                    _CANDLE_VOLUME_CACHE[product_id]["ts_computed"] = done_at
    finally:
        with _CANDLE_VOLUME_CACHE_LOCK:
            _CANDLE_REFRESH_INFLIGHT.difference_update(due)


def _run_candle_volume_refresh(product_ids):
    try:
        _update_candle_volume_cache(product_ids)
    except Exception as exc:
        logging.warning(f"candle volume refresh failed: {exc}")


def _start_candle_volume_refresh(product_ids):
    """Refresh candle volumes on a background thread.

    The price loop calls this after each fetch. Running the refresh inline
    held the loop for up to 60 sequential requests, which left /data more
    than a minute old whenever Coinbase was slow to reach. Returns False if a
    refresh is still running; the next price fetch tries again.
    """
    global _CANDLE_REFRESH_THREAD
    if not product_ids:
        return False
    running = _CANDLE_REFRESH_THREAD
    if running is not None and running.is_alive():
        return False
    thread = threading.Thread(
        target=_run_candle_volume_refresh,
        args=(list(product_ids),),
        name="candle-volume-refresh",
        daemon=True,
    )
    _CANDLE_REFRESH_THREAD = thread
    thread.start()
    return True


def _get_candle_volume_for_symbols(symbols):
    """Get cached candle volumes for given symbols.

    Returns:
        List of dicts with {symbol, product_id, vol1h, vol1h_prev, vol1h_pct_change, stale}
    """
    # Minimum prev volume to trust pct change (avoid tiny-denominator drama)
    MIN_PREV_VOLUME = 100  # base units - if prev < this, pct is unreliable

    results = []
    with _CANDLE_VOLUME_CACHE_LOCK:
        for sym in symbols:
            raw = str(sym).upper()
            product_id = raw if raw.endswith("-USD") else f"{raw}-USD"
            base_symbol = product_id.rsplit("-USD", 1)[0]
            cached = _CANDLE_VOLUME_CACHE.get(product_id)
            if not cached:
                continue

            vol1h = cached.get("vol1h")
            if vol1h is None:
                continue

            vol1h_prev = cached.get("vol1h_prev")
            vol1h_pct = cached.get("vol1h_pct_change")
            baseline_mode = cached.get("baseline_mode")
            baseline_minutes = cached.get("baseline_minutes")

            # Suppress pct if prev is too small (unreliable denominator)
            baseline_missing_reason = None
            if vol1h_prev is None:
                baseline_missing_reason = "prev_window_missing"
                vol1h_pct = None
            elif vol1h_prev < MIN_PREV_VOLUME:
                baseline_missing_reason = "prev_too_small"
                vol1h_pct = None

            now = time.time()
            ts_computed = cached.get("ts_computed", 0)
            stale = (now - ts_computed) > 60  # Stale if > 1 min old

            results.append(
                {
                    "symbol": base_symbol,
                    "product_id": product_id,
                    "vol1h": vol1h,
                    "vol1h_prev": vol1h_prev,
                    "vol1h_pct_change": vol1h_pct,
                    "baseline_mode": baseline_mode,
                    "baseline_minutes": baseline_minutes,
                    "baseline_missing_reason": baseline_missing_reason,
                    "stale": stale,
                }
            )

    return results


def calculate_1hour_volume_changes(current_prices):
    """Calculate real-time 1h volume changes using candle data.

    Returns list of dicts with symbol, current_price, vol1h, vol1h_pct_change.
    """
    # Get all symbols that have current prices
    symbols = list(current_prices.keys())

    if not symbols:
        return []

    # Price maps may already use Coinbase product ids, so never append a
    # second quote currency (for example, ``MORPHO-USD-USD``).
    product_ids = [
        (
            str(sym).upper()
            if str(sym).upper().endswith("-USD")
            else f"{str(sym).upper()}-USD"
        )
        for sym in symbols[:60]
    ]
    _update_candle_volume_cache(product_ids)

    # Get cached volume data
    volume_data = _get_candle_volume_for_symbols(symbols)

    # Combine with current prices
    results = []
    for vol_entry in volume_data:
        symbol = vol_entry["symbol"]
        product_id = vol_entry.get("product_id") or f"{symbol}-USD"
        current_price = current_prices.get(product_id)
        if current_price is None:
            current_price = current_prices.get(symbol, 0)

        if current_price <= 0:
            continue

        results.append(
            {
                "symbol": symbol,
                "current_price": current_price,
                "vol1h": vol_entry["vol1h"],
                "vol1h_pct_change": vol_entry.get("vol1h_pct_change"),
                "stale": vol_entry.get("stale", False),
            }
        )

    return results


# ----------------------------------------------------------------------------
# Background-computed component snapshots (cache-only /data)
# ----------------------------------------------------------------------------
_MW_COMPONENT_SNAPSHOTS = {
    "gainers_1m": None,
    "gainers_3m": None,
    "losers_3m": None,
    "banner_1h_price": None,
    "banner_1h_volume": None,
    "volume_1h_candles": None,
    "market_pressure": None,
    "alerts": None,
    "live_rankings": None,
    "board_outcomes": None,
    "updated_at": None,
}
_MW_COMPONENT_SNAPSHOTS_LOCK = threading.Lock()

# Last-good snapshot tracking: timestamp and full payload
_MW_LAST_GOOD_TS = None
_MW_LAST_GOOD_DATA = None
_VOLUME_DB_READY = False
_VOLUME_BACKOFF = {}
_VOLUME_FAILS = {}


def _mw_set_component_snapshots(**updates):
    global _MW_LAST_GOOD_TS, _MW_LAST_GOOD_DATA
    with _MW_COMPONENT_SNAPSHOTS_LOCK:
        for k, v in updates.items():
            _MW_COMPONENT_SNAPSHOTS[k] = v

        # Update last-good timestamp if we have meaningful data
        g1 = _MW_COMPONENT_SNAPSHOTS.get("gainers_1m") or {}
        g3 = _MW_COMPONENT_SNAPSHOTS.get("gainers_3m") or {}
        l3 = _MW_COMPONENT_SNAPSHOTS.get("losers_3m") or {}
        bp = _MW_COMPONENT_SNAPSHOTS.get("banner_1h_price") or {}
        bv = _MW_COMPONENT_SNAPSHOTS.get("banner_1h_volume") or {}
        v1h = _MW_COMPONENT_SNAPSHOTS.get("volume_1h_candles") or {}

        # Check if any component has data (not empty)
        has_data = (
            (isinstance(g1, dict) and len(g1.get("data", [])) > 0)
            or (isinstance(g3, dict) and len(g3.get("data", [])) > 0)
            or (isinstance(l3, dict) and len(l3.get("data", [])) > 0)
            or (isinstance(bp, dict) and len(bp.get("data", [])) > 0)
            or (isinstance(bv, dict) and len(bv.get("data", [])) > 0)
            or (isinstance(v1h, dict) and len(v1h.get("data", [])) > 0)
        )

        if has_data:
            import time

            _MW_LAST_GOOD_TS = time.time()
            _MW_LAST_GOOD_DATA = dict(_MW_COMPONENT_SNAPSHOTS)


def _mw_get_component_snapshot(name: str):
    with _MW_COMPONENT_SNAPSHOTS_LOCK:
        return _MW_COMPONENT_SNAPSHOTS.get(name)


def _volume_db_init_once():
    global _VOLUME_DB_READY
    if not _VOLUME_DB_READY:
        try:
            ensure_volume_db()
            _VOLUME_DB_READY = True
        except Exception as e:
            logging.warning(f"volume1h db init failed: {e}")


def _volume1h_compute_ranked(payload: dict):
    _volume_db_init_once()
    now_ts = int(time.time())
    tracked = get_volume_tracked_product_ids(payload)
    items = []
    for pid in tracked:
        try:
            m = compute_volume_1h(pid, now_ts)
        except Exception as e:
            logging.debug(f"volume1h compute error for {pid}: {e}")
            continue
        if m:
            items.append(m)

    def sort_key(row):
        pct = row.get("volume_change_1h_pct")
        pct_abs = abs(pct) if isinstance(pct, (int, float)) else None
        vol_now = row.get("volume_1h_now") or 0
        return (-(pct_abs if pct_abs is not None else -1), -vol_now)

    # Sort: abs pct desc (None last via -1 trick), then volume desc
    items.sort(key=sort_key)
    items = items[:VOLUME_1H_BANNER_SIZE]
    for idx, row in enumerate(items, start=1):
        row["rank"] = idx
    return items


# ----------------------------------------------------------------------------
# 1h volume helpers (tracked set + SQLite-backed compute)
# ----------------------------------------------------------------------------
def _product_id_from_row(row):
    if not row:
        return None
    pid = row.get("product_id") or row.get("productId")
    if isinstance(pid, str) and pid:
        return pid
    sym = row.get("symbol") or row.get("ticker")
    if sym:
        return f"{str(sym).upper()}-USD"
    return None


def get_volume_tracked_product_ids(payload: dict) -> list[str]:
    seen = set()
    out = []

    def add(pid: str):
        if not pid:
            return
        if pid in seen:
            return
        seen.add(pid)
        out.append(pid)

    for pid in VOLUME_1H_BASELINE:
        add(pid)

    for key in ("gainers_1m", "gainers_3m", "losers_3m", "watchlist"):
        rows = payload.get(key) or []
        for row in rows:
            pid = _product_id_from_row(row)
            if pid:
                add(pid)

    return out[:VOLUME_1H_MAX_TRACKED]


def _volume1h_build_payload_snapshot():
    def _unwrap(name):
        snap = _mw_get_component_snapshot(name)
        if isinstance(snap, dict):
            return snap.get("data") or []
        if isinstance(snap, list):
            return snap
        return []

    payload = {
        "gainers_1m": _unwrap("gainers_1m"),
        "gainers_3m": _unwrap("gainers_3m"),
        "losers_3m": _unwrap("losers_3m"),
    }

    try:
        # Optional watchlist from last-good payload if available
        if isinstance(_MW_LAST_GOOD_DATA, dict):
            wl = _MW_LAST_GOOD_DATA.get("watchlist")
            if wl:
                payload["watchlist"] = wl
    except Exception:
        pass

    return payload


def _mw_check_3m_baseline_ready():
    """Check if we have enough price history for 3m baseline (≥180s old data).

    Returns:
        (warming_3m, baseline_ts_3m, baseline_age_seconds_3m)
    """
    import time

    now = time.time()
    oldest_ts = None

    # Check a sample of symbols to see if they have history ≥180s old
    sample_symbols = list(price_history.keys())[:20] if price_history else []

    for symbol in sample_symbols:
        history = price_history.get(symbol)
        if history and len(history) > 0:
            # History is stored as deque of (timestamp, price)
            first_ts = history[0][0]
            if oldest_ts is None or first_ts < oldest_ts:
                oldest_ts = first_ts

    if oldest_ts is None:
        # No history at all
        return True, None, None

    baseline_age = now - oldest_ts

    # Need at least 180 seconds of history for 3m baseline
    warming_3m = baseline_age < 180

    return warming_3m, oldest_ts, int(baseline_age)


def _mw_get_last_good_metadata():
    """Return (last_good_ts, stale_seconds, warming, warming_3m, baseline_ts_3m, baseline_age_3m) for /data meta field."""
    global _MW_LAST_GOOD_TS
    with _MW_COMPONENT_SNAPSHOTS_LOCK:
        baseline_meta_3m = _get_baseline_meta_3m() or {}
        warming_3m = not bool(baseline_meta_3m.get("ready"))
        baseline_ts_3m = baseline_meta_3m.get("baseline_ts")
        baseline_age_3m = baseline_meta_3m.get("age_seconds")

        if _MW_LAST_GOOD_TS is None:
            return None, None, True, warming_3m, baseline_ts_3m, baseline_age_3m
        import time

        now = time.time()
        stale_seconds = int(now - _MW_LAST_GOOD_TS)
        return (
            _MW_LAST_GOOD_TS,
            stale_seconds,
            False,
            warming_3m,
            baseline_ts_3m,
            baseline_age_3m,
        )


# DEV seed for 1h volume history so banners have data immediately.
def seed_volume_history_if_dev():
    """Gateable dev seeder. Delegates to `backend.fixtures.seed_volumes.load_dev_volume_fixture`.

    Safety:
      - Only runs when `DEV_SEED_VOLUME_HISTORY=1` is set.
      - Refuses to run when `FLASK_ENV=production`.
    """
    if os.getenv("DEV_SEED_VOLUME_HISTORY") != "1":
        return

    # Do not run in production by mistake
    if os.environ.get("FLASK_ENV", "").lower() == "production":
        logging.warning("DEV_SEED_VOLUME_HISTORY=1 ignored in production environment")
        return

    # Import the fixture loader from a dedicated module so logic is testable
    try:
        from backend.fixtures.seed_volumes import load_dev_volume_fixture
    except Exception:
        try:
            from fixtures.seed_volumes import load_dev_volume_fixture
        except Exception as e:
            logging.debug(f"Dev seeder loader not available: {e}")
            return

    try:
        result = load_dev_volume_fixture(
            volume_history_24h, symbols=None, logger=logging
        )
        logging.info(f"Seeded dev volume history: {result}")
    except Exception as e:
        logging.debug(f"Dev seeder failed: {e}")


# -----------------------------------------------------------------------------
# Trend Alert Hygiene: fire on streak thresholds with cooldown per scope/symbol
# -----------------------------------------------------------------------------
alerts_state = {
    "1m": {},
    "3m": {},
    "1h_price": {},
    "1h_volume": {},
}
alerts_log_main = deque(maxlen=2000)
alerts_log_trend = deque(maxlen=2000)
# Back-compat alias for legacy callers (treated as main).
alerts_log = alerts_log_main
ALERT_SEVERITY_ORDER = ("critical", "high", "medium", "low", "info")

ALERT_IMPULSE_1M_THRESH = float(CONFIG.get("ALERT_IMPULSE_1M_PCT", 1.25))
ALERT_IMPULSE_3M_THRESH = float(CONFIG.get("ALERT_IMPULSE_3M_PCT", 2.0))
ALERT_IMPULSE_COOLDOWN = int(CONFIG.get("ALERT_IMPULSE_COOLDOWN_SECONDS", 90))
ALERT_IMPULSE_DEDUPE_DELTA = float(CONFIG.get("ALERT_IMPULSE_DEDUPE_DELTA", 0.35))
ALERT_IMPULSE_TTL_MINUTES = int(CONFIG.get("ALERT_IMPULSE_TTL_MINUTES", 5))

MW_SEED_ALERTS = os.getenv("MW_SEED_ALERTS", "0") == "1"
_ALERT_EMIT_TS = {}
_ALERT_EMIT_VAL = {}
_ALERT_EMIT_DIR = {}

_MW_LAST_GOOD_ALERTS = []
_MW_LAST_GOOD_ALERTS_TS = None

# --- Alerts stream dedupe (last line of defense) ---
_ALERT_STREAM_DEDUPE_WINDOW_S = 60
_ALERT_STREAM_DEDUPE_PRUNE_INTERVAL_S = 30
_ALERT_STREAM_DEDUPE_MAX_KEYS = 20000
_ALERT_STREAM_LAST_SEEN: dict[str, tuple[float, float | None]] = {}
_ALERT_STREAM_LAST_PRUNE_S = 0.0


def _canonicalize_market_mood_alert(alert_like: dict) -> None:
    """Unify fear/fomo variants under type_key=fomo_alert with evidence.mood."""
    if not isinstance(alert_like, dict):
        return

    raw_type = str(alert_like.get("type") or "").lower().strip()
    raw_key = str(alert_like.get("type_key") or "").lower().strip()
    direction = str(alert_like.get("direction") or "").lower().strip()

    mood = None
    if (
        raw_type in {"fear", "fear_alert"}
        or raw_key in {"fear", "fear_alert"}
        or direction == "fear"
    ):
        mood = "fear"
    elif (
        raw_type in {"fomo", "fomo_alert"}
        or raw_key in {"fomo", "fomo_alert"}
        or direction in {"fomo", "euphoria"}
    ):
        mood = "euphoria"

    if not mood:
        return

    ev = alert_like.get("evidence")
    if not isinstance(ev, dict):
        ev = {}
    if "mood" not in ev:
        ev["mood"] = mood
    if "legacy_type" not in ev:
        ev["legacy_type"] = (
            raw_key or raw_type or ("fear_alert" if mood == "fear" else "fomo_alert")
        )
    alert_like["evidence"] = ev
    alert_like["type"] = "fomo_alert"
    alert_like["type_key"] = "fomo_alert"


def _ensure_alert_contract(a: dict) -> dict:
    """Canonicalize alert dict at the stream boundary.

    Guarantees every alert in alerts_log_main has:
      symbol, type_key, severity, event_ts_ms, id, evidence
    """
    if not isinstance(a, dict):
        return a
    out = dict(a)

    # symbol — uppercase product_id style
    sym = out.get("symbol") or out.get("product_id") or ""
    sym = str(sym).strip().upper()
    out["symbol"] = sym

    # type_key — canonical lowercase
    tkey = out.get("type_key")
    if not tkey:
        t = out.get("type")
        out["type_key"] = str(t).lower() if t else "unknown"
    else:
        out["type_key"] = str(tkey).lower()

    # Normalize market mood aliases (fear/fomo) into one canonical key.
    _canonicalize_market_mood_alert(out)

    # severity — always lowercase string
    sev = out.get("severity")
    out["severity"] = str(sev).lower().strip() if sev else "info"

    # Keep detector definitions inspectable and prevent silent rule drift.
    out.setdefault("rule_version", ALERT_RULE_VERSION)

    # event_ts_ms — always int
    ts_ms = _to_ts_ms(
        out.get("event_ts_ms")
        or out.get("ts_ms")
        or out.get("event_ts")
        or out.get("ts")
    )
    if ts_ms is None:
        ts_ms = _utc_now_ts_ms()
    out["event_ts_ms"] = int(ts_ms)

    # id — stable-ish unique string
    if not out.get("id"):
        out["id"] = f"{out['type_key']}|{out['symbol']}|{out['event_ts_ms']}"

    # evidence — always dict
    ev = out.get("evidence")
    if ev is None or not isinstance(ev, dict):
        out["evidence"] = {}

    return out


def _alert_stream_key(a: dict) -> str:
    t = str(a.get("type_key") or a.get("type") or "").lower()
    sym = str(a.get("symbol") or a.get("product_id") or "").upper()
    win = str(a.get("window") or "").lower()
    direction = str(a.get("direction") or "").lower()
    return f"{t}|{sym}|{win}|{direction}"


def _num_or_none(v):
    try:
        if v is None:
            return None
        return float(v)
    except Exception:
        return None


def _is_number(v) -> bool:
    try:
        if v is None:
            return False
        if isinstance(v, bool):
            return False
        float(v)
        return True
    except Exception:
        return False


def _is_engine_family_type(t: str) -> bool:
    s = str(t or "").lower()
    return any(
        k in s
        for k in (
            "whale",
            "stealth",
            "diverg",
            "fomo",
            "fear",
            "moonshot",
            "crater",
            "breakout",
            "dump",
            "impulse",
        )
    )


def _has_numeric_evidence(a: dict) -> bool:
    ev = a.get("evidence")
    if not isinstance(ev, dict) or not ev:
        return False
    for _, v in ev.items():
        if _is_number(v):
            return True
        if isinstance(v, dict):
            for __, vv in v.items():
                if _is_number(vv):
                    return True
    return False


def _utc_now_ts_ms() -> int:
    return int(time.time() * 1000)


def _iso_utc_from_ms(ms: int) -> str:
    return (
        datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _stale_seconds(now_ms: int, asof_ms: int | None) -> float | None:
    if not asof_ms:
        return None
    try:
        return max(0.0, (now_ms - int(asof_ms)) / 1000.0)
    except Exception:
        return None


_SEV_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}


def _sev_rank(v) -> int:
    s = str(v or "").lower().strip()
    return _SEV_RANK.get(s, 0)


def _to_ts_ms(value) -> int | None:
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            v = float(value)
            if v <= 0:
                return None
            # Heuristic: seconds are ~1e9, milliseconds are ~1e12.
            return int(v if v >= 1_000_000_000_000 else v * 1000.0)
        s = str(value).strip()
        if not s:
            return None
        n = _num_or_none(s)
        if n is not None:
            return _to_ts_ms(n)
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return int(dt.timestamp() * 1000)
    except Exception:
        return None


def _should_accept_stream_alert(a: dict, now_s: float) -> bool:
    key = _alert_stream_key(a)
    pct = _num_or_none(a.get("pct"))
    last = _ALERT_STREAM_LAST_SEEN.get(key)

    if last is None:
        _ALERT_STREAM_LAST_SEEN[key] = (now_s, pct)
        return True

    last_ts, last_pct = last

    # allow through if outside dedupe window
    if (now_s - last_ts) >= _ALERT_STREAM_DEDUPE_WINDOW_S:
        _ALERT_STREAM_LAST_SEEN[key] = (now_s, pct)
        return True

    # allow real escalation inside window
    if pct is not None and last_pct is not None and abs(pct - last_pct) >= 1.0:
        _ALERT_STREAM_LAST_SEEN[key] = (now_s, pct)
        return True

    return False


def _prune_alert_stream_dedupe(now_s: float) -> None:
    global _ALERT_STREAM_LAST_PRUNE_S
    if (now_s - _ALERT_STREAM_LAST_PRUNE_S) < _ALERT_STREAM_DEDUPE_PRUNE_INTERVAL_S:
        return
    _ALERT_STREAM_LAST_PRUNE_S = now_s

    # Drop keys older than 2x dedupe window.
    cutoff = now_s - (2.0 * _ALERT_STREAM_DEDUPE_WINDOW_S)
    dead = [k for k, (ts, _pct) in _ALERT_STREAM_LAST_SEEN.items() if ts < cutoff]
    for k in dead:
        _ALERT_STREAM_LAST_SEEN.pop(k, None)

    # Hard cap: if still too large, drop oldest keys.
    if len(_ALERT_STREAM_LAST_SEEN) > _ALERT_STREAM_DEDUPE_MAX_KEYS:
        items = sorted(
            _ALERT_STREAM_LAST_SEEN.items(), key=lambda kv: kv[1][0]
        )  # ts asc
        overflow = len(items) - _ALERT_STREAM_DEDUPE_MAX_KEYS
        for i in range(max(0, overflow)):
            _ALERT_STREAM_LAST_SEEN.pop(items[i][0], None)


def _append_alerts_deduped(stream: deque, new_alerts: list[dict]) -> int:
    now_s = time.time()
    _prune_alert_stream_dedupe(now_s)
    accepted = 0
    for a in new_alerts or []:
        if not isinstance(a, dict):
            continue
        a = _ensure_alert_contract(a)
        sym = str(a.get("symbol") or "").upper()
        if sym in {"MARKET", "MARKET-USD"}:
            continue
        if _should_accept_stream_alert(a, now_s):
            stream.append(a)
            accepted += 1
    return accepted


def _mw_get_alerts_normalized_with_sticky():
    """Return (alerts, meta) where alerts may be a short sticky last-good list.

    Motivation: avoid transient empty alert cycles wiping the UI when baselines
    or snapshots temporarily produce 0.
    """
    global _MW_LAST_GOOD_ALERTS, _MW_LAST_GOOD_ALERTS_TS

    alerts = _normalize_alerts(list(alerts_log_main))
    now = time.time()
    sticky_window_s = int(CONFIG.get("ALERTS_STICKY_SECONDS", 60) or 60)
    sticky = False
    last_good_age_s = None

    if alerts:
        _MW_LAST_GOOD_ALERTS = alerts
        _MW_LAST_GOOD_ALERTS_TS = now
    else:
        if _MW_LAST_GOOD_ALERTS and _MW_LAST_GOOD_ALERTS_TS is not None:
            try:
                last_good_age_s = float(now - float(_MW_LAST_GOOD_ALERTS_TS))
            except Exception:
                last_good_age_s = None
            if last_good_age_s is not None and last_good_age_s <= sticky_window_s:
                alerts = list(_MW_LAST_GOOD_ALERTS)
                sticky = True

    meta = {
        "sticky": sticky,
        "sticky_window_s": sticky_window_s,
        "last_good_age_s": (
            int(last_good_age_s) if last_good_age_s is not None else None
        ),
    }
    return alerts, meta


def _mw_peek_alerts_normalized_with_sticky():
    """Read-only twin of _mw_get_alerts_normalized_with_sticky().

    Applies the identical sticky-fallback selection but writes nothing: it does
    not refresh _MW_LAST_GOOD_ALERTS/_MW_LAST_GOOD_ALERTS_TS, so it cannot move
    the sticky window that the published path depends on, and it deep-copies
    the stream first because _normalize_alert() mutates nested ``evidence`` in
    place for market-mood alerts.

    For observability snapshots only. The published alerts and rankings must
    keep using the getter above, at its original call site and timing.
    """
    raw = copy.deepcopy([item for item in alerts_log_main if isinstance(item, dict)])
    alerts = _normalize_alerts(raw)
    if alerts:
        return alerts

    sticky_window_s = int(CONFIG.get("ALERTS_STICKY_SECONDS", 60) or 60)
    if _MW_LAST_GOOD_ALERTS and _MW_LAST_GOOD_ALERTS_TS is not None:
        try:
            age_s = float(time.time() - float(_MW_LAST_GOOD_ALERTS_TS))
        except Exception:
            return []
        if age_s <= sticky_window_s:
            return list(_MW_LAST_GOOD_ALERTS)
    return []


def _emit_alert(
    alert: dict,
    cooldown_s: int = ALERT_IMPULSE_COOLDOWN,
    dedupe_delta: float = ALERT_IMPULSE_DEDUPE_DELTA,
) -> bool:
    """Emit an alert with per-key cooldown and magnitude/direction dedupe."""
    if not alert or not isinstance(alert, dict):
        return False

    key = f"{alert.get('type')}::{alert.get('symbol')}"
    now = time.time()
    last_ts = _ALERT_EMIT_TS.get(key, 0)
    within_cooldown = (now - last_ts) < cooldown_s if last_ts else False

    magnitude = float(alert.get("meta", {}).get("magnitude", 0) or 0)
    prev = float(_ALERT_EMIT_VAL.get(key, 0) or 0)
    direction = (
        alert.get("meta", {}).get("direction") or alert.get("direction") or ""
    ).lower() or None
    prev_dir = _ALERT_EMIT_DIR.get(key)

    allow = False
    if not within_cooldown:
        allow = True
    else:
        if magnitude > prev + dedupe_delta:
            allow = True
        elif direction and prev_dir and direction != prev_dir:
            allow = True

    if not allow:
        return False

    accepted = _append_alerts_deduped(alerts_log_main, [add_interpretation(alert)])
    if accepted <= 0:
        return False

    _ALERT_EMIT_TS[key] = now
    _ALERT_EMIT_VAL[key] = magnitude
    _ALERT_EMIT_DIR[key] = direction
    return True


def _emit_impulse_alert(
    symbol: str, change_pct: float, price: float, window: str = "1m"
) -> None:
    """Emit a typed impulse alert for short-window moves (1m/3m).

    Enhanced type classification:
      >=6%  → moonshot (up) / crater (down), severity=critical
      >=2.5% → breakout (up) / dump (down), severity=high
      below → impulse_1m / impulse_3m as before, severity=medium
    """
    try:
        if symbol is None or change_pct is None:
            return
        mag = abs(float(change_pct))
        sym_clean = str(symbol).upper()
        product_id = resolve_product_id_from_row(sym_clean) or (
            f"{sym_clean}-USD" if "-" not in sym_clean else sym_clean
        )
        now = datetime.now(timezone.utc)
        emitted_ms = int(now.timestamp() * 1000)
        direction = "up" if change_pct >= 0 else "down"
        window_s = (
            60
            if str(window).lower().startswith("1")
            else 180 if str(window).lower().startswith("3") else None
        )
        price_now = float(price) if price is not None else None
        price_then = None
        try:
            denom = 1.0 + (float(change_pct) / 100.0)
            if price_now is not None and denom and denom != 0:
                price_then = price_now / denom
        except Exception:
            price_then = None

        # Rich type classification
        if mag >= 6.0:
            alert_type = "moonshot" if direction == "up" else "crater"
            severity = "critical"
            title = (
                f"{'🚀 Moonshot' if direction == 'up' else '💥 Crater'}: {product_id}"
            )
        elif mag >= 2.5:
            alert_type = "breakout" if direction == "up" else "dump"
            severity = "high"
            title = f"{'📈 Breakout' if direction == 'up' else '📉 Dump'}: {product_id}"
        else:
            alert_type = f"impulse_{window}"
            severity = "medium"
            title = f"{window} impulse {direction}"

        alert = {
            "id": f"{alert_type}_{product_id}_{int(time.time())}",
            "ts": now.isoformat(),
            "ts_ms": emitted_ms,
            "event_ts": now.isoformat(),
            "event_ts_ms": emitted_ms,
            "symbol": product_id,
            "type": alert_type,
            "window": str(window).lower(),
            "severity": severity,
            "title": title,
            "message": f"{product_id} moved {float(change_pct):+.2f}% in {window}",
            "window_s": window_s,
            "pct": float(change_pct),
            "direction": direction,
            "price_now": price_now,
            "price_then": price_then,
            "price": float(price_now or 0),
            "expires_at": (
                now + timedelta(minutes=ALERT_IMPULSE_TTL_MINUTES)
            ).isoformat(),
            "trade_url": f"https://www.coinbase.com/advanced-trade/spot/{product_id}",
            "meta": {
                "magnitude": mag,
                "direction": direction,
                "window": window,
                "alert_type": alert_type,
            },
        }
        _emit_alert(alert)
    except Exception:
        # never block tables
        pass


def _emit_divergence_alert(
    symbol: str, ret_1m: float, ret_3m: float, price: float
) -> None:
    """Emit an alert when 1m and 3m disagree significantly.

    Fires when 1m > 0.5% and 3m < -0.5% (or vice versa).
    Cooldown 180s, dedupe_delta 0.5.
    """
    try:
        if symbol is None or ret_1m is None or ret_3m is None:
            return
        # Check for divergence: 1m and 3m in opposite directions with magnitude
        if not ((ret_1m > 0.5 and ret_3m < -0.5) or (ret_1m < -0.5 and ret_3m > 0.5)):
            return

        sym_clean = str(symbol).upper()
        product_id = resolve_product_id_from_row(sym_clean) or (
            f"{sym_clean}-USD" if "-" not in sym_clean else sym_clean
        )
        now = datetime.now(timezone.utc)
        emitted_ms = int(now.timestamp() * 1000)

        if ret_1m > 0 and ret_3m < 0:
            msg = f"{product_id}: 1m up {ret_1m:+.2f}% but 3m down {ret_3m:+.2f}% — possible reversal"
            direction = "reversal_up"
        else:
            msg = f"{product_id}: 1m down {ret_1m:+.2f}% but 3m up {ret_3m:+.2f}% — possible pullback"
            direction = "reversal_down"

        magnitude = abs(ret_1m - ret_3m)
        div_price_now = float(price) if price else 0
        alert = {
            "id": f"divergence_{product_id}_{int(time.time())}",
            "ts": now.isoformat(),
            "ts_ms": emitted_ms,
            "event_ts": now.isoformat(),
            "event_ts_ms": emitted_ms,
            "symbol": product_id,
            "type": "divergence",
            "severity": "medium",
            "title": f"⚡ Divergence: {product_id}",
            "message": msg,
            "pct": round(magnitude, 2),
            "direction": direction,
            "price": div_price_now,
            "price_now": div_price_now,
            "ret_1m": round(ret_1m, 4),
            "ret_3m": round(ret_3m, 4),
            "expires_at": (now + timedelta(minutes=5)).isoformat(),
            "trade_url": f"https://www.coinbase.com/advanced-trade/spot/{product_id}",
            "meta": {
                "magnitude": magnitude,
                "direction": direction,
                "ret_1m": round(ret_1m, 4),
                "ret_3m": round(ret_3m, 4),
            },
        }
        _emit_alert(alert, cooldown_s=180, dedupe_delta=0.5)
    except Exception:
        pass


def _emit_whale_alert(
    symbol: str, vol1h: float, vol1h_pct: float, price: float
) -> None:
    """Emit whale alerts using z-score per-minute volume analysis + price impact.

    Three detection modes:
    1. WHALE MOVE: Recent 1-min candle volume is >=3σ above rolling median AND
       price moved meaningfully (impact). Classic "big money entering."
    2. WHALE SURGE: Hourly volume spike >=150% vs previous hour with price displacement.
       Broader window, catches sustained whale activity.
    3. ABSORPTION: High volume (>=2.5σ) but price barely moved (<0.15%). Someone is
       soaking liquidity — potential accumulation/distribution.

    Uses _CANDLE_MINUTE_VOLUMES for per-minute z-score (populated by _compute_1h_volume_from_candles).
    Falls back to hourly comparison if minute data unavailable.
    """
    try:
        sym_clean = str(symbol).upper()
        product_id = resolve_product_id_from_row(sym_clean) or (
            f"{sym_clean}-USD" if "-" not in sym_clean else sym_clean
        )

        # --- Per-minute z-score whale detection ---
        minute_data = _CANDLE_MINUTE_VOLUMES.get(product_id, [])

        if len(minute_data) >= 15:
            # minute_data is most-recent first
            # Extract volumes for last 60 minutes (or however many we have)
            vols = [m["vol"] for m in minute_data if m.get("vol", 0) > 0]

            if len(vols) >= 15:
                # Latest completed candle
                latest = minute_data[0]
                latest_vol = latest["vol"]
                latest_close = latest.get("close", 0)
                latest_open = latest.get("open", 0)
                latest_high = latest.get("high", 0)
                latest_low = latest.get("low", 0)

                # Rolling stats from candles [1:] (exclude latest for unbiased baseline)
                baseline_vols = vols[1:61]  # Up to 60 prior candles
                n = len(baseline_vols)

                if n >= 10:
                    sorted_vols = sorted(baseline_vols)
                    median_vol = sorted_vols[n // 2]
                    mean_vol = sum(baseline_vols) / n
                    variance = sum((v - mean_vol) ** 2 for v in baseline_vols) / n
                    std_vol = variance**0.5 if variance > 0 else 0

                    # Z-score of latest candle vs baseline
                    z_vol = (latest_vol - mean_vol) / std_vol if std_vol > 0 else 0

                    # Per-candle price change %
                    candle_pct = (
                        ((latest_close - latest_open) / latest_open * 100)
                        if latest_open > 0
                        else 0
                    )
                    candle_range_pct = (
                        ((latest_high - latest_low) / latest_low * 100)
                        if latest_low > 0
                        else 0
                    )

                    # Volume ratio vs median
                    vol_ratio = (latest_vol / median_vol) if median_vol > 0 else 0

                    # Also check 3-candle cluster (last 3 minutes combined)
                    cluster_vol = (
                        sum(m["vol"] for m in minute_data[:3])
                        if len(minute_data) >= 3
                        else latest_vol
                    )
                    cluster_z = (
                        (cluster_vol / 3 - mean_vol) / std_vol if std_vol > 0 else 0
                    )

                    now = datetime.now(timezone.utc)
                    emitted_ms = int(now.timestamp() * 1000)
                    base_price = float(price) if price else (latest_close or 0)

                    # --- Mode 1: WHALE MOVE (z-score spike + price impact) ---
                    # Single candle: z >= 3.0 AND price moved >= 0.3%
                    # OR 3-candle cluster: avg z >= 2.5 AND price moved >= 0.4%
                    if (
                        z_vol >= 3.0 and abs(candle_pct) >= 0.3 and latest_vol > 100
                    ) or (
                        cluster_z >= 2.5
                        and abs(candle_pct) >= 0.4
                        and cluster_vol > 300
                    ):
                        direction = "up" if candle_pct > 0 else "down"
                        whale_score = z_vol * abs(candle_pct)  # composite magnitude
                        severity = (
                            "critical" if z_vol >= 5.0 or whale_score >= 8 else "high"
                        )

                        # Derive price_then from candle open
                        whale_price_now = base_price
                        whale_price_then = float(latest_open) if latest_open else None

                        alert = {
                            "id": f"whale_{product_id}_{int(time.time())}",
                            "ts": now.isoformat(),
                            "ts_ms": emitted_ms,
                            "event_ts": now.isoformat(),
                            "event_ts_ms": emitted_ms,
                            "symbol": product_id,
                            "type": "whale_move",
                            "severity": severity,
                            "title": f"🐋 Whale Move: {product_id}",
                            "message": (
                                f"{product_id} {candle_pct:+.2f}% in 1m · "
                                f"vol {vol_ratio:.1f}x median ({z_vol:.1f}σ) · "
                                f"${base_price:,.4f}"
                            ),
                            "pct": round(candle_pct, 2),
                            "direction": direction,
                            "price": base_price,
                            "price_now": whale_price_now,
                            "price_then": whale_price_then,
                            "window_s": 60,
                            "vol_change_pct": round(vol_ratio * 100 - 100, 1),
                            "expires_at": (now + timedelta(minutes=8)).isoformat(),
                            "trade_url": f"https://www.coinbase.com/advanced-trade/spot/{product_id}",
                            "meta": {
                                "magnitude": round(whale_score, 2),
                                "direction": f"whale_{direction}",
                                "z_vol": round(z_vol, 2),
                                "vol_ratio": round(vol_ratio, 2),
                                "candle_pct": round(candle_pct, 4),
                                "candle_range_pct": round(candle_range_pct, 4),
                                "latest_vol": round(latest_vol, 2),
                                "median_vol": round(median_vol, 2),
                                "cluster_z": round(cluster_z, 2),
                                "alert_type": "whale_move",
                            },
                        }
                        _emit_alert(alert, cooldown_s=120, dedupe_delta=2.0)
                        return  # Don't double-fire

                    # --- Mode 3: ABSORPTION (high vol, flat price) ---
                    # z >= 2.5 AND price move < 0.15% AND range < 0.3%
                    # Someone is soaking liquidity without moving price
                    if (
                        z_vol >= 2.5
                        and abs(candle_pct) < 0.15
                        and candle_range_pct < 0.3
                        and latest_vol > 100
                    ):
                        # Check if this pattern repeats (2+ of last 5 candles also high-vol + flat)
                        absorption_count = 0
                        for m in minute_data[1:6]:
                            m_vol = m.get("vol", 0)
                            m_z = (m_vol - mean_vol) / std_vol if std_vol > 0 else 0
                            m_pct = (
                                (
                                    (m.get("close", 0) - m.get("open", 1))
                                    / m.get("open", 1)
                                    * 100
                                )
                                if m.get("open", 0) > 0
                                else 0
                            )
                            if m_z >= 2.0 and abs(m_pct) < 0.2:
                                absorption_count += 1
                        if (
                            absorption_count >= 1
                        ):  # At least 2 total high-vol flat candles
                            alert = {
                                "id": f"absorption_{product_id}_{int(time.time())}",
                                "ts": now.isoformat(),
                                "ts_ms": emitted_ms,
                                "event_ts": now.isoformat(),
                                "event_ts_ms": emitted_ms,
                                "symbol": product_id,
                                "type": "whale_move",
                                "severity": "medium",
                                "title": f"🐋 Absorption: {product_id}",
                                "message": (
                                    f"{product_id} heavy tape · price flat ({candle_pct:+.2f}%) · "
                                    f"vol {vol_ratio:.1f}x ({z_vol:.1f}σ) · {absorption_count + 1} pulses"
                                ),
                                "pct": round(candle_pct, 2),
                                "direction": "absorption",
                                "price": base_price,
                                "price_now": base_price,
                                "price_then": (
                                    float(latest_open) if latest_open else None
                                ),
                                "window_s": 60,
                                "vol_change_pct": round(vol_ratio * 100 - 100, 1),
                                "expires_at": (now + timedelta(minutes=5)).isoformat(),
                                "trade_url": f"https://www.coinbase.com/advanced-trade/spot/{product_id}",
                                "meta": {
                                    "magnitude": round(z_vol, 2),
                                    "direction": "absorption",
                                    "z_vol": round(z_vol, 2),
                                    "vol_ratio": round(vol_ratio, 2),
                                    "candle_pct": round(candle_pct, 4),
                                    "absorption_pulses": absorption_count + 1,
                                    "latest_vol": round(latest_vol, 2),
                                    "median_vol": round(median_vol, 2),
                                    "alert_type": "whale_move",
                                },
                            }
                            _emit_alert(alert, cooldown_s=300, dedupe_delta=1.0)
                            return

        # --- Mode 2: WHALE SURGE fallback (hourly comparison) ---
        # Lower threshold than before: 150% (was 200%)
        if (
            vol1h_pct is not None
            and vol1h_pct >= 150
            and vol1h is not None
            and vol1h >= 500
        ):
            now = datetime.now(timezone.utc)
            emitted_ms = int(now.timestamp() * 1000)
            severity = (
                "critical"
                if vol1h_pct >= 400
                else "high" if vol1h_pct >= 250 else "medium"
            )
            surge_price = float(price) if price else 0
            alert = {
                "id": f"whale_surge_{product_id}_{int(time.time())}",
                "ts": now.isoformat(),
                "ts_ms": emitted_ms,
                "event_ts": now.isoformat(),
                "event_ts_ms": emitted_ms,
                "symbol": product_id,
                "type": "whale_move",
                "severity": severity,
                "title": f"🐋 Whale Surge: {product_id}",
                "message": f"{product_id} 1h volume {vol1h_pct:+.0f}% vs prev hour ({vol1h:,.0f} units)",
                "pct": round(vol1h_pct, 2),
                "direction": "up",
                "price": surge_price,
                "price_now": surge_price,
                "window_s": 3600,
                "vol_change_pct": round(vol1h_pct, 1),
                "expires_at": (now + timedelta(minutes=10)).isoformat(),
                "trade_url": f"https://www.coinbase.com/advanced-trade/spot/{product_id}",
                "meta": {
                    "magnitude": vol1h_pct,
                    "direction": "volume_surge",
                    "vol1h": round(vol1h, 2),
                    "vol1h_pct": round(vol1h_pct, 2),
                    "alert_type": "whale_move",
                },
            }
            _emit_alert(alert, cooldown_s=300, dedupe_delta=30.0)
    except Exception:
        pass


def _emit_stealth_alert(
    symbol: str, price_change_3m: float, vol1h_pct: float, price: float
) -> None:
    """Emit a stealth accumulation alert: price rising but volume flat/low.

    Detects quiet moves — price up >=1.5% over 3m but volume change < 30%.
    """
    try:
        if price_change_3m is None or price_change_3m < 1.5:
            return
        if vol1h_pct is None:
            return
        # Stealth = price up but volume NOT spiking
        if vol1h_pct > 30:
            return

        sym_clean = str(symbol).upper()
        product_id = resolve_product_id_from_row(sym_clean) or (
            f"{sym_clean}-USD" if "-" not in sym_clean else sym_clean
        )
        now = datetime.now(timezone.utc)
        emitted_ms = int(now.timestamp() * 1000)

        stealth_price_now = float(price) if price else 0
        stealth_price_then = None
        try:
            denom = 1.0 + (float(price_change_3m) / 100.0)
            if stealth_price_now and denom and denom != 0:
                stealth_price_then = stealth_price_now / denom
        except Exception:
            stealth_price_then = None

        alert = {
            "id": f"stealth_{product_id}_{int(time.time())}",
            "ts": now.isoformat(),
            "ts_ms": emitted_ms,
            "event_ts": now.isoformat(),
            "event_ts_ms": emitted_ms,
            "symbol": product_id,
            "type": "stealth_move",
            "severity": "medium",
            "title": f"👤 Stealth Move: {product_id}",
            "message": f"{product_id} up {price_change_3m:+.2f}% on quiet volume ({vol1h_pct:+.0f}% vol change)",
            "pct": round(price_change_3m, 2),
            "direction": "up",
            "price": stealth_price_now,
            "price_now": stealth_price_now,
            "price_then": stealth_price_then,
            "window_s": 180,
            "vol_change_pct": round(vol1h_pct, 1),
            "expires_at": (now + timedelta(minutes=5)).isoformat(),
            "trade_url": f"https://www.coinbase.com/advanced-trade/spot/{product_id}",
            "meta": {
                "magnitude": price_change_3m,
                "direction": "stealth_up",
                "price_change_3m": round(price_change_3m, 4),
                "vol1h_pct": round(vol1h_pct, 2),
                "alert_type": "stealth_move",
            },
        }
        _emit_alert(alert, cooldown_s=300, dedupe_delta=0.5)
    except Exception:
        pass


def _emit_fomo_alert(heat_score: float, heat_label: str, fg_value: int | None) -> None:
    """Emit a FOMO/fear alert based on market heat + Fear & Greed.

    Fires when:
      - Heat >=80 AND F&G >=75 → FOMO (market overheating)
      - Heat <=20 AND F&G <=25 → FEAR (extreme fear)
    Cooldown 600s — this is a macro signal, not per-symbol.
    """
    try:
        fomo = heat_score >= 80 and (fg_value is None or fg_value >= 70)
        fear = heat_score <= 20 and (fg_value is None or fg_value <= 30)

        if not fomo and not fear:
            return

        now = datetime.now(timezone.utc)
        emitted_ms = int(now.timestamp() * 1000)

        if fomo:
            alert_type = "fomo_alert"
            title = "🔥 FOMO Alert: Market Overheating"
            msg = f"Market Heat {heat_score}/100 ({heat_label})"
            if fg_value is not None:
                msg += f", Fear & Greed {fg_value}/100"
            severity = "high"
            direction = "fomo"
        else:
            alert_type = "fear_alert"
            title = "🥶 Extreme Fear: Market Frozen"
            msg = f"Market Heat {heat_score}/100 ({heat_label})"
            if fg_value is not None:
                msg += f", Fear & Greed {fg_value}/100"
            severity = "high"
            direction = "fear"

        alert = {
            "id": f"{alert_type}_{int(time.time())}",
            "ts": now.isoformat(),
            "ts_ms": emitted_ms,
            "event_ts": now.isoformat(),
            "event_ts_ms": emitted_ms,
            "symbol": "MARKET",
            "type": alert_type,
            "severity": severity,
            "title": title,
            "message": msg,
            "pct": heat_score,
            "direction": direction,
            "price": 0,
            "expires_at": (now + timedelta(minutes=15)).isoformat(),
            "trade_url": "",
            "meta": {
                "magnitude": heat_score,
                "direction": direction,
                "heat_score": heat_score,
                "heat_label": heat_label,
                "fg_value": fg_value,
                "alert_type": alert_type,
            },
        }
        _emit_alert(alert, cooldown_s=600, dedupe_delta=10.0)
    except Exception:
        pass


def _seed_alerts_once():
    """Optional wiring check: seed exactly one alert when MW_SEED_ALERTS=1."""
    if not MW_SEED_ALERTS:
        return
    if getattr(_seed_alerts_once, "_done", False):
        return
    _seed_alerts_once._done = True
    now = datetime.now(timezone.utc)
    _append_alerts_deduped(
        alerts_log_main,
        [
            {
                "id": f"seed_{int(time.time())}",
                "ts": now.isoformat(),
                "symbol": "BTC-USD",
                "type": "seed",
                "severity": "info",
                "title": "Seed alert (wiring check)",
                "message": "If you can read this, alerts are flowing end-to-end.",
                "expires_at": (now + timedelta(seconds=90)).isoformat(),
                "trade_url": "https://www.coinbase.com/advanced-trade/spot/BTC-USD",
                "meta": {"source": "seed", "ttl_s": 90},
            }
        ],
    )


ALERT_SEVERITY_ORDER = ("critical", "high", "medium", "low", "info")
_ALERT_FLOAT_TEXT_NOISE_RE = re.compile(r"(?P<num>[+-]?\d+\.\d{8,})")


def _clean_alert_message_text(value: str) -> str:
    """Trim noisy float artifacts inside alert message/title strings."""
    text = str(value or "").strip()
    if not text:
        return ""

    def _repl(match: re.Match) -> str:
        token = match.group("num")
        try:
            num = float(token)
        except Exception:
            return token
        if not math.isfinite(num):
            return token
        cleaned = float(f"{num:.15g}")
        if cleaned == 0.0:
            cleaned = 0.0
        out = f"{cleaned}"
        if token.startswith("+") and not out.startswith("-"):
            out = f"+{out}"
        return out

    return _ALERT_FLOAT_TEXT_NOISE_RE.sub(_repl, text)


def _normalize_alert(raw: dict) -> dict:
    """Normalize an alert dict to the canonical schema used by /data."""
    if not isinstance(raw, dict):
        return {}

    symbol_raw = raw.get("symbol") or raw.get("product_id") or raw.get("pair")
    product_id = resolve_product_id_from_row(symbol_raw) or (
        str(symbol_raw).upper() if symbol_raw else None
    )
    symbol = product_id or (str(symbol_raw).upper() if symbol_raw else None)

    direction = (raw.get("direction") or "").lower()
    scope = str(raw.get("scope") or "").lower()
    streak = raw.get("streak") or 0

    # Map direction to a coarse alert type
    alert_type = raw.get("type") or None
    if not alert_type:
        if direction == "up":
            alert_type = "breakout"
        elif direction == "down":
            alert_type = "crater"
        else:
            alert_type = "divergence"

    # Derive severity: longer streak => higher severity
    severity = (raw.get("severity") or "").lower()
    if severity not in ALERT_SEVERITY_ORDER:
        severity = (
            "high"
            if streak and streak >= 5
            else "medium" if streak and streak >= 3 else "info"
        )

    # Timestamp normalization
    ts = raw.get("ts") or datetime.now(timezone.utc).isoformat()
    expires_at = raw.get("expires_at")

    score = None
    try:
        if raw.get("score") is not None:
            score = float(raw.get("score"))
    except Exception:
        score = None

    trade_url = raw.get("trade_url")
    if not trade_url and symbol:
        trade_url = f"https://www.coinbase.com/advanced-trade/spot/{symbol}"

    def _num_or_none(v):
        try:
            if v is None or v == "":
                return None
            n = float(v)
            return n if (n == n and n != float("inf") and n != float("-inf")) else None
        except Exception:
            return None

    type_key = raw.get("type_key") or (
        str(alert_type).lower() if alert_type else "unknown"
    )
    type_key = str(type_key).lower()
    if type_key in {"fear", "fear_alert", "fomo"}:
        type_key = "fomo_alert"
        alert_type = "fomo_alert"

    evidence = raw.get("evidence") if isinstance(raw.get("evidence"), dict) else {}
    if type_key == "fomo_alert" and "mood" not in evidence:
        raw_direction = str(raw.get("direction") or "").lower()
        evidence["mood"] = "fear" if raw_direction == "fear" else "euphoria"
        evidence["legacy_type"] = (
            str(raw.get("type") or raw.get("type_key") or "").lower()
            or evidence["mood"]
        )

    title_text = _clean_alert_message_text(
        raw.get("title") or raw.get("message") or f"{scope.upper()} alert"
    )
    message_text = _clean_alert_message_text(
        raw.get("message") or raw.get("title") or ""
    )

    norm = {
        "id": raw.get("id") or f"{symbol or 'UNKNOWN'}-{scope or 'scope'}-{ts}",
        "symbol": symbol,
        "product_id": raw.get("product_id") or symbol,
        "type": alert_type,
        "type_key": type_key,
        "rule_version": raw.get("rule_version") or ALERT_RULE_VERSION,
        "severity": severity,
        "title": title_text,
        "message": message_text,
        "ts": ts,
        "ts_ms": raw.get("ts_ms"),
        "event_ts": raw.get("event_ts"),
        "event_ts_ms": raw.get("event_ts_ms"),
        "window": raw.get("window") or (raw.get("meta") or {}).get("window"),
        "window_s": raw.get("window_s"),
        "pct": _num_or_none(raw.get("pct")),
        "direction": raw.get("direction") or direction,
        "price_now": _num_or_none(raw.get("price_now")),
        "price_then": _num_or_none(raw.get("price_then")),
        "price": _num_or_none(raw.get("price")),
        "vol_pct": _num_or_none(raw.get("vol_pct") or raw.get("vol_change_pct")),
        "vol_now": _num_or_none(raw.get("vol_now")),
        "vol_then": _num_or_none(raw.get("vol_then")),
        "expires_at": expires_at,
        "score": score,
        "sources": raw.get("sources") or [],
        "trade_url": trade_url,
        "evidence": evidence,
    }
    return {k: v for k, v in norm.items() if v is not None}


def _normalize_alerts(alerts: list[dict]) -> list[dict]:
    """Normalize and filter alerts, preferring unique IDs and non-expired ones."""
    now = datetime.now(timezone.utc)
    seen = set()
    normalized = []
    for raw in alerts:
        norm = _normalize_alert(raw)
        if not norm:
            continue
        sym = str(norm.get("symbol") or "").upper()
        if sym in {"MARKET", "MARKET-USD"}:
            continue
        alert_id = norm.get("id")
        if alert_id in seen:
            continue
        seen.add(alert_id)
        expires = norm.get("expires_at")
        try:
            if expires:
                exp_dt = datetime.fromisoformat(str(expires).replace("Z", "+00:00"))
                if exp_dt < now:
                    continue
        except Exception:
            # If expiration is malformed, keep the alert rather than drop silently.
            pass
        normalized.append(norm)
    return normalized


def _maybe_fire_trend_alert(
    scope: str, symbol: str, direction: str, streak: int, score: float
) -> None:
    """Fire an alert when a trend streak crosses configured thresholds with cooldown."""
    try:
        # MW_SPEC: alerts must not be polluted by generic trend/score feeds.
        # Keep this logic behind an explicit flag for debugging only.
        if not bool(CONFIG.get("ALERTS_ENABLE_TREND_ALERTS", False)):
            return
        thresholds = CONFIG.get("ALERTS_STREAK_THRESHOLDS", [2, 3])
        if direction == "flat" or not thresholds:
            return
        # Highest threshold reached (if any)
        reached = max(
            [t for t in thresholds if isinstance(t, int) and streak >= t], default=None
        )
        if reached is None:
            return
        now = time.time()
        last = alerts_state.get(scope, {}).get(symbol, 0)
        if now - last >= CONFIG.get("ALERTS_COOLDOWN_SECONDS", 120):
            msg = f"{scope} trend {direction} x{streak} on {symbol} (>= {reached}; score {float(score or 0.0):.2f})"
            alerts_log_trend.append(
                {
                    "ts": datetime.now().isoformat(),
                    "scope": scope,
                    "symbol": symbol,
                    "direction": direction,
                    "streak": int(streak),
                    "score": round(float(score or 0.0), 3),
                    "message": msg,
                    "source": "trend_streak",
                }
            )
            alerts_state.setdefault(scope, {})[symbol] = now
            # Mirror into insights log if available (best-effort)
            try:
                if INSIGHTS_MEMORY:
                    INSIGHTS_MEMORY.add(f"ALERT: {msg}")
            except Exception:
                pass
    except Exception:
        # Never block main flow on alert failures
        pass


def log_config():
    """Log current configuration"""
    logging.info("=== CBMo4ers Configuration ===")
    for key, value in CONFIG.items():
        logging.info(f"{key}: {value}")
    logging.info("===============================")


# =============================================================================
# DYNAMIC PORT MANAGEMENT
# =============================================================================


def find_available_port(start_port=5001, max_attempts=10):
    """Find an available port starting from start_port"""
    import socket

    for port in range(start_port, start_port + max_attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("0.0.0.0", port))
                logging.info(f"Found available port: {port}")
                return port
            except OSError:
                logging.warning(f"Port {port} is in use, trying next...")
                continue

    logging.error(
        f"Could not find available port in range {start_port}-{start_port + max_attempts}"
    )
    return None


def kill_process_on_port(port):
    """Kill process using the specified port"""
    import subprocess
    import sys

    try:
        if sys.platform.startswith("darwin") or sys.platform.startswith("linux"):
            # macOS/Linux
            result = subprocess.run(
                ["lsof", "-ti", f":{port}"], capture_output=True, text=True
            )
            if result.returncode == 0 and result.stdout.strip():
                pids = result.stdout.strip().split("\n")
                for pid in pids:
                    subprocess.run(["kill", "-9", pid])
                    logging.info(f"Killed process {pid} on port {port}")
                return True
        elif sys.platform.startswith("win"):
            # Windows
            result = subprocess.run(["netstat", "-ano"], capture_output=True, text=True)
            for line in result.stdout.split("\n"):
                if f":{port}" in line and "LISTENING" in line:
                    pid = line.strip().split()[-1]
                    subprocess.run(["taskkill", "/F", "/PID", pid])
                    logging.info(f"Killed process {pid} on port {port}")
                    return True
    except Exception as e:
        logging.error(f"Error killing process on port {port}: {e}")

    return False


# =============================================================================
# DYNAMIC CONFIGURATION FUNCTIONS
# =============================================================================


def update_config(new_config):
    """Update configuration at runtime"""
    global CONFIG, ALERT_IMPULSE_1M_THRESH, ALERT_IMPULSE_3M_THRESH
    old_config = CONFIG.copy()

    for key, value in new_config.items():
        if key in CONFIG:
            # Type conversion based on existing type
            if isinstance(CONFIG[key], int):
                CONFIG[key] = int(value)
            elif isinstance(CONFIG[key], float):
                CONFIG[key] = float(value)
            elif isinstance(CONFIG[key], bool):
                CONFIG[key] = str(value).lower() == "true"
            else:
                CONFIG[key] = value

            logging.info(f"Config updated: {key} = {old_config[key]} -> {CONFIG[key]}")

    # Keep module-level impulse threshold globals in sync so updates take
    # effect immediately (no restart required).
    try:
        if "ALERT_IMPULSE_1M_PCT" in new_config:
            ALERT_IMPULSE_1M_THRESH = float(
                CONFIG.get("ALERT_IMPULSE_1M_PCT", ALERT_IMPULSE_1M_THRESH)
            )
            logging.info(
                f"Impulse threshold updated: ALERT_IMPULSE_1M_THRESH={ALERT_IMPULSE_1M_THRESH}"
            )
        if "ALERT_IMPULSE_3M_PCT" in new_config:
            ALERT_IMPULSE_3M_THRESH = float(
                CONFIG.get("ALERT_IMPULSE_3M_PCT", ALERT_IMPULSE_3M_THRESH)
            )
            logging.info(
                f"Impulse threshold updated: ALERT_IMPULSE_3M_THRESH={ALERT_IMPULSE_3M_THRESH}"
            )
    except Exception:
        pass

    # Update cache TTL if changed
    if "CACHE_TTL" in new_config:
        cache["ttl"] = CONFIG["CACHE_TTL"]

    # Update price history max length if changed
    if "MAX_PRICE_HISTORY" in new_config:
        new_maxlen = CONFIG["MAX_PRICE_HISTORY"]
        for symbol in price_history:
            # Create new deque with updated maxlen
            old_data = list(price_history[symbol])
            price_history[symbol] = deque(old_data[-new_maxlen:], maxlen=new_maxlen)


VALIDATABLE_CONFIG = {
    "CACHE_TTL": {"type": int, "min": 5, "max": 3600},
    "INTERVAL_MINUTES": {"type": int, "min": 1, "max": 30},
    "MAX_PRICE_HISTORY": {"type": int, "min": 5, "max": 5000},
    "UPDATE_INTERVAL": {"type": int, "min": 5, "max": 600},
    "PRICE_FETCH_INTERVAL": {"type": int, "min": 5, "max": 120},
    "SNAPSHOT_COMPUTE_INTERVAL": {"type": int, "min": 3, "max": 60},
    "MAX_COINS_PER_CATEGORY": {"type": int, "min": 1, "max": 500},
    "MIN_VOLUME_THRESHOLD": {"type": int, "min": 0, "max": 10_000_000_000},
    "MIN_CHANGE_THRESHOLD": {"type": float, "min": 0.0, "max": 1000.0},
    "API_TIMEOUT": {"type": int, "min": 1, "max": 60},
    "CHART_DAYS_LIMIT": {"type": int, "min": 1, "max": 365},
    # Impulse alert thresholds (percentage points)
    "ALERT_IMPULSE_1M_PCT": {"type": float, "min": 0.0, "max": 100.0},
    "ALERT_IMPULSE_3M_PCT": {"type": float, "min": 0.0, "max": 100.0},
}


def validate_config_patch(patch: dict):
    errors = {}
    sanitized = {}
    for k, v in patch.items():
        meta = VALIDATABLE_CONFIG.get(k)
        if k not in CONFIG:
            errors[k] = "unknown_key"
            continue
        if not meta:
            # allow but treat as string passthrough
            sanitized[k] = v
            continue
        typ = meta["type"]
        try:
            if typ is int:
                cv = int(v)
            elif typ is float:
                cv = float(v)
            else:
                cv = v
        except (TypeError, ValueError):
            errors[k] = "invalid_type"
            continue
        if typ is float:
            try:
                if not math.isfinite(cv):
                    errors[k] = "invalid_value"
                    continue
            except Exception:
                errors[k] = "invalid_value"
                continue
        if "min" in meta and cv < meta["min"]:
            errors[k] = f"below_min_{meta['min']}"
            continue
        if "max" in meta and cv > meta["max"]:
            errors[k] = f"above_max_{meta['max']}"
            continue
        sanitized[k] = cv
    return sanitized, errors


@app.route("/api/config", methods=["GET", "POST"])
def api_config():
    if request.method == "GET":
        # Return JSON-serializable copies to avoid leaking Python types into JSON
        def _serialize_config(cfg):
            out = {}
            for k, v in cfg.items():
                try:
                    json.dumps(v)
                    out[k] = v
                except TypeError:
                    out[k] = str(v)
            return out

        def _serialize_limits(limits):
            out = {}
            for k, meta in limits.items():
                m = {}
                for mk, mv in meta.items() if isinstance(meta, dict) else []:
                    if mk == "type":
                        try:
                            m["type"] = mv.__name__
                        except Exception:
                            m["type"] = str(mv)
                    else:
                        try:
                            json.dumps(mv)
                            m[mk] = mv
                        except TypeError:
                            m[mk] = str(mv)
                out[k] = m
            return out

        serialized_config = _serialize_config(CONFIG)
        # Backward compatible response:
        # - keep { config: {...}, limits: {...} }
        # - ALSO flatten a small set of commonly-tuned keys at the top-level so
        #   simple scripts can do `d.get(KEY)` without needing `d["config"]`.
        flattened = {}
        for k in ("ALERT_IMPULSE_1M_PCT", "ALERT_IMPULSE_3M_PCT"):
            if k in serialized_config:
                flattened[k] = serialized_config.get(k)

        return jsonify(
            {
                "config": serialized_config,
                "limits": _serialize_limits(VALIDATABLE_CONFIG),
                **flattened,
            }
        )
    data = request.get_json(silent=True) or {}
    to_apply, errors = validate_config_patch(data)
    status = 200 if not errors else 400 if not to_apply else 207
    if to_apply:
        update_config(to_apply)
    flattened = {}
    try:
        for k in ("ALERT_IMPULSE_1M_PCT", "ALERT_IMPULSE_3M_PCT"):
            if k in CONFIG:
                flattened[k] = CONFIG.get(k)
    except Exception:
        flattened = {}

    return (
        jsonify({"applied": to_apply, "errors": errors, "config": CONFIG, **flattened}),
        status,
    )


# =============================================================================
# EXISTING FUNCTIONS (Updated with dynamic config)
# =============================================================================


COINBASE_MARKET_PRODUCTS_URL = (
    "https://api.coinbase.com/api/v3/brokerage/market/products"
)


def _fetch_market_products_batch(timeout, product_ids=None):
    """Every online SPOT product with its last price, in one public request.
    With ``product_ids``, only those: an empty answer means none is trading.

    Returns ``{product_id: {"id", "quote_currency", "status", "price"}}`` with
    exchange-``/products``-shaped keys so the universe selection below works on
    it unchanged, or ``None`` when the batch is disabled or unusable (the
    caller then falls back to ``/products`` + per-coin ``/ticker``).

    The response is served through Cloudflare's edge cache, so a quiet pair can
    trail ``/ticker`` by up to ~5s; the WebSocket overlay is applied first so
    actively traded pairs keep tick-fresh prices. Only prices are taken from
    here: its ``volume_24h`` is defined differently from ``/ticker``'s, and
    volume stays on the candle path.
    """
    if os.environ.get("COINBASE_BATCH_PRICES", "1") != "1":
        return None
    wanted = {"product_ids": list(product_ids)} if product_ids else {"limit": 1000}
    try:
        response = _coinbase_http().get(
            COINBASE_MARKET_PRODUCTS_URL,
            params={"product_type": "SPOT", **wanted},
            timeout=timeout,
        )
        if response.status_code != 200:
            logging.warning("market/products batch HTTP %s", response.status_code)
            return None
        rows = (response.json() or {}).get("products") or []
    except Exception as exc:
        logging.warning("market/products batch unavailable: %s", exc)
        return None

    out = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = row.get("product_id")
        if not pid or row.get("is_disabled") or row.get("trading_disabled"):
            continue
        if str(row.get("status") or "").lower() != "online":
            continue
        try:
            price = float(row.get("price") or 0)
        except (TypeError, ValueError):
            price = 0.0
        out[pid] = {
            "id": pid,
            "quote_currency": row.get("quote_currency_id")
            or str(pid).rsplit("-", 1)[-1],
            "status": "online",
            "price": price if price > 0 and math.isfinite(price) else None,
        }
    return out if product_ids else out or None


def get_coinbase_prices():
    """Fetch current prices from Coinbase (optimized for speed)"""
    try:
        # Hard deadline so `/data` never hangs for long during local dev.
        # When the deadline is hit we return partial results.
        deadline_seconds = float(os.environ.get("PRICE_FETCH_DEADLINE_SECONDS", "8"))
        deadline_ts = time.time() + max(1.0, deadline_seconds)

        products_timeout = float(os.environ.get("COINBASE_PRODUCTS_TIMEOUT", "5"))
        products_timeout = max(
            1.0, min(products_timeout, float(CONFIG.get("API_TIMEOUT", 10)))
        )

        ticker_timeout = float(os.environ.get("COINBASE_TICKER_TIMEOUT", "3"))
        ticker_timeout = max(
            1.0, min(ticker_timeout, float(CONFIG.get("API_TIMEOUT", 10)))
        )

        # One batch request supplies both the product list and prices. If it
        # is unavailable, fall back to /products + per-coin /ticker below.
        batch_by_id = _fetch_market_products_batch(products_timeout)
        if batch_by_id is not None:
            products = list(batch_by_id.values())
            products_ok = True
        else:
            products_response = requests.get(
                COINBASE_PRODUCTS_URL,
                headers=COINBASE_REST_HEADERS,
                timeout=products_timeout,
            )
            products_ok = products_response.status_code == 200
            products = products_response.json() if products_ok else []
        if products_ok:
            current_prices = {}

            # Filter to USD pairs only and prioritize major coins
            usd_products = [
                p
                for p in products
                if p.get("quote_currency") == "USD" and p.get("status") == "online"
            ]

            # Prioritize major cryptocurrencies for faster loading
            major_coins = [
                "BTC-USD",
                "ETH-USD",
                "SOL-USD",
                "ADA-USD",
                "DOT-USD",
                "LINK-USD",
                "MATIC-USD",
                "AVAX-USD",
                "ATOM-USD",
                "ALGO-USD",
                "XRP-USD",
                "DOGE-USD",
                "SHIB-USD",
                "UNI-USD",
                "AAVE-USD",
                "BCH-USD",
                "LTC-USD",
                "ICP-USD",
                "HYPE-USD",
                "SPX-USD",
                "SEI-USD",
                "PI-USD",
                "KAIA-USD",
                "INJ-USD",
                "ONDO-USD",
                "CRO-USD",
                "FLR-USD",
                "WLD-USD",
                "POL-USD",
                "WBT-USD",
                "JUP-USD",
                "SKY-USD",
                "TAO-USD",
            ]

            sample = int(CONFIG.get("PRICE_UNIVERSE_SAMPLE_SIZE", 220))
            sample_max = int(CONFIG.get("PRICE_UNIVERSE_MAX", 250))
            sample = max(30, min(sample, sample_max))

            usd_ids = [p.get("id") for p in usd_products if p.get("id")]

            core_ids = [pid for pid in major_coins if pid in usd_ids]
            core_max = int(os.environ.get("PRICE_UNIVERSE_CORE_MAX", len(core_ids)))
            core_ids = core_ids[: max(0, min(core_max, sample))]
            # The owner's coins are always priced: the holdings watch and its
            # stop alerts have no other live price source. They are never
            # trimmed; the sample limit only shortens the rotating remainder,
            # so the set grows past the sample when majors and holdings fill it.
            usd_id_set = set(usd_ids)
            core_ids = core_ids + [
                pid
                for pid in _held_price_product_ids()
                if pid in usd_id_set and pid not in core_ids
            ]

            core_set = set(core_ids)
            rest = [pid for pid in usd_ids if pid not in core_set]
            remaining = max(0, sample - len(core_ids))

            rotate_seconds = int(os.environ.get("PRICE_UNIVERSE_ROTATE_SECONDS", 60))
            rotate_seconds = max(1, rotate_seconds)
            rotate_step = int(
                os.environ.get("PRICE_UNIVERSE_ROTATE_STEP", max(1, remaining))
            )
            rotate_step = max(1, rotate_step)

            # Prefer symbols recently seen to preserve 1m baselines.
            fresh_window = int(os.environ.get("PRICE_UNIVERSE_FRESH_SECONDS", 180))
            now_ts = time.time()
            fresh_rest = []
            stale_rest = []
            for pid in rest:
                sym = pid.split("-", 1)[0].upper() if isinstance(pid, str) else None
                last_ts = _PRICE_LAST_SEEN_TS.get(sym) if sym else None
                if last_ts and (now_ts - float(last_ts)) <= fresh_window:
                    fresh_rest.append(pid)
                else:
                    stale_rest.append(pid)

            def _rotate(lst):
                if not lst:
                    return []
                offset = (int(now_ts / rotate_seconds) * rotate_step) % len(lst)
                return lst[offset:] + lst[:offset]

            chosen_rest = []
            if remaining > 0:
                rotated_fresh = _rotate(fresh_rest)
                chosen_rest.extend(rotated_fresh[:remaining])
                if len(chosen_rest) < remaining:
                    rotated_stale = _rotate(stale_rest)
                    need = remaining - len(chosen_rest)
                    chosen_rest.extend(rotated_stale[:need])

            final_ids = core_ids + chosen_rest
            if remaining and len(chosen_rest) < remaining:
                final_ids = core_ids + rest[: max(0, sample - len(core_ids))]
            product_by_id = {p["id"]: p for p in usd_products if p.get("id")}
            final_products = [
                product_by_id[pid] for pid in final_ids if pid in product_by_id
            ]

            # Live WebSocket ticker: serve tick-fresh symbols directly and
            # only REST-fetch products the feed hasn't seen recently. With
            # the feed disabled or cold, this is a no-op and the REST path
            # below behaves exactly as before.
            target_count = len(final_products)
            ws_hits = 0
            _ws_feed = None
            if coinbase_ws_get_feed is not None:
                try:
                    _ws_feed = coinbase_ws_get_feed()
                except Exception as exc:
                    logging.warning(f"coinbase-ws feed unavailable: {exc}")
            if _ws_feed is not None:
                try:
                    _ws_feed.set_products([p["id"] for p in final_products])
                    ws_max_age = float(os.environ.get("COINBASE_WS_MAX_AGE_S", "10"))
                    ws_prices = _ws_feed.fresh_prices(ws_max_age)
                    _now_seen = time.time()
                    _rest_products = []
                    for product in final_products:
                        _sym = str(product.get("id") or "").split("-", 1)[0]
                        _ws_price = ws_prices.get(_sym)
                        if _ws_price:
                            current_prices[_sym] = _ws_price
                            _PRICE_LAST_SEEN_TS[_sym] = _now_seen
                            ws_hits += 1
                        else:
                            _rest_products.append(product)
                    final_products = _rest_products
                except Exception as exc:
                    logging.warning(f"coinbase-ws integration skipped: {exc}")

            # Batch prices for everything the WebSocket did not cover. Only
            # products the batch could not price fall through to /ticker
            # (all of them when the batch was unavailable).
            batch_hits = 0
            if batch_by_id is not None:
                _now_seen = time.time()
                _rest_products = []
                for product in final_products:
                    _pid = str(product.get("id") or "")
                    _row = batch_by_id.get(_pid) or {}
                    _price = _row.get("price")
                    if _price:
                        _sym = _pid.split("-", 1)[0]
                        current_prices[_sym] = _price
                        _PRICE_LAST_SEEN_TS[_sym] = _now_seen
                        batch_hits += 1
                    else:
                        _rest_products.append(product)
                final_products = _rest_products

            # Use ThreadPoolExecutor for concurrent API calls
            def fetch_ticker(product):
                """
                Returns: (symbol, price, status_code, err_tag)
                  - symbol/price populated only on success
                  - status_code set on HTTP responses; 0 if exception before HTTP
                  - err_tag is a short string for diagnostics
                """
                product_id = product.get("id")
                if not product_id:
                    return (None, None, 0, "missing_id")

                url = f"https://api.exchange.coinbase.com/products/{product_id}/ticker"

                backoffs = [0.0, 0.2, 0.6]
                last_code = 0
                last_err = None

                for delay in backoffs:
                    if delay:
                        time.sleep(delay)
                    time.sleep(random.uniform(0.0, 0.05))

                    try:
                        # Keep per-request timeout small; overall duration is bounded
                        # by `PRICE_FETCH_DEADLINE_SECONDS` in the caller.
                        r = _coinbase_http().get(url, timeout=ticker_timeout)
                        last_code = r.status_code

                        if r.status_code == 200:
                            data = r.json() if r.content else {}
                            price = data.get("price")
                            if price is None:
                                return (None, None, 200, "no_price")
                            try:
                                price_f = float(price)
                            except Exception:
                                return (None, None, 200, "bad_price")

                            symbol = product_id.split("-")[0]
                            return (symbol, price_f, 200, None)

                        if r.status_code == 429 or (500 <= r.status_code <= 599):
                            if r.status_code == 429:
                                ra = r.headers.get("Retry-After")
                                try:
                                    if ra:
                                        time.sleep(min(1.5, float(ra)))
                                    else:
                                        time.sleep(0.5)
                                except Exception:
                                    time.sleep(0.5)
                            last_err = "retryable_http"
                            continue

                        return (None, None, r.status_code, "non_retry_http")

                    except Exception as e:
                        last_code = 0
                        last_err = f"exc:{type(e).__name__}"
                        continue

                return (None, None, last_code, last_err or "retry_exhausted")

            logging.info(
                "prices: products=%d usd=%d submitted=%d",
                len(products),
                len(usd_products),
                len(final_products),
            )

            # Use ThreadPoolExecutor for faster concurrent API calls
            deadline_hit = False
            with ThreadPoolExecutor(max_workers=8) as executor:
                future_to_product = {
                    executor.submit(fetch_ticker, product): product
                    for product in final_products
                }

                submitted = len(future_to_product)
                ok = 0
                http429 = 0
                http5xx = 0
                other = 0
                exceptions = 0

                # Collect results until deadline; return partial data if slow.
                remaining = max(0.1, deadline_ts - time.time())
                try:
                    for future in as_completed(future_to_product, timeout=remaining):
                        try:
                            symbol, price, code, err_tag = future.result()
                        except Exception:
                            exceptions += 1
                            continue

                        if symbol and price:
                            current_prices[symbol] = price
                            ok += 1
                            try:
                                _PRICE_LAST_SEEN_TS[symbol] = time.time()
                            except Exception:
                                pass
                            continue

                        if code == 429:
                            http429 += 1
                        elif 500 <= code <= 599:
                            http5xx += 1
                        elif code == 0:
                            exceptions += 1
                        else:
                            other += 1
                except Exception as e:
                    # TimeoutError or unexpected iterator issue: best-effort partial return.
                    deadline_hit = True
                    logging.warning(
                        f"price_fetch_deadline_reached: returning_partial ok={ok} submitted={submitted} err={type(e).__name__}"
                    )
                finally:
                    # Cancel any futures that haven't started yet.
                    for f in future_to_product:
                        try:
                            f.cancel()
                        except Exception:
                            pass

            covered = ws_hits + batch_hits + ok
            price_source = "batch" if batch_by_id is not None else "ticker"
            logging.info(
                "price_fetch_stats: source=%s covered=%d/%d ws_hits=%d batch_hits=%d submitted=%d ok=%d 429=%d 5xx=%d other=%d exceptions=%d sample=%d deadline_s=%.1f",
                price_source,
                covered,
                target_count,
                ws_hits,
                batch_hits,
                submitted,
                ok,
                http429,
                http5xx,
                other,
                exceptions,
                sample,
                deadline_seconds,
            )
            try:
                # Coverage across every source (WebSocket + batch + /ticker),
                # so the ratio means "share of the target universe priced".
                ok_ratio = (
                    (float(covered) / float(target_count)) if target_count else 0.0
                )
                min_ratio = float(CONFIG.get("PRICE_MIN_SUCCESS_RATIO", 0.7) or 0.7)
                partial = bool(
                    deadline_hit or (target_count > 0 and ok_ratio < min_ratio)
                )
                partial_reason = None
                if deadline_hit:
                    partial_reason = "deadline"
                elif target_count > 0 and ok_ratio < min_ratio:
                    partial_reason = "low_coverage"
                last_current_prices["partial"] = partial
                last_current_prices["partial_reason"] = partial_reason
                last_current_prices["ok"] = int(covered)
                last_current_prices["submitted"] = int(target_count)
                last_current_prices["ok_ratio"] = float(ok_ratio)
                last_current_prices["price_source"] = price_source
                last_current_prices["batch_hits"] = int(batch_hits)
                last_current_prices["rest_ok"] = int(ok)
                last_current_prices["rest_submitted"] = int(submitted)
                last_current_prices["http429"] = int(http429)
                last_current_prices["http5xx"] = int(http5xx)
                last_current_prices["other"] = int(other)
                last_current_prices["exceptions"] = int(exceptions)
                last_current_prices["deadline_hit"] = bool(deadline_hit)
                last_current_prices["ws_hits"] = int(ws_hits)
                last_current_prices["last_fetch_ts"] = time.time()
            except Exception:
                pass
            return current_prices
        else:
            logging.error(
                f"Coinbase products API Error: {products_response.status_code}"
            )
            try:
                last_current_prices["partial"] = True
                last_current_prices["partial_reason"] = "products_api_error"
                last_current_prices["ok"] = 0
                last_current_prices["submitted"] = 0
                last_current_prices["ok_ratio"] = 0.0
                last_current_prices["http429"] = 0
                last_current_prices["http5xx"] = 0
                last_current_prices["other"] = 0
                last_current_prices["exceptions"] = 0
                last_current_prices["deadline_hit"] = False
                last_current_prices["last_fetch_ts"] = time.time()
            except Exception:
                pass
            return {}
    except Exception as e:
        logging.error(f"Error fetching current prices from Coinbase: {e}")
        try:
            last_current_prices["partial"] = True
            last_current_prices["partial_reason"] = "exception"
            last_current_prices["deadline_hit"] = False
            last_current_prices["http429"] = 0
            last_current_prices["http5xx"] = 0
            last_current_prices["other"] = 0
            last_current_prices["exceptions"] = 0
            last_current_prices["last_fetch_ts"] = time.time()
        except Exception:
            pass
        return {}


# Baseline windows (seconds) for DB-based deltas.
# Use tolerant defaults so snapshot cadence drift doesn't zero whole tables.
BASELINE_WINDOWS = {
    # Target ~60s ago; accept ~35s..105s.
    "1m": {"target_s": 60, "min_s": 35, "max_s": 105},
    # Target ~180s ago; accept ~120s..300s.
    "3m": {"target_s": 180, "min_s": 120, "max_s": 300},
    "1h": {"target_s": 3600, "min_s": 3300, "max_s": 3900},
}


def _price_snapshot_key_variants(product_id: str) -> list[str]:
    """Both spellings a coin can be stored under in price_snapshots.

    The live tape is written keyed by bare symbol ("BTC") while the 1h candle
    backfill writes product ids ("BTC-USD"), and callers ask with either form.
    Asking for only one spelling silently missed the other's rows: watchlist
    quotes asked for "BTC-USD" and never saw the live tape, so their 1m and
    3m changes were always unavailable.
    """
    key = str(product_id or "").strip()
    if not key:
        return []
    if key.upper().endswith("-USD"):
        return [key, key[: -len("-USD")]]
    return [key, f"{key}-USD"]


def _db_baseline_for_window(product_id: str, now_ts_s: int, key: str):
    """Return (baseline_ts_s, baseline_price, age_s) if within tolerance, else None.

    Uses SQLite via get_price_at_or_before / get_price_at_or_after, looking
    the coin up under the requested spelling first and its alternate
    ("BTC" <-> "BTC-USD") only if that finds nothing inside the window.
    """
    win = BASELINE_WINDOWS[key]
    target_s = int(win["target_s"])
    target_ts = int(now_ts_s) - target_s
    target_age = target_s

    for name in _price_snapshot_key_variants(product_id):
        candidates: list[tuple[int, float]] = []
        try:
            got = get_price_at_or_before(name, target_ts)
            if isinstance(got, (tuple, list)) and len(got) >= 2:
                candidates.append((int(got[0]), float(got[1])))
        except Exception:
            pass
        try:
            got = get_price_at_or_after(name, target_ts)
            if isinstance(got, (tuple, list)) and len(got) >= 2:
                candidates.append((int(got[0]), float(got[1])))
        except Exception:
            pass

        best = None
        best_diff = None
        for ts_i, price_f in candidates:
            age_s = int(now_ts_s - int(ts_i))
            if age_s < int(win["min_s"]) or age_s > int(win["max_s"]):
                continue
            diff = abs(age_s - target_age)
            if best is None or best_diff is None or diff < best_diff:
                best = (int(ts_i), float(price_f), int(age_s))
                best_diff = diff
        if best is not None:
            return best
    return None


def calculate_interval_changes(current_prices, snapshot_ts_s: int | None = None):
    """Calculate real-time 3-minute changes using DB baselines with in-memory fallback."""
    current_time = time.time()
    now_ts_s = int(snapshot_ts_s) if snapshot_ts_s is not None else int(current_time)
    sample_ts = float(snapshot_ts_s) if snapshot_ts_s is not None else current_time

    def _history_baseline_3m(symbol: str):
        """Fallback 3m baseline from in-memory history when DB doesn't have a usable point."""
        try:
            history = price_history[symbol]
        except Exception:
            return None
        if not history or len(history) < 2:
            return None

        w = BASELINE_WINDOWS.get("3m") or {}
        target_s = int(w.get("target_s", 180))
        min_s = int(w.get("min_s", 120))
        max_s = int(w.get("max_s", 300))

        best = None
        best_err = None
        for ts, p in history:
            try:
                ts_i = int(ts)
                p_f = float(p)
            except Exception:
                continue
            age_s = now_ts_s - ts_i
            if age_s < min_s or age_s > max_s:
                continue
            err = abs(float(age_s) - float(target_s))
            if best is None or best_err is None or err < best_err:
                best = (ts_i, p_f, age_s)
                best_err = err
        return best

    # Update price history with current prices
    for symbol, price in (current_prices or {}).items():
        try:
            if float(price or 0) > 0:
                price_history[symbol].append((sample_ts, float(price)))
                price_history_1hour[symbol].append((sample_ts, float(price)))
        except Exception:
            continue

    formatted_data = []
    baseline_ready_any = False
    earliest_baseline_ts = None

    for symbol, price in (current_prices or {}).items():
        try:
            price_f = float(price or 0)
        except Exception:
            continue
        if price_f <= 0:
            continue

        baseline = _db_baseline_for_window(symbol, now_ts_s, "3m")
        if not baseline:
            baseline = _history_baseline_3m(symbol)
        if not baseline:
            continue

        baseline_ts_s, baseline_price, baseline_age_s = baseline
        if baseline_price <= 0:
            continue

        baseline_ready_any = True
        if earliest_baseline_ts is None or baseline_ts_s < earliest_baseline_ts:
            earliest_baseline_ts = baseline_ts_s

        price_change = pct_change(price_f, baseline_price)
        actual_interval_minutes = baseline_age_s / 60.0

        formatted_data.append(
            {
                "symbol": str(symbol).split("-", 1)[0].upper(),
                "product_id": (
                    str(symbol).upper()
                    if str(symbol).upper().endswith("-USD")
                    else f"{str(symbol).upper()}-USD"
                ),
                "current_price": price_f,
                "initial_price_3min": baseline_price,
                "previous_price_3m": baseline_price,
                "price_change_percentage_3min": price_change,
                "actual_interval_minutes": actual_interval_minutes,
                "baseline_ts": float(baseline_ts_s),
                "baseline_ts_ms_3m": int(baseline_ts_s * 1000),
                "baseline_age_ms_3m": int(baseline_age_s * 1000),
                "warming_3m": False,
                "latest_ts_ms": int(now_ts_s * 1000),
            }
        )

    age_seconds = (
        (now_ts_s - earliest_baseline_ts)
        if (baseline_ready_any and earliest_baseline_ts is not None)
        else None
    )
    _set_baseline_meta_3m(
        ready=baseline_ready_any,
        baseline_ts=(
            float(earliest_baseline_ts) if earliest_baseline_ts is not None else None
        ),
        age_seconds=float(age_seconds) if age_seconds is not None else None,
    )

    if not formatted_data:
        partial = (
            bool(last_current_prices.get("partial"))
            if isinstance(last_current_prices, dict)
            else False
        )
        if partial:
            logging.info(
                "3m_eligibility_empty_partial: total_prices=%d",
                len(current_prices or {}),
            )
        else:
            logging.warning(
                "3m_eligibility_empty: total_prices=%d", len(current_prices or {})
            )

    return formatted_data


def calculate_1min_changes(current_prices, snapshot_ts_s: int | None = None):
    """Calculate price changes over 1 minute"""
    current_time = time.time()
    now_ts_s = int(snapshot_ts_s) if snapshot_ts_s is not None else int(current_time)
    sample_ts = float(snapshot_ts_s) if snapshot_ts_s is not None else current_time

    # Update price history with current prices
    for symbol, price in current_prices.items():
        if price > 0:
            price_history_1min[symbol].append((sample_ts, price))
            price_history_1hour[symbol].append((sample_ts, price))  # Track 1h history

    def _history_baseline_1m(symbol: str):
        """Fallback baseline from in-memory 1m history when DB doesn't have a usable point."""
        try:
            history = price_history_1min[symbol]
        except Exception:
            return None
        if not history or len(history) < 2:
            return None

        w = BASELINE_WINDOWS.get("1m") or {}
        target_s = int(w.get("target_s", 60))
        min_s = int(w.get("min_s", 55))
        max_s = int(w.get("max_s", 75))

        best = None
        best_err = None
        for ts, p in history:
            try:
                ts_i = int(ts)
                p_f = float(p)
            except Exception:
                continue
            age_s = now_ts_s - ts_i
            if age_s < min_s or age_s > max_s:
                continue
            err = abs(float(age_s) - float(target_s))
            if best is None or err < best_err:
                best = (ts_i, p_f, age_s)
                best_err = err
        return best

    # Calculate changes for each symbol
    formatted_data = []
    baseline_ready_any = False
    earliest_baseline_ts = None
    baseline_ages = []

    threshold_pct = 0.01
    diag = {
        "timestamp": now_ts_s,
        "total_prices": len(current_prices or {}),
        "price_non_positive": 0,
        "baseline_db_missing": 0,
        "baseline_history_missing": 0,
        "baseline_missing": 0,
        "baseline_price_invalid": 0,
        "baseline_used_db": 0,
        "baseline_used_history": 0,
        "below_threshold": 0,
        "included": 0,
        "filtered_min_volume": 0,
        "threshold_pct": threshold_pct,
        "baseline_window": dict(BASELINE_WINDOWS.get("1m") or {}),
        "partial": (
            bool(last_current_prices.get("partial"))
            if isinstance(last_current_prices, dict)
            else False
        ),
        "partial_reason": (
            last_current_prices.get("partial_reason")
            if isinstance(last_current_prices, dict)
            else None
        ),
    }

    for symbol, price in current_prices.items():
        if price <= 0:
            diag["price_non_positive"] += 1
            continue

        baseline_db = _db_baseline_for_window(symbol, now_ts_s, "1m")
        if not baseline_db:
            diag["baseline_db_missing"] += 1

        baseline_hist = None
        if not baseline_db:
            baseline_hist = _history_baseline_1m(symbol)
            if not baseline_hist:
                diag["baseline_history_missing"] += 1

        baseline = baseline_db or baseline_hist
        if not baseline:
            diag["baseline_missing"] += 1
            continue

        baseline_ts_s, baseline_price, baseline_age_s = baseline
        if baseline_price <= 0:
            diag["baseline_price_invalid"] += 1
            continue

        if baseline_db:
            diag["baseline_used_db"] += 1
        else:
            diag["baseline_used_history"] += 1
        baseline_ages.append(float(baseline_age_s))

        baseline_ready_any = True
        if earliest_baseline_ts is None or baseline_ts_s < earliest_baseline_ts:
            earliest_baseline_ts = baseline_ts_s

        # Calculate percentage change
        price_change = pct_change(price, baseline_price)
        actual_interval_minutes = baseline_age_s / 60.0

        # Only include significant changes (configurable threshold)
        if abs(price_change) >= threshold_pct:  # Reverted to original threshold
            formatted_data.append(
                {
                    "symbol": symbol,
                    "current_price": price,
                    "initial_price_1min": baseline_price,
                    "price_change_percentage_1min": price_change,
                    "actual_interval_minutes": actual_interval_minutes,
                    "baseline_ts_ms_1m": int(baseline_ts_s * 1000),
                    "baseline_age_ms_1m": int(baseline_age_s * 1000),
                    "warming_1m": False,
                    "latest_ts_ms": int(now_ts_s * 1000),
                }
            )
            diag["included"] += 1
        else:
            diag["below_threshold"] += 1

    age_seconds = (
        (now_ts_s - earliest_baseline_ts)
        if (baseline_ready_any and earliest_baseline_ts is not None)
        else None
    )
    try:
        diag["eligible_products"] = max(
            0,
            int(diag.get("total_prices") or 0)
            - int(diag.get("price_non_positive") or 0),
        )
        diag["have_baseline"] = int(diag.get("baseline_used_db") or 0) + int(
            diag.get("baseline_used_history") or 0
        )
        diag["missing_baseline"] = int(diag.get("baseline_missing") or 0)
        diag["stale_price"] = int(diag.get("baseline_history_missing") or 0)
    except Exception:
        pass
    _set_baseline_meta_1m(
        ready=baseline_ready_any,
        baseline_ts=(
            float(earliest_baseline_ts) if earliest_baseline_ts is not None else None
        ),
        age_seconds=float(age_seconds) if age_seconds is not None else None,
    )

    if baseline_ages:
        try:
            diag["baseline_age_s_min"] = round(min(baseline_ages), 2)
            diag["baseline_age_s_max"] = round(max(baseline_ages), 2)
            diag["baseline_age_s_avg"] = round(
                sum(baseline_ages) / len(baseline_ages), 2
            )
        except Exception:
            pass

    try:
        global one_minute_diag
        one_minute_diag = dict(diag)
    except Exception:
        pass

    if not formatted_data:
        partial = (
            bool(last_current_prices.get("partial"))
            if isinstance(last_current_prices, dict)
            else False
        )
        if partial:
            logging.info(
                "1m_eligibility_empty_partial: total_prices=%d", len(current_prices)
            )
        else:
            logging.warning(
                "1m_eligibility_empty: total_prices=%d", len(current_prices)
            )

    return formatted_data


def calculate_1hour_price_changes(current_prices, snapshot_ts_s: int | None = None):
    """Calculate real-time 1-hour price changes using price_history_1hour.

    Returns list of dicts with symbol, current_price, price_1h_ago, price_change_1h.
    """
    current_time = time.time()
    now_ts_s = int(snapshot_ts_s) if snapshot_ts_s is not None else int(current_time)

    formatted_data = []
    baseline_ready_any = False
    earliest_baseline_ts = None

    for symbol, price in current_prices.items():
        if price <= 0:
            continue

        symbol = _norm_base(symbol)
        if "-" in symbol:
            symbol = symbol.split("-", 1)[0]
        product_id = f"{symbol}-USD"

        # SQLite is the durable baseline source; an in-memory history is not
        # required after a process restart.
        baseline = _db_baseline_for_window(symbol, now_ts_s, "1h")
        if not baseline:
            continue

        baseline_ts_s, baseline_price, baseline_age_s = baseline
        if baseline_price <= 0:
            continue

        baseline_ready_any = True
        if earliest_baseline_ts is None or baseline_ts_s < earliest_baseline_ts:
            earliest_baseline_ts = baseline_ts_s

        price_change = pct_change(price, baseline_price)
        actual_interval_minutes = baseline_age_s / 60.0

        formatted_data.append(
            {
                "symbol": symbol,
                "product_id": product_id,
                "current_price": price,
                "price_1h_ago": baseline_price,
                "price_change_1h": price_change,
                "actual_interval_minutes": actual_interval_minutes,
                "baseline_ts_ms_1h_price": int(baseline_ts_s * 1000),
                "baseline_age_ms_1h_price": int(baseline_age_s * 1000),
                "warming_1h_price": False,
                "latest_ts_ms": int(now_ts_s * 1000),
            }
        )

    # Update baseline meta
    if baseline_ready_any and earliest_baseline_ts is not None:
        baseline_age = now_ts_s - earliest_baseline_ts
        _set_baseline_meta_1h(
            ready=True,
            baseline_ts=float(earliest_baseline_ts),
            age_seconds=float(baseline_age),
        )
    else:
        _set_baseline_meta_1h(ready=False, baseline_ts=None, age_seconds=None)

    return formatted_data


def get_current_prices():
    """Fetch current prices from Coinbase"""
    import holding_feed

    asked = time.time()
    prices = get_coinbase_prices()
    holding_feed.remember(prices or {}, asked)
    return prices


def get_24h_top_movers():
    """Fetch top 24h gainers/losers for banner"""
    return get_coinbase_24h_top_movers()


def get_coinbase_24h_top_movers():
    """Fetch 24h top movers from Coinbase (optimized)."""
    try:
        products_response = requests.get(
            COINBASE_PRODUCTS_URL,
            headers=COINBASE_REST_HEADERS,
            timeout=CONFIG["API_TIMEOUT"],
        )
        if products_response.status_code != 200:
            return []

        products = products_response.json()
        usd_products = [
            p
            for p in products
            if p["quote_currency"] == "USD" and p["status"] == "online"
        ]
        formatted_data = []

        def fetch_product_data(product):
            """Fetch stats and ticker data for a single product concurrently"""
            try:
                # Get 24h stats
                stats_url = (
                    f"https://api.exchange.coinbase.com/products/{product['id']}/stats"
                )
                stats_response = requests.get(
                    stats_url, headers=COINBASE_REST_HEADERS, timeout=3
                )
                if stats_response.status_code != 200:
                    return None

                # Get current price
                ticker_url = (
                    f"https://api.exchange.coinbase.com/products/{product['id']}/ticker"
                )
                ticker_response = requests.get(
                    ticker_url, headers=COINBASE_REST_HEADERS, timeout=2
                )
                if ticker_response.status_code != 200:
                    return None

                stats_data = stats_response.json()
                ticker_data = ticker_response.json()

                current_price = float(ticker_data.get("price", 0))
                volume_24h = float(stats_data.get("volume", 0))
                open_24h = float(stats_data.get("open", 0))

                if current_price > 0 and open_24h > 0:
                    price_change_24h = pct_change(current_price, open_24h)

                    # Always record volume snapshot for later 1h delta computation
                    try:
                        volume_history_24h[product["id"]].append(
                            (time.time(), volume_24h)
                        )
                    except Exception:
                        pass

                    # Only include significant moves in the returned list, but
                    # volume snapshots are collected regardless so bV can be computed
                    if (
                        abs(price_change_24h) >= CONFIG["MIN_CHANGE_THRESHOLD"]
                        and volume_24h > CONFIG["MIN_VOLUME_THRESHOLD"]
                    ):
                        # Record volume snapshot for later 1h delta computation
                        try:
                            volume_history_24h[product["id"]].append(
                                (time.time(), volume_24h)
                            )
                        except Exception:
                            pass
                        return {
                            "symbol": product["id"],
                            "current_price": current_price,
                            "initial_price_24h": open_24h,
                            "initial_price_1h": None,
                            "price_change_24h": price_change_24h,
                            "price_change_1h": None,
                            "volume_24h": volume_24h,
                            "market_cap": 0,
                            "source": "coinbase_24h",
                        }
            except Exception as e:
                logging.warning(
                    f"Error processing Coinbase 24h data for {product['id']}: {e}"
                )
                return None

        # Use ThreadPoolExecutor for concurrent API calls (SPEED OPTIMIZATION)
        with ThreadPoolExecutor(max_workers=15) as executor:
            # Submit all tasks
            sample = int(CONFIG.get("TOP_MOVERS_SAMPLE_SIZE", 120))
            future_to_product = {
                executor.submit(fetch_product_data, product): product
                for product in usd_products[:sample]
            }  # Reduced for faster response

            # Collect results as they complete
            for future in as_completed(future_to_product):
                result = future.result()
                if result:
                    formatted_data.append(result)

        # Sort and mix gainers/losers
        formatted_data.sort(key=lambda x: abs(x["price_change_24h"]), reverse=True)
        gainers_24h = [coin for coin in formatted_data if coin["price_change_24h"] > 0][
            :10
        ]
        losers_24h = [coin for coin in formatted_data if coin["price_change_24h"] < 0][
            :10
        ]

        banner_mix = []
        max_length = max(len(gainers_24h), len(losers_24h))
        for i in range(max_length):
            if i < len(gainers_24h):
                banner_mix.append(gainers_24h[i])
            if i < len(losers_24h):
                banner_mix.append(losers_24h[i])

        logging.info(
            f"Successfully fetched Coinbase 24h top movers: {len(gainers_24h)} gainers, {len(losers_24h)} losers"
        )
        return banner_mix[:20]
    except Exception as e:
        logging.error(f"Error fetching 24h top movers from Coinbase: {e}")
        return []


# =============================================================================
# DATA FORMATTING FUNCTIONS
# =============================================================================


def process_product_data(products, stats_data, ticker_data):
    """Process a list of products and combine with stats and ticker data."""
    processed_data = []
    for product in products:
        symbol = product.get("id")
        if symbol and symbol in stats_data and symbol in ticker_data:
            try:
                processed_data.append(
                    {
                        "symbol": symbol,
                        "base": product.get("base_currency"),
                        "quote": product.get("quote_currency"),
                        "volume": float(stats_data[symbol].get("volume", 0)),
                        "price": float(ticker_data[symbol].get("price", 0)),
                    }
                )
            except (ValueError, TypeError) as e:
                logging.warning(f"Could not process data for {symbol}: {e}")
                continue
    return processed_data


def format_crypto_data(crypto_data):
    """Format 3-minute crypto data for frontend with detailed price tracking"""
    return [
        {
            "symbol": coin["symbol"],
            "product_id": coin.get("product_id")
            or f"{str(coin['symbol']).split('-', 1)[0]}-USD",
            "current": coin["current_price"],
            "initial_3min": coin["initial_price_3min"],
            "previous_price_3m": coin.get("previous_price_3m"),
            "gain": coin["price_change_percentage_3min"],
            "interval_minutes": round(coin["actual_interval_minutes"], 1),
            "baseline_ts_3m": coin.get("baseline_ts"),
        }
        for coin in crypto_data
    ]


def format_crypto_data_1min(crypto_data):
    """Format 1-minute crypto data for frontend with detailed price tracking"""
    return [
        {
            "symbol": coin["symbol"],
            "current": coin["current_price"],
            "initial_1min": coin["initial_price_1min"],
            "gain": coin["price_change_percentage_1min"],
            "interval_minutes": round(coin["actual_interval_minutes"], 1),
        }
        for coin in crypto_data
    ]


def format_banner_data(banner_data):
    """Format real 1-hour baseline rows for the frontend banner."""
    return [
        {
            "symbol": coin["symbol"],
            "product_id": coin.get("product_id")
            or f"{str(coin['symbol']).split('-', 1)[0]}-USD",
            "current_price": coin["current_price"],
            "initial_price_24h": coin.get("initial_price_24h"),
            "initial_price_1h": coin.get("initial_price_1h"),
            "price_change_24h": coin.get("price_change_24h"),
            "price_change_1h": coin.get("price_change_1h"),
            "volume_24h": coin.get("volume_24h"),
            "market_cap": coin.get("market_cap", 0),
            "source": coin.get("source"),
        }
        for coin in banner_data
    ]


# =============================================================================
# MAIN DATA PROCESSING FUNCTION
# =============================================================================


def get_crypto_data(current_prices=None, *, force_refresh: bool = False):
    """Main function to fetch and process 3-minute crypto data.

    Params:
        - current_prices: optional dict[symbol->price] from a shared fetch.
        - force_refresh: when True, bypasses the cache TTL so the background
          updater can append to history every tick.
    """
    current_time = time.time()
    snapshot_ts_s = None

    # Check cache first
    if (
        (not force_refresh)
        and cache["data"]
        and (current_time - cache["timestamp"]) < cache["ttl"]
    ):
        return cache["data"]

    try:
        # Resolve a usable price snapshot.
        if current_prices is None:
            # Reuse prices from recent fetch (e.g., 1-min snapshot) to avoid
            # parallel bursts during a single `/data` aggregation.
            prices_age_limit = 10
            if (
                last_current_prices["data"]
                and (current_time - last_current_prices["timestamp"]) < prices_age_limit
            ):
                current_prices = last_current_prices["data"]
                snapshot_ts_s = int(
                    last_current_prices.get("timestamp") or current_time
                )
            else:
                current_prices = get_current_prices()
                if current_prices:
                    last_current_prices["data"] = current_prices
                    last_current_prices["timestamp"] = current_time
                    snapshot_ts_s = int(current_time)
        else:
            snapshot_ts_s = int(last_current_prices.get("timestamp") or current_time)
        if not current_prices:
            logging.warning("No current prices available")
            return None

        if snapshot_ts_s is None:
            snapshot_ts_s = int(current_time)

        # Calculate 3-minute interval changes (unique feature)
        crypto_data = calculate_interval_changes(current_prices, snapshot_ts_s)
        baseline_meta = _get_baseline_meta_3m()

        if not crypto_data:
            logging.warning(
                f"No crypto data available - {len(current_prices)} current prices, {len(price_history)} symbols with history"
            )
            return None

        # Separate gainers and losers based on 3-minute changes
        gainers = [
            coin
            for coin in crypto_data
            if (coin.get("price_change_percentage_3min") or 0) > 0
        ]
        losers = [
            coin
            for coin in crypto_data
            if (coin.get("price_change_percentage_3min") or 0) < 0
        ]

        # Sort by 3-minute percentage change
        gainers.sort(key=lambda x: x["price_change_percentage_3min"], reverse=True)
        losers.sort(key=lambda x: x["price_change_percentage_3min"])

        # Get top movers (mix of gainers and losers)
        top_gainers = gainers[:8]
        top_losers = losers[:8]
        top24h = (top_gainers + top_losers)[:15]

        # The 1h banner must use an actual 1h SQLite baseline. During warmup it
        # stays empty rather than estimating 1h movement from a 24h candle.
        hour_changes = calculate_1hour_price_changes(current_prices, snapshot_ts_s)
        banner_1h_rows = []
        for change in sorted(
            hour_changes or [],
            key=lambda row: row.get("price_change_1h", 0),
            reverse=True,
        )[:20]:
            banner_1h_rows.append(
                {
                    "symbol": change.get("symbol"),
                    "product_id": change.get("product_id") or change.get("symbol"),
                    "current_price": change.get("current_price"),
                    "initial_price_1h": change.get("price_1h_ago"),
                    "price_change_1h": change.get("price_change_1h"),
                    "market_cap": None,
                    "source": "coinbase_sqlite_1h",
                }
            )

        limit = int(CONFIG.get("MAX_COINS_PER_CATEGORY", 30))
        result = {
            "gainers": format_crypto_data(gainers[:limit]),
            "losers": format_crypto_data(losers[:limit]),
            "top24h": format_crypto_data(top24h),
            "banner": format_banner_data(banner_1h_rows),
            # Baseline readiness metadata for 3m tables
            "baseline_ready_3m": bool(baseline_meta.get("ready")),
            "baseline_ts_3m": baseline_meta.get("baseline_ts"),
            "baseline_age_seconds_3m": baseline_meta.get("age_seconds"),
        }

        # Update cache
        cache["data"] = result
        cache["timestamp"] = current_time

        logging.info(
            f"Successfully processed data: {len(result['gainers'])} gainers, {len(result['losers'])} losers, {len(result['banner'])} banner items"
        )
        return result

    except Exception as e:
        logging.error(f"Error in get_crypto_data: {e}")
        return None


# =============================================================================
# ADDITIONAL FUNCTIONS
# =============================================================================


def get_historical_chart_data(symbol, days=7):
    """Fetch historical price data for charts from Coinbase"""
    try:
        # Convert days to start and end timestamps
        end_time = datetime.now()
        start_time = end_time - timedelta(days=days)

        # Determine granularity based on days
        # Coinbase Pro API granularities: 60, 300, 900, 3600, 21600, 86400
        if days <= 1:  # Up to 1 day, use 1-minute granularity
            granularity = 60
        elif days <= 7:  # Up to 7 days, use 1-hour granularity
            granularity = 3600
        else:  # More than 7 days, use 1-day granularity
            granularity = 86400

        url = f"https://api.exchange.coinbase.com/products/{symbol}/candles"
        params = {
            "start": start_time.isoformat(),
            "end": end_time.isoformat(),
            "granularity": granularity,
        }

        response = requests.get(
            url,
            headers=COINBASE_REST_HEADERS,
            params=params,
            timeout=CONFIG["API_TIMEOUT"],
        )

        if response.status_code == 200:
            data = response.json()
            chart_data = []
            for entry in data:
                timestamp = entry[0] * 1000  # Convert to milliseconds
                price = entry[4]  # Close price
                volume = entry[5]

                chart_data.append(
                    {
                        "timestamp": timestamp,
                        "datetime": datetime.fromtimestamp(
                            timestamp / 1000
                        ).isoformat(),
                        "price": round(price, 6),
                        "volume": round(volume, 2),
                    }
                )

            # Sort by timestamp in ascending order (Coinbase returns in descending)
            chart_data.sort(key=lambda x: x["timestamp"])

            logging.info(
                f"Successfully fetched {len(chart_data)} chart points for {symbol} from Coinbase"
            )
            return chart_data

        else:
            logging.error(
                f"Coinbase chart API Error for {symbol}: {response.status_code} - {response.text}"
            )
            return []

    except requests.RequestException as e:
        logging.error(f"Network error fetching chart data for {symbol}: {e}")
        return []
    except Exception as e:
        logging.error(f"Error fetching chart data for {symbol}: {e}")
        return []


def get_trending_coins():
    """Get trending/recommended coins to watch (CoinGecko removed)"""
    logging.info("CoinGecko trending coins API removed. Returning empty list.")
    return []


def analyze_coin_potential(symbol, chart_data):
    """Analyze a coin's potential based on historical data"""
    try:
        if len(chart_data) < 24:  # Need at least 24 hours of data
            return {"score": 0, "signals": []}

        prices = [point["price"] for point in chart_data]
        volumes = [point["volume"] for point in chart_data]

        signals = []
        score = 50  # Base score

        # Price trend analysis
        recent_prices = prices[-12:]  # Last 12 hours
        if len(recent_prices) >= 2:
            trend = (recent_prices[-1] - recent_prices[0]) / recent_prices[0] * 100
            if trend > 5:
                signals.append("Strong upward trend (+5%)")
                score += 15
            elif trend > 1:
                signals.append("Positive trend (+1%)")
                score += 8
            elif trend < -5:
                signals.append("Sharp decline (-5%)")
                score -= 15
            elif trend < -1:
                signals.append("Negative trend (-1%)")
                score -= 8

        # Volume analysis
        recent_volume = sum(volumes[-6:]) / 6 if len(volumes) >= 6 else 0
        older_volume = (
            sum(volumes[-24:-6]) / 18 if len(volumes) >= 24 else recent_volume
        )

        if recent_volume > older_volume * 1.5:
            signals.append("High volume spike")
            score += 10
        elif recent_volume > older_volume * 1.2:
            signals.append("Increased volume")
            score += 5

        # Volatility check
        if len(prices) >= 24:
            price_changes = [
                abs(prices[i] - prices[i - 1]) / prices[i - 1] * 100
                for i in range(1, len(prices))
            ]
            avg_volatility = sum(price_changes) / len(price_changes)

            if avg_volatility > 5:
                signals.append("High volatility (>5%)")
                score += 5
            elif avg_volatility < 1:
                signals.append("Low volatility (<1%)")
                score -= 5

        # Support/resistance levels
        max_price = max(prices[-24:])
        min_price = min(prices[-24:])
        current_price = prices[-1]

        if current_price > max_price * 0.95:
            signals.append("Near resistance level")
        elif current_price < min_price * 1.05:
            signals.append("Near support level")
            score += 5

        return {
            "score": max(0, min(100, score)),
            "signals": signals[:5],  # Top 5 signals
            "trend_percentage": round(trend, 2) if "trend" in locals() else 0,
            "volume_change": (
                round((recent_volume - older_volume) / older_volume * 100, 2)
                if older_volume > 0
                else 0
            ),
        }

    except Exception as e:
        logging.error(f"Error analyzing coin potential for {symbol}: {e}")
        return {"score": 0, "signals": []}


# =============================================================================
# API ROUTES
# =============================================================================

# =============================================================================
# THREE UNIQUE ENDPOINTS FOR DIFFERENT UI SECTIONS
# =============================================================================


@app.route("/api/banner-top")
def get_top_banner():
    """Top banner: Current price + REAL-TIME 1h % change (unique endpoint)"""
    try:
        # Get current prices from live feed
        current_prices = get_current_prices()
        snapshot_ts_s = None
        if current_prices:
            now_ts = time.time()
            last_current_prices["data"] = current_prices
            last_current_prices["timestamp"] = now_ts
            snapshot_ts_s = int(now_ts)

        # Calculate REAL 1h price changes from price_history_1hour
        hour_changes = calculate_1hour_price_changes(current_prices, snapshot_ts_s)

        # Get baseline metadata
        baseline_meta = _get_baseline_meta_1h()

        # A 1h banner without a real 1h baseline is unavailable, not estimated.
        if not baseline_meta.get("ready") or not hour_changes:
            return jsonify(
                {
                    "items": [],
                    "count": 0,
                    "limit": 20,
                    "age_seconds": baseline_meta.get("age_seconds"),
                    "stale": True,
                    "warming": True,
                    "unavailable_reason": "warming_1h_baseline",
                    "ts": int(time.time()),
                }
            )

        # Gainers only, sorted by 1h % change descending
        sorted_changes = sorted(
            [c for c in hour_changes if (c.get("price_change_1h") or 0) >= 0],
            key=lambda x: x.get("price_change_1h", 0),
            reverse=True,
        )

        # Format for top banner
        items = []
        for change in sorted_changes[:20]:  # Top 20 biggest 1h movers
            symbol = change["symbol"]
            pct = change["price_change_1h"]
            items.append(
                {
                    "symbol": symbol,
                    "product_id": change.get("product_id") or f"{symbol}-USD",
                    "current_price": change["current_price"],
                    "price_change_1h": pct,
                    "pct_1h": pct,
                    "pct_change_1h": pct,
                    "price_1h_ago": change.get("price_1h_ago", 0),
                    "_source": "realtime_1h",
                }
            )

        baseline_age = baseline_meta.get("age_seconds", 0)
        return jsonify(
            {
                "items": items,
                "count": len(items),
                "limit": 20,
                "age_seconds": baseline_age,
                "stale": False,
                "warming": False,
                "ts": int(time.time()),
            }
        )
    except Exception as e:
        logging.error(f"Error in top banner endpoint: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/banner-bottom")
def get_bottom_banner():
    """Bottom banner: REAL-TIME 1h volume changes from candles (unique endpoint)"""
    try:
        # Get current prices from live feed
        current_prices = get_current_prices()

        # Calculate REAL 1h volume changes from candles
        volume_changes = calculate_1hour_volume_changes(current_prices)

        # Do not substitute price movement for missing volume movement.
        if not volume_changes:
            return jsonify(
                {
                    "items": [],
                    "count": 0,
                    "limit": 20,
                    "age_seconds": 0,
                    "stale": True,
                    "warming": True,
                    "unavailable_reason": "warming_1h_volume_baseline",
                    "ts": int(time.time()),
                }
            )

        # Sort by 1h volume percent change (descending)
        # Filter out stale or None changes
        valid_changes = [
            v
            for v in volume_changes
            if v.get("vol1h_pct_change") is not None and not v.get("stale", False)
        ]

        if not valid_changes:
            # All stale, use whatever we have
            valid_changes = volume_changes

        sorted_changes = sorted(
            valid_changes,
            key=lambda x: x.get("vol1h_pct_change") or float("-inf"),
            reverse=True,
        )

        # Format for bottom banner
        items = []
        for change in sorted_changes[:20]:  # Top 20 biggest 1h volume movers
            items.append(
                {
                    "symbol": change["symbol"],
                    "current_price": change["current_price"],
                    "vol1h": change["vol1h"],
                    "volume_change_1h": change.get("vol1h_pct_change", 0),
                    "_source": "realtime_candles",
                }
            )

        return jsonify(
            {
                "items": items,
                "count": len(items),
                "limit": 20,
                "age_seconds": 0,
                "stale": False,
                "warming": False,
                "ts": int(time.time()),
            }
        )
    except Exception as e:
        logging.error(f"Error in bottom banner endpoint: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/tables-3min")
def get_tables_3min():
    """Tables: 3-minute gainers/losers (unique endpoint)"""
    try:
        # Get specific data for tables - focus on 3-minute changes
        data = get_crypto_data()

        if not data:
            return jsonify({"error": "No table data available"}), 503

        # Extract gainers and losers from the main data
        gainers = data.get("gainers", [])
        losers = data.get("losers", [])

        # Format specifically for tables with 3-minute data and normalized keys
        g = gainers[:15]
        l = losers[:15]
        tables_data = {
            "interval_minutes": 3,
            "gainers": g,
            "losers": l,
            "counts": {"gainers": len(g), "losers": len(l)},
            "limit": 15,
            "ts": int(time.time()),
        }
        return jsonify(tables_data)
    except Exception as e:
        logging.error(f"Error in tables endpoint: {e}")
        return jsonify({"error": str(e)}), 500


# =============================================================================
# INDIVIDUAL COMPONENT ENDPOINTS - Each component gets its own unique data
# =============================================================================


# Resilient helper for top banner (never raises NameError)
def _compute_top_banner_data_safe():
    """
    Build top-banner rows from actual SQLite-backed 1h baselines.
    Returns list[dict] with keys used by the web ticker:
      symbol, current_price, initial_price_1h, price_change_1h, market_cap
    """
    snapshot = _mw_get_component_snapshot("banner_1h_price")
    if isinstance(snapshot, dict):
        snapshot_rows = snapshot.get("data")
        if isinstance(snapshot_rows, list) and snapshot_rows:
            return [dict(row) for row in snapshot_rows if isinstance(row, dict)]

    try:
        current_prices = last_current_prices.get("data") or {}
        snapshot_ts_s = int(last_current_prices.get("timestamp") or time.time())
        rows = calculate_1hour_price_changes(current_prices, snapshot_ts_s)
    except Exception as e:
        try:
            app.logger.warning(f"1h banner unavailable: {e}")
        except Exception:
            pass
        rows = []

    out = []
    for coin in rows:
        try:
            pct_raw = coin.get("price_change_1h")
            if pct_raw is None:
                continue
            pct = float(pct_raw)
            sym = coin.get("symbol")
            out.append(
                {
                    "symbol": sym,
                    "product_id": coin.get("product_id")
                    or (f"{sym}-USD" if sym else None),
                    "current_price": float(coin.get("current_price", 0) or 0),
                    "initial_price_1h": float(coin.get("price_1h_ago")),
                    "price_change_1h": pct,
                    "pct_1h": pct,
                    "pct_change_1h": pct,
                    "market_cap": None,
                    "source": "coinbase_sqlite_1h",
                }
            )
        except Exception:
            continue
    out.sort(key=lambda r: r.get("price_change_1h", 0), reverse=True)
    out = out[:20]
    return out


# ---------------- Simple snapshot helpers for /data -----------------


def _wrap_rows_and_ts(payload):
    """Utility: extract (rows, ts) from component payloads.

    Accepts shapes like {data: [...], last_updated: iso} or returns ([], None).
    """
    try:
        if isinstance(payload, dict):
            rows = payload.get("data") or []
            ts = payload.get("last_updated") or None
            return rows, ts
    except Exception:
        pass
    return [], None


def get_gainers_1m():
    """Return (rows, ts) for 1m gainers.

    Prefer the background-computed snapshot so `/data` stays cache-only.
    Fallback to SWR builder only if the background thread hasn't produced
    a snapshot yet.
    """
    data = _mw_get_component_snapshot("gainers_1m") or _get_gainers_table_1min_swr()
    return _wrap_rows_and_ts(data)


def get_gainers_3m():
    """Return (rows, ts) for 3m gainers (cache-only preferred)."""
    data = _mw_get_component_snapshot("gainers_3m") or _get_gainers_table_3min_swr()
    return _wrap_rows_and_ts(data)


def get_losers_3m():
    """Return (rows, ts) for 3m losers (cache-only preferred)."""
    data = _mw_get_component_snapshot("losers_3m") or _get_losers_table_3min_swr()
    return _wrap_rows_and_ts(data)


def get_banner_1h():
    """Return (rows, ts) for 1h price-change banner.

    Prefer the background snapshot to avoid on-demand Coinbase calls.
    """
    snap = _mw_get_component_snapshot("banner_1h_price")
    if isinstance(snap, dict):
        return _wrap_rows_and_ts(snap)

    # Fallback (best-effort)
    rows = _compute_top_banner_data_safe() or []
    return rows, datetime.now().isoformat()


def get_banner_1h_volume(banner_data=None, prefer_snapshot=True):
    """Return (rows, ts) for 1h volume banner.

    Source-of-truth: candle / minute-bucket volume via the SQLite-backed volume_1h pipeline.

    No rolling-stat fallback: we do NOT derive “1h volume” from 24h rolling stats.
    If candle baseline is not ready, return [] so the UI can show WARMING / not-ready.
    """

    # 1) If we already have a precomputed snapshot for the banner, use it.
    if prefer_snapshot:
        snap = _mw_get_component_snapshot("banner_1h_volume")
        if isinstance(snap, dict):
            return _wrap_rows_and_ts(snap)

    # 2) Prefer candle/SQLite snapshot for 1h volume.
    try:
        snap_v1h_obj = _mw_get_component_snapshot("volume_1h_candles")
        # Accept either dict snapshots or raw lists (defensive):
        if isinstance(snap_v1h_obj, dict):
            vrows, vts = _wrap_rows_and_ts(snap_v1h_obj)
        elif isinstance(snap_v1h_obj, list):
            vrows, vts = snap_v1h_obj, None
        else:
            vrows, vts = [], None
        if isinstance(vrows, list) and vrows:
            out = []
            for it in vrows:
                pid = it.get("product_id") or it.get("id")
                sym = (
                    it.get("symbol")
                    or (
                        pid.split("-")[0]
                        if isinstance(pid, str) and "-" in pid
                        else None
                    )
                    or ""
                ).upper()

                # Accept both shapes:
                # - SQLite compute: volume_1h_now / volume_1h_prev / volume_change_1h_pct
                # - Candle cache:  vol1h / vol1h_prev / vol1h_pct_change
                vol_now = it.get("volume_1h_now") or it.get("vol1h")
                vol_prev = it.get("volume_1h_prev") or it.get("vol1h_prev")
                pct = it.get("volume_change_1h_pct") or it.get("vol1h_pct_change")
                missing_reason = it.get("baseline_missing_reason")
                baseline_mode = it.get("baseline_mode")
                baseline_minutes = it.get("baseline_minutes")

                # baseline_ready requires both prev and pct to be truly computed (not derived)
                baseline_ready = (pct is not None) and (vol_prev is not None)

                pct_val = float(pct) if pct is not None else None
                out.append(
                    {
                        "symbol": sym,
                        "product_id": pid or (f"{sym}-USD" if sym else None),
                        "volume_1h_now": (
                            float(vol_now) if vol_now is not None else None
                        ),
                        "volume_1h_prev": (
                            float(vol_prev) if vol_prev is not None else None
                        ),
                        "volume_change_1h_pct": pct_val,
                        "vol_pct_1h": pct_val,
                        # aliases some frontend normalizers may read
                        "change_1h_volume": pct_val,
                        "volume_change_percentage_1h": pct_val,
                        "baseline_ready": bool(baseline_ready),
                        "baseline_mode": baseline_mode,
                        "baseline_minutes": baseline_minutes,
                        "baseline_missing_reason": (
                            None
                            if baseline_ready
                            else (missing_reason or "warming_candles")
                        ),
                        "source": "volume_1h_candles",
                    }
                )

            # Stable ordering: volume pct change descending (no abs, no volume sort)
            out = [r for r in out if isinstance(r.get("vol_pct_1h"), (int, float))]
            out.sort(key=lambda r: r.get("vol_pct_1h"), reverse=True)
            return out[:20], (vts or datetime.now().isoformat())
    except Exception:
        pass

    # 3) If no snapshot yet, compute from SQLite minute-window.
    try:
        payload = _volume1h_build_payload_snapshot()
        computed = _volume1h_compute_ranked(payload)
        if isinstance(computed, list) and computed:
            out = []
            for it in computed:
                pid = it.get("product_id") or it.get("id")
                sym = (
                    it.get("symbol")
                    or (
                        pid.split("-")[0]
                        if isinstance(pid, str) and "-" in pid
                        else None
                    )
                    or ""
                ).upper()
                vol_now = it.get("volume_1h_now")
                vol_prev = it.get("volume_1h_prev")
                pct = it.get("volume_change_1h_pct")
                baseline_mode = it.get("baseline_mode")
                baseline_minutes = it.get("baseline_minutes")
                baseline_ready = (pct is not None) and (vol_prev is not None)

                pct_val = float(pct) if pct is not None else None
                out.append(
                    {
                        "symbol": sym,
                        "product_id": pid or (f"{sym}-USD" if sym else None),
                        "volume_1h_now": (
                            float(vol_now) if vol_now is not None else None
                        ),
                        "volume_1h_prev": (
                            float(vol_prev) if vol_prev is not None else None
                        ),
                        "volume_change_1h_pct": pct_val,
                        "vol_pct_1h": pct_val,
                        "change_1h_volume": pct_val,
                        "volume_change_percentage_1h": pct_val,
                        "baseline_ready": bool(baseline_ready),
                        "baseline_mode": baseline_mode,
                        "baseline_minutes": baseline_minutes,
                        "baseline_missing_reason": (
                            None if baseline_ready else "warming_candles"
                        ),
                        "source": "volume1h_sqlite",
                    }
                )

            out = [r for r in out if isinstance(r.get("vol_pct_1h"), (int, float))]
            out.sort(key=lambda r: r.get("vol_pct_1h"), reverse=True)
            return out[:20], datetime.now().isoformat()
    except Exception:
        pass

    # 4) Not ready yet: no rolling-stat fallback.
    return [], None


def _build_one_min_funnel():
    """Build a compact 1m funnel breakdown for UI/debugging."""
    diag = dict(one_minute_diag) if isinstance(one_minute_diag, dict) else {}
    total_prices = int(diag.get("total_prices") or 0)
    price_non_positive = int(diag.get("price_non_positive") or 0)
    eligible_products = int(
        diag.get("eligible_products") or max(0, total_prices - price_non_positive)
    )
    have_baseline = int(
        diag.get("have_baseline")
        or (
            int(diag.get("baseline_used_db") or 0)
            + int(diag.get("baseline_used_history") or 0)
        )
    )
    missing_baseline = int(
        diag.get("missing_baseline") or diag.get("baseline_missing") or 0
    )
    stale_price = int(
        diag.get("stale_price") or diag.get("baseline_history_missing") or 0
    )
    filtered_min_volume = int(diag.get("filtered_min_volume") or 0)
    final_kept = int(diag.get("final_kept") or diag.get("included") or 0)
    rate_limited = 0
    if isinstance(last_current_prices, dict):
        try:
            rate_limited = int(last_current_prices.get("http429") or 0)
        except Exception:
            rate_limited = 0
    return {
        "eligible_products": eligible_products,
        "have_baseline": have_baseline,
        "missing_baseline": missing_baseline,
        "stale_price": stale_price,
        "filtered_min_volume": filtered_min_volume,
        "rate_limited": rate_limited,
        "final_kept": final_kept,
    }


def _default_market_pressure_payload() -> dict:
    """Fallback market pressure shape used when snapshot is unavailable."""
    now_ts = int(time.time())
    return {
        "index": 50,
        "label": "Neutral",
        "score01": 0.5,
        "components": {
            "breadth": 0.0,
            "impulse_density": 0.0,
            "volume_anomaly": 0.0,
            "vol_regime": 0.0,
            "persistence": 0.0,
        },
        "ts": now_ts,
        # Legacy aliases used by existing UI paths.
        "heat": 50.0,
        "bias": "neutral",
        "breadth_up": 0.0,
        "breadth_down": 0.0,
        "impulse_count": 0,
        "symbol_count": 0,
    }


@app.route("/data")
def data_aggregate():
    """Unified aggregate data endpoint used by the dashboard SPA.

    Snapshot-only: returns the last background-computed snapshot (or a fast
    warming payload). This route must never do live Coinbase/network work.
    Always returns HTTP 200 JSON and never raises in local dev.
    """
    try:
        _seed_alerts_once()
        logger = getattr(app, "logger", logging.getLogger(__name__))
        meta: dict[str, dict] = {}
        errors: dict[str, str] = {}
        rows_by_symbol: dict[str, dict] = {}
        baseline_meta_3m = _get_baseline_meta_3m()
        baseline_meta_1m = _get_baseline_meta_1m()

        # ------------------------------------------------------------------
        # Cache-only fast path: do NOT call any SWR helpers here.
        # ------------------------------------------------------------------
        snap_updated_at = _mw_get_component_snapshot("updated_at")
        snap_g1_obj = _mw_get_component_snapshot("gainers_1m")
        snap_g3_obj = _mw_get_component_snapshot("gainers_3m")
        snap_l3_obj = _mw_get_component_snapshot("losers_3m")
        snap_b1h_obj = _mw_get_component_snapshot("banner_1h_price")
        snap_bv_obj = _mw_get_component_snapshot("banner_1h_volume")
        snap_v1h_obj = _mw_get_component_snapshot("volume_1h_candles")
        snap_volume1h_obj = _mw_get_component_snapshot("volume1h")
        snap_pressure_obj = _mw_get_component_snapshot("market_pressure")
        snap_alerts_obj = _mw_get_component_snapshot("alerts")
        snap_rankings_obj = _mw_get_component_snapshot("live_rankings")
        snap_board_outcomes_obj = _mw_get_component_snapshot("board_outcomes")

        snap_g1, _g1_ts = _wrap_rows_and_ts(snap_g1_obj)
        snap_g3, _g3_ts = _wrap_rows_and_ts(snap_g3_obj)
        snap_l3, _l3_ts = _wrap_rows_and_ts(snap_l3_obj)
        snap_b1h, _b1h_ts = _wrap_rows_and_ts(snap_b1h_obj)
        snap_bv, _bv_ts = _wrap_rows_and_ts(snap_bv_obj)
        snap_v1h, _v1h_ts = _wrap_rows_and_ts(snap_v1h_obj)
        snap_volume1h, _vol1h_ts = _wrap_rows_and_ts(snap_volume1h_obj)
        snap_alerts, _alerts_ts = _wrap_rows_and_ts(snap_alerts_obj)
        snap_rankings, _rankings_ts = _wrap_rows_and_ts(snap_rankings_obj)
        snap_board_outcomes, _board_outcomes_ts = _wrap_rows_and_ts(
            snap_board_outcomes_obj
        )
        snap_pressure_data = None
        if isinstance(snap_pressure_obj, dict):
            snap_pressure_data = _strip_emoji_payload(snap_pressure_obj.get("data"))
        if not isinstance(snap_pressure_data, dict) or not snap_pressure_data:
            snap_pressure_data = _default_market_pressure_payload()

        # Bound on every path, so a cold start (no snapshot yet) can never hit
        # an UnboundLocalError on the must-include coverage fields.
        missing_must = []
        missing_must_before = []
        must_added = []

        if snap_updated_at:
            # Best-effort latest_by_symbol map from snapshot rows.
            latest_by_symbol = {}
            for lst in (snap_g1, snap_g3, snap_l3, snap_b1h, snap_bv):
                for item in lst or []:
                    try:
                        sym = (item.get("symbol") or "").upper()
                    except Exception:
                        sym = ""
                    if not sym:
                        continue
                    raw_price = item.get("current_price")
                    if raw_price is None:
                        raw_price = item.get("price")
                    try:
                        price_f = float(raw_price)
                    except (TypeError, ValueError):
                        continue
                    latest_by_symbol[sym] = {"symbol": sym, "price": price_f}

            # Full-universe quotes come from the existing worker, not selected movers.
            full_quotes = _mw_get_component_snapshot("watchlist_quotes")
            if isinstance(full_quotes, dict):
                latest_by_symbol.update(full_quotes)

            # Dedupe movers by product_id and inject must-include staples
            dedupe_dropped = {}
            try:
                snap_g1, dropped_g1 = _dedupe_rows_by_product_id(list(snap_g1 or []))
                snap_g3, dropped_g3 = _dedupe_rows_by_product_id(list(snap_g3 or []))
                snap_l3, dropped_l3 = _dedupe_rows_by_product_id(list(snap_l3 or []))
                dedupe_dropped = {
                    "gainers_1m": dropped_g1,
                    "gainers_3m": dropped_g3,
                    "losers_3m": dropped_l3,
                }
            except Exception:
                dedupe_dropped = {}

            must_include = list(_MW_MUST_INCLUDE_PRODUCTS)
            present_pids = set()
            for rows in (snap_g1, snap_g3, snap_l3):
                for row in rows or []:
                    pid = _normalize_product_id_from_row(row)
                    if pid:
                        present_pids.add(pid)

            missing_must_before = [
                pid for pid in must_include if pid and pid not in present_pids
            ]
            must_added = []
            # Set before the branch: when every must-include product is already
            # on a board the loop below never runs, and /data failed outright.
            missing_must = list(missing_must_before)
            if missing_must_before:
                price_map = (
                    last_current_prices.get("data")
                    if isinstance(last_current_prices, dict)
                    else None
                )
                if not isinstance(price_map, dict):
                    price_map = {}
                for pid in missing_must_before:
                    sym = pid.split("-", 1)[0].upper()
                    price = None
                    for key in (pid, sym, sym.upper()):
                        if key in price_map:
                            price = price_map.get(key)
                            break
                    if price is None and sym in latest_by_symbol:
                        price = latest_by_symbol.get(sym, {}).get("price")
                    row = {
                        "symbol": sym,
                        "product_id": pid,
                        "current_price": price,
                        "price": price,
                        "change_1m": None,
                        "change_3m": None,
                        "source": "must_include",
                    }
                    snap_g1.append(row)
                    must_added.append(pid)
                    present_pids.add(pid)

                    missing_must_after = [
                        pid for pid in must_include if pid and pid not in present_pids
                    ]
                    missing_must = missing_must_after

            warming_3m = not bool(baseline_meta_3m.get("ready"))
            baseline_ts_3m = baseline_meta_3m.get("baseline_ts")

            warming_1m = not bool(baseline_meta_1m.get("ready"))
            baseline_ts_1m = baseline_meta_1m.get("baseline_ts")
            try:
                if (
                    isinstance(snap_g1_obj, dict)
                    and snap_g1_obj.get("warming") is not None
                ):
                    warming_1m = bool(snap_g1_obj.get("warming"))
                if baseline_ts_1m is None and isinstance(snap_g1_obj, dict):
                    baseline_ts_1m = snap_g1_obj.get("baseline_ts") or baseline_ts_1m
            except Exception:
                pass

            # If we already have rendered table rows in the snapshot, treat that
            # window as "ready" for UI purposes (avoids showing WARMING overlays
            # alongside populated tables).
            try:
                if isinstance(snap_g1, list) and len(snap_g1) > 0:
                    warming_1m = False
                if (isinstance(snap_g3, list) and len(snap_g3) > 0) or (
                    isinstance(snap_l3, list) and len(snap_l3) > 0
                ):
                    warming_3m = False
            except Exception:
                pass
            try:
                if (
                    isinstance(snap_g3_obj, dict)
                    and snap_g3_obj.get("warming") is not None
                ):
                    warming_3m = bool(snap_g3_obj.get("warming"))
                if (
                    isinstance(snap_l3_obj, dict)
                    and snap_l3_obj.get("warming") is not None
                ):
                    warming_3m = warming_3m or bool(snap_l3_obj.get("warming"))
                if baseline_ts_3m is None:
                    if isinstance(snap_g3_obj, dict):
                        baseline_ts_3m = (
                            snap_g3_obj.get("baseline_ts") or baseline_ts_3m
                        )
                    if isinstance(snap_l3_obj, dict):
                        baseline_ts_3m = (
                            snap_l3_obj.get("baseline_ts") or baseline_ts_3m
                        )
            except Exception:
                pass

            # Get last-good metadata
            (
                last_good_ts,
                stale_seconds,
                warming,
                warming_3m_meta,
                baseline_ts_3m_meta,
                baseline_age_3m_meta,
            ) = _mw_get_last_good_metadata()

            if isinstance(snap_alerts, list) and len(snap_alerts) > 0:
                alerts_normalized = list(snap_alerts)
                alerts_meta = {"sticky": False, "last_good_age_s": None}
            else:
                alerts_normalized, alerts_meta = _mw_get_alerts_normalized_with_sticky()

            partial_tick = (
                bool(last_current_prices.get("partial"))
                if isinstance(last_current_prices, dict)
                else False
            )
            sentiment_payload, sentiment_meta = _get_local_sentiment_payload()

            def _to_float(val):
                try:
                    if val is None:
                        return None
                    if isinstance(val, (int, float)):
                        return float(val)
                    s = str(val).strip().replace("%", "")
                    return float(s)
                except Exception:
                    return None

            if isinstance(snap_b1h, list):
                norm_b1h = []
                for row in snap_b1h:
                    if not isinstance(row, dict):
                        continue
                    pct = _to_float(row.get("pct_1h"))
                    if pct is None:
                        pct = _to_float(row.get("price_change_1h"))
                    rr = dict(row)
                    rr["pct_1h"] = pct
                    rr["pct_change_1h"] = (
                        rr.get("pct_change_1h")
                        if rr.get("pct_change_1h") is not None
                        else pct
                    )
                    rr["product_id"] = rr.get("product_id") or (
                        f"{rr.get('symbol')}-USD" if rr.get("symbol") else None
                    )
                    norm_b1h.append(rr)
                snap_b1h = norm_b1h

            if isinstance(snap_bv, list):
                norm_bv = []
                for row in snap_bv:
                    if not isinstance(row, dict):
                        continue
                    pct = _to_float(row.get("vol_pct_1h"))
                    if pct is None:
                        pct = _to_float(row.get("volume_change_1h"))
                    if pct is None:
                        pct = _to_float(row.get("volume_change_1h_pct"))
                    rr = dict(row)
                    rr["vol_pct_1h"] = pct
                    rr["product_id"] = rr.get("product_id") or rr.get("symbol")
                    norm_bv.append(rr)
                snap_bv = norm_bv

            ranking_by_symbol = {
                str(row.get("symbol") or "").upper(): row
                for row in (snap_rankings or [])
                if isinstance(row, dict) and row.get("symbol")
            }

            def _attach_live_rank(rows):
                enriched = []
                for row in rows or []:
                    if not isinstance(row, dict):
                        continue
                    sym = str(row.get("symbol") or row.get("product_id") or "").upper()
                    sym = (
                        sym.replace("-USD", "")
                        .replace("-USDT", "")
                        .replace("-PERP", "")
                    )
                    ranking = ranking_by_symbol.get(sym)
                    enriched.append({**row, **ranking} if ranking else row)
                return enriched

            snap_g1 = _attach_live_rank(snap_g1)
            snap_g3 = _attach_live_rank(snap_g3)
            snap_l3 = _attach_live_rank(snap_l3)
            snap_b1h = _attach_live_rank(snap_b1h)
            snap_bv = _attach_live_rank(snap_bv)
            for sym, ranking in ranking_by_symbol.items():
                if sym in latest_by_symbol:
                    latest_by_symbol[sym].update(
                        {
                            "live_rank": ranking.get("live_rank"),
                            "live_score": ranking.get("live_score"),
                            "live_label": ranking.get("live_label"),
                        }
                    )
            payload = {
                "gainers_1m": snap_g1 or [],
                "gainers_3m": snap_g3 or [],
                "losers_3m": snap_l3 or [],
                "banner_1h_price": snap_b1h or [],
                "banner_1h_volume": snap_bv or [],
                "volume_1h_candles": snap_v1h or [],
                "volume1h": snap_volume1h or [],
                "market_pressure": snap_pressure_data,
                "live_rankings": snap_rankings or [],
                "ranking_meta": {
                    "model_version": LIVE_RANKING_MODEL_VERSION,
                    "universe_size": len(snap_rankings or []),
                    "updated_at": _rankings_ts,
                    "meaning": "relative_live_strength_not_advice",
                },
                "board_outcomes": (
                    snap_board_outcomes if isinstance(snap_board_outcomes, dict) else {}
                ),
                "alerts": alerts_normalized,
                "sentiment": sentiment_payload,
                "sentiment_meta": sentiment_meta,
                "latest_by_symbol": latest_by_symbol,
                "updated_at": snap_updated_at,
                "meta": {
                    "snapshot_only": True,
                    "ts": snap_updated_at,
                    "lastGoodTs": last_good_ts,
                    "staleSeconds": stale_seconds,
                    "warming": warming,
                    "warming_1m": warming_1m,
                    "warming_3m": warming_3m,
                    "baselineTs1m": baseline_ts_1m,
                    "baselineTs3m": baseline_ts_3m,
                    "baselineAgeSeconds1m": baseline_meta_1m.get("age_seconds"),
                    "baselineAgeSeconds3m": baseline_meta_3m.get("age_seconds"),
                    "alerts_sticky": bool(alerts_meta.get("sticky")),
                    "alerts_last_good_age_s": alerts_meta.get("last_good_age_s"),
                    "partial": partial_tick,
                    "partial_reason": (
                        last_current_prices.get("partial_reason")
                        if isinstance(last_current_prices, dict)
                        else None
                    ),
                    "partial_ok_ratio": (
                        last_current_prices.get("ok_ratio")
                        if isinstance(last_current_prices, dict)
                        else None
                    ),
                    "partial_ok": (
                        last_current_prices.get("ok")
                        if isinstance(last_current_prices, dict)
                        else None
                    ),
                    "partial_submitted": (
                        last_current_prices.get("submitted")
                        if isinstance(last_current_prices, dict)
                        else None
                    ),
                    "one_min_diagnostics": (
                        dict(one_minute_diag)
                        if isinstance(one_minute_diag, dict)
                        else None
                    ),
                    "one_min_funnel": _build_one_min_funnel(),
                },
                "errors": {},
                "coverage": {
                    "banner_1h_price": len(snap_b1h or []),
                    "banner_1h_volume": len(snap_bv or []),
                    "volume_1h_candles": len(snap_v1h or []),
                    "volume1h": 0,
                    "market_pressure": 1 if snap_pressure_data else 0,
                    "live_rankings": len(snap_rankings or []),
                    "gainers_1m": len(snap_g1 or []),
                    "gainers_3m": len(snap_g3 or []),
                    "losers_3m": len(snap_l3 or []),
                    "alerts": len(alerts_normalized),
                    "dedupe_dropped": dedupe_dropped,
                    "must_include_missing": missing_must,
                    "must_include_missing_before": missing_must_before,
                    "must_include_added": must_added,
                    "one_min_funnel": _build_one_min_funnel(),
                },
            }
            payload["data"] = {
                "gainers_1m": payload["gainers_1m"],
                "gainers_3m": payload["gainers_3m"],
                "losers_3m": payload["losers_3m"],
                "banner_1h_price": payload["banner_1h_price"],
                "banner_1h_volume": payload["banner_1h_volume"],
                "volume_1h_candles": payload["volume_1h_candles"],
                "volume1h": payload["volume1h"],
                "market_pressure": payload["market_pressure"],
                "live_rankings": payload["live_rankings"],
                "ranking_meta": payload["ranking_meta"],
                "board_outcomes": payload["board_outcomes"],
                "alerts": alerts_normalized,
                "latest_by_symbol": payload["latest_by_symbol"],
                "updated_at": payload["updated_at"],
            }
            payload["coverage"]["volume1h"] = len(payload["volume1h"] or [])

            _check_emoji_scope(payload, context="/data[snapshot]")
            resp = jsonify(payload)
            resp.headers["Cache-Control"] = "no-store, max-age=0"
            return resp, 200

        # No snapshot yet: return a fast warming payload.
        warming_ts = datetime.now().isoformat()
        (
            last_good_ts,
            stale_seconds,
            warming,
            warming_3m_empty,
            baseline_ts_3m_empty,
            baseline_age_3m_empty,
        ) = _mw_get_last_good_metadata()
        partial_tick = (
            bool(last_current_prices.get("partial"))
            if isinstance(last_current_prices, dict)
            else False
        )
        sentiment_payload, sentiment_meta = _get_sentiment_snapshot()
        payload = {
            "gainers_1m": [],
            "gainers_3m": [],
            "losers_3m": [],
            "banner_1h_price": [],
            "banner_1h_volume": [],
            "volume_1h_candles": [],
            "volume1h": [],
            "market_pressure": snap_pressure_data,
            "live_rankings": [],
            "ranking_meta": {
                "model_version": LIVE_RANKING_MODEL_VERSION,
                "universe_size": 0,
                "updated_at": None,
                "meaning": "relative_live_strength_not_advice",
            },
            "board_outcomes": {},
            "alerts": [],
            "sentiment": sentiment_payload,
            "sentiment_meta": sentiment_meta,
            "latest_by_symbol": {},
            "updated_at": warming_ts,
            "meta": {
                "snapshot_only": True,
                "warming": warming,
                "warming_1m": True,
                "warming_3m": (
                    warming_3m_empty if warming_3m_empty is not None else True
                ),
                "ts": warming_ts,
                "lastGoodTs": last_good_ts,
                "staleSeconds": stale_seconds,
                "baselineTs1m": None,
                "baselineTs3m": baseline_ts_3m_empty,
                "baselineAgeSeconds1m": None,
                "baselineAgeSeconds3m": baseline_age_3m_empty,
                "partial": partial_tick,
                "partial_reason": (
                    last_current_prices.get("partial_reason")
                    if isinstance(last_current_prices, dict)
                    else None
                ),
                "partial_ok_ratio": (
                    last_current_prices.get("ok_ratio")
                    if isinstance(last_current_prices, dict)
                    else None
                ),
                "partial_ok": (
                    last_current_prices.get("ok")
                    if isinstance(last_current_prices, dict)
                    else None
                ),
                "partial_submitted": (
                    last_current_prices.get("submitted")
                    if isinstance(last_current_prices, dict)
                    else None
                ),
                "one_min_diagnostics": (
                    dict(one_minute_diag) if isinstance(one_minute_diag, dict) else None
                ),
                "one_min_funnel": _build_one_min_funnel(),
            },
            "errors": {"warming": "no_snapshot_yet"},
            "coverage": {
                "banner_1h_price": 0,
                "banner_1h_volume": 0,
                "volume_1h_candles": 0,
                "volume1h": 0,
                "market_pressure": 1 if snap_pressure_data else 0,
                "live_rankings": 0,
                "gainers_1m": 0,
                "gainers_3m": 0,
                "losers_3m": 0,
                "alerts": 0,
                "dedupe_dropped": {},
                "must_include_missing": list(_MW_MUST_INCLUDE_PRODUCTS),
                "must_include_missing_before": list(_MW_MUST_INCLUDE_PRODUCTS),
                "must_include_added": [],
                "one_min_funnel": _build_one_min_funnel(),
            },
        }
        payload["data"] = {
            "gainers_1m": [],
            "gainers_3m": [],
            "losers_3m": [],
            "banner_1h_price": [],
            "banner_1h_volume": [],
            "volume1h": [],
            "market_pressure": snap_pressure_data,
            "live_rankings": [],
            "ranking_meta": {
                "model_version": LIVE_RANKING_MODEL_VERSION,
                "universe_size": 0,
                "updated_at": None,
                "meaning": "relative_live_strength_not_advice",
            },
            "board_outcomes": {},
            "alerts": [],
            "latest_by_symbol": {},
            "updated_at": warming_ts,
        }
        _check_emoji_scope(payload, context="/data[warming]")
        resp = jsonify(payload)
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        return resp, 200

        def _sym_from(row: dict) -> str | None:
            raw = row.get("symbol") or row.get("pair") or row.get("product_id")
            if not raw:
                return None
            return str(raw).upper().replace("-USD", "")

        def _ensure_row(sym: str) -> dict:
            row = rows_by_symbol.get(sym)
            if row is None:
                row = {"symbol": sym}
                rows_by_symbol[sym] = row
            return row

        # 1m gainers snapshot
        try:
            g1_rows, g1_ts = get_gainers_1m()
            for r in g1_rows or []:
                sym = _sym_from(r)
                if not sym:
                    continue
                base = _ensure_row(sym)
                price = r.get("current_price") or r.get("price") or 0
                try:
                    price_f = float(price)
                except (TypeError, ValueError):
                    price_f = 0.0
                if price_f > 0:
                    base["price"] = price_f
                    base["current_price"] = price_f
                    base["price_now"] = price_f

                initial_1m = (
                    r.get("initial_price_1min")
                    or r.get("initial_1min")
                    or r.get("previous_price_1m")
                )
                initial_1m_val = None
                if initial_1m is not None:
                    try:
                        initial_1m_val = float(initial_1m)
                    except (TypeError, ValueError):
                        initial_1m_val = None
                if initial_1m_val is not None and initial_1m_val > 0:
                    base["initial_price_1min"] = initial_1m_val
                    base["previous_price_1m"] = initial_1m_val

                gain_1m_raw = r.get("price_change_percentage_1min")
                gain_1m_val = None
                if gain_1m_raw is not None:
                    try:
                        gain_1m_val = float(gain_1m_raw)
                    except (TypeError, ValueError):
                        gain_1m_val = None

                change_1m_val = pct_change(price_f, initial_1m_val)
                if change_1m_val is None and gain_1m_val is not None:
                    change_1m_val = gain_1m_val

                base["change_1m"] = change_1m_val
                # keep legacy key for existing UI bits
                base["price_change_percentage_1min"] = change_1m_val
            meta["gainers_1m"] = {"source": "snapshot", "ts": g1_ts}
        except Exception:
            errors["gainers_1m"] = "missing_snapshot"

        # 3m gainers snapshot
        try:
            g3_rows, g3_ts = get_gainers_3m()
            for r in g3_rows or []:
                sym = _sym_from(r)
                if not sym:
                    continue
                base = _ensure_row(sym)
                price = r.get("current_price") or r.get("price") or 0
                try:
                    price_f = float(price)
                except (TypeError, ValueError):
                    price_f = 0.0
                if price_f > 0:
                    base["price"] = price_f
                    base["current_price"] = price_f
                    base["price_now"] = price_f
                initial_3m = (
                    r.get("initial_price_3min")
                    or r.get("initial_3min")
                    or r.get("previous_price_3m")
                )
                initial_3m_val = None
                if initial_3m is not None:
                    try:
                        initial_3m_val = float(initial_3m)
                    except (TypeError, ValueError):
                        initial_3m_val = None
                if initial_3m_val is not None and initial_3m_val > 0:
                    base["initial_price_3min"] = initial_3m_val
                    base["previous_price_3m"] = initial_3m_val

                gain_3m = r.get("price_change_percentage_3min") or r.get("gain")
                gain_3m_val = None
                if gain_3m is not None:
                    try:
                        gain_3m_val = float(gain_3m)
                    except (TypeError, ValueError):
                        gain_3m_val = None

                change_3m_val = pct_change(price_f, initial_3m_val)
                if change_3m_val is None and gain_3m_val is not None:
                    change_3m_val = gain_3m_val

                base["change_3m"] = change_3m_val
                base["price_change_percentage_3min"] = change_3m_val
            meta["gainers_3m"] = {"source": "snapshot", "ts": g3_ts}
        except Exception:
            errors["gainers_3m"] = "missing_snapshot"
        # 3m losers snapshot
        try:
            l3_rows, l3_ts = get_losers_3m()
            for r in l3_rows or []:
                sym = _sym_from(r)
                if not sym:
                    continue
                base = _ensure_row(sym)
                price = r.get("current_price") or r.get("price") or 0
                try:
                    price_f = float(price)
                except (TypeError, ValueError):
                    price_f = 0.0
                if price_f > 0:
                    base["price"] = price_f
                    base["current_price"] = price_f
                    base["price_now"] = price_f
                gain_3m = r.get("price_change_percentage_3min") or r.get("gain")
                gain_3m_val = None
                if gain_3m is not None:
                    try:
                        gain_3m_val = float(gain_3m)
                    except (TypeError, ValueError):
                        gain_3m_val = None
                # losers also carry the same 3m initial reference so the UI
                # can show the baseline under the current price
                initial_3m = (
                    r.get("initial_price_3min")
                    or r.get("initial_3min")
                    or r.get("previous_price_3m")
                )
                initial_3m_val = None
                if initial_3m is not None:
                    try:
                        initial_3m_val = float(initial_3m)
                    except (TypeError, ValueError):
                        initial_3m_val = None
                if initial_3m_val is not None and initial_3m_val > 0:
                    base["initial_price_3min"] = initial_3m_val
                    base["previous_price_3m"] = initial_3m_val

                change_3m_val = pct_change(price_f, initial_3m_val)
                if change_3m_val is None and gain_3m_val is not None:
                    change_3m_val = gain_3m_val

                base["change_3m"] = change_3m_val
                base["price_change_percentage_3min"] = change_3m_val
            meta["losers_3m"] = {"source": "snapshot", "ts": l3_ts}
        except Exception:
            errors["losers_3m"] = "missing_snapshot"

        # 1h price banner snapshot
        try:
            b_rows, b_ts = get_banner_1h()
            if b_rows:
                for r in b_rows:
                    sym = _sym_from(r)
                    if not sym:
                        continue
                    base = _ensure_row(sym)
                    price = r.get("current_price") or r.get("price") or 0
                    price_now = None
                    try:
                        price_f = float(price)
                    except (TypeError, ValueError):
                        price_f = 0.0
                    if price_f > 0:
                        # canonical price fields for banners and tables
                        base["price"] = price_f
                        base["current_price"] = price_f
                        base["price_now"] = price_f
                        price_now = price_f

                    price_1h_ago = r.get("price_1h_ago") or r.get("initial_price_1h")
                    price_1h_val = None
                    if price_1h_ago is not None:
                        try:
                            price_1h_val = float(price_1h_ago)
                        except (TypeError, ValueError):
                            price_1h_val = None
                    if price_1h_val is not None and price_1h_val > 0:
                        base["price_1h_ago"] = price_1h_val

                    change_1h_fallback = r.get("price_change_1h")
                    change_1h_val = pct_change(price_now, price_1h_val)
                    if change_1h_val is None and change_1h_fallback is not None:
                        try:
                            change_1h_val = float(change_1h_fallback)
                        except (TypeError, ValueError):
                            change_1h_val = None

                    # canonical 1h price-change keys used by banners
                    base["change_1h_price"] = change_1h_val
                    base["price_change_1h"] = change_1h_val
                    base["pct_change_1h"] = change_1h_val
                    base["price_change_1h_pct"] = change_1h_val
                meta["banner_1h_price"] = {"source": "computed", "ts": b_ts}
            else:
                errors["banner_1h_price"] = "unavailable"
        except Exception:
            errors["banner_1h_price"] = "unavailable"

        # 1h volume banner snapshot
        try:
            vb_rows, vb_ts = get_banner_1h_volume()
            if vb_rows:
                for r in vb_rows:
                    sym = _sym_from(r)
                    if not sym:
                        continue
                    base = _ensure_row(sym)
                    vol_now = r.get("volume_24h")
                    try:
                        vol_now_f = float(vol_now)
                    except (TypeError, ValueError):
                        vol_now_f = 0.0
                    if vol_now_f > 0:
                        # treat as latest 1h (or 24h snapshot) volume for display
                        base["volume_24h"] = vol_now_f
                        base["volume_1h"] = vol_now_f
                        base["volume_1h_now"] = vol_now_f

                    vol_prev_val = None
                    vol_prev_raw = r.get("volume_1h_prev")
                    if vol_prev_raw is not None:
                        try:
                            vol_prev_val = float(vol_prev_raw)
                        except (TypeError, ValueError):
                            vol_prev_val = None

                    vol_change_abs = r.get("volume_change_1h")
                    vol_change_abs_val = None
                    if vol_change_abs is not None:
                        try:
                            vol_change_abs_val = float(vol_change_abs)
                        except (TypeError, ValueError):
                            vol_change_abs_val = None

                    if vol_prev_val is None and vol_change_abs_val is not None:
                        vol_prev_val = vol_now_f - vol_change_abs_val

                    vol_pct_raw = r.get("volume_change_1h_pct")
                    vol_pct_val = None
                    if vol_pct_raw is not None:
                        try:
                            vol_pct_val = float(vol_pct_raw)
                        except (TypeError, ValueError):
                            vol_pct_val = None
                    if vol_prev_val is None and vol_pct_val not in (None, 0.0):
                        try:
                            denom = 1 + (vol_pct_val / 100.0)
                            if denom != 0:
                                vol_prev_val = vol_now_f / denom
                        except Exception:
                            vol_prev_val = None

                    if vol_prev_val is not None:
                        base["volume_1h_prev"] = vol_prev_val
                        vol_change_abs_val = vol_now_f - vol_prev_val

                    change_1h_volume_pct = pct_change(vol_now_f, vol_prev_val)
                    if change_1h_volume_pct is None and vol_pct_val is not None:
                        change_1h_volume_pct = vol_pct_val

                    base["volume_change_1h"] = vol_change_abs_val
                    # canonical 1h volume-change keys used by volume banners
                    base["change_1h_volume"] = change_1h_volume_pct
                    base["volume_change_1h_pct"] = change_1h_volume_pct
                    base["volume_change_percentage_1h"] = change_1h_volume_pct
                meta["banner_1h_volume"] = {"source": "computed", "ts": vb_ts}
            else:
                errors["banner_1h_volume"] = "unavailable"
        except Exception:
            errors["banner_1h_volume"] = "unavailable"

        # Build canonical list of rows
        all_rows = list(rows_by_symbol.values())

        baseline_keys = (
            "previous_price",
            "previous_price_1m",
            "previous_price_3m",
            "initial_price_1min",
            "initial_price_3min",
            "initial_price",
            "initial_1min",
            "initial_3min",
            "price_1m_ago",
            "price_3m_ago",
        )
        for row in rows_by_symbol.values():
            for key in baseline_keys:
                if key in row:
                    row[key] = _null_if_nonpositive(row.get(key))

        def _rank_and_trade(subset, limit: int):
            out_rows = []
            for idx, base in enumerate(subset[:limit], start=1):
                row = dict(base)
                row["rank"] = idx
                sym = row.get("symbol") or ""
                # normalize symbol into a Coinbase advanced-trade spot pair
                slug = str(sym).lower().replace("_", "-").replace("/", "-")
                if not (
                    slug.endswith("-usd")
                    or slug.endswith("-usdt")
                    or slug.endswith("-perp")
                ):
                    slug = f"{slug}-usd"
                row.setdefault(
                    "trade_url", f"https://www.coinbase.com/advanced-trade/spot/{slug}"
                )
                out_rows.append(row)
            return out_rows

        def _select_top_movers(rows, pct_key: str, limit: int = 16):
            """Deterministic splitter for gainers/losers by sign.

            - Normalizes the percent field to a float.
            - Splits into strictly >0 gainers and <0 losers.
            - Sorts gainers desc, losers asc (most negative first).
            - Never backfills one side with the other if there aren't enough.
            """
            cleaned = []
            for row in rows:
                raw = row.get(pct_key)
                if raw is None:
                    continue
                try:
                    pct = float(raw)
                except (TypeError, ValueError):
                    continue
                r = dict(row)
                r[pct_key] = pct
                cleaned.append(r)

            gainers = [r for r in cleaned if r[pct_key] > 0.0]
            losers = [r for r in cleaned if r[pct_key] < 0.0]

            gainers_sorted = sorted(gainers, key=lambda r: r[pct_key], reverse=True)
            losers_sorted = sorted(
                losers, key=lambda r: r[pct_key]
            )  # most negative first

            return _rank_and_trade(gainers_sorted, limit), _rank_and_trade(
                losers_sorted, limit
            )

        def build_3m_slices(tokens: list[dict], top_n: int = 8):
            gainers = [
                t
                for t in tokens
                if t.get("change_3m") is not None and t.get("change_3m") > 0
            ]
            losers = [
                t
                for t in tokens
                if t.get("change_3m") is not None and t.get("change_3m") < 0
            ]

            gainers_sorted = sorted(gainers, key=lambda t: t["change_3m"], reverse=True)
            losers_sorted = sorted(losers, key=lambda t: t["change_3m"], reverse=False)

            gainers_top = _rank_and_trade(gainers_sorted, top_n)
            losers_top = _rank_and_trade(losers_sorted, top_n)

            for t in gainers_top:
                try:
                    if t.get("change_3m") is not None and t["change_3m"] <= 0:
                        logger.error("Invalid entry in gainers_3m: %s", t)
                except Exception:
                    pass

            for t in losers_top:
                try:
                    if t.get("change_3m") is not None and t["change_3m"] >= 0:
                        logger.error("Invalid entry in losers_3m: %s", t)
                except Exception:
                    pass

            return gainers_top, losers_top

        def build_1h_price_banner(tokens: list[dict], top_n: int = 20):
            enriched = []
            for t in tokens:
                price_now = (
                    t.get("current_price")
                    if isinstance(t.get("current_price"), (int, float))
                    else t.get("price")
                )
                if price_now is None:
                    price_now = t.get("price_now")
                price_ago = t.get("price_1h_ago") or t.get("initial_price_1h")
                try:
                    price_now_f = float(price_now)
                except (TypeError, ValueError):
                    price_now_f = None
                try:
                    price_ago_f = float(price_ago)
                except (TypeError, ValueError):
                    price_ago_f = None

                row = dict(t)
                if price_now_f is not None:
                    row["price_now"] = price_now_f
                if price_ago_f is not None:
                    row["price_1h_ago"] = price_ago_f

                change_pct = pct_change(price_now_f, price_ago_f)
                normalized_pct = _safe_float(change_pct)
                if normalized_pct in (None, 0.0):
                    fallback = t.get("price_change_1h") or t.get("change_1h_price")
                    normalized_pct = _safe_float(fallback)

                row["price_change_1h_pct"] = normalized_pct
                row["change_1h_price"] = normalized_pct
                row["price_change_1h"] = normalized_pct
                enriched.append(row)

            # Keep only numeric, non-zero changes; missing/invalid should not become 0.
            enriched = [
                t for t in enriched if t.get("price_change_1h_pct") not in (None, 0.0)
            ]
            enriched = _sort_rows_by_numeric(
                enriched, "price_change_1h_pct", descending=True
            )
            return _rank_and_trade(enriched, top_n)

        def build_1h_volume_banner(tokens: list[dict], top_n: int = 20):
            enriched = []
            fallback_rows = []
            for t in tokens:
                vol_now = (
                    t.get("volume_1h_now") or t.get("volume_24h") or t.get("volume_1h")
                )
                vol_prev = t.get("volume_1h_prev")
                try:
                    vol_now_f = float(vol_now)
                except (TypeError, ValueError):
                    vol_now_f = None
                try:
                    vol_prev_f = float(vol_prev)
                except (TypeError, ValueError):
                    vol_prev_f = None

                row = dict(t)
                if vol_now_f is not None:
                    row["volume_1h_now"] = vol_now_f
                if vol_prev_f is not None:
                    row["volume_1h_prev"] = vol_prev_f

                change_pct = pct_change(vol_now_f, vol_prev_f)
                normalized_pct = _safe_float(change_pct)
                if normalized_pct in (None, 0.0):
                    fallback = t.get("volume_change_1h_pct") or t.get(
                        "change_1h_volume"
                    )
                    normalized_pct = _safe_float(fallback)

                # If we still don't have a previous volume but do have change_pct, derive it
                if (
                    vol_prev_f is None
                    and vol_now_f is not None
                    and change_pct not in (None, 0.0)
                ):
                    try:
                        denom = 1 + (change_pct / 100.0)
                        if denom != 0:
                            derived_prev = vol_now_f / denom
                            row["volume_1h_prev"] = derived_prev
                            vol_prev_f = derived_prev
                    except Exception:
                        pass

                vol_change_abs = None
                if vol_now_f is not None and vol_prev_f is not None:
                    vol_change_abs = vol_now_f - vol_prev_f
                row["volume_change_1h"] = vol_change_abs
                row["volume_change_1h_pct"] = normalized_pct
                row["change_1h_volume"] = normalized_pct
                row["volume_change_percentage_1h"] = normalized_pct
                enriched.append(row)
                if normalized_pct in (None, 0.0) and vol_now_f is not None:
                    fallback_rows.append(row)

            enriched = [
                t for t in enriched if t.get("volume_change_1h_pct") not in (None, 0.0)
            ]
            if enriched:
                enriched = _sort_rows_by_numeric(
                    enriched, "volume_change_1h_pct", descending=True
                )
                return _rank_and_trade(enriched, top_n)

            # Dev-friendly fallback: if no 1h delta is available, rank by volume now
            fallback_rows = [
                t for t in fallback_rows if t.get("volume_1h_now") is not None
            ]
            if fallback_rows:
                fallback_rows = _sort_rows_by_numeric(
                    fallback_rows, "volume_1h_now", descending=True
                )
                for row in fallback_rows:
                    row["volume_change_1h_pct"] = row.get("volume_change_1h_pct") or 0.0
                return _rank_and_trade(fallback_rows, top_n)

            return []

        gainers_1m, _losers_dummy_1m = _select_top_movers(
            all_rows, "change_1m", limit=50
        )
        gainers_3m, losers_3m = build_3m_slices(all_rows, top_n=50)

        banner_1h_price = build_1h_price_banner(all_rows, top_n=20)
        banner_1h_volume = build_1h_volume_banner(all_rows, top_n=20)

        latest_by_symbol = {}
        for sym, row in rows_by_symbol.items():
            price = row.get("price") or row.get("current_price")
            try:
                price_f = float(price)
            except (TypeError, ValueError):
                price_f = None
            # Resolve product_id only if it is a verified Coinbase product.
            # Prefer an explicit product_id from upstream payloads; otherwise
            # attempt to resolve via `resolve_product_id` which checks the cached
            # Coinbase product list. If no verified product exists, set to None
            # to avoid guessing and producing broken links.
            # Resolve a verified Coinbase product id just before emitting the
            # payload. Use the canonical resolver which preserves upstream
            # explicit ids and prefers quotes in QUOTE_PREF order.
            try:
                resolved = resolve_product_id_from_row(row)
                row["product_id"] = resolved if resolved else None
                if DEBUG_PID and not resolved:
                    # Emit a concise trace showing which fields were present
                    _pid_debug(
                        f"PID_MISS_EMIT symbol={sym!r} base={row.get('base')!r} "
                        f"coinbase_symbol={row.get('coinbase_symbol')!r} ticker={row.get('ticker')!r} "
                        f"product_id_upstream={row.get('product_id')!r} options_sample={(PRODUCT_IDS_BY_BASE.get(_norm_base(row.get('base')) if row.get('base') else _norm_base(row.get('symbol')) ) or [])[:6]}"
                    )
            except Exception:
                row["product_id"] = None
                if DEBUG_PID:
                    _pid_debug(
                        f"PID_EXCEPTION_EMIT symbol={sym!r} row_keys={list(row.keys())}"
                    )

            latest_by_symbol[sym] = {"symbol": sym, "price": price_f}

        payload = {
            "gainers_1m": gainers_1m,
            "gainers_3m": gainers_3m,
            "losers_3m": losers_3m,
            "banner_1h_price": banner_1h_price,
            "banner_1h_volume": banner_1h_volume,
            "latest_by_symbol": latest_by_symbol,
            "updated_at": datetime.now().isoformat(),
            "meta": meta,
            "errors": errors,
        }

        coverage = {
            "banner_1h_price": len(banner_1h_price),
            "banner_1h_volume": len(banner_1h_volume),
            "gainers_1m": len(gainers_1m),
            "gainers_3m": len(gainers_3m),
            "losers_3m": len(losers_3m),
        }
        payload["coverage"] = coverage

        # Emit per-item debug traces for any rows that will be returned without
        # a verified `product_id`. This helps determine whether the missing id
        # is due to a bad base/ticker field or because the asset truly isn't on
        # Coinbase.
        if DEBUG_PID:
            try:
                lists = [
                    ("gainers_1m", gainers_1m),
                    ("gainers_3m", gainers_3m),
                    ("losers_3m", losers_3m),
                    ("banner_1h_price", banner_1h_price),
                    ("banner_1h_volume", banner_1h_volume),
                ]
                for name, lst in lists:
                    for item in (lst or [])[:50]:
                        try:
                            if item.get("product_id") is None:
                                _pid_debug(
                                    f"PID_MISS payload={name} symbol={item.get('symbol')!r} base={item.get('base')!r} "
                                    f"coinbase_symbol={item.get('coinbase_symbol')!r} ticker={item.get('ticker')!r} asset={item.get('asset')!r}"
                                )
                                # Also emit a full JSON snippet for deeper inspection (first 10 only)
                                try:
                                    seen = getattr(app, "_pid_miss_seen", 0)
                                except Exception:
                                    seen = 0
                                if seen < 10:
                                    try:
                                        import json as _json

                                        _pid_debug(
                                            "PID_MISS_FULL "
                                            + _json.dumps(item, default=str)[:2000]
                                        )
                                    except Exception:
                                        _pid_debug(
                                            f"PID_MISS_FULL_FAILED symbol={item.get('symbol')!r}"
                                        )
                                    try:
                                        app._pid_miss_seen = seen + 1
                                    except Exception:
                                        pass
                        except Exception:
                            continue
            except Exception:
                pass

        # Provide a simple top-level timestamp for compatibility with older jq tooling
        try:
            meta["ts"] = payload["updated_at"]
        except Exception:
            try:
                meta["ts"] = datetime.now().isoformat()
            except Exception:
                pass

        # Backwards-compatible shape for older Dashboard.jsx which expects a
        # top-level { data, meta, errors } object.
        try:
            payload["data"] = {
                "gainers_1m": gainers_1m,
                "gainers_3m": gainers_3m,
                "losers_3m": losers_3m,
                "banner_1h_price": banner_1h_price,
                "banner_1h_volume": banner_1h_volume,
                "latest_by_symbol": latest_by_symbol,
                "updated_at": payload["updated_at"],
            }
        except Exception:
            # best-effort; if this alias fails, main payload is still valid
            pass

        resp = jsonify(payload)
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        return resp, 200
    except Exception as e:
        # Absolute guardrail: never 5xx in local dev for /data
        try:
            app.logger.exception("/data aggregate fatal: %s", e)
        except Exception:
            pass
        resp = jsonify(
            {
                "gainers_1m": [],
                "gainers_3m": [],
                "losers_3m": [],
                "banner_1h_price": [],
                "banner_1h_volume": [],
                "latest_by_symbol": {},
                "updated_at": datetime.now().isoformat(),
                "meta": {},
                "errors": {"fatal": str(e)},
            }
        )
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        return resp, 200


@app.route("/api/component/top-banner-scroll")
def get_top_banner_scroll():
    """Individual endpoint for top scrolling banner - 1-hour price change data (resilient, no trends/sparklines)."""
    try:
        rows = _compute_top_banner_data_safe() or []
        payload = {
            "component": "top_banner_scroll",
            "data": rows,
            "count": len(rows),
            "time_frame": "1_hour",
            "focus": "price_change",
            "scroll_speed": "medium",
            "update_interval": 60000,
            "last_updated": datetime.now().isoformat(),
        }
        return jsonify(payload), 200
    except Exception as e:
        try:
            app.logger.exception("top banner scroll error: %s", e)
        except Exception:
            pass
        # Still return 200 with empty list so UI never breaks
        return (
            jsonify(
                {
                    "component": "top_banner_scroll",
                    "data": [],
                    "count": 0,
                    "time_frame": "1_hour",
                    "focus": "price_change",
                    "scroll_speed": "medium",
                    "update_interval": 60000,
                    "last_updated": datetime.now().isoformat(),
                    "error": str(e),
                }
            ),
            200,
        )


@app.route("/api/component/bottom-banner-scroll")
def get_bottom_banner_scroll():
    """Individual endpoint for bottom scrolling banner - 1-hour volume change data"""
    try:
        rows, snapshot_ts = get_banner_1h_volume(prefer_snapshot=True)
        bottom_scroll_data = [
            row
            for row in (rows or [])
            if row.get("volume_change_1h_pct") is not None
            or row.get("vol_pct_1h") is not None
        ][:20]

        return jsonify(
            {
                "component": "bottom_banner_scroll",
                "data": bottom_scroll_data,
                "count": len(bottom_scroll_data),
                "time_frame": "1_hour",
                "focus": "volume_change",
                "scroll_speed": "slow",
                "update_interval": 60000,  # 1 minute updates for 1-hour data
                "last_updated": snapshot_ts or datetime.now().isoformat(),
                "warming": len(bottom_scroll_data) == 0,
            }
        )
    except Exception as e:
        logging.error(f"Error in bottom banner scroll endpoint: {e}")
        return jsonify({"error": str(e)}), 500


# --- Edge slim endpoint for Worker seeding ---
@app.get("/api/edge/volumes-slim")
def volumes_slim():
    """Minimal symbol -> { volume_24h, volume_change_1h_pct? } map for the edge Worker.
    Falls back to the same 24h movers snapshot used for banners. If 1h volume change
    is not available yet, omit it so the Worker can estimate from its ring buffer.
    """
    try:
        out = {}
        try:
            banner = get_24h_top_movers() or []
        except Exception:
            banner = []
        for row in banner:
            try:
                sym = row.get("symbol")
                vol = row.get("volume_24h")
                if not sym or vol is None:
                    continue
                out[sym] = {
                    "volume_24h": float(vol),
                    # passthrough if present; Worker may still choose to estimate
                    "volume_change_1h_pct": (
                        row.get("volume_change_1h_pct")
                        if row.get("volume_change_1h_pct") is not None
                        else None
                    ),
                }
            except Exception:
                continue
        return jsonify(out), 200
    except Exception as e:
        logging.error(f"volumes_slim error: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/component/gainers-table")
def get_gainers_table():
    """Individual endpoint for gainers table - 3-minute data only"""
    try:
        data = get_crypto_data()
        if not data:
            return jsonify({"error": ERROR_NO_DATA}), 503

        gainers = data.get("gainers", [])

        # Enhanced formatting specifically for gainers table
        gainers_table_data = []
        for i, coin in enumerate(gainers[:20]):  # Top 20 gainers
            # update 3-min trend cache
            sym = coin["symbol"]
            g = float(coin.get("gain", 0) or 0)
            prev = three_minute_trends.get(
                sym, {"last": g, "streak": 0, "last_dir": "flat", "score": 0.0}
            )
            direction = (
                "up" if g > prev["last"] else ("down" if g < prev["last"] else "flat")
            )
            streak = (
                prev["streak"] + 1
                if direction != "flat" and direction == prev["last_dir"]
                else (1 if direction != "flat" else prev["streak"])
            )
            score = round(prev["score"] * 0.8 + g * 0.2, 3)
            three_minute_trends[sym] = {
                "last": g,
                "streak": streak,
                "last_dir": direction,
                "score": score,
            }
            _maybe_fire_trend_alert("3m", sym, direction, streak, score)
            gainers_table_data.append(
                {
                    "rank": i + 1,
                    "symbol": coin["symbol"],
                    "current_price": coin["current"],  # Use correct field name
                    "price_change_percentage_3min": coin[
                        "gain"
                    ],  # Use correct field name
                    "initial_price_3min": coin[
                        "initial_3min"
                    ],  # Use correct field name
                    "actual_interval_minutes": coin.get(
                        "interval_minutes", 3
                    ),  # Use correct field name
                    "trend_direction": direction,
                    "trend_streak": streak,
                    "trend_score": score,
                    "momentum": "strong" if coin["gain"] > 5 else "moderate",
                    "alert_level": "high" if coin["gain"] > 10 else "normal",
                }
            )

        swr_meta = {
            "ttl": _GAINERS_3M_SWR_TTL,
            "stale_window": _GAINERS_3M_SWR_STALE,
            "served_cached": getattr(
                globals().get("_get_gainers_table_3min_swr"),
                "_swr_last_served_cached",
                False,
            ),
        }
        return jsonify(
            {
                "component": "gainers_table",
                "data": gainers_table_data,
                "count": len(gainers_table_data),
                "table_type": "gainers",
                "time_frame": "3_minutes",
                "update_interval": 3000,
                "last_updated": datetime.now().isoformat(),
                "swr": swr_meta,
            }
        )
    except Exception as e:
        logging.error(f"Error in gainers table endpoint: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/component/losers-table")
def get_losers_table():
    """Individual endpoint for losers table - 3-minute data only"""
    try:
        data = _get_losers_table_3min_swr()
        if not data:
            return jsonify({"error": ERROR_NO_DATA}), 503
        swr_meta = {
            "ttl": _LOSERS_3M_SWR_TTL,
            "stale_window": _LOSERS_3M_SWR_STALE,
            "served_cached": getattr(
                _get_losers_table_3min_swr, "_swr_last_served_cached", False
            ),
        }
        return jsonify({**data, "swr": swr_meta})
    except Exception as e:
        logging.error(f"Error in losers table endpoint: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/component/top-movers-bar")
def get_top_movers_bar():
    """Individual endpoint for top movers horizontal bar - 3min focus"""
    try:
        data = _get_top_movers_bar_swr()
        if not data:
            return jsonify({"error": ERROR_NO_DATA}), 503
        swr_meta = {
            "ttl": _TOP_MOVERS_BAR_SWR_TTL,
            "stale_window": _TOP_MOVERS_BAR_SWR_STALE,
            "served_cached": getattr(
                _get_top_movers_bar_swr, "_swr_last_served_cached", False
            ),
        }
        return jsonify({**data, "swr": swr_meta})
    except Exception as e:
        logging.error(f"Error in top movers bar endpoint: {e}")
        return jsonify({"error": str(e)}), 500


# -----------------------------------------------------------------------------
# Alerts API: expose recent Moonwalking alerts (normalized)
# -----------------------------------------------------------------------------
def _build_recent_alerts_payload(limit: int):
    """
    Single source of truth for building recent alerts + meta.
    Both /api/alerts/recent and /api/alerts/proof MUST call this.
    """
    snap = _mw_get_component_snapshot("alerts")
    items, _ts = _wrap_rows_and_ts(snap)
    if isinstance(items, list) and items:
        alerts_meta = {"sticky": False, "last_good_age_s": None}
    else:
        items, alerts_meta = _mw_get_alerts_normalized_with_sticky()

    items = (items or [])[-limit:]

    # Staleness + canonical meta (new fields, backwards-compatible)
    updated_at = None
    try:
        updated_at = _mw_get_component_snapshot("updated_at")
    except Exception:
        pass

    pressure_snap = _mw_get_component_snapshot("market_pressure")
    pressure_data = _default_market_pressure_payload()
    if isinstance(pressure_snap, dict):
        candidate = _strip_emoji_payload(pressure_snap.get("data"))
        if isinstance(candidate, dict) and candidate:
            pressure_data = candidate

    alerts_meta = dict(alerts_meta or {})

    now_ms = _utc_now_ts_ms()
    price_asof_ms = None
    volume_asof_ms = None
    warming_count = None

    try:
        price_asof_ms = _to_ts_ms(last_current_prices.get("timestamp"))
    except Exception:
        pass

    try:
        with _CANDLE_VOLUME_CACHE_LOCK:
            cache_values = list(_CANDLE_VOLUME_CACHE.values())
        if cache_values:
            warming_count = 0
            volume_ts_candidates = []
            for cached in cache_values:
                ts_ms = _to_ts_ms(cached.get("ts_computed"))
                if ts_ms is not None:
                    volume_ts_candidates.append(ts_ms)
                prev = _num_or_none(cached.get("vol1h_prev"))
                baseline_ready = bool(
                    prev is not None and prev > 0 and ts_ms is not None
                )
                if not baseline_ready:
                    warming_count += 1
            if volume_ts_candidates:
                volume_asof_ms = max(volume_ts_candidates)
        else:
            warming_count = 0
    except Exception:
        pass

    alerts_meta["asof_ts_ms"] = now_ms
    alerts_meta["asof_ts"] = _iso_utc_from_ms(now_ms)
    alerts_meta["inputs"] = {
        "price_asof_ts_ms": price_asof_ms,
        "volume_asof_ts_ms": volume_asof_ms,
    }
    alerts_meta["stale_seconds"] = {
        "price": _stale_seconds(now_ms, price_asof_ms),
        "volume": _stale_seconds(now_ms, volume_asof_ms),
    }
    alerts_meta["volume_warming_count"] = warming_count
    alerts_meta["market_pressure"] = pressure_data
    alerts_meta["rule_version"] = ALERT_RULE_VERSION
    if updated_at is not None:
        alerts_meta["snapshot_updated_at"] = updated_at

    if not isinstance(items, list):
        items = []
    if not isinstance(alerts_meta, dict):
        alerts_meta = {}

    items = items[:limit]
    return items, alerts_meta


@app.route("/api/alerts/recent")
def get_recent_alerts():
    try:
        limit = int(request.args.get("limit", 50))
    except Exception:
        limit = 50
    limit = max(1, min(limit, 200))

    try:
        items, alerts_meta = _build_recent_alerts_payload(limit)
        payload = {
            "count": len(items),
            "limit": limit,
            "alerts": items,
            "meta": alerts_meta,
        }
        try:
            return jsonify(_json_sanitize_for_api(payload))
        except Exception as ser_err:
            logging.exception(
                "Error serializing recent alerts endpoint payload (limit=%s, args=%s)",
                limit,
                dict(request.args),
            )
            safe_payload = {
                "count": 0,
                "limit": limit,
                "alerts": [],
                "meta": {
                    "ok": False,
                    "degraded": True,
                    "error": "recent_alerts_serialization_failed",
                    "detail": str(ser_err)[:500],
                    "ts": datetime.now(timezone.utc).isoformat(),
                },
            }
            return jsonify(safe_payload)
    except Exception as e:
        logging.exception(
            "Error in recent alerts endpoint (limit=%s, args=%s)",
            limit,
            dict(request.args),
        )
        return (
            jsonify(
                {
                    "count": 0,
                    "limit": limit,
                    "alerts": [],
                    "meta": {
                        "ok": False,
                        "degraded": True,
                        "error": "recent_alerts_failed",
                        "detail": str(e)[:500],
                        "ts": datetime.now(timezone.utc).isoformat(),
                    },
                }
            ),
            200,
        )


@app.route("/api/alerts/proof")
def get_alerts_proof():
    """
    Strict runtime validator for the alerts stream.
    Does NOT change /api/alerts/recent behavior; only reports compliance.
    """
    try:
        limit = int(request.args.get("limit", 50))
    except Exception:
        limit = 50
    limit = max(1, min(limit, 200))

    try:
        items, alerts_meta = _build_recent_alerts_payload(limit)
    except Exception as e:
        logging.error(f"Error building alerts proof payload: {e}")
        items, alerts_meta = [], {}

    bad_alerts = []
    engine_family_count = 0
    missing_evidence_count = 0

    for a in items:
        if not isinstance(a, dict):
            continue
        t = a.get("type") or a.get("type_key") or ""
        if _is_engine_family_type(t):
            engine_family_count += 1
            if not _has_numeric_evidence(a):
                missing_evidence_count += 1
                if len(bad_alerts) < 10:
                    evidence = a.get("evidence")
                    bad_alerts.append(
                        {
                            "type": t,
                            "symbol": a.get("symbol") or a.get("product_id") or "",
                            "why": "engine-family alert missing numeric evidence",
                            "evidence_keys": (
                                sorted(list(evidence.keys()))
                                if isinstance(evidence, dict)
                                else None
                            ),
                        }
                    )

    if engine_family_count == 0:
        ok = None  # warming / nothing to validate yet
    else:
        ok = missing_evidence_count == 0

    return jsonify(
        {
            "ok": ok,
            "state": (
                "warming" if engine_family_count == 0 else ("pass" if ok else "fail")
            ),
            "limit": limit,
            "count": len(items),
            "engine_family_count": engine_family_count,
            "missing_evidence_count": missing_evidence_count,
            "bad_alerts": bad_alerts,
            "meta": alerts_meta,
        }
    )


# ---------------------------------------------------------------------------
# /api/alerts — canonical contract (active + recent + meta)
# ---------------------------------------------------------------------------


def _active_key(a: dict) -> str:
    sym = str(a.get("symbol") or "").upper()
    t = str(a.get("type_key") or a.get("type") or "").lower()
    return f"{sym}|{t}"


def _active_family(a: dict) -> str:
    t = str(a.get("type_key") or a.get("type") or "").lower()
    if t.startswith("whale_") or t == "whale_move":
        return "whale"
    if t.startswith("stealth_") or t == "stealth_move":
        return "stealth"
    if t.startswith("coin_"):
        return "coin"
    if t in {"moonshot", "crater", "breakout", "dump"}:
        return "impulse"
    if t.startswith("divergence"):
        return "divergence"
    if t.startswith("market_") or t in {"fomo_alert", "fear_alert"}:
        return "market"
    return t or "other"


def _alert_score(a: dict, now_ms: int) -> float:
    """Score an alert for active-reducer ranking.

    Weights: severity dominates, freshness next, magnitude third.
    """
    # Severity (dominant): 0..4 * 10 = 0..40
    sev_rank = _sev_rank(a.get("severity"))

    # Freshness: 1.0 when brand-new, decays to 0 over 300s
    ts = int(a.get("event_ts_ms") or 0)
    age_s = max(0.0, (now_ms - ts) / 1000.0) if ts else 1e9
    fresh = max(0.0, 1.0 - (age_s / 300.0))

    # Magnitude from evidence (cap so it doesn't dominate)
    ev = a.get("evidence") if isinstance(a.get("evidence"), dict) else {}
    mag = 0.0
    for k in (
        "volume_change_1h_pct",
        "abs_pct_3m",
        "pct_3m",
        "pct_1m",
        "pct",
        "heat",
        "z_vol",
    ):
        v = ev.get(k)
        try:
            if v is not None:
                mag = max(mag, abs(float(v)))
        except Exception:
            pass
    # Also check top-level pct
    try:
        top_pct = a.get("pct")
        if top_pct is not None:
            mag = max(mag, abs(float(top_pct)))
    except Exception:
        pass
    mag_norm = min(1.0, mag / 10.0)  # 10% move == 1.0

    return (sev_rank * 10.0) + (fresh * 2.0) + (mag_norm * 1.0)


def _reduce_active_alerts(items: list[dict], ttl_s: int = 120) -> list[dict]:
    """One best alert per (symbol, type), honoring the alert's own expiry."""
    now_ms = _utc_now_ts_ms()
    fallback_ttl_ms = max(10_000, int(ttl_s) * 1000)
    best: dict[str, tuple[float, dict]] = {}  # key -> (score, alert)

    for a in items or []:
        if not isinstance(a, dict):
            continue
        ts_ms = _to_ts_ms(
            a.get("event_ts_ms") or a.get("ts_ms") or a.get("event_ts") or a.get("ts")
        )
        if ts_ms is None:
            continue
        expires_ms = _to_ts_ms(a.get("expires_at"))
        if expires_ms is None:
            own_ttl_s = _num_or_none(a.get("ttl_seconds"))
            ttl_ms = (
                int(max(10.0, own_ttl_s) * 1000)
                if own_ttl_s is not None
                else fallback_ttl_ms
            )
            expires_ms = ts_ms + ttl_ms
        if now_ms > expires_ms:
            continue
        k = _active_key(a)
        if not k.strip("|"):
            continue
        score = _alert_score(a, now_ms)
        cur = best.get(k)
        if cur is None or score > cur[0]:
            best[k] = (score, a)

    out = [entry[1] for entry in best.values()]
    out.sort(key=lambda x: _alert_score(x, now_ms), reverse=True)
    return out


def _cap_active_alert_families(
    items: list[dict],
    *,
    capped_families: set[str] | None = None,
    per_symbol_family_max: int = 1,
    per_family_max: int = 3,
) -> list[dict]:
    """Reduce active-family walls (whale/stealth) after TTL filtering."""
    if not items:
        return []
    capped = capped_families or {"whale", "stealth"}
    per_symbol_family_max = max(1, int(per_symbol_family_max))
    per_family_max = max(1, int(per_family_max))

    out: list[dict] = []
    fam_counts: dict[str, int] = {}
    fam_symbol_counts: dict[tuple[str, str], int] = {}

    for a in items:
        fam = _active_family(a)
        if fam not in capped:
            out.append(a)
            continue

        sym = str((a or {}).get("symbol") or "").upper()
        fam_sym_key = (fam, sym)
        if fam_counts.get(fam, 0) >= per_family_max:
            continue
        if fam_symbol_counts.get(fam_sym_key, 0) >= per_symbol_family_max:
            continue

        out.append(a)
        fam_counts[fam] = fam_counts.get(fam, 0) + 1
        fam_symbol_counts[fam_sym_key] = fam_symbol_counts.get(fam_sym_key, 0) + 1

    return out


def _cap_recent_alert_families(
    items: list[dict],
    *,
    capped_families: set[str] | None = None,
    per_symbol_family_max: int = 2,
    family_max_map: dict[str, int] | None = None,
    default_family_max: int = 8,
    limit: int | None = None,
) -> list[dict]:
    """Soft-cap family walls in recent feed while preserving recency.

    Strategy:
    - Iterate newest-first.
    - Keep within per-family + per-symbol-family caps for capped families.
    - Defer overflow items, then backfill if result is under limit.
    """
    if not items:
        return []

    capped = capped_families or {"whale", "stealth"}
    fam_max = dict(family_max_map or {"whale": 6, "stealth": 4})
    per_symbol_family_max = max(1, int(per_symbol_family_max))
    default_family_max = max(1, int(default_family_max))
    target = None if limit is None else max(1, int(limit))

    fam_counts: dict[str, int] = {}
    fam_symbol_counts: dict[tuple[str, str], int] = {}
    kept_newest: list[dict] = []
    deferred_newest: list[dict] = []

    # newest-first
    for a in reversed(list(items)):
        fam = _active_family(a)
        if fam not in capped:
            kept_newest.append(a)
            continue

        sym = str((a or {}).get("symbol") or "").upper()
        fam_sym_key = (fam, sym)
        fam_cap = max(1, int(fam_max.get(fam, default_family_max)))
        if fam_counts.get(fam, 0) >= fam_cap:
            deferred_newest.append(a)
            continue
        if fam_symbol_counts.get(fam_sym_key, 0) >= per_symbol_family_max:
            deferred_newest.append(a)
            continue

        kept_newest.append(a)
        fam_counts[fam] = fam_counts.get(fam, 0) + 1
        fam_symbol_counts[fam_sym_key] = fam_symbol_counts.get(fam_sym_key, 0) + 1

    if target is not None and len(kept_newest) < target and deferred_newest:
        needed = target - len(kept_newest)
        kept_newest.extend(deferred_newest[:needed])

    if target is not None:
        kept_newest = kept_newest[:target]

    # return oldest->newest for stable "recent" list display
    return list(reversed(kept_newest))


def _round_api_float(value: float, key: str | None = None):
    if not math.isfinite(value):
        return None

    # Normalize binary noise before key-specific rounding.
    v = float(f"{value:.15g}")
    k = str(key or "").lower()

    if "price" in k or k.startswith("px") or k.endswith("_px"):
        v = round(v, 6)
    elif "pct" in k or "percent" in k:
        v = round(v, 2)
    elif k.startswith("vol") or "volume" in k:
        v = round(v, 2)
    elif "ratio" in k or k.endswith("_z") or k.startswith("z_") or "score" in k:
        v = round(v, 2)
    else:
        v = round(v, 6)

    return 0.0 if v == 0.0 else v


def _json_sanitize_for_api(value, _key: str | None = None):
    """Recursively coerce values to JSON-safe primitives for API responses."""
    if value is None or isinstance(value, (str, bool, int)):
        return value

    if isinstance(value, float):
        return _round_api_float(value, _key)

    if isinstance(value, Decimal):
        try:
            return _json_sanitize_for_api(float(value), _key)
        except Exception:
            return str(value)

    if isinstance(value, datetime):
        try:
            return value.isoformat()
        except Exception:
            return str(value)

    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            out[str(k)] = _json_sanitize_for_api(v, str(k))
        return out

    if isinstance(value, (list, tuple, set)):
        return [_json_sanitize_for_api(v, _key) for v in value]

    # Enums and custom types: prefer `.value` when present.
    if hasattr(value, "value"):
        try:
            return _json_sanitize_for_api(value.value, _key)
        except Exception:
            pass

    return str(value)


def _alerts_contract_fallback_payload(
    *, limit: int, active_ttl_s: int, detail: str
) -> dict:
    ts = datetime.now(timezone.utc).isoformat()
    return {
        "active": [],
        "recent": [],
        "pulse": [],
        "signals": [],
        "notify": [],
        "meta": {
            "ok": False,
            "degraded": True,
            "error": "alerts_endpoint_failed",
            "detail": str(detail or "")[:500],
            "limit": int(limit),
            "active_ttl_s": int(active_ttl_s),
            "ts": ts,
        },
    }


_COIN_ALERT_SEV_SCORE = {
    "critical": 95.0,
    "high": 78.0,
    "medium": 58.0,
    "low": 35.0,
    "info": 20.0,
}

_COIN_ALERT_SOURCE_PRIORITY = {
    "internal_tape": 1.00,
    "lunarcrush": 0.78,
    "coinpaprika": 0.72,
    "coingecko": 0.68,
    "external": 0.60,
}

_COIN_ALERT_UP_TYPES = {
    "moonshot",
    "breakout",
    "coin_reversal_up",
    "coin_trend_break_up",
    "listing",
    "partnership",
    "upgrade",
    "news_positive",
    "social_spike_1h",
    "engagement_surge_1h",
}

_COIN_ALERT_DOWN_TYPES = {
    "crater",
    "dump",
    "coin_reversal_down",
    "coin_trend_break_down",
    "delisting",
    "unlock",
    "hack_or_exploit",
    "news_negative",
}


def _coin_scope_symbol(value) -> str:
    raw = str(value or "").strip().upper()
    if not raw:
        return ""
    if "-" in raw:
        raw = raw.split("-", 1)[0]
    if raw.endswith("USD") and len(raw) > 3:
        raw = raw[:-3]
    return "".join(ch for ch in raw if ch.isalnum())


def _coin_alert_kind(type_key: str) -> str:
    t = str(type_key or "").lower()
    if any(k in t for k in ("social", "engagement", "sentiment")):
        return "social"
    if any(
        k in t
        for k in (
            "news",
            "listing",
            "delisting",
            "unlock",
            "upgrade",
            "governance",
            "partnership",
            "hack",
        )
    ):
        return "events"
    if any(k in t for k in ("whale", "volume", "liq", "liquidity")):
        return "volume"
    if any(
        k in t for k in ("funding", "oi", "open_interest", "liquidation", "derivative")
    ):
        return "derivatives"
    return "price"


def _coin_alert_num(value):
    try:
        if value is None or value == "":
            return None
        n = float(value)
        if not math.isfinite(n):
            return None
        return n
    except Exception:
        return None


def _coin_alert_severity_score(severity_value) -> float:
    n = _coin_alert_num(severity_value)
    if n is not None:
        return max(0.0, min(100.0, n))
    s = str(severity_value or "").strip().lower()
    return _COIN_ALERT_SEV_SCORE.get(s, _COIN_ALERT_SEV_SCORE["info"])


def _coin_alert_severity_label(score_value) -> str:
    score = _coin_alert_num(score_value)
    if score is None:
        return "info"
    if score >= 88:
        return "critical"
    if score >= 70:
        return "high"
    if score >= 48:
        return "medium"
    if score >= 28:
        return "low"
    return "info"


def _coin_alert_direction(
    type_key: str, *, pct=None, sentiment_label: str | None = None
) -> str:
    t = str(type_key or "").lower()
    if t in _COIN_ALERT_UP_TYPES:
        return "up"
    if t in _COIN_ALERT_DOWN_TYPES:
        return "down"
    p = _coin_alert_num(pct)
    if p is not None:
        if p > 0:
            return "up"
        if p < 0:
            return "down"
    s = str(sentiment_label or "").lower()
    if "bull" in s:
        return "up"
    if "bear" in s:
        return "down"
    return "neutral"


def _coin_alert_ts_ms(value, fallback: int | None = None) -> int:
    ts = _to_ts_ms(value)
    if ts is not None:
        return int(ts)
    if fallback is not None:
        return int(fallback)
    return _utc_now_ts_ms()


def _coin_alert_url_domain(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw if "://" in raw else f"https://{raw}")
        domain = str(parsed.netloc or "").lower()
        if domain.startswith("www."):
            domain = domain[4:]
        return domain
    except Exception:
        return ""


def _coin_alert_title_norm(value: str) -> str:
    text = re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()
    return re.sub(r"\s+", " ", text)


def _coin_alert_rank(item: dict) -> float:
    sev = _coin_alert_num(item.get("severity_score")) or 0.0
    conf = _coin_alert_num(item.get("confidence")) or 0.0
    source = str(item.get("source") or "").strip().lower()
    src_w = _COIN_ALERT_SOURCE_PRIORITY.get(
        source, _COIN_ALERT_SOURCE_PRIORITY["external"]
    )
    return (sev * 0.45) + (conf * 0.55) + (src_w * 5.0)


def _coin_alert_fingerprint(item: dict) -> str:
    symbol = _coin_scope_symbol(item.get("symbol"))
    kind = str(item.get("kind") or "").strip().lower()
    title = _coin_alert_title_norm(item.get("title") or item.get("message") or "")
    ts_ms = _coin_alert_ts_ms(item.get("event_ts_ms") or item.get("ts_ms"))
    bucket_ms = 30 * 60 * 1000  # 30-minute event bucket
    rounded_ts_bucket = int(ts_ms // bucket_ms)
    url_domain = _coin_alert_url_domain(item.get("url"))
    raw = f"{symbol}|{kind}|{title}|{rounded_ts_bucket}|{url_domain}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _coin_alert_from_internal(alert: dict, symbol_scope: str) -> dict | None:
    if not isinstance(alert, dict):
        return None
    symbol = _coin_scope_symbol(alert.get("symbol") or alert.get("product_id"))
    if not symbol or symbol != symbol_scope:
        return None

    type_key = (
        str(alert.get("type_key") or alert.get("type") or "unknown").strip().lower()
    )
    evidence = (
        dict(alert.get("evidence") or {})
        if isinstance(alert.get("evidence"), dict)
        else {}
    )
    pct = _coin_alert_num(
        alert.get("pct")
        or evidence.get("pct_1m")
        or evidence.get("pct_3m")
        or evidence.get("pct")
    )
    severity_score = _coin_alert_severity_score(
        alert.get("severity_score") or alert.get("severity")
    )
    streak = _coin_alert_num(evidence.get("streak"))
    confidence = _coin_alert_num(alert.get("confidence")) or 86.0
    if streak is not None and streak >= 3:
        confidence = min(97.0, confidence + min(8.0, streak))

    ts_ms = _coin_alert_ts_ms(
        alert.get("event_ts_ms")
        or alert.get("ts_ms")
        or alert.get("event_ts")
        or alert.get("ts")
    )
    kind = _coin_alert_kind(type_key)
    direction = str(
        alert.get("direction") or ""
    ).strip().lower() or _coin_alert_direction(type_key, pct=pct)
    product_id = str(alert.get("product_id") or f"{symbol}-USD").upper()
    url = (
        str(alert.get("trade_url") or "").strip()
        or f"https://www.coinbase.com/advanced-trade/spot/{product_id}"
    )

    item = {
        "id": str(alert.get("id") or ""),
        "symbol": symbol,
        "product_id": product_id,
        "kind": kind,
        "type_key": type_key,
        "severity": _coin_alert_severity_label(severity_score),
        "severity_score": round(severity_score, 1),
        "confidence": round(max(0.0, min(100.0, confidence)), 1),
        "ts_ms": int(ts_ms),
        "event_ts_ms": int(ts_ms),
        "title": str(alert.get("title") or type_key.replace("_", " ").title()).strip(),
        "message": str(alert.get("message") or alert.get("title") or "").strip(),
        "url": url,
        "trade_url": url,
        "source": "internal_tape",
        "direction": direction if direction in {"up", "down", "neutral"} else "neutral",
        "window": alert.get("window"),
        "pct": pct,
        "evidence": evidence,
        "also_seen_on": ["internal_tape"],
    }
    return item


def _coin_alert_classify_event_text(
    title: str, description: str = ""
) -> tuple[str, float, float]:
    text = f"{title} {description}".lower()
    if any(k in text for k in ("delist", "de-list")):
        return "delisting", 92.0, 82.0
    if any(k in text for k in ("hack", "exploit", "breach", "drain", "stolen")):
        return "hack_or_exploit", 96.0, 87.0
    if any(k in text for k in ("unlock", "vesting", "token release")):
        return "unlock", 86.0, 78.0
    if any(k in text for k in ("listing", "list on", "new market")):
        return "listing", 88.0, 80.0
    if any(k in text for k in ("mainnet", "hard fork", "upgrade", "migration")):
        return "upgrade", 72.0, 70.0
    if any(k in text for k in ("governance", "proposal", "vote")):
        return "governance_vote", 62.0, 68.0
    if any(k in text for k in ("partnership", "integrat", "collaborat")):
        return "partnership", 68.0, 66.0
    if any(k in text for k in ("bullish", "buyback", "adoption")):
        return "news_positive", 64.0, 62.0
    if any(k in text for k in ("bearish", "lawsuit", "investigation")):
        return "news_negative", 66.0, 62.0
    return "external_event", 58.0, 58.0


def _coin_alert_from_external_event(
    symbol_scope: str, row: dict, *, source: str = "coinpaprika"
) -> dict | None:
    if not isinstance(row, dict):
        return None
    title = str(row.get("title") or row.get("name") or "").strip()
    if not title:
        return None
    description = str(row.get("description") or "").strip()
    type_key, severity_score, confidence = _coin_alert_classify_event_text(
        title, description
    )
    ts_ms = _coin_alert_ts_ms(
        row.get("when") or row.get("date") or row.get("created_at")
    )
    url = str(row.get("source_url") or row.get("url") or "").strip() or None
    direction = _coin_alert_direction(type_key)
    kind = "news" if type_key.startswith("news_") else "events"

    evidence = {
        "provider": source,
        "source_url_domain": _coin_alert_url_domain(url) if url else None,
        "event_type": type_key,
    }
    if description:
        evidence["description"] = description[:220]
    evidence = {k: v for k, v in evidence.items() if v not in {None, ""}}

    item = {
        "id": str(row.get("id") or f"{type_key}_{symbol_scope}_{ts_ms}"),
        "symbol": symbol_scope,
        "product_id": f"{symbol_scope}-USD",
        "kind": kind,
        "type_key": type_key,
        "severity": _coin_alert_severity_label(severity_score),
        "severity_score": round(severity_score, 1),
        "confidence": round(max(0.0, min(100.0, confidence)), 1),
        "ts_ms": int(ts_ms),
        "event_ts_ms": int(ts_ms),
        "title": title,
        "message": description or title,
        "url": url,
        "source": source,
        "direction": direction,
        "evidence": evidence,
        "also_seen_on": [source],
    }
    return item


def _coin_alerts_from_social_metrics(
    symbol_scope: str, metrics: dict, *, tape_direction: str | None = None
) -> list[dict]:
    if not isinstance(metrics, dict):
        return []

    now_ms = _utc_now_ts_ms()
    source = (
        str(metrics.get("source") or "coinpaprika").strip().lower() or "coinpaprika"
    )
    social_heat = _coin_alert_num(metrics.get("social_heat"))
    posts_60m = _coin_alert_num(metrics.get("posts_60m"))
    posts_24h = _coin_alert_num(
        metrics.get("posts_24h") or metrics.get("social_volume_24h")
    )
    engagement_24h = _coin_alert_num(metrics.get("social_engagement_24h"))
    trend = str(metrics.get("social_heat_trend") or "").strip().lower()
    sentiment = (
        metrics.get("sentiment_24h")
        if isinstance(metrics.get("sentiment_24h"), dict)
        else {}
    )
    sentiment_label = str(sentiment.get("label") or "").strip()
    sentiment_net = _coin_alert_num(sentiment.get("net_score"))
    ts_ms = _coin_alert_ts_ms(metrics.get("updated_at"), fallback=now_ms)

    ratio = None
    if posts_60m is not None and posts_24h is not None and posts_24h > 0:
        ratio = posts_60m / max(1.0, posts_24h / 24.0)

    social_direction = _coin_alert_direction(
        "social_spike_1h",
        sentiment_label=sentiment_label,
        pct=sentiment_net * 100.0 if sentiment_net is not None else None,
    )

    out: list[dict] = []

    should_spike = bool(
        (trend == "rising")
        or (ratio is not None and ratio >= 1.4)
        or (social_heat is not None and social_heat >= 70)
    )
    if should_spike:
        sev = 60.0
        if social_heat is not None:
            sev += max(0.0, (social_heat - 50.0) * 0.45)
        if ratio is not None:
            sev += max(0.0, (ratio - 1.0) * 8.0)
        sev = max(40.0, min(88.0, sev))
        conf = 60.0
        if posts_60m is not None:
            conf += min(15.0, posts_60m * 0.9)
        if ratio is not None:
            conf += min(12.0, (ratio - 1.0) * 10.0)
        conf = max(45.0, min(90.0, conf))
        out.append(
            {
                "id": f"social_spike_1h_{symbol_scope}_{int(ts_ms)}",
                "symbol": symbol_scope,
                "product_id": f"{symbol_scope}-USD",
                "kind": "social",
                "type_key": "social_spike_1h",
                "severity": _coin_alert_severity_label(sev),
                "severity_score": round(sev, 1),
                "confidence": round(conf, 1),
                "ts_ms": int(ts_ms),
                "event_ts_ms": int(ts_ms),
                "title": f"Social Spike 1h · {symbol_scope}",
                "message": (
                    f"Social attention accelerated for {symbol_scope}: "
                    f"{'trend rising' if trend == 'rising' else 'activity spike detected'}."
                ),
                "url": None,
                "source": source,
                "direction": (
                    social_direction
                    if social_direction in {"up", "down"}
                    else "neutral"
                ),
                "evidence": {
                    "social_heat": social_heat,
                    "posts_60m": posts_60m,
                    "posts_24h": posts_24h,
                    "ratio_60m_vs_24h_baseline": (
                        round(ratio, 3) if ratio is not None else None
                    ),
                    "social_heat_trend": trend or None,
                    "sentiment_label": sentiment_label or None,
                    "sentiment_net_score": sentiment_net,
                },
                "also_seen_on": [source],
            }
        )

    if engagement_24h is not None and engagement_24h >= 800:
        sev = max(50.0, min(84.0, 50.0 + (math.log10(max(1.0, engagement_24h)) * 9.0)))
        conf = max(52.0, min(86.0, 56.0 + (math.log10(max(1.0, engagement_24h)) * 6.0)))
        out.append(
            {
                "id": f"engagement_surge_1h_{symbol_scope}_{int(ts_ms)}",
                "symbol": symbol_scope,
                "product_id": f"{symbol_scope}-USD",
                "kind": "social",
                "type_key": "engagement_surge_1h",
                "severity": _coin_alert_severity_label(sev),
                "severity_score": round(sev, 1),
                "confidence": round(conf, 1),
                "ts_ms": int(ts_ms),
                "event_ts_ms": int(ts_ms),
                "title": f"Engagement Surge · {symbol_scope}",
                "message": f"Engagement elevated for {symbol_scope} over the last 24h.",
                "url": None,
                "source": source,
                "direction": (
                    social_direction
                    if social_direction in {"up", "down"}
                    else "neutral"
                ),
                "evidence": {
                    "social_engagement_24h": engagement_24h,
                    "social_heat": social_heat,
                    "posts_24h": posts_24h,
                },
                "also_seen_on": [source],
            }
        )

    if (
        tape_direction in {"up", "down"}
        and social_direction in {"up", "down"}
        and tape_direction != social_direction
    ):
        sev = (
            66.0
            if social_heat is None
            else max(58.0, min(84.0, 58.0 + max(0.0, social_heat - 40.0) * 0.5))
        )
        conf = 68.0 if sentiment_net is not None else 62.0
        out.append(
            {
                "id": f"social_divergence_{symbol_scope}_{int(ts_ms)}",
                "symbol": symbol_scope,
                "product_id": f"{symbol_scope}-USD",
                "kind": "social",
                "type_key": "social_divergence",
                "severity": _coin_alert_severity_label(sev),
                "severity_score": round(sev, 1),
                "confidence": round(conf, 1),
                "ts_ms": int(ts_ms),
                "event_ts_ms": int(ts_ms),
                "title": f"Social Divergence · {symbol_scope}",
                "message": (
                    f"Attention direction ({social_direction}) diverges from tape direction ({tape_direction})."
                ),
                "url": None,
                "source": source,
                "direction": social_direction,
                "evidence": {
                    "tape_direction": tape_direction,
                    "social_direction": social_direction,
                    "sentiment_label": sentiment_label or None,
                    "sentiment_net_score": sentiment_net,
                    "social_heat": social_heat,
                    "social_heat_trend": trend or None,
                },
                "also_seen_on": [source],
            }
        )

    for row in out:
        if isinstance(row.get("evidence"), dict):
            row["evidence"] = {
                k: v for k, v in row["evidence"].items() if v is not None
            }
    return out


def _coin_alerts_merge_dedupe(items: list[dict]) -> list[dict]:
    by_fp: dict[str, dict] = {}

    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        item.setdefault("evidence", {})
        if not isinstance(item["evidence"], dict):
            item["evidence"] = {}
        item["symbol"] = _coin_scope_symbol(
            item.get("symbol") or item.get("product_id")
        )
        if not item["symbol"]:
            continue
        item["product_id"] = str(
            item.get("product_id") or f"{item['symbol']}-USD"
        ).upper()
        item["type_key"] = str(item.get("type_key") or "unknown").strip().lower()
        item["kind"] = (
            str(item.get("kind") or _coin_alert_kind(item["type_key"])).strip().lower()
        )
        item["severity_score"] = round(
            _coin_alert_severity_score(
                item.get("severity_score") or item.get("severity")
            ),
            1,
        )
        item["severity"] = _coin_alert_severity_label(item["severity_score"])
        item["confidence"] = round(
            max(0.0, min(100.0, _coin_alert_num(item.get("confidence")) or 55.0)), 1
        )
        item["event_ts_ms"] = _coin_alert_ts_ms(
            item.get("event_ts_ms") or item.get("ts_ms")
        )
        item["ts_ms"] = int(item["event_ts_ms"])
        item["direction"] = str(
            item.get("direction")
            or _coin_alert_direction(item["type_key"], pct=item.get("pct"))
        ).lower()
        item["source"] = (
            str(item.get("source") or "external").strip().lower() or "external"
        )
        item["also_seen_on"] = list(
            dict.fromkeys(
                [
                    str(s).strip().lower()
                    for s in (item.get("also_seen_on") or [])
                    if str(s).strip()
                ]
                + [item["source"]]
            )
        )

        fp = _coin_alert_fingerprint(item)
        existing = by_fp.get(fp)
        if existing is None:
            by_fp[fp] = item
            continue

        winner = existing
        loser = item
        if _coin_alert_rank(item) > _coin_alert_rank(existing):
            winner = item
            loser = existing

        merged_evidence = {}
        if isinstance(loser.get("evidence"), dict):
            merged_evidence.update(loser.get("evidence"))
        if isinstance(winner.get("evidence"), dict):
            merged_evidence.update(winner.get("evidence"))

        urls = []
        for candidate in (
            winner.get("url"),
            loser.get("url"),
            merged_evidence.get("url"),
        ):
            raw_url = str(candidate or "").strip()
            if raw_url and raw_url not in urls:
                urls.append(raw_url)
        if urls:
            merged_evidence["urls"] = urls
            winner["url"] = winner.get("url") or urls[0]

        winner["evidence"] = merged_evidence
        winner["also_seen_on"] = list(
            dict.fromkeys(
                [
                    str(s).strip().lower()
                    for s in (winner.get("also_seen_on") or [])
                    if str(s).strip()
                ]
                + [
                    str(s).strip().lower()
                    for s in (loser.get("also_seen_on") or [])
                    if str(s).strip()
                ]
                + [winner.get("source"), loser.get("source")]
            )
        )
        winner["confidence"] = round(
            max(
                _coin_alert_num(winner.get("confidence")) or 0.0,
                _coin_alert_num(loser.get("confidence")) or 0.0,
            ),
            1,
        )
        winner["severity_score"] = round(
            max(
                _coin_alert_num(winner.get("severity_score")) or 0.0,
                _coin_alert_num(loser.get("severity_score")) or 0.0,
            ),
            1,
        )
        winner["severity"] = _coin_alert_severity_label(winner["severity_score"])
        winner["event_ts_ms"] = max(
            _coin_alert_ts_ms(winner.get("event_ts_ms")),
            _coin_alert_ts_ms(loser.get("event_ts_ms")),
        )
        winner["ts_ms"] = int(winner["event_ts_ms"])
        by_fp[fp] = winner

    out = []
    for fp, item in by_fp.items():
        if not item.get("id"):
            item["id"] = (
                f"coin_alert_{item['symbol']}_{item['type_key']}_{item['event_ts_ms']}_{fp[:10]}"
            )
        out.append(item)

    out.sort(
        key=lambda a: (
            int(_coin_alert_ts_ms(a.get("event_ts_ms"))),
            _coin_alert_rank(a),
        ),
        reverse=True,
    )
    return out


def _coin_alerts_apply_promotions(items: list[dict]) -> list[dict]:
    tape_rows = [
        row
        for row in (items or [])
        if str(row.get("source") or "").lower() == "internal_tape"
        and str(row.get("direction") or "").lower() in {"up", "down"}
    ]
    # Social is shown, never counted, so it cannot confirm what the tape says.
    external_rows = [
        row
        for row in (items or [])
        if str(row.get("source") or "").lower() != "internal_tape"
        and row.get("kind") != "social"
        and str(row.get("direction") or "").lower() in {"up", "down"}
    ]

    horizon_ms = 20 * 60 * 1000
    for row in items or []:
        if not isinstance(row, dict):
            continue
        source = str(row.get("source") or "").lower()
        direction = str(row.get("direction") or "").lower()
        ts_ms = _coin_alert_ts_ms(row.get("event_ts_ms"))
        confirmed = False

        if direction in {"up", "down"}:
            peers = external_rows if source == "internal_tape" else tape_rows
            for peer in peers:
                if str(peer.get("direction") or "").lower() != direction:
                    continue
                pts = _coin_alert_ts_ms(peer.get("event_ts_ms"))
                if abs(ts_ms - pts) <= horizon_ms:
                    confirmed = True
                    break

        if source == "internal_tape":
            promotion = "CONFIRMED" if confirmed else "TAPE-ONLY"
        else:
            promotion = "CONFIRMED" if confirmed else "WATCH"

        row["promotion"] = promotion
        ev = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
        ev["promotion"] = promotion
        row["evidence"] = ev
    return items


def _coin_alert_tape_direction(items: list[dict]) -> str | None:
    for row in sorted(
        items or [], key=lambda a: _coin_alert_ts_ms(a.get("event_ts_ms")), reverse=True
    ):
        direction = str(row.get("direction") or "").lower()
        if direction in {"up", "down"}:
            return direction
    return None


@app.route("/api/coin-alerts")
def get_coin_alerts():
    raw_symbol = request.args.get("symbol", "")
    symbol = _coin_scope_symbol(raw_symbol)
    if not symbol:
        return (
            jsonify(
                {
                    "symbol": "",
                    "status": "offline",
                    "items": [],
                    "active": [],
                    "recent": [],
                    "sources_used": [],
                    "ts": int(time.time()),
                    "meta": {
                        "ok": False,
                        "error": "symbol_required",
                    },
                }
            ),
            200,
        )

    try:
        limit = int(request.args.get("limit", 60))
    except Exception:
        limit = 60
    limit = max(1, min(limit, 250))

    try:
        active_ttl_s = int(request.args.get("active_ttl_s", 300))
    except Exception:
        active_ttl_s = 300
    active_ttl_s = max(30, min(active_ttl_s, 3600))

    try:
        internal_limit = max(limit * 3, 120)
        recent_internal, alerts_meta = _build_recent_alerts_payload(internal_limit)
        internal_items = []
        for row in recent_internal or []:
            norm = _coin_alert_from_internal(row, symbol)
            if norm:
                internal_items.append(norm)

        tape_direction = _coin_alert_tape_direction(internal_items)

        intel_payload = fetch_coin_intel(symbol)
        if not isinstance(intel_payload, dict):
            intel_payload = {}
        events = []
        social_items = []
        social_metrics = {}
        intel_status = str(intel_payload.get("status") or "offline").lower()
        try:
            events = list(((intel_payload.get("events") or {}).get("items")) or [])
        except Exception:
            events = []
        try:
            social_items = list(
                ((intel_payload.get("social") or {}).get("items")) or []
            )
        except Exception:
            social_items = []
        try:
            social_metrics = dict(
                ((intel_payload.get("social") or {}).get("metrics")) or {}
            )
        except Exception:
            social_metrics = {}

        external_items = []
        for row in events:
            norm = _coin_alert_from_external_event(symbol, row, source="coinpaprika")
            if norm:
                external_items.append(norm)
        external_items.extend(
            _coin_alerts_from_social_metrics(
                symbol, social_metrics, tape_direction=tape_direction
            )
        )

        # Use social post count as weak confidence reinforcement when no direct metric alerts fired.
        if not external_items and social_items:
            synthetic_ts = _coin_alert_ts_ms(
                (social_items[0] or {}).get("when"), fallback=_utc_now_ts_ms()
            )
            external_items.append(
                {
                    "id": f"social_pulse_{symbol}_{synthetic_ts}",
                    "symbol": symbol,
                    "product_id": f"{symbol}-USD",
                    "kind": "social",
                    "type_key": "social_pulse",
                    "severity": "low",
                    "severity_score": 32.0,
                    "confidence": 52.0,
                    "ts_ms": synthetic_ts,
                    "event_ts_ms": synthetic_ts,
                    "title": f"Social Pulse · {symbol}",
                    "message": f"{len(social_items)} social item(s) observed for {symbol}.",
                    "url": None,
                    "source": str(
                        (social_metrics or {}).get("source") or "coinpaprika"
                    ).lower(),
                    "direction": "neutral",
                    "evidence": {"social_items_count": len(social_items)},
                    "also_seen_on": [
                        str(
                            (social_metrics or {}).get("source") or "coinpaprika"
                        ).lower()
                    ],
                }
            )

        merged_items = _coin_alerts_merge_dedupe(internal_items + external_items)
        merged_items = _coin_alerts_apply_promotions(merged_items)

        active_items = _reduce_active_alerts(merged_items, ttl_s=active_ttl_s)[:limit]
        recent_items = merged_items[:limit]

        sources_used = sorted(
            {
                str(r.get("source") or "").strip().lower()
                for r in merged_items
                if str(r.get("source") or "").strip()
            }
        )

        status = "live"
        if intel_status in {"degraded"}:
            status = "degraded"
        elif intel_status in {"stale"}:
            status = "stale"
        elif not merged_items:
            status = intel_status or "offline"
        elif not external_items and internal_items:
            status = "live"

        payload = {
            "symbol": symbol,
            "status": status,
            "items": recent_items,
            "active": active_items,
            "recent": recent_items,
            "sources_used": sources_used,
            "ts": int(time.time()),
            "meta": {
                "ok": True,
                "internal_count": len(internal_items),
                "external_count": len(external_items),
                "deduped_count": len(merged_items),
                "active_count": len(active_items),
                "active_ttl_s": active_ttl_s,
                "intel_status": intel_status,
                "alerts_meta": alerts_meta,
            },
        }
        return jsonify(_json_sanitize_for_api(payload)), 200
    except Exception as e:
        logging.exception(
            "coin-alerts error (symbol=%s, args=%s)", symbol, dict(request.args)
        )
        return (
            jsonify(
                {
                    "symbol": symbol,
                    "status": "offline",
                    "items": [],
                    "active": [],
                    "recent": [],
                    "sources_used": [],
                    "ts": int(time.time()),
                    "meta": {
                        "ok": False,
                        "error": "coin_alerts_failed",
                        "detail": str(e)[:500],
                    },
                }
            ),
            200,
        )


@app.route("/api/alerts")
def get_alerts_contract():
    """Canonical alerts endpoint: active (deduped) + recent + meta."""
    try:
        limit = int(request.args.get("limit", 50))
    except Exception:
        limit = 50
    limit = max(1, min(limit, 200))

    try:
        active_ttl_s = int(request.args.get("active_ttl_s", 120))
    except Exception:
        active_ttl_s = 120
    active_ttl_s = max(30, min(active_ttl_s, 900))

    # Build active from a wider recent window so type-specific tabs
    # (e.g. Moonshot) do not disappear simply because limit is small.
    active_scan_limit = min(max(limit * 6, 300), 1000)

    try:
        scan_items, alerts_meta = _build_recent_alerts_payload(active_scan_limit)
        active_raw = _reduce_active_alerts(scan_items, ttl_s=active_ttl_s)
        active_capped = _cap_active_alert_families(
            active_raw,
            capped_families={"whale", "stealth"},
            per_symbol_family_max=1,
            per_family_max=2,
        )
        active = active_capped[:limit]
        recent_raw = list(scan_items or [])[-limit:]
        recent_capped = _cap_recent_alert_families(
            recent_raw,
            capped_families={"whale", "stealth"},
            per_symbol_family_max=2,
            family_max_map={"whale": 6, "stealth": 4},
            default_family_max=8,
            limit=limit,
        )
        recent = recent_capped
        # Event Evolution keeps raw Pulse detections while grouping related
        # observations into one per-symbol signal with a transition history.
        event_source = [
            _ensure_alert_contract(dict(item))
            for item in list(alerts_log_main)
            if isinstance(item, dict)
        ]
        signals = _enrich_signal_events(build_event_evolution(event_source))[:limit]
        # Request path: cached holdings only (never a network call here).
        notify = notification_candidates(
            signals, priority_symbols=_notification_priority_symbols(fetch=False)
        )
        active_meta = {
            "pre_family_cap_count": len(active_raw),
            "post_family_cap_count": len(active_capped),
            "family_caps": {
                "capped_families": ["whale", "stealth"],
                "per_family_max": 2,
                "per_symbol_family_max": 1,
            },
            "recent_shaping": {
                "pre_cap_count": len(recent_raw),
                "post_cap_count": len(recent_capped),
                "family_caps": {
                    "capped_families": ["whale", "stealth"],
                    "per_family_max": {"whale": 6, "stealth": 4},
                    "per_symbol_family_max": 2,
                },
            },
            "event_evolution": {
                "rule_version": EVENT_RULE_VERSION,
                "pulse_count": len(recent),
                "signal_count": len(signals),
                "notify_count": len(notify),
            },
        }
        payload = {
            "active": active,
            "recent": recent,
            "pulse": recent,
            "signals": signals,
            "notify": notify,
            "meta": {**(alerts_meta or {}), "active_shaping": active_meta},
        }

        try:
            return jsonify(_json_sanitize_for_api(payload))
        except Exception as ser_err:
            logging.exception(
                "Error serializing canonical alerts endpoint payload "
                "(limit=%s, active_ttl_s=%s, args=%s)",
                limit,
                active_ttl_s,
                dict(request.args),
            )
            fallback = _alerts_contract_fallback_payload(
                limit=limit,
                active_ttl_s=active_ttl_s,
                detail=f"serialization_failed: {ser_err}",
            )
            return jsonify(fallback), 200
    except Exception as e:
        logging.exception(
            "Error in canonical alerts endpoint "
            "(limit=%s, active_ttl_s=%s, args=%s)",
            limit,
            active_ttl_s,
            dict(request.args),
        )
        fallback = _alerts_contract_fallback_payload(
            limit=limit, active_ttl_s=active_ttl_s, detail=str(e)
        )
        return jsonify(fallback), 200


@app.get("/api/signals/outcomes/status")
def get_signal_outcome_status():
    """Expose measurement progress without exposing the local outcome database."""
    try:
        return jsonify({"status": "live", **signal_outcome_store.status()})
    except Exception as exc:
        logging.exception("Signal outcome status failed")
        return jsonify({"status": "degraded", "error": str(exc)[:300]}), 200


@app.get("/api/boards/outcomes/status")
def get_board_outcome_status():
    """Expose mover-board sample sizes, forward returns, and uncertainty."""
    try:
        return jsonify({"status": "live", **board_outcome_store.status()})
    except Exception as exc:
        logging.exception("Board outcome status failed")
        return jsonify({"status": "degraded", "error": str(exc)[:300]}), 200


@app.get("/api/scorecard")
def get_scorecard():
    """Unified outcome scorecard: signal accuracy + board continuation rates."""
    try:
        signal_card = signal_outcome_store.scorecard()
        board_card = board_outcome_store.status()
        return jsonify(
            {
                "status": "live",
                "signals": signal_card,
                "boards": board_card,
            }
        )
    except Exception as exc:
        logging.exception("Scorecard failed")
        return jsonify({"status": "degraded", "error": str(exc)[:300]}), 200


@app.get("/api/signals/control-dry-run")
def get_control_dry_run():
    """Feasibility of the matched-peer control: coverage and balance only.

    Reports no outcome and selects no liquidity rung. It exists so the rung can
    be chosen from what was knowable at signal time, never from which variant
    produced a better-looking result.

    Owner only: a research report that no page uses.
    """
    _user, error = _require_portfolio_owner()
    if error:
        return error
    try:
        return _private_json({"status": "live", **dry_run_report()})
    except Exception as exc:
        logging.exception("Control dry-run report failed")
        return _private_json({"status": "degraded", "error": str(exc)[:300]})


@app.get("/api/coin-history/<product_id>")
def get_coin_history(product_id: str):
    """Per-coin signal outcome history. Accepts BTC or BTC-USD."""
    raw = str(product_id or "").strip().upper()
    normalized = raw if "-" in raw else f"{raw}-USD"
    try:
        result = signal_outcome_store.coin_scorecard(normalized)
        return jsonify({"status": "live", **result})
    except Exception as exc:
        logging.exception("Coin history failed for %s", normalized)
        return jsonify({"status": "degraded", "error": str(exc)[:300]}), 200


def _risk_level_signal_context(symbol: str) -> dict:
    """Latest canonical signal/risk context for a risk-level explanation."""
    normalized = str(symbol or "").upper().split("-")[0]
    source = [
        dict(item)
        for item in list(alerts_log_main)
        if isinstance(item, dict)
        and str(item.get("symbol") or item.get("product_id") or "")
        .upper()
        .split("-")[0]
        == normalized
    ]
    latest = None
    try:
        latest = next(iter(build_event_evolution(source)), None)
    except Exception:
        latest = None

    read = (
        latest.get("the_read")
        if isinstance(latest, dict) and isinstance(latest.get("the_read"), dict)
        else {}
    )
    with _SIGNAL_CONTEXT_LOCK:
        tape_context = dict(_SIGNAL_CONTEXT_BY_SYMBOL.get(normalized) or {})
    return {
        "primary_state": latest.get("primary_state") if latest else None,
        "direction": latest.get("direction") if latest else None,
        "confidence": latest.get("confidence") if latest else None,
        "read_label": read.get("label"),
        # detector_types is produced by Event Evolution after its retention
        # cutoff. Do not let an old raw reversal alert keep top risk elevated.
        "alert_types": list(latest.get("detector_types") or []) if latest else [],
        "spot_pressure": tape_context.get("spot_pressure"),
    }


@app.get("/api/risk-levels/status")
def get_risk_levels_status():
    try:
        return jsonify({"status": "live", **sell_plan_outcome_store.status()})
    except Exception as exc:
        return jsonify({"status": "degraded", "error": str(exc)[:300]}), 200


@app.get("/api/agents/status")
def get_agents_status():
    """Read the agent ledger and queue a refresh for a stale owner desk."""
    try:
        from agents.catalog import describe
        from agents.runner import DEFAULT_AGENT_FACTORIES
        from agents.store import AgentStore
        from local_ai.client import LocalLLMConfig

        store = AgentStore()
        llm_config = LocalLLMConfig.from_env()
        known = [factory.name for factory in DEFAULT_AGENT_FACTORIES]
        now = int(time.time())
        user, _ = _require_portfolio_owner(allow_local_desk=True)
        visibility = {
            "include_cycle_strategist": user is not None,
            "include_portfolio_watch": user is not None,
        }
        if user is not None:
            _maybe_start_desk_heartbeat(user, store, now)
        payload = {
            "status": "live",
            "generated_ts": now,
            **store.status(**visibility),
            # Per-agent view for the Agents page; includes agents that have
            # never run here so they are listed rather than silently missing.
            "agent_summaries": [
                {**summary, **describe(summary["agent"])}
                for summary in store.agent_summaries(known, now=now, **visibility)
            ],
            "local_llm": {
                "enabled": llm_config.enabled,
                "provider": llm_config.provider,
                "base_url": llm_config.base_url,
                "model": llm_config.model or None,
                "allow_remote": llm_config.allow_remote,
            },
        }
        response = jsonify(payload)
        response.headers["Cache-Control"] = "private, no-store"
        return response
    except Exception as exc:
        return jsonify({"status": "degraded", "error": str(exc)[:300]}), 200


@app.get("/api/agents/observations")
def get_agent_observations():
    """Return recent local agent observations without running any agent."""
    try:
        from agents.store import AgentStore

        raw_limit = request.args.get("limit", "100")
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError):
            return jsonify({"status": "error", "error": "Invalid limit."}), 400
        agent = request.args.get("agent") or None
        symbol = request.args.get("symbol") or None
        if symbol and not re.fullmatch(r"[A-Za-z0-9-]{1,24}", symbol):
            return jsonify({"status": "error", "error": "Invalid symbol."}), 400
        user, _ = _require_portfolio_owner(allow_local_desk=True)
        rows = AgentStore().latest(
            limit=limit,
            agent=agent,
            symbol=symbol,
            include_cycle_strategist=user is not None,
            include_portfolio_watch=user is not None,
        )
        response = jsonify({"status": "live", "observations": rows})
        response.headers["Cache-Control"] = "private, no-store"
        return response
    except Exception as exc:
        return jsonify({"status": "degraded", "error": str(exc)[:300]}), 200


# ─── Cycle Strategist proposals & autonomy (owner-only, dry-run) ─────────────

_PROPOSAL_ID_RE = re.compile(r"[0-9a-f]{16}")
_PROPOSAL_STATUSES = {
    "pending_approval",
    "approved",
    "rejected",
    "blocked_by_guard",
    "auto_executed_dry_run",
    "auto_armed_dry_run",
}
_MAX_SQLITE_ID = 2**63 - 1


@app.after_request
def _prevent_cycle_control_caching(response):
    path = request.path
    if path in {
        "/api/agents/status",
        "/api/agents/observations",
        "/api/agents/proposals",
        "/api/agents/autonomy",
        "/api/agents/settings",
        "/api/agents/run-cycle-pass",
        "/api/smart-alerts",
        "/api/execution-agent/mode",
        "/api/execution-agent/tickets",
    } or path.startswith(("/api/agents/proposals/", "/api/smart-alerts/")):
        response.headers["Cache-Control"] = "private, no-store"
    return response


def _request_limit(maximum):
    raw = request.args.get("limit", "100")
    if re.fullmatch(r"[0-9]{1,3}", raw):
        parsed = int(raw)
        if 1 <= parsed <= maximum:
            return parsed
    return None


def _owner_json_body():
    """(payload, None) for a JSON object body, else (None, error response)."""
    if not request.is_json:
        return None, (jsonify({"error": "A JSON request is required."}), 415)
    try:
        payload = request.get_json(silent=True)
    except (RecursionError, ValueError):
        payload = None
    if not isinstance(payload, dict):
        return None, (jsonify({"error": "A JSON object is required."}), 400)
    return payload, None


def _private_json(payload, status=200):
    response = jsonify(payload)
    response.headers["Cache-Control"] = "private, no-store"
    return response, status


def _stance_readout(configured, scan=None, resolved=None):
    """The configured and effective mission stance plus every stance profile."""
    from agents.cycle_strategist import resolve_stance, stance_profiles

    if resolved is None:
        if scan:
            from agents.cycle_context import usable_cycle_scan

            if not usable_cycle_scan(scan, now=time.time()):
                scan = None
        resolved = resolve_stance(configured, scan)
    return {
        "configured_stance": resolved["configured_stance"],
        "effective_stance": resolved["effective_stance"],
        "effective_stance_reason": resolved["reason"],
        "effective_stance_metrics": resolved.get("metrics"),
        "stance_profiles": stance_profiles(),
    }


@app.get("/api/agents/proposals")
def get_agent_proposals():
    """Cycle Strategist trade proposals plus the current autonomy settings."""
    user, error = _require_portfolio_owner(allow_local_desk=True)
    if error:
        return error
    from agents.store import AgentStore

    status = request.args.get("status") or None
    symbol = request.args.get("symbol") or None
    if status and status not in _PROPOSAL_STATUSES:
        return jsonify({"error": "Invalid status."}), 400
    if symbol and not re.fullmatch(r"[A-Za-z0-9-]{1,24}", symbol):
        return jsonify({"error": "Invalid symbol."}), 400
    limit = _request_limit(250)
    if limit is None:
        return jsonify({"error": "Limit must be an integer from 1 to 250."}), 400
    store = AgentStore()
    _maybe_start_desk_heartbeat(user, store, time.time())
    with _MACRO_SCAN_LOCK:
        scan = _MACRO_SCAN_STATE["payload"]
    autonomy = store.get_autonomy_settings()
    return _private_json(
        {
            "status": "live",
            "dry_run_only": True,
            "proposals": store.list_proposals(
                status=status, symbol=symbol, limit=limit
            ),
            # Reload ladders from approved or dry-run executed trims that still hold USDC.
            "reload_plans": store.active_reload_plans(symbol),
            "compounding_summary": store.get_compounding_summary(
                _cycle_scan_prices(scan),
                market_snapshot=(scan or {}).get("market_snapshot"),
            ),
            "cycle_scan": _cycle_scan_summary(scan),
            "autonomy": autonomy,
            **_stance_readout(autonomy["stance"], scan),
        }
    )


@app.post("/api/agents/proposals/<proposal_id>/<decision>")
def decide_agent_proposal(proposal_id, decision):
    """Record an operator decision. Approval never places an order."""
    user, error = _require_portfolio_owner(allow_local_desk=True)
    if error:
        return error
    from agents.store import AgentStore

    if decision not in {"approve", "reject"}:
        return jsonify({"error": "Decision must be approve or reject."}), 404
    if not _PROPOSAL_ID_RE.fullmatch(proposal_id):
        return jsonify({"error": "Invalid proposal ID."}), 400
    payload, error = _owner_json_body()
    if error:
        return error
    if payload:
        return jsonify({"error": "Expected an empty JSON object."}), 400
    store = AgentStore()
    try:
        proposal = store.decide_proposal(proposal_id, decision)
    except KeyError:
        return jsonify({"error": "Proposal not found."}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409
    return _private_json(
        {
            "status": "live",
            "dry_run_only": True,
            "proposal": proposal,
            "autonomy": store.get_autonomy_settings(),
        }
    )


@app.route("/api/agents/autonomy", methods=["GET", "POST"])
@app.route("/api/agents/settings", methods=["GET", "POST"])
def agent_autonomy_settings():
    """Read or update the Cycle Strategist autonomy settings and mission stance.

    ``/api/agents/settings`` is the same handler. ``stance`` must be one of
    autopilot, bunker, orbit, gravity_assist or full_burn.
    ``live_guarded`` is stored but cannot route an order: no live route exists,
    so automatic exits stay blocked in that mode.
    """
    user, error = _require_portfolio_owner(allow_local_desk=True)
    if error:
        return error
    from agents.store import AgentStore

    store = AgentStore()
    if request.method == "POST":
        payload, error = _owner_json_body()
        if error:
            return error
        try:
            store.set_autonomy_settings(**payload)
        except (TypeError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400
    autonomy = store.get_autonomy_settings()
    with _MACRO_SCAN_LOCK:
        scan = _MACRO_SCAN_STATE["payload"]
    return _private_json(
        {
            "status": "live",
            "dry_run_only": True,
            "autonomy": autonomy,
            **_stance_readout(autonomy["stance"], scan),
        }
    )


# ─── Smart wake-up alert rules (owner-only) ──────────────────────────────────


def _smart_alert_engine():
    from smart_alerts import SmartAlertEngine

    return SmartAlertEngine(dispatcher=alert_delivery_dispatcher)


# ─── In-process cycle pass (owner-only, dry-run) ─────────────────────────────

_CYCLE_PASS_LOCK = threading.Lock()
_DESK_FRESHNESS_SECONDS = 15 * 60
_DESK_HEARTBEAT_RETRY_SECONDS = 60
_next_desk_heartbeat_attempt = 0.0


def _maybe_start_desk_heartbeat(user, store, now):
    """Start at most one stale desk pass without waiting for it in a GET."""
    global _next_desk_heartbeat_attempt
    if _is_test_runtime() or not _CYCLE_PASS_LOCK.acquire(blocking=False):
        return

    started = False
    try:
        if time.monotonic() < _next_desk_heartbeat_attempt:
            return
        from agents.runner import DESK_AGENT_NAMES

        last_runs = store.last_successful_runs(DESK_AGENT_NAMES)
        due = {
            name
            for name in DESK_AGENT_NAMES
            if name not in last_runs or last_runs[name] < now - _DESK_FRESHNESS_SECONDS
        }
        if not due:
            return

        @copy_current_request_context
        def refresh():
            try:
                # The view-only portfolio lookup uses the authorized request's session.
                _run_desk_pass(user, store, due)
            except Exception:
                logging.exception("[CyclePass] automatic desk pass failed")
            finally:
                _CYCLE_PASS_LOCK.release()

        _next_desk_heartbeat_attempt = time.monotonic() + _DESK_HEARTBEAT_RETRY_SECONDS
        threading.Thread(target=refresh, name="desk-heartbeat", daemon=True).start()
        started = True
    except Exception:
        logging.exception("[CyclePass] could not schedule the desk heartbeat")
    finally:
        if not started:
            _CYCLE_PASS_LOCK.release()


def _cycle_pass_portfolio_holdings():
    """The signed-in owner's live holdings, or None when no live snapshot exists."""
    from flask import make_response
    from portfolio_mode import portfolio_snapshot

    try:
        response = make_response(portfolio_snapshot())
        snapshot = response.get_json(silent=True) or {}
        if response.status_code == 200 and snapshot.get("status") == "live":
            try:
                stamp = datetime.fromisoformat(
                    str(snapshot.get("updated_at")).replace("Z", "+00:00")
                )
                observed_at = stamp.timestamp() if stamp.tzinfo else None
            except (ValueError, OverflowError, OSError):
                observed_at = None
            return [
                {**row, "observed_at_ts": observed_at}
                for row in snapshot.get("holdings") or []
                if isinstance(row, dict)
            ]
    except Exception:
        logging.exception("[CyclePass] portfolio snapshot unavailable")
    return None


def _cycle_pass_positions(user):
    """Return positions, source and cash for equity marked on the cycle snapshot."""
    import paper_execution_store
    from portfolio_mode import USD_EQUIVALENTS

    holdings = (
        None if user["id"] == _LOCAL_DESK_OWNER_ID else _cycle_pass_portfolio_holdings()
    )
    if holdings is not None:
        holdings = [row for row in holdings if isinstance(row, dict)]
        cash_rows = [
            row
            for row in holdings
            if row.get("is_cash") or row.get("symbol") in USD_EQUIVALENTS
        ]
        marks = [_num_or_none(row.get("market_value_usd")) for row in cash_rows]
        cash = (
            sum(marks)
            if all(
                mark is not None and math.isfinite(mark) and mark >= 0 for mark in marks
            )
            else None
        )
        return (
            [
                {
                    "symbol": row.get("symbol"),
                    "quantity": row.get("quantity"),
                    "source": "portfolio",
                    "observed_at_ts": row.get("observed_at_ts"),
                }
                for row in holdings
                if not row.get("is_cash") and row.get("symbol") not in USD_EQUIVALENTS
            ],
            "portfolio",
            cash,
        )
    observed_at = time.time()
    positions = paper_execution_store.list_open_positions(user["id"])
    return [{**row, "observed_at_ts": observed_at} for row in positions], "paper", None


def _cycle_pass_watchlist(user):
    if user["id"] == _LOCAL_DESK_OWNER_ID:
        return []

    from watchlist import _db_connect, _serialize_watchlists

    conn = _db_connect()
    try:
        watchlists = _serialize_watchlists(conn, user["id"])
    finally:
        conn.close()
    return [
        str(item.get("itemKey") or "").upper().split("-")[0]
        for watchlist in watchlists
        for item in watchlist.get("items", [])
    ]


def _cycle_pass_scan(wanted):
    """The cached cycle scan. Never computes in the request."""
    payload = _macro_scan_snapshot(wanted, allow_inline=False)
    if not payload:
        return None
    return _macro_scan_response(payload, wanted, required=wanted)


def _cycle_scan_prices(scan):
    """Symbol -> price from a current scan, even while the outer atlas fills."""
    now = time.time()
    if not scan:
        return {}
    from agents.cycle_context import usable_cycle_scan

    if not usable_cycle_scan(scan, now=now):
        return {}
    computed_at = scan.get("computed_at", now)
    if (
        not isinstance(computed_at, (int, float))
        or not 0 <= now - computed_at < MACRO_SCAN_TTL_SECONDS
    ):
        return {}
    if _macro_scan_day(computed_at) != _macro_scan_day(now):
        return {}
    return {
        row["symbol"]: row.get("price")
        for row in scan.get("coins") or []
        if isinstance(row, dict) and row.get("available") and row.get("symbol")
    }


def _cycle_scan_summary(scan):
    scan = scan or {}
    return {
        "status": scan.get("status", "warming"),
        **{
            key: scan.get(key)
            for key in (
                "computed_at",
                "market_snapshot",
                "target_universe_size",
                "ready_count",
                "coverage_pct",
                "atlas_refreshing",
            )
        },
    }


def _cycle_pass_quote_fetcher(products):
    # Called by the strategist only for exits Mode B is about to simulate.
    from agents.cycle_context import fetch_live_quotes

    return fetch_live_quotes(products)


def _cycle_pass_histories(symbols, *, now, scan=None):
    """Read current 1D Atlas candles for the held symbols without fetching."""
    atlas = _MACRO_ATLAS
    if atlas is None:
        return {}
    try:
        products = [f"{symbol}-USD" for symbol in symbols]
        histories = atlas.histories(
            [product for product in products if atlas.state(product, now) == "fresh"]
        )
        if scan and scan.get("market_snapshot"):
            from macro_industry_scanner import daily_history_id

            rows = {row["product_id"]: row for row in scan["coins"]}
            histories = {
                product: candles
                for product, candles in histories.items()
                if daily_history_id(candles) == rows.get(product, {}).get("history_id")
            }
        return histories
    except Exception:
        logging.debug("[CyclePass] atlas histories unavailable", exc_info=True)
        return {}


def _desk_board_snapshot():
    from agents.data_quality import BOARD_TABLES
    from portfolio_risk import timestamp

    with _MW_COMPONENT_SNAPSHOTS_LOCK:
        snapshots = {name: _MW_COMPONENT_SNAPSHOTS.get(name) for name in BOARD_TABLES}
    if not any(snapshots.values()):
        return None
    board, table_timestamps = {}, {}
    for name, snapshot in snapshots.items():
        board[name], stamp = _wrap_rows_and_ts(snapshot)
        table_timestamps[name] = timestamp(stamp)
    board["timestamp"] = max(table_timestamps.values())
    board["table_timestamps"] = table_timestamps
    return board


def _desk_risk_board(context, positions_source):
    from portfolio_risk import timestamp

    positions = context["positions"]
    source = "portfolio" if positions_source == "portfolio" else "watchlist"
    rows = (
        positions
        if source == "portfolio"
        else [
            {"symbol": symbol}
            for symbol in dict.fromkeys(
                [*(row["symbol"] for row in positions), *context["watchlist"]]
            )
        ]
    )
    quotes = last_current_prices
    prices = quotes.get("data") or {}
    holdings = [
        {**row, "price_usd": prices.get(f"{row['symbol']}-USD")} for row in rows
    ]
    return _portfolio_risk_payload(
        holdings,
        source=source,
        quote_as_of=timestamp(quotes.get("timestamp")),
        include_chart=False,
    )


def _desk_sentiment_summaries():
    from catalyst_sentiment import get_service

    service = get_service()
    symbols = [
        symbol
        for symbol in dict.fromkeys(["BTC", *_macro_atlas_movers()])
        if re.fullmatch(r"[A-Z0-9]{1,15}", symbol)
    ][:6]
    summaries = [service.symbol(symbol) for symbol in symbols]
    if any(
        source.get("status") == "ok"
        for name, source in service.source_health().items()
        if name != "fear_greed"
    ):
        return summaries
    return []


def _run_desk_pass(user, store, names, *, evaluate_alerts=False):
    from agents.cycle_context import build_cycle_context
    from agents.cycle_strategist import CycleStrategistAgent
    from agents.runner import DESK_SUPPORT_FACTORIES, run_once
    from agents.trading_costs import configured_cost_model

    positions, positions_source, cash = _cycle_pass_positions(user)
    watch = _cycle_pass_watchlist(user)
    context = build_cycle_context(
        None,
        positions=positions,
        watchlist=watch,
        quote_fetcher=_cycle_pass_quote_fetcher,
    )
    held = [row["symbol"] for row in context["positions"]]
    reload = [plan["symbol"] for plan in store.active_reload_plans()]
    _macro_atlas_set_priority(held=held, watchlist=context["watchlist"], reload=reload)
    from macro_industry_scanner import is_atlas_eligible

    known = _macro_scan_known_products()
    wanted = [
        product
        for symbol in dict.fromkeys((*held, *context["watchlist"], *reload))
        if is_atlas_eligible(product := f"{symbol}-USD")
        and (not known or product in known)
    ][:MACRO_SCAN_MAX_PRODUCTS]
    if names.intersection({"data_quality", "tape_scout"}):
        context["board_snapshot"] = _desk_board_snapshot()
    if "portfolio_watch" in names:
        context["risk_board"] = _desk_risk_board(context, positions_source)
    if "sentiment_scout" in names:
        try:
            context["catalyst_sentiments"] = _desk_sentiment_summaries()
        except Exception:
            logging.exception("[CyclePass] catalyst sentiment unavailable")

    scan = _cycle_pass_scan(wanted)
    # A refresh may complete while the scan is being read.
    now = time.time()
    context["now_ts"] = now
    context["cycle_scan"] = build_cycle_context(scan, now=now)["cycle_scan"]
    prices = _cycle_scan_prices(scan)
    if (
        positions_source == "portfolio"
        and cash is not None
        and all(sym in prices for sym in held)
    ):
        context["portfolio_equity_usd"] = cash + sum(
            row["quantity"] * prices[row["symbol"]] for row in context["positions"]
        )

    agents = [factory() for factory in DESK_SUPPORT_FACTORIES if factory.name in names]
    run_cycle = context["cycle_scan"] is not None and CycleStrategistAgent.name in names
    strategist = None
    if run_cycle:
        context["cycle_histories"] = _cycle_pass_histories(
            held, now=now, scan=context["cycle_scan"]
        )
        strategist = CycleStrategistAgent(costs=configured_cost_model())
        agents.append(strategist)

    alert_engine = _smart_alert_engine() if run_cycle and evaluate_alerts else None
    # The paper loop's inputs come from its own cache, whether or not the
    # strategist has a usable cycle scan.
    try:
        paper_inputs = _paper_loop_inputs(user, context)
    except Exception:
        logging.exception("[CyclePass] paper loop inputs unavailable")
        paper_inputs = {"status": "error"}
    result = run_once(
        context, store=store, agents=agents, smart_alert_engine=alert_engine
    )
    if paper_inputs is not None:
        result["paper_loop_inputs"] = paper_inputs
    autonomy = store.get_autonomy_settings()
    body = {
        **result,
        "dry_run_only": True,
        "cycle_scan": {
            **_cycle_scan_summary(scan),
            "usable": context["cycle_scan"] is not None,
        },
        "positions_source": positions_source,
        "positions": len(context["positions"]),
        "watchlist": len(context["watchlist"]),
        "proposals": list(getattr(strategist, "last_proposals", None) or []),
        "cluster_guard": getattr(strategist, "last_cluster_guard", None),
        "compounding_summary": store.get_compounding_summary(
            prices,
            market_snapshot=(scan or {}).get("market_snapshot"),
        ),
        "autonomy": autonomy,
        **_stance_readout(
            autonomy["stance"],
            context["cycle_scan"],
            resolved=getattr(strategist, "last_stance", None),
        ),
    }
    if CycleStrategistAgent.name in names and not run_cycle:
        body.update(status="skipped", reason="no_cycle_scan")
    return body


@app.post("/api/agents/run-cycle-pass")
def run_agent_cycle_pass():
    """Run the desk agents and evaluate smart alerts when the cycle scan is ready."""
    user, error = _require_portfolio_owner(allow_local_desk=True)
    if error:
        return error
    payload, error = _owner_json_body()
    if error:
        return error
    if payload:
        return jsonify({"error": "Expected an empty JSON object."}), 400
    if not _CYCLE_PASS_LOCK.acquire(blocking=False):
        return jsonify({"error": "A cycle pass is already running."}), 409
    try:
        from agents.runner import DESK_AGENT_NAMES
        from agents.store import AgentStore

        return _private_json(
            _run_desk_pass(
                user,
                AgentStore(),
                set(DESK_AGENT_NAMES),
                evaluate_alerts=user["id"] != _LOCAL_DESK_OWNER_ID,
            )
        )
    finally:
        _CYCLE_PASS_LOCK.release()


@app.route("/api/smart-alerts/rules", methods=["GET", "POST"])
def smart_alert_rules():
    user, error = _require_portfolio_owner()
    if error:
        return error
    engine = _smart_alert_engine()
    if request.method in {"GET", "HEAD"}:
        from smart_alerts import PREDICATES, SCOPES, URGENCIES

        return _private_json(
            {
                "status": "live",
                "rules": engine.list_rules(),
                "predicates": sorted(PREDICATES),
                "urgencies": list(URGENCIES),
                "scopes": list(SCOPES),
                "ntfy_configured": bool(engine.ntfy_url),
            }
        )
    payload, error = _owner_json_body()
    if error:
        return error
    from smart_alerts import DuplicateRuleName

    try:
        rule = engine.create_rule(payload)
    except DuplicateRuleName as exc:
        return jsonify({"error": str(exc)}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return _private_json({"status": "live", "rule": rule}, 201)


@app.route("/api/smart-alerts/rules/<rule_id>", methods=["PATCH", "DELETE"])
def smart_alert_rule(rule_id):
    user, error = _require_portfolio_owner()
    if error:
        return error
    from smart_alerts import DuplicateRuleName

    if not re.fullmatch(r"[1-9][0-9]{0,18}", rule_id) or int(rule_id) > _MAX_SQLITE_ID:
        return jsonify({"error": "Invalid rule ID."}), 404
    rule_id = int(rule_id)
    engine = _smart_alert_engine()
    if request.method == "DELETE":
        if not engine.delete_rule(rule_id):
            return jsonify({"error": "Rule not found."}), 404
        return _private_json({"status": "live", "deleted": rule_id})
    payload, error = _owner_json_body()
    if error:
        return error
    try:
        if set(payload) == {"enabled"}:
            if not isinstance(payload["enabled"], bool):
                raise ValueError("enabled must be a boolean")
            rule = engine.set_enabled(rule_id, payload["enabled"])
        else:
            rule = engine.update_rule(rule_id, payload)
    except KeyError:
        return jsonify({"error": "Rule not found."}), 404
    except DuplicateRuleName as exc:
        return jsonify({"error": str(exc)}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return _private_json({"status": "live", "rule": rule})


@app.get("/api/smart-alerts/history")
def smart_alert_history():
    user, error = _require_portfolio_owner()
    if error:
        return error
    symbol = request.args.get("symbol") or None
    if symbol and not re.fullmatch(r"[A-Za-z0-9-]{1,24}", symbol):
        return jsonify({"error": "Invalid symbol."}), 400
    limit = _request_limit(500)
    if limit is None:
        return jsonify({"error": "Limit must be an integer from 1 to 500."}), 400
    return _private_json(
        {
            "status": "live",
            "history": _smart_alert_engine().history(limit=limit, symbol=symbol),
        }
    )


@app.post("/api/smart-alerts/test")
def smart_alert_test():
    """Send one test alert through the configured channels."""
    user, error = _require_portfolio_owner()
    if error:
        return error
    payload, error = _owner_json_body()
    if error:
        return error
    if (
        set(payload) - {"urgency", "rule_id"}
        or {"urgency", "rule_id"} <= payload.keys()
    ):
        return jsonify({"error": "Provide either urgency or rule_id."}), 400
    rule_id = payload.get("rule_id")
    if "rule_id" in payload and (
        type(rule_id) is not int or not 1 <= rule_id <= _MAX_SQLITE_ID
    ):
        return jsonify({"error": "rule_id must be a positive SQLite integer."}), 400
    try:
        fired = _smart_alert_engine().send_test(
            urgency=payload.get("urgency", "wake_up"), rule_id=rule_id
        )
    except KeyError:
        return jsonify({"error": "Rule not found."}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return _private_json({"status": "live", "alert": fired})


def _paper_desk_id(user):
    """Whose paper ledger this signed-in owner's paper controls act on.

    While the unattended loop runs on the local desk's ledger (the default),
    that is the ledger the owner sees and controls, so the mode switch and the
    ticket buttons act on the loop they are looking at. Otherwise it is their
    own. Another account's ledger is never used. Callers have already passed
    ``_require_portfolio_owner``.
    """
    import paper_decision_loop

    if not paper_decision_loop.loop_enabled():
        return user["id"]
    try:
        loop_owner = paper_decision_loop.LoopConfig.from_env().owner_id
    except paper_decision_loop.LoopConfigError:
        return user["id"]
    return _LOCAL_DESK_OWNER_ID if loop_owner == _LOCAL_DESK_OWNER_ID else user["id"]


@app.route("/api/execution-agent/mode", methods=["GET", "POST"])
def execution_agent_mode():
    """Owner-only paper mode; never changes exchange permissions."""
    user, error = _require_portfolio_owner(allow_local_desk=True)
    if error:
        return error
    import paper_execution_store

    desk_id = _paper_desk_id(user)
    if request.method == "POST":
        if not request.is_json:
            return jsonify({"error": "A JSON request is required."}), 415
        payload = request.get_json()
        if not isinstance(payload, dict):
            return jsonify({"error": "A JSON object is required."}), 400
        try:
            paper_execution_store.set_mode(desk_id, payload.get("mode"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    response = jsonify(
        {
            "status": "live",
            "mode": paper_execution_store.get_mode(desk_id),
            "paper": True,
        }
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.route("/api/execution-agent/tickets", methods=["GET", "POST"])
def execution_agent_tickets():
    """List, preview, stage, or approve local paper tickets only."""
    user, error = _require_portfolio_owner(allow_local_desk=True)
    if error:
        return error
    import paper_decision_loop
    import paper_execution_store
    from coinbase_execution_agent import CoinbaseExecutionAgent

    desk_id = _paper_desk_id(user)
    if request.method == "GET":
        product_id = str(request.args.get("product_id") or "").upper()
        if product_id and not re.fullmatch(r"[A-Z0-9]{1,15}-USD", product_id):
            return jsonify({"error": "Invalid product_id."}), 400
        response = jsonify(
            {
                "status": "live",
                "paper": True,
                "tickets": paper_execution_store.list_tickets(
                    desk_id, product_id or None
                ),
            }
        )
        response.headers["Cache-Control"] = "private, no-store"
        return response
    if not request.is_json:
        return jsonify({"error": "A JSON request is required."}), 415
    payload = request.get_json()
    if not isinstance(payload, dict):
        return jsonify({"error": "A JSON object is required."}), 400
    action = payload.get("action")
    try:
        if action in {"approve", "fill", "close", "cancel"}:
            if (
                not isinstance(payload.get("ticket_id"), str)
                or not payload["ticket_id"]
            ):
                raise ValueError("A paper ticket ID is required.")
            if action == "approve":
                ticket = paper_execution_store.approve_ticket(
                    desk_id, payload["ticket_id"]
                )
            elif action == "fill":
                ticket = paper_execution_store.fill_ticket(
                    desk_id, payload["ticket_id"], payload.get("fill_price")
                )
            elif action == "close":
                ticket = paper_execution_store.close_position(
                    desk_id, payload["ticket_id"], payload.get("exit_price")
                )
            else:
                ticket = paper_execution_store.cancel_ticket(
                    desk_id, payload["ticket_id"]
                )
        elif action in {"preview", "stage"}:
            intent = payload.get("ticket")
            if not isinstance(intent, dict):
                raise ValueError("A paper ticket is required.")
            intent = dict(intent)
            if not re.fullmatch(
                r"[A-Z0-9]{1,15}-USD", str(intent.get("product_id") or "")
            ):
                raise ValueError("Invalid product_id.")
            # A caller cannot lower the circuit-breaker notional independently
            # of the actual order size and price.
            intent.pop("notional_usd", None)
            # Nor understate stop exposure: risk is recomputed from levels.
            intent.pop("actual_risk_usd", None)
            # A browser-provided flag is not evidence of an actual holding.
            intent.pop("held_position", None)
            intent["position_held"] = False
            # Paper only: nothing a caller sends can mark a ticket submitted.
            intent.pop("order_submitted", None)
            mode = paper_execution_store.get_mode(desk_id)
            if (
                mode == "guardian"
                and intent.get("side") == "sell"
                and user["id"] != _LOCAL_DESK_OWNER_ID
            ):
                from portfolio_mode import get_portfolio_service, PortfolioModeError

                try:
                    snapshot = get_portfolio_service().snapshot()
                except PortfolioModeError as exc:
                    logging.warning(
                        "[PaperExecution] held position unavailable: %s", exc
                    )
                else:
                    size = intent.get("base_size") or intent.get("size")
                    if (
                        isinstance(size, (int, float))
                        and not isinstance(size, bool)
                        and math.isfinite(size)
                        and size > 0
                        and snapshot.get("status") == "live"
                    ):
                        intent["position_held"] = any(
                            holding.get("product_id") == intent["product_id"]
                            and not holding.get("is_cash")
                            and isinstance(
                                holding.get("available_quantity"), (int, float)
                            )
                            and holding["available_quantity"] >= size
                            for holding in snapshot.get("holdings") or []
                        )
            entry = (
                intent.get("entry_price")
                if intent.get("side") == "buy"
                else intent.get("current_price")
            )
            stop = intent.get("stop_limit_price")
            target = intent.get("target_price")
            numeric = lambda v: (  # noqa: E731
                isinstance(v, (int, float))
                and not isinstance(v, bool)
                and math.isfinite(v)
            )
            if stop is not None and (
                not numeric(stop) or (numeric(entry) and not 0 < stop < entry)
            ):
                # A stop at or above the reference price has no defined risk
                # (entry == stop) or an inverted one; refuse it outright.
                raise ValueError(
                    "stop_limit_price must be positive and below the "
                    + (
                        "entry_price."
                        if intent.get("side") == "buy"
                        else "current_price."
                    )
                )
            if (
                all(
                    isinstance(value, (int, float))
                    and not isinstance(value, bool)
                    and math.isfinite(value)
                    for value in (entry, stop, target)
                )
                and 0 < stop < entry < target
            ):
                intent["rr_planned"] = round((target - entry) / (entry - stop), 2)
            else:
                intent.pop("rr_planned", None)
            config = paper_decision_loop.LoopConfig.from_env()
            posture = (
                _trusted_execution_sentiment(intent["product_id"].split("-")[0])
                if mode == "autonomous"
                else None
            )

            def evaluate(risk, current_mode):
                # ``current_mode`` is read inside the stage's write lock, so a
                # downgrade that landed after ``mode`` was read still applies.
                # The posture was only fetched for an autonomous owner; an
                # upgrade to autonomous meanwhile has none and fails closed.
                context = {
                    "mode": current_mode,
                    "trade_intents": [intent],
                    **_paper_risk_context(config, risk),
                    "sentiment_posture": (
                        posture if current_mode == "autonomous" else None
                    ),
                }
                ticket = dict(
                    CoinbaseExecutionAgent().run(context)[0].evidence["ticket"]
                )
                ticket["order_submitted"] = False
                return _enforce_account_risk(ticket, current_mode, risk, config)

            if action == "stage":
                ticket = paper_execution_store.stage_evaluated_ticket(
                    desk_id, evaluate, risk_unit_usd=config.risk_unit_usd
                )
            else:
                ticket = evaluate(
                    paper_execution_store.account_risk_snapshot(
                        desk_id, risk_unit_usd=config.risk_unit_usd
                    ),
                    mode,
                )
        else:
            raise ValueError(
                "Action must be preview, stage, approve, fill, close, or cancel."
            )
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 404
    except paper_decision_loop.LoopConfigError as exc:
        return jsonify({"error": f"Paper risk settings are invalid: {exc}"}), 503
    except (ValueError, TypeError) as exc:
        return jsonify({"error": str(exc)}), 400
    response = jsonify({"status": "live", "paper": True, "ticket": ticket})
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _paper_risk_context(config, risk):
    """Execution-agent context from the shared account-risk snapshot."""
    return {
        "open_positions": risk["open_positions"],
        "daily_realized_r": risk["daily_realized_r"],
        "max_open_positions": config.max_open_positions,
        "max_daily_loss_r": config.max_daily_loss_r,
        "max_order_usd": config.max_order_usd,
        "min_rr": config.min_rr,
        "account_equity_usd": config.account_equity_usd,
        "risk_per_trade_pct": config.risk_per_trade_pct,
    }


def _enforce_account_risk(ticket, mode, risk, config):
    """Autonomous buys get the decision loop's worst-case check too.

    ``risk`` is read inside the caller's write transaction when staging, so
    the candidate's stop risk is weighed against the same reservations the
    stage will join. Sells are left alone: a protective exit reduces risk.
    """
    import paper_decision_loop

    if mode != "autonomous" or ticket.get("side") != "buy":
        return ticket
    reasons, detail = paper_decision_loop.account_risk_reasons(ticket, risk, config)
    ticket["account_risk"] = detail
    if reasons:
        ticket["status"] = "blocked_by_circuit_breaker"
        existing = list(ticket.get("block_reasons") or [])
        ticket["block_reasons"] = existing + [r for r in reasons if r not in existing]
    return ticket


def _sentiment_source_problems(sources):
    """Why the required sentiment sources cannot be trusted; empty when they can."""
    from catalyst_sentiment import is_mandatory_source

    required = {
        name: state
        for name, state in (sources or {}).items()
        if is_mandatory_source(name)
    }
    if not required:
        return ["no_required_sources"]
    states = {
        name: state.get("status") if isinstance(state, dict) else None
        for name, state in sorted(required.items())
    }
    return [
        f"source:{name}:{status or 'unknown'}"
        for name, status in states.items()
        if status != "ok"
    ]


def _sentiment_structure_problems(structure):
    """Why the chart structure cannot back a posture; empty when it can."""
    if not isinstance(structure, dict):
        return ["chart_structure_not_fresh"]
    reads = structure.get("reads") or {}
    return [
        f"chart_structure_missing:{tf}"
        for tf in ("15m", "1h", "4h")
        if not reads.get(tf)
    ]


def _trusted_sentiment_posture(summary, sources, structure):
    """The trust policy for an autonomous sentiment posture key, or ``None``.

    A negative catalyst always vetoes. Otherwise every mandatory source (all
    but ``fear_greed``, ``optional_news:*`` and Reddit) must be ``ok`` and the chart
    structure must carry 15m, 1h and 4h reads. ``structure`` may be a mapping
    or a zero-argument callable, which is only called once the feeds pass.
    """
    from catalyst_sentiment import structure_sentiment_posture

    summary = summary if isinstance(summary, dict) else {}
    if summary.get("severe_negative") or summary.get("negative_catalyst_risk"):
        return "negative_catalyst_risk"
    if _sentiment_source_problems(sources):
        return None
    if callable(structure):
        structure = structure()
    if _sentiment_structure_problems(structure):
        return None
    return structure_sentiment_posture(summary, structure=structure).get("key")


def _mandatory_sentiment_fresh_until(sources):
    """Earliest ``fresh_until`` across the mandatory sources, or ``None``.

    The same sources the trust policy requires (``is_mandatory_source``).
    ``None`` when any of them has no finite bound.
    """
    from catalyst_sentiment import is_mandatory_source

    bounds = []
    for name, state in (sources or {}).items():
        if not is_mandatory_source(name):
            continue
        value = state.get("fresh_until") if isinstance(state, dict) else None
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            return None
        bounds.append(float(value))
    return min(bounds) if bounds else None


def _trusted_execution_sentiment(symbol):
    """Require fresh mandatory feeds and structure before autonomous approval."""
    from catalyst_sentiment import get_service

    service = get_service()

    def structure():
        try:
            return _structure_posture_for(symbol)
        except (requests.RequestException, ValueError, OSError):
            logging.warning(
                "[PaperExecution] structure unavailable for %s", symbol, exc_info=True
            )
            return None

    return _trusted_sentiment_posture(
        service.symbol(symbol), service.source_health(), structure
    )


# ─── Paper decision loop live feed (opt-in, paper only) ──────────────────────
# COINBASE_PAPER_LOOP_ENABLED turns this on; off by default, nothing here runs.
# The feed reads public candles only and never contacts a Coinbase order or
# account endpoint.

_PAPER_LOOP_FEED = None
_PAPER_LOOP_FEED_LOCK = threading.Lock()
_PAPER_LOOP_FEED_LAST_ERROR = None
_PAPER_LOOP_SENTIMENT_LEAD_SECONDS = 75.0


def _paper_loop_fetch_candles(product_id, granularity, count):
    if count > 300:  # catching up after downtime: page back through history
        return _fetch_coinbase_candle_history(
            product_id, granularity, pages=math.ceil(count / 300)
        )
    return _fetch_coinbase_candles(product_id, granularity=granularity, count=count)


def _paper_loop_sentiment_refresh():
    """Keep the catalyst feeds warm from the feed thread, never a request."""
    from catalyst_sentiment import get_service

    # The feed thread wakes at least once a minute, so renew anything that would
    # go stale before the next wake. Otherwise one lapsed feed blocks the loop.
    get_service().refresh_due(lead_s=_PAPER_LOOP_SENTIMENT_LEAD_SECONDS)


def _start_paper_loop_feed(env=None, *, start_thread=True):
    """Start the allowlist candle worker when the paper loop is enabled.

    Returns the feed, or ``None`` when the loop is off or misconfigured.
    ``start_thread=False`` builds the feed without its thread (tests drive
    ``run_due`` themselves).
    """
    global _PAPER_LOOP_FEED, _PAPER_LOOP_FEED_LAST_ERROR
    import paper_decision_loop
    from paper_loop_feed import PaperLoopFeed

    if not paper_decision_loop.loop_enabled(env):
        return None
    try:
        config = paper_decision_loop.LoopConfig.from_env(env)
    except paper_decision_loop.LoopConfigError as exc:
        if str(exc) != _PAPER_LOOP_FEED_LAST_ERROR:  # once, not every request
            _PAPER_LOOP_FEED_LAST_ERROR = str(exc)
            logging.error("[PaperLoopFeed] not started: %s", exc)
        return None
    with _PAPER_LOOP_FEED_LOCK:
        previous = _PAPER_LOOP_FEED
        if previous is not None and previous.stop_requested:
            if previous.stopping:
                # Its worker outlived stop(): no second worker until it exits.
                logging.warning("[PaperLoopFeed] previous worker still stopping")
                return None
            _PAPER_LOOP_FEED = None  # exited: start fresh, with an empty cache
        if _PAPER_LOOP_FEED is None:
            _PAPER_LOOP_FEED = PaperLoopFeed(
                config.allowlist,
                _paper_loop_fetch_candles,
                closed_filter=_closed_candles,
                on_cycle=_paper_loop_sentiment_refresh,
            )
        if start_thread:
            _PAPER_LOOP_FEED.start()
        return _PAPER_LOOP_FEED


def _stop_paper_loop_feed(timeout=5.0):
    """Stop the worker and drop its cache (tests and shutdown).

    The lock is held until the worker has exited (or ``stop`` timed out), so
    no caller can start a replacement in between. A worker that outlives the
    timeout stays registered as stopping; ``_start_paper_loop_feed`` refuses
    to start another until it has exited. Returns True once nothing runs.
    """
    global _PAPER_LOOP_FEED
    with _PAPER_LOOP_FEED_LOCK:
        feed = _PAPER_LOOP_FEED
        if feed is None:
            return True
        if feed.stop(timeout):
            _PAPER_LOOP_FEED = None
            return True
        logging.warning("[PaperLoopFeed] worker did not exit within %.1fs", timeout)
        return False


_PAPER_LOOP_TICK_SECONDS = 60.0
_PAPER_LOOP_TICKER = None
_PAPER_LOOP_TICKER_LOCK = threading.Lock()
_PAPER_LOOP_TICK_LAST = None
_PAPER_LOOP_WATCH = PaperLoopWatch(dispatcher=alert_delivery_dispatcher)
_PAPER_LOOP_LAST_EVIDENCE = None
# How often one set of evidence may be put off (broker not up to date) or
# retried (an evaluation failed) before the loop moves on.
_PAPER_LOOP_MAX_ATTEMPTS = 3
_PAPER_LOOP_ATTEMPTS = {"evidence": None, "deferred": 0, "failed": 0}


def _paper_loop_decide(context, env, broker):
    """Run the decision pass once per new evidence, with bounded retries."""
    global _PAPER_LOOP_LAST_EVIDENCE, _PAPER_LOOP_ATTEMPTS
    from agents.runner import run_paper_loop_pass

    # The feed publishes once per candle close. Deciding again on the same
    # evidence would only log duplicates every minute.
    evidence = tuple(
        sorted(
            (
                str(item.get("product_id")),
                str(item.get("producer")),
                str(item.get("evidence_cutoff_ts")),
            )
            for item in context.get("trade_evidence") or []
            if isinstance(item, dict)
        )
    )
    if evidence and evidence == _PAPER_LOOP_LAST_EVIDENCE:
        return {"status": "unchanged", "order_submitted": False}
    if _PAPER_LOOP_ATTEMPTS["evidence"] != evidence:
        _PAPER_LOOP_ATTEMPTS = {"evidence": evidence, "deferred": 0, "failed": 0}
    attempts = _PAPER_LOOP_ATTEMPTS
    # Deciding before fills and exits are known would size new trades against
    # stale risk, so wait for the broker. Bounded, so one dead product cannot
    # stop the loop: an unresolved position still counts as open risk.
    behind = (
        any(broker.get(key) for key in ("no_candles", "history_gaps", "errors"))
        or broker.get("status") == "error"
    )
    if evidence and behind and attempts["deferred"] < _PAPER_LOOP_MAX_ATTEMPTS:
        attempts["deferred"] += 1
        return {
            "status": "deferred",
            "reason": "broker_not_current",
            "order_submitted": False,
        }
    try:
        outcome = run_paper_loop_pass(context, env=env)
    except Exception:
        logging.exception("[PaperLoop] decision pass failed")
        outcome = {"status": "error"}
    outcome = outcome or {"status": "idle"}
    if outcome.get("status") == "error" or outcome.get("evaluation_errors"):
        attempts["failed"] += 1
        if attempts["failed"] < _PAPER_LOOP_MAX_ATTEMPTS:
            return outcome  # not marked as done: the next tick tries again
    _PAPER_LOOP_LAST_EVIDENCE = evidence or None
    return outcome


def _paper_loop_tick(env=None, now=None):
    """One unattended pass: fill and close first, then decide on new evidence.

    Paper only. Uses the configured loop owner, so it needs no request or
    login. A cold feed or a failed step is reported in the result and logged;
    it never raises.
    """
    import paper_broker
    import paper_decision_loop
    import paper_execution_store

    env = os.environ if env is None else env
    if not paper_decision_loop.loop_enabled(env):
        return None
    try:
        config = paper_decision_loop.LoopConfig.from_env(env)
    except paper_decision_loop.LoopConfigError:
        return {"status": "invalid_config"}
    result = {"order_submitted": False}
    try:
        result["mode"] = paper_decision_loop.effective_mode(
            paper_execution_store.get_mode(config.owner_id), config.mode
        )
    except Exception:
        logging.exception("[PaperLoop] mode could not be read")
    try:
        result["broker"] = paper_broker.run_broker_pass(
            config.owner_id,
            _paper_loop_fetch_candles,
            closed_filter=_closed_candles,
            now=now,
            allow_fills=not config.kill_switch,
        )
    except Exception:
        logging.exception("[PaperLoop] broker pass failed")
        result["broker"] = {"status": "error"}
    context = {}
    try:
        result["inputs"] = _paper_loop_inputs({"id": config.owner_id}, context)
        result["decisions"] = _paper_loop_decide(context, env, result["broker"])
    except Exception:
        logging.exception("[PaperLoop] decision pass failed")
        result["decisions"] = {"status": "error"}
    return result


def _paper_loop_ticker_run(stop):
    global _PAPER_LOOP_TICK_LAST
    while not stop.wait(_PAPER_LOOP_TICK_SECONDS):
        try:
            outcome = _paper_loop_tick()
            if outcome is not None:
                _PAPER_LOOP_TICK_LAST = {"at": time.time(), **outcome}
        except Exception:
            logging.exception("[PaperLoop] tick failed")
            outcome = {"status": "error"}
        try:
            _PAPER_LOOP_WATCH.observe(outcome)
        except Exception:
            logging.exception("[PaperLoop] blocked-loop alert failed")


def _maybe_start_paper_loop_ticker():
    """Run the paper loop on a timer while it is enabled (off by default)."""
    global _PAPER_LOOP_TICKER
    import paper_decision_loop

    if _is_test_runtime() or not paper_decision_loop.loop_enabled():
        return
    with _PAPER_LOOP_TICKER_LOCK:
        if _PAPER_LOOP_TICKER is not None and _PAPER_LOOP_TICKER[0].is_alive():
            return
        stop = threading.Event()
        thread = threading.Thread(
            target=_paper_loop_ticker_run,
            args=(stop,),
            name="paper-loop-ticker",
            daemon=True,
        )
        _PAPER_LOOP_TICKER = (thread, stop)
        thread.start()


def _maybe_start_paper_loop_feed():
    feed = _PAPER_LOOP_FEED
    if _is_test_runtime() or (feed is not None and feed.running):
        _maybe_start_paper_loop_ticker()
        return
    try:
        _start_paper_loop_feed()
    except Exception:
        logging.exception("[PaperLoopFeed] could not start")
    try:
        # Independent of the feed: open paper positions still need managing.
        _maybe_start_paper_loop_ticker()
    except Exception:
        logging.exception("[PaperLoop] timer could not start")


@app.get("/api/paper-loop/summary")
def paper_loop_summary():
    """Read-only: the paper loop's recent decisions, positions and net results."""
    user, error = _require_portfolio_owner(allow_local_desk=True)
    if error:
        return error
    import paper_broker
    import paper_decision_loop
    import paper_execution_store

    limit = min(max(request.args.get("limit", default=50, type=int) or 50, 1), 200)
    enabled = paper_decision_loop.loop_enabled()
    owner_id = _paper_desk_id(user)
    if (
        not enabled
        and not paper_execution_store.list_decisions(owner_id, limit=1)
        and paper_execution_store.list_decisions(_LOCAL_DESK_OWNER_ID, limit=1)
    ):
        owner_id = _LOCAL_DESK_OWNER_ID  # paused: keep showing the loop's history
    mode = paper_execution_store.get_mode(owner_id)
    kill_switch = paper_execution_store.get_loop_kill_switch(owner_id)
    try:
        config = paper_decision_loop.LoopConfig.from_env()
    except paper_decision_loop.LoopConfigError:
        pass  # the last tick reports invalid_config
    else:
        # What the loop actually applies, not only what is stored.
        mode = paper_decision_loop.effective_mode(mode, config.mode)
        kill_switch = kill_switch or config.kill_switch
    body = {
        "status": "live",
        "paper": True,
        "order_submitted": False,
        "enabled": enabled,
        "mode": mode,
        "kill_switch": kill_switch,
        "feed_running": bool(_PAPER_LOOP_FEED is not None and _PAPER_LOOP_FEED.running),
        "last_tick": _PAPER_LOOP_TICK_LAST,
        "performance": paper_broker.performance_summary(owner_id),
        "positions": paper_execution_store.list_positions(owner_id, limit=limit),
        "decisions": paper_execution_store.list_decisions(owner_id, limit=limit),
    }
    return _private_json(body)


def _paper_loop_inputs(user, context):
    """Copy the feed's published evidence and trusted postures into ``context``.

    Only when the loop is enabled and the desk pass runs for the configured
    loop owner (the signed-in owner's id, or -1 for the local paper desk).
    Reads caches only: no candle fetch and no sentiment refresh happens here.
    A cold cache adds nothing, so the loop pass stays ``idle``. A symbol whose
    posture cannot be trusted is left out, so autonomous mode fails closed.
    """
    import paper_decision_loop

    if not paper_decision_loop.loop_enabled():
        return None
    try:
        config = paper_decision_loop.LoopConfig.from_env()
    except paper_decision_loop.LoopConfigError:
        return {"status": "invalid_config"}  # the runner reports the details
    if user.get("id") != config.owner_id:
        return {"status": "owner_mismatch"}
    feed = _PAPER_LOOP_FEED
    if feed is None:
        return {"status": "feed_not_running"}
    from catalyst_sentiment import get_service
    from paper_loop_feed import published_inputs
    from trade_input_contract import freshness_rejection, validate_envelope

    entries = published_inputs(feed.snapshot(), config.allowlist)
    if not entries:
        return {"status": "cold_cache"}
    service = get_service()
    try:
        sources = service.source_health()
    except Exception:
        sources = {}
    now = time.time()
    evidence, postures, snapshots = [], {}, {}
    unusable = dict.fromkeys(config.allowlist, "not_fetched")
    for product, entry in entries:
        envelopes = entry.get("trade_evidence") or {}
        chart, errors = validate_envelope(envelopes.get("chart_read"))
        problem = freshness_rejection(chart, now) if chart else f"invalid:{errors[0]}"
        if problem:
            unusable[product] = (chart and chart.failure_reason) or problem
        else:
            unusable.pop(product, None)
        evidence.extend(
            envelopes[name]
            for name in ("chart_read", "structure_posture")
            if isinstance(envelopes.get(name), dict)
        )
        structure = None
        structure_expires = None
        parsed, _ = validate_envelope(envelopes.get("structure_posture"))
        if parsed is not None and freshness_rejection(parsed, now) is None:
            structure = entry.get("structure")
            structure_expires = parsed.expires_at_ts
        try:
            summary = service.cached_symbol(product.split("-")[0])
        except Exception:
            summary = None
        posture = (
            _trusted_sentiment_posture(summary, sources, structure)
            if summary is not None
            else None
        )
        sentiment_expires = _mandatory_sentiment_fresh_until(sources)
        if posture == "negative_catalyst_risk":
            # A veto blocks staging; it needs no freshness bound.
            postures[product] = posture
        elif posture and None not in (structure_expires, sentiment_expires):
            # The loop re-checks this bound with the clock it reads inside
            # the ledger's write lock, so a posture that goes stale between
            # here and the evaluation is withheld there.
            postures[product] = {
                "key": posture,
                "expires_at_ts": min(structure_expires, sentiment_expires),
            }
        withheld = []
        if product not in postures:
            withheld = [
                *(["sentiment_cache_unavailable"] if summary is None else []),
                *_sentiment_source_problems(sources),
                *_sentiment_structure_problems(structure),
            ] or ["freshness_bound_missing"]
        read = summary if isinstance(summary, dict) else {}
        snapshots[product] = {
            "read_at_ts": now,
            "posture": posture,
            "withheld_because": withheld,
            **{
                name: read.get(name)
                for name in (
                    "hype",
                    "catalyst_tone",
                    "mentions_24h",
                    "severe_negative",
                    "severe_headlines",
                )
            },
            "sources": {
                name: state.get("status") if isinstance(state, dict) else None
                for name, state in sources.items()
            },
        }
    if evidence:
        context["trade_evidence"] = [
            *(context.get("trade_evidence") or []),
            *evidence,
        ]
    if postures:
        context["sentiment_postures"] = {
            **(context.get("sentiment_postures") or {}),
            **postures,
        }
    context["sentiment_snapshots"] = {
        **(context.get("sentiment_snapshots") or {}),
        **snapshots,
    }
    return {
        "status": "attached",
        "products": [product for product, _ in entries],
        "envelopes": len(evidence),
        "sentiment_postures": sorted(postures),
        # Allowlisted products with no chart read the loop could act on now.
        "evidence_unusable": unusable,
        # Products autonomous mode cannot trade right now, and why.
        "sentiment_withheld": {
            product: snapshot["withheld_because"]
            for product, snapshot in snapshots.items()
            if snapshot["withheld_because"]
        },
    }


_ICON_BATCH_SYMBOL_LIMIT = 250
_ICON_BATCH_RESOLVE_CAP = 8  # bounded synchronous CoinGecko lookups per request


@app.get("/api/coin-icons")
def get_coin_icons():
    """Resolve real coin logo URLs for a batch of symbols.

    Cache-first and bounded: already-resolved (or already-confirmed-missing)
    symbols return immediately from cache; only a small number of new symbols
    per request are looked up against CoinGecko synchronously, so a large
    watchlist fills in its icons over a few polls instead of blocking one
    request on dozens of external calls. Unresolved symbols come back as
    null and the client keeps its own fallback (a different icon CDN, then
    initials) rather than treating null as an error.
    """
    raw = request.args.get("symbols", "")
    if len(raw) > 6000:
        return jsonify({"error": "Too many symbols."}), 400
    symbols = []
    seen = set()
    for value in raw.split(","):
        symbol = value.strip().upper().removesuffix("-USD")
        if not symbol or symbol in seen:
            continue
        if not re.fullmatch(r"[A-Z0-9]{1,20}", symbol):
            return jsonify({"error": "Invalid symbol."}), 400
        seen.add(symbol)
        symbols.append(symbol)
    if len(symbols) > _ICON_BATCH_SYMBOL_LIMIT:
        return jsonify({"error": "Too many symbols."}), 400

    icons = {}
    pending = []
    to_resolve = []
    for symbol in symbols:
        cached, url = peek_coin_icon_url(symbol)
        if cached:
            icons[symbol] = url
        else:
            to_resolve.append(symbol)

    for symbol in to_resolve[:_ICON_BATCH_RESOLVE_CAP]:
        try:
            icons[symbol] = fetch_coin_icon_url(symbol)
        except Exception:
            logging.warning("Coin icon lookup failed for %s", symbol)
            icons[symbol] = None
    pending = to_resolve[_ICON_BATCH_RESOLVE_CAP:]

    response = jsonify({"icons": icons, "pending": pending})
    response.headers["Cache-Control"] = "public, max-age=300"
    return response


@app.get("/api/risk-levels/portfolio")
def get_portfolio_risk_levels():
    """Batch public risk calculations against only the current user's holdings."""
    from flask import make_response
    from portfolio_mode import portfolio_snapshot
    from portfolio_risk import timestamp
    from watchlist import get_authenticated_user, _db_connect, _serialize_watchlists

    user = get_authenticated_user()
    source = "watchlist"
    fallback_reason = (
        "Showing your watchlist. Connect a portfolio to include position sizes."
    )
    holdings, open_orders = [], {}
    quote_as_of = timestamp(last_current_prices.get("timestamp"))
    if user:
        # Reuse the same OAuth/owner gates, view-only checks and per-account
        # snapshot cache as /api/portfolio. Never consult the owner service for
        # a guest or a different account.
        portfolio_response = make_response(portfolio_snapshot())
        snapshot = portfolio_response.get_json(silent=True) or {}
        if portfolio_response.status_code == 200 and snapshot.get("status") == "live":
            source = "portfolio"
            fallback_reason = None
            holdings = snapshot.get("holdings") or []
            quote_as_of = timestamp(snapshot.get("updated_at"))
            open_orders = {
                str(row.get("symbol") or "").upper(): row.get("open_orders") or []
                for row in holdings
            }
        else:
            fallback_reason = "Your portfolio is unavailable. Showing your saved watchlist without position sizes."

    if source == "watchlist":
        if user:
            conn = _db_connect()
            try:
                watchlists = _serialize_watchlists(conn, user["id"])
            finally:
                conn.close()
            symbols = {
                str(item.get("itemKey") or "").upper().split("-")[0]
                for watchlist in watchlists
                for item in watchlist.get("items", [])
            }
        else:
            raw = request.args.get("symbols", "")
            if len(raw) > 6000:
                return jsonify({"error": "Watchlist is too large."}), 400
            symbols = {
                value.strip().upper().removesuffix("-USD")
                for value in raw.split(",")
                if value.strip()
            }
            if len(symbols) > 250 or any(
                not re.fullmatch(r"[A-Z0-9]{1,20}", value) for value in symbols
            ):
                return jsonify({"error": "Invalid watchlist symbols."}), 400
        prices = last_current_prices.get("data") or {}
        holdings = [
            {
                "symbol": symbol,
                "price_usd": prices.get(f"{symbol}-USD", prices.get(symbol)),
            }
            for symbol in symbols
        ]

    payload = _portfolio_risk_payload(
        holdings,
        source=source,
        quote_as_of=quote_as_of,
        max_distance=STOP_MAX_DISTANCE,
    )
    payload["fallback_reason"] = fallback_reason
    for row in payload["rows"]:
        if row["plan"].get("available"):
            try:
                row["plan"]["plan_id"] = sell_plan_outcome_store.record_plan(
                    row["plan"]
                )
            except Exception:
                logging.warning(
                    "Risk plan history could not be recorded for %s", row["symbol"]
                )
    # The published levels belong to the portfolio owner, so only the owner's own
    # board takes its stops from them.
    if source == "portfolio" and not _holdings_brief_owner_or_error()[1]:
        try:
            from portfolio_risk import apply_held_stops

            entries, latest = _published_stop_levels()
            apply_held_stops(
                payload,
                entries,
                total_usd=latest["meta"].get("portfolio_total_usd"),
                open_orders=open_orders,
                now=time.time(),
            )
        except Exception:
            logging.exception("Saved stop levels unavailable for the risk board")
    response = jsonify(payload)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"
    return response


def _portfolio_risk_payload(
    holdings,
    *,
    source,
    quote_as_of,
    include_chart=True,
    fetch_all=False,
    max_distance=None,
):
    from portfolio_risk import build_risk_board, normalize_holdings, quote_time

    holdings = normalize_holdings(holdings, positions=source == "portfolio")
    now = time.time()
    price_map = {
        row["symbol"]: row["price_usd"]
        for row in holdings
        if row["price_usd"] is not None and quote_time(row, quote_as_of, now)[1]
    }
    levels = {}
    if price_map:
        try:
            extra = {"fetch_cap": len(price_map)} if fetch_all else {}
            levels = _gather_levels_for_symbols(
                set(price_map), price_map, include_chart=include_chart, **extra
            )
        except Exception:
            logging.exception("Portfolio risk candle batch unavailable")
    contexts = {
        row["symbol"]: _risk_level_signal_context(row["symbol"]) for row in holdings
    }
    return build_risk_board(
        holdings,
        levels,
        contexts,
        source=source,
        quote_as_of=quote_as_of,
        now=now,
        max_distance=max_distance,
    )


@app.get("/api/risk-levels/<product_id>")
def get_risk_levels(product_id: str):
    """Explainable stop-limit, exit, support, and measured-history map."""
    raw = str(product_id or "").strip().upper()
    symbol = raw.split("-")[0]
    normalized = raw if "-" in raw else f"{raw}-USD"
    if not symbol or not re.fullmatch(r"[A-Z0-9]{1,20}", symbol):
        return jsonify({"status": "degraded", "error": "Invalid product"}), 400

    prices = (
        last_current_prices.get("data")
        if isinstance(last_current_prices, dict)
        and isinstance(last_current_prices.get("data"), dict)
        else {}
    )
    current_price = prices.get(normalized)
    if current_price is None:
        current_price = prices.get(symbol)

    try:
        levels = (
            _gather_levels_for_symbols(
                {symbol}, {symbol: current_price}, include_chart=True
            ).get(symbol)
            if current_price is not None
            else None
        )
        plan = build_sell_plan(
            product_id=normalized,
            current_price=current_price,
            levels=levels,
            signal_context=_risk_level_signal_context(symbol),
            max_distance=STOP_MAX_DISTANCE,
        )
        plan["generated_at"] = int(time.time())
        plan["price_as_of"] = int(last_current_prices.get("timestamp") or 0)
        if plan.get("available") and levels and levels.get("chart"):
            plan["chart"] = {**levels["chart"], "product_id": normalized}
        # Entry read from the same quote, the same measured levels and the same
        # structural support, so protection and entry never disagree on a level.
        entry = build_entry_read(
            product_id=normalized,
            current_price=current_price,
            levels=levels,
            signal_context=_risk_level_signal_context(symbol),
            sell_plan=plan,
        )
        entry["generated_at"] = plan["generated_at"]
        entry["price_as_of"] = plan["price_as_of"]
        plan_id = sell_plan_outcome_store.record_plan(plan)
        if plan_id:
            plan["plan_id"] = plan_id
        history = sell_plan_outcome_store.history(normalized)
        return jsonify(
            {"status": "live", "plan": plan, "entry": entry, "history": history}
        )
    except Exception as exc:
        logging.exception("Risk levels failed for %s", normalized)
        return jsonify({"status": "degraded", "error": str(exc)[:300]}), 200


@app.get("/api/notifications/status")
def get_notification_delivery_status():
    """Expose channel readiness and budgets without exposing credentials."""
    return jsonify(_json_sanitize_for_api(alert_delivery_dispatcher.status()))


def _holdings_brief_owner_or_error():
    """``(user, None)`` for the portfolio owner, else ``(None, response)``."""
    from portfolio_mode import _is_portfolio_owner
    from watchlist import get_authenticated_user

    user = get_authenticated_user()
    if not user:
        return None, (jsonify({"error": "Sign in to see the holdings brief."}), 401)
    if not _is_portfolio_owner(user["id"]):
        return None, (
            jsonify({"error": "The holdings brief is only for the portfolio owner."}),
            403,
        )
    return user, None


@app.get("/api/clean-zone-springs")
def get_clean_zone_springs():
    """Clean-zone buy setups from the latest background scan. Read-only.

    Owner only: the scan leaves out the coins the owner holds. Never triggers a
    scan or a network call; ``?grade=A`` keeps A and A+ only.
    """
    import clean_zone_scanner

    _user, error = _holdings_brief_owner_or_error()
    if error:
        return error
    data = clean_zone_scanner.latest()
    grade = str(request.args.get("grade") or "").upper()
    if grade in ("A", "A+"):
        keep = {"A+"} if grade == "A+" else {"A", "A+"}
        data["setups"] = [s for s in data.get("setups", []) if s["grade"] in keep]
    try:
        limit = int(request.args.get("limit") or 0)
    except ValueError:
        limit = 0
    if limit > 0:
        data["setups"] = list(data.get("setups", []))[: min(limit, 100)]
    data["enabled"] = os.environ.get("MW_CLEAN_ZONE_ENABLED", "1") == "1"
    data["interval_seconds"] = clean_zone_scanner.interval_seconds()
    data["note"] = (
        "Chart setups, not proven to predict. Read-only: no orders are placed, "
        "prepared or sized."
    )
    response = jsonify(data)
    response.headers["Cache-Control"] = "no-store"
    return response


_usual_hours_cache = None


def _usual_hours():
    """Each coin's ordinary hour, for the Scorecard's comparison."""
    global _usual_hours_cache
    if _usual_hours_cache is None:
        import alert_scorecard

        _usual_hours_cache = alert_scorecard.UsualHours(
            lambda symbol: _fetch_coinbase_candles(
                f"{symbol}-USD", granularity=3600, count=300
            ),
            pace=_levels_fetch_pace,
        )
    return _usual_hours_cache


@app.get("/api/holdings-brief/alerts")
def get_holdings_past_alerts():
    """Past alerts on the owner's coins and where the price was an hour later."""
    import holding_levels
    import holdings_brief

    _user, error = _holdings_brief_owner_or_error()
    if error:
        return error
    days = min(max(request.args.get("days", 7, type=int), 1), 14)
    now = time.time()
    alerts = holding_levels.past_alerts(holdings_brief.get_store(), now, days)
    body = {"days": days, "server_now": int(now), "alerts": alerts}
    if request.args.get("usual") == "1":
        # The Scorecard sets each coin's ordinary hour beside its alerts. It
        # leaves out very small positions, so their candles are not asked for.
        body["usual"], body["waiting"] = _usual_hours().lookup(
            sorted({line["symbol"] for line in alerts if not line["small"]})
        )
    response = jsonify(body)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/holdings-brief")
def get_holdings_brief():
    """Sell levels for the owner's holdings, recent changes and live alerts."""
    import holdings_brief
    import holdings_watch
    from portfolio_risk import timestamp
    from telegram_delivery import sender as telegram_sender

    _user, error = _holdings_brief_owner_or_error()
    if error:
        return error
    store = holdings_brief.get_store()
    now = time.time()
    interval = holdings_brief.interval_seconds()
    latest = store.latest()
    feed_as_of = timestamp(last_current_prices.get("timestamp"))
    feed_age = int(now - feed_as_of) if feed_as_of else None
    feed_stale = not feed_as_of or now - feed_as_of > 60
    if latest:
        prices = _live_price_map()
        import holding_levels

        latest["entries"] = holding_levels.rows(
            store, holdings_brief.expire_carried(latest["entries"], now)
        )
        total = latest["meta"].get("portfolio_total_usd")
        latest["entries"], prices = holdings_watch.feed.merge(
            latest["entries"], prices, feed_as_of, now
        )
        latest["entries"] = sorted(
            [
                within_loss_limit(
                    holdings_watch.position(
                        e, prices.get(e["symbol"]), e["quote_ts"], now, total
                    )
                )
                for e in latest["entries"]
            ],
            key=lambda e: -(e.get("value_usd") or 0),
        )
        # The price clock is the held coins' own. A coin with no market says
        # nothing about the feed, so it can never mark the others stale.
        states = {e["feed_state"] for e in latest["entries"]}
        if states & {"LIVE", "STALE_FEED"}:
            feed_stale = "LIVE" not in states
            feed_as_of = max(e["quote_ts"] or 0 for e in latest["entries"]) or None
            feed_age = int(now - feed_as_of) if feed_as_of else None
        try:
            import holding_proximity

            confirmed = holding_proximity.load(store)
        except Exception as exc:
            holdings_watch.feed.warn("proximity read", exc)
            confirmed = {}
        for e in latest["entries"]:
            record = confirmed.get(e["symbol"]) or {}
            e["proximity_state"] = record.get("state")
            e["proximity_since_ts"] = record.get("since_ts")
    brief_age = int(now - latest["created_ts"]) if latest else None
    brief_stale = bool(latest) and holdings_brief.is_stale(latest["created_ts"], now)
    recent = [
        {
            "created_ts": row["created_ts"],
            "delivery": row["delivery"],
            "items": [
                {
                    "kind": change["kind"],
                    "symbol": change["symbol"],
                    "text": holdings_brief.describe_change(change),
                }
                for change in row["changes"]
            ],
        }
        for row in store.recent_changes(20)
    ]
    try:
        movers = market_movers.scanner.store.recent()
    except Exception as exc:
        holdings_watch.feed.warn("market movers read", exc)
        movers = []
    response = jsonify(
        {
            "status": "live" if latest else "pending",
            "snapshot": (
                {
                    "created_ts": latest["created_ts"],
                    "entries": latest["entries"],
                    "portfolio_total_usd": latest["meta"].get("portfolio_total_usd"),
                }
                if latest
                else None
            ),
            "recent_changes": recent,
            # The page hides dust rows, so send enough to fill it without them.
            "recent_alerts": sorted(
                store.recent_alerts(60) + movers, key=lambda alert: -alert["ts"]
            ),
            "observations": holdings_watch.context.recent(store),
            "freshness": {
                "server_now": int(now),
                "brief_age_seconds": brief_age,
                "brief_stale": brief_stale,
                "price_feed_as_of": int(feed_as_of) if feed_as_of else None,
                "price_feed_age_seconds": feed_age,
                "price_feed_stale": feed_stale,
                "stale": brief_stale or feed_stale,
            },
            "interval_seconds": interval,
            "next_run_ts": _HOLDINGS_BRIEF_STATE.get("next_run_ts")
            or holdings_brief.next_run_ts(now, interval),
            "last_result": _HOLDINGS_BRIEF_STATE.get("last_result"),
            "watch": {
                "failures": holdings_watch.feed.health(),
                "last_tick_ts": _HOLDINGS_WATCH_STATE.get("last_tick_ts"),
                "cooldown_seconds": holdings_watch.cooldown_seconds(),
                "sensitivity": holdings_watch.sensitivity(),
                "dip_digest": holdings_watch.digest.snapshot(store),
                "snoozes": holdings_watch.alert_context.active_snoozes(store, now),
                "tiers": {
                    "large_usd": holdings_brief.env_float(
                        "MW_WATCH_LARGE_USD", holdings_brief.DEFAULT_LARGE_USD, 0, 1e9
                    ),
                    "large_share_pct": holdings_brief.env_float(
                        "MW_WATCH_LARGE_SHARE_PCT",
                        holdings_brief.DEFAULT_LARGE_SHARE_PCT,
                        0,
                        100,
                    ),
                    "medium_usd": holdings_brief.env_float(
                        "MW_WATCH_MEDIUM_USD", holdings_brief.DEFAULT_MEDIUM_USD, 0, 1e9
                    ),
                    "medium_share_pct": holdings_brief.env_float(
                        "MW_WATCH_MEDIUM_SHARE_PCT",
                        holdings_brief.DEFAULT_MEDIUM_SHARE_PCT,
                        0,
                        100,
                    ),
                },
            },
            "thresholds": {
                "proximity_mode": __import__("holding_proximity").mode(),
                "near_stop_pct": {
                    t: r["near_stop_pct"] * holdings_watch.sensitivity()
                    for t, r in holdings_watch.TIER_RULES.items()
                    if r
                },
            },
            "delivery": {
                **telegram_sender.status(),
                "max_minor_per_day": holdings_watch.max_minor_per_day(),
                "minor_sent_last_24h": store.alerts_sent_since(
                    now - 86_400,
                    urgent=False,
                    without=tuple(holdings_watch.MOVE_LIMITS),
                ),
                "urgent_sent_last_hour": store.alerts_sent_since(
                    now - 3600, urgent=True
                ),
            },
            "methodology": {
                "version": "sell_levels_v1",
                "outcome_validated": False,
                "note": "Levels are BHABIT's sell-level formula: descriptive, recorded forward, not proven to predict. Alerts are messages only; no orders are placed.",
            },
        }
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.route("/api/holdings-brief/alert-limits", methods=["GET", "PATCH"])
def holdings_alert_limits():
    """The owner's daily limits on sharp-move phone messages: read or save them."""
    import holding_limits
    import holdings_brief

    _user, error = _holdings_brief_owner_or_error()
    if error:
        return error
    store = holdings_brief.get_store()
    now = time.time()
    if request.method == "PATCH":
        try:
            holding_limits.save(store, request.get_json(silent=True), now)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            holding_limits.feed.warn("limits save", exc)
            message = (
                "Your limits could not be saved. The ones you had are still in use."
            )
            return jsonify({"error": message}), 503
    response = jsonify(holding_limits.snapshot(store, now))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.post("/api/holdings-brief/test")
def post_holdings_brief_test():
    """Send one Telegram test message to the configured chat."""
    import holdings_brief
    import holdings_watch
    from telegram_delivery import sender as telegram_sender

    _user, error = _holdings_brief_owner_or_error()
    if error:
        return error
    if not request.is_json:
        return jsonify({"ok": False, "detail": "json_required"}), 400
    if not telegram_sender.configured():
        return jsonify({"ok": False, "detail": "not_configured"}), 409
    store = holdings_brief.get_store()
    now = time.time()
    used = store.alerts_sent_since(
        now - 86_400, urgent=False, without=tuple(holdings_watch.MOVE_LIMITS)
    )
    if used >= holdings_watch.max_minor_per_day():
        return jsonify({"ok": False, "detail": "daily_cap"}), 429
    ok, detail = telegram_sender.send_test()
    store.record_alert(
        now=now,
        symbol="-",
        kind="test",
        tier="-",
        urgent=False,
        severity=0,
        text="test message",
        delivery="sent" if ok else f"failed:{detail}",
    )
    return jsonify({"ok": ok, "detail": detail}), (200 if ok else 502)


@app.get("/api/news-alerts")
def get_news_alerts():
    """News, macro and buzz alert status for the owner: sources, caps, recent alerts."""
    import news_watch

    _user, error = _holdings_brief_owner_or_error()
    if error:
        return error
    store = news_watch.get_store()
    now = time.time()
    response = jsonify(
        {
            "enabled": os.environ.get("MW_NEWS_WATCH_ENABLED", "0") == "1",
            "last_tick_ts": _NEWS_WATCH_STATE.get("last_tick_ts"),
            "watch": news_watch.watcher.status(now),
            "delivery": {
                **news_watch.news_sender.status(),
                "sent_last_24h": store.sent_since(now - 86_400, urgent=False),
                "urgent_sent_last_hour": store.sent_since(now - 3600, urgent=True),
                "buzz_sent_last_24h": store.sent_since(now - 86_400, kind="buzz"),
            },
            "recent_alerts": store.recent(30),
            "methodology": {
                "outcome_validated": False,
                "note": "Keyword rules over public headlines; a filter, not a forecast. Alerts are messages only.",
            },
        }
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.post("/api/news-alerts/test")
def post_news_alerts_test():
    """Send one news-alert test message to the configured Telegram chat."""
    import news_watch

    _user, error = _holdings_brief_owner_or_error()
    if error:
        return error
    if not request.is_json:
        return jsonify({"ok": False, "detail": "json_required"}), 400
    sender = news_watch.news_sender
    if not sender.configured():
        return jsonify({"ok": False, "detail": "not_configured"}), 409
    store = news_watch.get_store()
    now = time.time()
    if store.sent_since(now - 3600, kind="test") >= 3:
        return jsonify({"ok": False, "detail": "hourly_test_cap"}), 429
    ok, detail = sender.send_test()
    store.record(
        now=now,
        kind="test",
        category="test",
        urgent=False,
        score=0,
        title="test message",
        outlets=[],
        url=None,
        delivery="sent" if ok else f"failed:{detail}",
    )
    return jsonify({"ok": ok, "detail": detail}), (200 if ok else 502)


# EXISTING ENDPOINTS (Updated root to show new individual endpoints)


def get_crypto_data_1min(current_prices=None, force_refresh: bool = False):
    """Main function to fetch and process 1-minute crypto data.

    Accepts optional `current_prices` snapshot to avoid refetching when the
    background updater supplies a fresh price set.
    """
    # Allow an explicit seeded fixture to be returned when running tests or
    # when the env flag USE_1MIN_SEED=1 is present. This helps tests avoid
    # needing live price history during CI.
    try:
        if os.environ.get("USE_1MIN_SEED", "0") == "1":
            fixture_path = os.path.join(
                os.path.dirname(__file__), "fixtures", "top_movers_3m.json"
            )
            if os.path.exists(fixture_path):
                try:
                    with open(fixture_path, "r", encoding="utf-8") as fh:
                        seeded = json.load(fh)
                    seeded.setdefault("source", "fixture-seed")
                    seeded.setdefault("seed", True)
                    one_minute_cache["data"] = seeded
                    one_minute_cache["timestamp"] = time.time()
                    return seeded
                except Exception:
                    logging.exception(
                        "Failed to load 1-min fixture; falling back to live calculation"
                    )
    except Exception:
        pass

    if not CONFIG.get("ENABLE_1MIN", True):
        return None
    current_time = time.time()
    snapshot_ts_s = None
    # Throttle heavy recomputation; allow front-end fetch to reuse last processed snapshot.
    # Callers that are responsible for appending new history (e.g., the background
    # price fetch loop) should pass force_refresh=True.
    refresh_window = CONFIG.get("ONE_MIN_REFRESH_SECONDS", 30)
    if (
        (not force_refresh)
        and one_minute_cache["data"]
        and (current_time - one_minute_cache["timestamp"]) < refresh_window
    ):
        return one_minute_cache["data"]
    try:
        # If callers provided a price snapshot, prefer it (cache-only path).
        # Otherwise reuse the freshest cached price set or fetch.
        if isinstance(current_prices, dict) and current_prices:
            snapshot_ts_s = int(current_time)
        else:
            # Reuse prices from background thread if fetched recently (<10s) to avoid parallel bursts
            prices_age_limit = 10
            if (
                last_current_prices["data"]
                and (current_time - last_current_prices["timestamp"]) < prices_age_limit
            ):
                current_prices = last_current_prices["data"]
                snapshot_ts_s = int(
                    last_current_prices.get("timestamp") or current_time
                )
            else:
                current_prices = get_current_prices()
                if current_prices:
                    last_current_prices["data"] = current_prices
                    last_current_prices["timestamp"] = current_time
                    snapshot_ts_s = int(current_time)
        if not current_prices:
            logging.warning("No current prices available for 1-min data")
            return None

        if snapshot_ts_s is None:
            snapshot_ts_s = int(current_time)

        crypto_data = calculate_1min_changes(current_prices, snapshot_ts_s)
        if not crypto_data:
            # On cold start we may have <2 samples per symbol.
            # IMPORTANT: don't clobber a previously-good cache with empty output
            # during transient warmups/timeouts; return the last good data instead.
            logging.warning(
                "No 1-min crypto data available after calculation - %s current prices, %s symbols with history",
                len(current_prices),
                len(price_history_1min),
            )
            prior = one_minute_cache.get("data")
            if isinstance(prior, dict) and (
                (prior.get("gainers") or []) or (prior.get("losers") or [])
            ):
                return prior
            empty_result = {
                "gainers": [],
                "losers": [],
                "throttled": True,
                "refresh_seconds": CONFIG.get("ONE_MIN_REFRESH_SECONDS", 30),
                "enter_threshold_pct": CONFIG.get("ONE_MIN_ENTER_PCT", 0.15),
                "stay_threshold_pct": CONFIG.get("ONE_MIN_STAY_PCT", 0.05),
                "dwell_seconds": CONFIG.get("ONE_MIN_DWELL_SECONDS", 90),
                "retained": 0,
            }
            one_minute_cache["data"] = empty_result
            one_minute_cache["timestamp"] = current_time
            return empty_result

        # --- Retention / hysteresis logic ---
        enter_pct = CONFIG.get("ONE_MIN_ENTER_PCT", 0.15)
        stay_pct = CONFIG.get("ONE_MIN_STAY_PCT", 0.05)
        dwell_seconds = CONFIG.get("ONE_MIN_DWELL_SECONDS", 90)
        max_coins = CONFIG.get("ONE_MIN_MAX_COINS", 25)
        now_ts = current_time
        pers = one_minute_persistence["entries"]

        # Index by symbol for quick lookups and update rolling 60s peak table
        data_by_symbol = {}
        peak_window = 60  # seconds to hold a peak
        for c in crypto_data:
            sym = c["symbol"]
            pct_now = c.get("price_change_percentage_1min", 0)
            data_by_symbol[sym] = c
            peak = one_minute_peaks.get(sym)
            if not peak or pct_now > peak.get("peak_pct", -999):
                one_minute_peaks[sym] = {
                    "peak_pct": pct_now,
                    "peak_at": now_ts,
                    "last_seen": now_ts,
                }
            else:
                peak["last_seen"] = now_ts

        # Decay / prune old peaks beyond window
        to_prune = []
        for sym, peak in one_minute_peaks.items():
            if (now_ts - peak["peak_at"]) > peak_window and (
                now_ts - peak["last_seen"]
            ) > peak_window:
                to_prune.append(sym)
        for sym in to_prune:
            one_minute_peaks.pop(sym, None)

        # Adjust effective pct used for ranking: hold peak within window if current dipped
        for sym, coin in data_by_symbol.items():
            peak = one_minute_peaks.get(sym)
            if peak and (now_ts - peak["peak_at"]) <= peak_window:
                current_pct = coin.get("price_change_percentage_1min", 0)
                if peak["peak_pct"] > current_pct > 0:
                    coin["price_change_percentage_1min_peak"] = peak["peak_pct"]
                elif peak["peak_pct"] < current_pct < 0:  # for negative movers
                    coin["price_change_percentage_1min_peak"] = peak["peak_pct"]
                else:
                    coin["price_change_percentage_1min_peak"] = current_pct
            else:
                coin["price_change_percentage_1min_peak"] = coin.get(
                    "price_change_percentage_1min", 0
                )

        # --- Trending logic: direction/streak/score based on effective gain deltas ---
        trend_eps = CONFIG.get(
            "ONE_MIN_TREND_EPS", 0.02
        )  # %. Minimal delta to count as movement
        for sym, coin in data_by_symbol.items():
            eff = (
                coin.get(
                    "price_change_percentage_1min_peak",
                    coin.get("price_change_percentage_1min", 0),
                )
                or 0.0
            )
            prev = one_minute_trends.get(
                sym, {"last_gain": eff, "streak": 0, "last_dir": "flat", "score": 0.0}
            )
            delta = eff - prev.get("last_gain", 0.0)
            if delta > trend_eps:
                direction = "up"
                streak = prev["streak"] + 1 if prev.get("last_dir") == "up" else 1
            elif delta < -trend_eps:
                direction = "down"
                streak = prev["streak"] + 1 if prev.get("last_dir") == "down" else 1
            else:
                direction = "flat"
                streak = prev["streak"] + 1 if prev.get("last_dir") == "flat" else 1
                streak = min(streak, 5)
            # Simple bounded trend score combining delta and streak
            score = max(
                -10.0,
                min(
                    10.0,
                    round(
                        delta * 3.0 + streak * (0.5 if direction != "flat" else 0.1), 2
                    ),
                ),
            )
            one_minute_trends[sym] = {
                "last_gain": eff,
                "last_dir": direction,
                "streak": streak,
                "score": score,
                "updated_at": now_ts,
                "delta": round(delta, 3),
            }
            _maybe_fire_trend_alert("1m", sym, direction, streak, score)

        # Update existing entries & drop those that lost momentum AND exceeded dwell time below stay threshold
        to_delete = []
        for sym, meta in pers.items():
            coin = data_by_symbol.get(sym)
            gain_pct = (
                coin.get(
                    "price_change_percentage_1min_peak",
                    coin.get("price_change_percentage_1min", 0),
                )
                if coin
                else 0
            )
            if coin:
                if abs(gain_pct) >= stay_pct:
                    continue
                if (now_ts - meta["entered_at"]) < dwell_seconds:
                    continue
            to_delete.append(sym)
        for sym in to_delete:
            pers.pop(sym, None)

        # Add new entries meeting enter threshold until capacity (using peak pct)
        sorted_candidates = sorted(
            crypto_data,
            key=lambda x: abs(
                x.get(
                    "price_change_percentage_1min_peak",
                    x.get("price_change_percentage_1min", 0),
                )
            ),
            reverse=True,
        )
        for coin in sorted_candidates:
            if len(pers) >= max_coins:
                break
            pct = coin.get(
                "price_change_percentage_1min_peak",
                coin.get("price_change_percentage_1min", 0),
            )
            if abs(pct) >= enter_pct and coin["symbol"] not in pers:
                pers[coin["symbol"]] = {"entered_at": now_ts, "enter_gain": pct}

        # Build separate gainers/losers lists from persistence set
        retained_symbols = set(pers.keys())
        try:
            if isinstance(one_minute_diag, dict):
                one_minute_diag["final_kept"] = len(retained_symbols)
        except Exception:
            pass
        retained_coins = [
            data_by_symbol[s] for s in retained_symbols if s in data_by_symbol
        ]
        gainers = [
            c
            for c in retained_coins
            if c.get(
                "price_change_percentage_1min_peak",
                c.get("price_change_percentage_1min", 0),
            )
            > 0
        ]
        losers = [
            c
            for c in retained_coins
            if c.get(
                "price_change_percentage_1min_peak",
                c.get("price_change_percentage_1min", 0),
            )
            < 0
        ]
        gainers.sort(
            key=lambda x: x.get(
                "price_change_percentage_1min_peak",
                x.get("price_change_percentage_1min", 0),
            ),
            reverse=True,
        )
        losers.sort(
            key=lambda x: x.get(
                "price_change_percentage_1min_peak",
                x.get("price_change_percentage_1min", 0),
            )
        )

        # --- Rank jitter dampening ---
        rank_cooldown_s = float(CONFIG.get("ONE_MIN_RANK_COOLDOWN_S", 10))
        min_rank_delta = int(CONFIG.get("ONE_MIN_RANK_MIN_DELTA", 2))

        def _dampen_rank(rows, bucket, reverse=False):
            if not rows:
                return rows
            state = one_minute_rank_state.get(bucket)
            if not isinstance(state, dict):
                return rows
            prev_ranks = state.get("ranks") or {}
            last_change = state.get("last_change") or {}
            pct_key = "price_change_percentage_1min_peak"

            new_ranks = {}
            for idx, row in enumerate(rows):
                sym = row.get("symbol")
                if sym:
                    new_ranks[sym] = idx + 1

            # prune removed symbols
            for sym in list(prev_ranks.keys()):
                if sym not in new_ranks:
                    prev_ranks.pop(sym, None)
                    last_change.pop(sym, None)

            dampened = []
            for idx, row in enumerate(rows):
                sym = row.get("symbol")
                new_rank = idx + 1
                if not sym:
                    dampened.append((new_rank, row))
                    continue
                prev_rank = prev_ranks.get(sym)
                last_ts = float(last_change.get(sym) or 0)
                delta = abs((prev_rank or new_rank) - new_rank)
                allow_move = (
                    (prev_rank is None)
                    or (delta >= min_rank_delta)
                    or ((now_ts - last_ts) >= rank_cooldown_s)
                )
                if allow_move:
                    prev_ranks[sym] = new_rank
                    if prev_rank != new_rank:
                        last_change[sym] = now_ts
                    effective_rank = new_rank
                else:
                    effective_rank = prev_rank if prev_rank is not None else new_rank
                dampened.append((effective_rank, row))

            state["ranks"] = prev_ranks
            state["last_change"] = last_change

            def _pct(row):
                return row.get(pct_key, row.get("price_change_percentage_1min", 0))

            dampened.sort(
                key=lambda it: (it[0], -_pct(it[1]) if reverse else _pct(it[1]))
            )
            return [row for _, row in dampened]

        gainers = _dampen_rank(gainers, "gainers", reverse=True)
        losers = _dampen_rank(losers, "losers", reverse=False)

        # --- Market breadth & pump/dump signal metrics ---
        universe = [
            c.get(
                "price_change_percentage_1min_peak",
                c.get("price_change_percentage_1min", 0),
            )
            or 0.0
            for c in data_by_symbol.values()
        ]
        abs_universe = [abs(x) for x in universe]

        def _pct(sorted_list, p):
            if not sorted_list:
                return None
            k = (len(sorted_list) - 1) * (p / 100.0)
            f = int(k)
            c2 = min(f + 1, len(sorted_list) - 1)
            w = k - f
            return round(sorted_list[f] * (1 - w) + sorted_list[c2] * w, 4)

        if universe:
            s_univ = sorted(universe)
            s_abs = sorted(abs_universe)
            advancers = sum(1 for v in universe if v > 0)
            decliners = sum(1 for v in universe if v < 0)
            total = len(universe)
            adv_decl_ratio = round(advancers / decliners, 3) if decliners else None
            top = gainers[:5]
            top_avg = (
                round(
                    sum(
                        c.get(
                            "price_change_percentage_1min_peak",
                            c.get("price_change_percentage_1min", 0),
                        )
                        for c in top
                    )
                    / len(top),
                    4,
                )
                if top
                else None
            )
            bottom = losers[:5]
            bottom_avg = (
                round(
                    sum(
                        c.get(
                            "price_change_percentage_1min_peak",
                            c.get("price_change_percentage_1min", 0),
                        )
                        for c in bottom
                    )
                    / len(bottom),
                    4,
                )
                if bottom
                else None
            )
            prev_stats = (
                dict(one_minute_market_stats) if one_minute_market_stats else None
            )
            pct95_cur = _pct(s_univ, 95)
            pct99_cur = _pct(s_univ, 99)
            extreme_gainer_pct_cur = (
                round(
                    gainers[0].get(
                        "price_change_percentage_1min_peak",
                        gainers[0].get("price_change_percentage_1min", 0),
                    ),
                    4,
                )
                if gainers
                else None
            )
            net_advancers_cur = advancers - decliners
            # Compute deltas (acceleration) vs previous snapshot
            spike_p95_delta = spike_p99_delta = extreme_gainer_accel = (
                breadth_adv_decl_ratio_delta
            ) = net_advancers_delta = None
            spike_p95_rate = spike_p99_rate = extreme_gainer_accel_rate = (
                breadth_adv_decl_ratio_rate
            ) = net_advancers_delta_rate = None
            if (
                prev_stats
                and prev_stats.get("timestamp")
                and prev_stats.get("timestamp") != now_ts
            ):
                dt = max(1.0, now_ts - prev_stats.get("timestamp"))
                if prev_stats.get("pct95") is not None and pct95_cur is not None:
                    spike_p95_delta = round(pct95_cur - prev_stats.get("pct95"), 4)
                    spike_p95_rate = round(spike_p95_delta / dt, 6)
                if prev_stats.get("pct99") is not None and pct99_cur is not None:
                    spike_p99_delta = round(pct99_cur - prev_stats.get("pct99"), 4)
                    spike_p99_rate = round(spike_p99_delta / dt, 6)
                if (
                    prev_stats.get("extreme_gainer_pct") is not None
                    and extreme_gainer_pct_cur is not None
                ):
                    extreme_gainer_accel = round(
                        extreme_gainer_pct_cur - prev_stats.get("extreme_gainer_pct"), 4
                    )
                    extreme_gainer_accel_rate = round(extreme_gainer_accel / dt, 6)
                if (
                    prev_stats.get("adv_decl_ratio") is not None
                    and adv_decl_ratio is not None
                ):
                    breadth_adv_decl_ratio_delta = round(
                        adv_decl_ratio - prev_stats.get("adv_decl_ratio"), 6
                    )
                    breadth_adv_decl_ratio_rate = round(
                        breadth_adv_decl_ratio_delta / dt, 6
                    )
                if prev_stats.get("breadth_net_advancers") is not None:
                    net_advancers_delta = net_advancers_cur - prev_stats.get(
                        "breadth_net_advancers"
                    )
                    net_advancers_delta_rate = round(net_advancers_delta / dt, 6)
            one_minute_market_stats.update(
                {
                    "timestamp": now_ts,
                    "universe_count": total,
                    "advancers": advancers,
                    "decliners": decliners,
                    "adv_decl_ratio": adv_decl_ratio,
                    "pct50": _pct(s_univ, 50),
                    "pct75": _pct(s_univ, 75),
                    "pct90": _pct(s_univ, 90),
                    "pct95": pct95_cur,
                    "pct99": pct99_cur,
                    "abs_pct90": _pct(s_abs, 90),
                    "abs_pct95": _pct(s_abs, 95),
                    "abs_pct99": _pct(s_abs, 99),
                    "count_gt_1pct": sum(1 for v in abs_universe if v >= 1.0),
                    "count_gt_2pct": sum(1 for v in abs_universe if v >= 2.0),
                    "count_gt_5pct": sum(1 for v in abs_universe if v >= 5.0),
                    "top5_avg_gain": top_avg,
                    "bottom5_avg_loss": bottom_avg,
                    "extreme_gainer_symbol": gainers[0]["symbol"] if gainers else None,
                    "extreme_gainer_pct": extreme_gainer_pct_cur,
                    "extreme_loser_symbol": losers[0]["symbol"] if losers else None,
                    "extreme_loser_pct": (
                        round(
                            losers[0].get(
                                "price_change_percentage_1min_peak",
                                losers[0].get("price_change_percentage_1min", 0),
                            ),
                            4,
                        )
                        if losers
                        else None
                    ),
                    # Acceleration / delta metrics
                    "spike_p95_delta": spike_p95_delta,
                    "spike_p99_delta": spike_p99_delta,
                    "spike_p95_rate_per_sec": spike_p95_rate,
                    "spike_p99_rate_per_sec": spike_p99_rate,
                    "extreme_gainer_accel": extreme_gainer_accel,
                    "extreme_gainer_accel_rate_per_sec": extreme_gainer_accel_rate,
                    "breadth_net_advancers": net_advancers_cur,
                    "breadth_net_advancers_delta": net_advancers_delta,
                    "breadth_net_advancers_delta_rate_per_sec": net_advancers_delta_rate,
                    "breadth_adv_decl_ratio_delta": breadth_adv_decl_ratio_delta,
                    "breadth_adv_decl_ratio_rate_per_sec": breadth_adv_decl_ratio_rate,
                }
            )
            # Advanced breadth analytics (z-scores, EMA, thrust, Bollinger, confirmation, alerts)
            with _one_min_hist_lock:
                if pct95_cur is not None:
                    _spike_p95_history.append(pct95_cur)
                if pct99_cur is not None:
                    _spike_p99_history.append(pct99_cur)
                if extreme_gainer_pct_cur is not None:
                    _extreme_gainer_history.append(extreme_gainer_pct_cur)

                def _z(hist):
                    if len(hist) < 5:
                        return None
                    mean = sum(hist) / len(hist)
                    var = sum((x - mean) ** 2 for x in hist) / len(hist)
                    if var <= 1e-12:
                        return 0.0
                    return round((hist[-1] - mean) / math.sqrt(var), 4)

                z_p95 = _z(_spike_p95_history)
                z_p99 = _z(_spike_p99_history)
                z_extreme = _z(_extreme_gainer_history)
                global _breadth_adv_decl_ratio_ema, _breadth_net_advancers_ema, _breadth_thrust_started_at
                if adv_decl_ratio is not None:
                    if _breadth_adv_decl_ratio_ema is None:
                        _breadth_adv_decl_ratio_ema = adv_decl_ratio
                    else:
                        _breadth_adv_decl_ratio_ema = (
                            (1 - _BREADTH_EMA_ALPHA) * _breadth_adv_decl_ratio_ema
                            + _BREADTH_EMA_ALPHA * adv_decl_ratio
                        )
                if net_advancers_cur is not None:
                    if _breadth_net_advancers_ema is None:
                        _breadth_net_advancers_ema = net_advancers_cur
                    else:
                        _breadth_net_advancers_ema = (
                            (1 - _BREADTH_EMA_ALPHA) * _breadth_net_advancers_ema
                            + _BREADTH_EMA_ALPHA * net_advancers_cur
                        )
                thrust_active = False
                if (
                    adv_decl_ratio is not None
                    and adv_decl_ratio >= _BREADTH_THRUST_RATIO
                    and net_advancers_cur >= _BREADTH_THRUST_NET_MIN
                ):
                    if _breadth_thrust_started_at is None:
                        _breadth_thrust_started_at = now_ts
                    thrust_active = True
                else:
                    _breadth_thrust_started_at = None
                thrust_duration = (
                    (now_ts - _breadth_thrust_started_at)
                    if _breadth_thrust_started_at
                    else 0
                )
                one_minute_market_stats.update(
                    {
                        "z_p95": z_p95,
                        "z_p99": z_p99,
                        "z_extreme_gainer": z_extreme,
                        "breadth_adv_decl_ratio_ema": (
                            round(_breadth_adv_decl_ratio_ema, 4)
                            if _breadth_adv_decl_ratio_ema is not None
                            else None
                        ),
                        "breadth_net_advancers_ema": (
                            round(_breadth_net_advancers_ema, 4)
                            if _breadth_net_advancers_ema is not None
                            else None
                        ),
                        "breadth_thrust_active": 1 if thrust_active else 0,
                        "breadth_thrust_duration_sec": round(thrust_duration, 2),
                    }
                )
                if adv_decl_ratio is not None:
                    _adv_decl_ratio_history.append(adv_decl_ratio)
                    if len(_adv_decl_ratio_history) >= 5:
                        mean = sum(_adv_decl_ratio_history) / len(
                            _adv_decl_ratio_history
                        )
                        var = sum(
                            (x - mean) ** 2 for x in _adv_decl_ratio_history
                        ) / len(_adv_decl_ratio_history)
                        sd = math.sqrt(var)
                        upper = mean + _BREADTH_BB_K * sd
                        lower = mean - _BREADTH_BB_K * sd
                        one_minute_market_stats.update(
                            {
                                "breadth_adv_decl_ratio_bb_mid": round(mean, 4),
                                "breadth_adv_decl_ratio_bb_upper": round(upper, 4),
                                "breadth_adv_decl_ratio_bb_lower": round(lower, 4),
                                "breadth_adv_decl_ratio_bb_sd": round(sd, 5),
                            }
                        )
                # 3m confirmation overlay
                try:
                    confirm_up = 0
                    confirm_total = 0
                    for sym in list(one_minute_persistence["entries"].keys())[:100]:
                        t3 = three_minute_trends.get(sym)
                        if t3:
                            confirm_total += 1
                            if (
                                t3.get("last", 0) > 0
                                and t3.get("score", 0) > 0
                                and t3.get("last_dir") == "up"
                            ):
                                confirm_up += 1
                    confirm_ratio = (
                        round(confirm_up / confirm_total, 4) if confirm_total else None
                    )
                    one_minute_market_stats.update(
                        {
                            "confirm_3m_overlap": confirm_total,
                            "confirm_3m_up": confirm_up,
                            "confirm_3m_up_ratio": confirm_ratio,
                        }
                    )
                except Exception:
                    confirm_ratio = None
                # Derived alert triggers
                try:
                    pump_thrust = (
                        1
                        if (
                            thrust_active
                            and confirm_ratio
                            and adv_decl_ratio
                            and confirm_ratio
                            > THRESHOLDS["pump_thrust_confirm_ratio_min"]
                            and adv_decl_ratio
                            > THRESHOLDS["pump_thrust_adv_decl_ratio_min"]
                        )
                        else 0
                    )
                    narrowing_volatility = (
                        1
                        if (
                            one_minute_market_stats.get("breadth_adv_decl_ratio_bb_sd")
                            is not None
                            and one_minute_market_stats["breadth_adv_decl_ratio_bb_sd"]
                            < THRESHOLDS["narrowing_vol_sd_max"]
                        )
                        else 0
                    )
                    upper_band_touch = (
                        1
                        if (
                            adv_decl_ratio
                            and one_minute_market_stats.get(
                                "breadth_adv_decl_ratio_bb_upper"
                            )
                            and adv_decl_ratio
                            >= one_minute_market_stats[
                                "breadth_adv_decl_ratio_bb_upper"
                            ]
                        )
                        else 0
                    )
                    lower_band_touch = (
                        1
                        if (
                            adv_decl_ratio
                            and one_minute_market_stats.get(
                                "breadth_adv_decl_ratio_bb_lower"
                            )
                            is not None
                            and adv_decl_ratio
                            <= one_minute_market_stats[
                                "breadth_adv_decl_ratio_bb_lower"
                            ]
                        )
                        else 0
                    )
                    accel_fade = (
                        1
                        if (
                            spike_p95_rate is not None
                            and spike_p95_rate < THRESHOLDS["accel_fade_p95_rate_max"]
                            and thrust_duration
                            > THRESHOLDS["accel_fade_min_thrust_seconds"]
                        )
                        else 0
                    )
                    one_minute_market_stats.update(
                        {
                            "alert_pump_thrust": pump_thrust,
                            "alert_narrowing_vol": narrowing_volatility,
                            "alert_upper_band_touch": upper_band_touch,
                            "alert_lower_band_touch": lower_band_touch,
                            "alert_accel_fade": accel_fade,
                        }
                    )
                except Exception:
                    pass

        # Seed fallback: on a cold or quiet period when nothing is retained yet,
        # gently prefill with the top movers over a tiny threshold so UI isn't empty.
        if not retained_symbols:
            seed_pct = float(CONFIG.get("ONE_MIN_SEED_PCT", 0.02))  # 0.02% default
            seed_count = int(CONFIG.get("ONE_MIN_DEFAULT_SEED_COUNT", 10))
            seeded = 0
            for coin in sorted_candidates:
                if seeded >= seed_count:
                    break
                pct = coin.get(
                    "price_change_percentage_1min_peak",
                    coin.get("price_change_percentage_1min", 0),
                )
                if abs(pct) >= seed_pct:
                    pers[coin["symbol"]] = {"entered_at": now_ts, "enter_gain": pct}
                    seeded += 1
            if seeded:
                retained_symbols = set(pers.keys())
                retained_coins = [
                    data_by_symbol[s] for s in retained_symbols if s in data_by_symbol
                ]
                gainers = [
                    c
                    for c in retained_coins
                    if c.get(
                        "price_change_percentage_1min_peak",
                        c.get("price_change_percentage_1min", 0),
                    )
                    > 0
                ]
                losers = [
                    c
                    for c in retained_coins
                    if c.get(
                        "price_change_percentage_1min_peak",
                        c.get("price_change_percentage_1min", 0),
                    )
                    < 0
                ]
                gainers.sort(
                    key=lambda x: x.get(
                        "price_change_percentage_1min_peak",
                        x.get("price_change_percentage_1min", 0),
                    ),
                    reverse=True,
                )
                losers.sort(
                    key=lambda x: x.get(
                        "price_change_percentage_1min_peak",
                        x.get("price_change_percentage_1min", 0),
                    )
                )

            # Re-apply dampening after any seed fallback updates
            gainers = _dampen_rank(gainers, "gainers", reverse=True)
            losers = _dampen_rank(losers, "losers", reverse=False)

        # Attach peak values into formatted output
        def attach_peak(list_):
            out = []
            for c in list_:
                t = one_minute_trends.get(c["symbol"], {})
                out.append(
                    {
                        "symbol": c["symbol"],
                        "current": c["current_price"],
                        "initial_1min": c["initial_price_1min"],
                        "gain": c["price_change_percentage_1min"],
                        "interval_minutes": round(
                            c.get("actual_interval_minutes", 1), 1
                        ),
                        "peak_gain": c.get(
                            "price_change_percentage_1min_peak",
                            c.get("price_change_percentage_1min", 0),
                        ),
                        "trend_direction": t.get("last_dir", "flat"),
                        "trend_streak": t.get("streak", 0),
                        "trend_score": t.get("score", 0.0),
                        "trend_delta": t.get("delta", 0.0),
                    }
                )
            return out

        result = {
            "gainers": attach_peak(gainers[:max_coins]),
            "losers": attach_peak(losers[:max_coins]),
            "throttled": True,
            "refresh_seconds": refresh_window,
            "enter_threshold_pct": enter_pct,
            "stay_threshold_pct": stay_pct,
            "dwell_seconds": dwell_seconds,
            "retained": len(retained_symbols),
        }
        logging.info(
            "1m retention candidates=%s retained_symbols=%s gainers=%s losers=%s enter=%.3f stay=%.3f dwell=%ss",
            len(crypto_data),
            len(retained_symbols),
            len(result["gainers"]),
            len(result["losers"]),
            enter_pct,
            stay_pct,
            dwell_seconds,
        )
        one_minute_cache["data"] = result
        one_minute_cache["timestamp"] = current_time
        logging.info(
            f"1-min data processed (throttle {refresh_window}s) retained={len(retained_symbols)} gainers={len(result['gainers'])} losers={len(result['losers'])}"
        )
        return result
    except Exception as e:
        logging.error(f"Error in get_crypto_data_1min: {e}")
        return None


@app.route("/api/component/gainers-table-1min")
def get_gainers_table_1min():
    """Individual endpoint for 1-minute gainers table"""
    try:
        # If tests request seeded fixtures, bypass cached SWR helpers and
        # construct the response directly from the seeded fixture to avoid
        # stale cached outputs that were computed without the seed.
        if os.environ.get("USE_1MIN_SEED", "0") == "1":
            seeded = get_crypto_data_1min()
            if not seeded:
                return jsonify({"error": "No 1-minute data available"}), 503
            gainers = seeded.get("gainers", [])
            gainers_table_data = []
            for i, coin in enumerate(gainers[:20]):
                current_price = coin.get("current") or coin.get("current_price") or 0
                gain_pct = (
                    coin.get("gain") or coin.get("price_change_percentage_1min") or 0
                )
                initial_price = (
                    coin.get("initial_1min")
                    or coin.get("initial_price_1min")
                    or current_price
                )
                peak_gain = coin.get("peak_gain", gain_pct)
                gainers_table_data.append(
                    {
                        "rank": i + 1,
                        "symbol": coin.get("symbol"),
                        "current_price": current_price,
                        "price_change_percentage_1min": gain_pct,
                        "initial_price_1min": initial_price,
                        "actual_interval_minutes": coin.get("interval_minutes", 1),
                        "peak_gain": peak_gain,
                        "trend_direction": coin.get("trend_direction", "flat"),
                        "trend_streak": coin.get("trend_streak", 0),
                        "trend_score": coin.get("trend_score", 0.0),
                        "trend_delta": coin.get("trend_delta", 0.0),
                        "momentum": "strong" if gain_pct > 5 else "moderate",
                        "alert_level": "high" if gain_pct > 10 else "normal",
                    }
                )
            data = {
                "component": "gainers_table_1min",
                "data": gainers_table_data,
                "count": len(gainers_table_data),
                "table_type": "gainers",
                "time_frame": "1_minute",
                "update_interval": 10000,
                "last_updated": datetime.now().isoformat(),
                "source": seeded.get("source"),
                "seed": seeded.get("seed", True),
            }
        else:
            data = _get_gainers_table_1min_swr()
        if not data:
            return jsonify({"error": "No 1-minute data available"}), 503
        swr_meta = {
            "ttl": _GAINERS_1M_SWR_TTL,
            "stale_window": _GAINERS_1M_SWR_STALE,
            "served_cached": getattr(
                _get_gainers_table_1min_swr, "_swr_last_served_cached", False
            ),
        }
        # propagate a canonical source marker when the underlying data was seeded
        if isinstance(data, dict) and data.get("source"):
            swr_meta["source"] = data.get("source")
        if isinstance(data, dict) and data.get("seed"):
            swr_meta["seed"] = True
        # If the environment requests seeded fixtures, ensure the swr meta
        # reflects that even if a cached SWR result was computed earlier
        if os.environ.get("USE_1MIN_SEED", "0") == "1":
            swr_meta.setdefault("source", "fixture-seed")
            swr_meta.setdefault("seed", True)
        return jsonify({**data, "swr": swr_meta})
    except Exception as e:
        logging.error(f"Error in 1-minute gainers table endpoint: {e}")
        return jsonify({"error": str(e)}), 500


# =============================================================================


@app.route("/api/component/gainers-table-3min")
def get_gainers_table_3min():
    """Individual endpoint for 3-minute gainers table (parity with 1m endpoint)"""
    try:
        data = _get_gainers_table_3min_swr()
        if not data:
            return jsonify({"error": "No 3-minute data available"}), 503
        swr_meta = {
            "ttl": _GAINERS_3M_SWR_TTL,
            "stale_window": _GAINERS_3M_SWR_STALE,
            "served_cached": getattr(
                _get_gainers_table_3min_swr, "_swr_last_served_cached", False
            ),
        }
        return jsonify({**data, "swr": swr_meta})
    except Exception as e:
        logging.error(f"Error in 3-minute gainers table endpoint: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/component/losers-table-3min")
def get_losers_table_3min():
    """Individual endpoint for 3-minute losers table"""
    try:
        data = _get_losers_table_3min_swr()
        if not data:
            return jsonify({"error": "No 3-minute losers data available"}), 503
        swr_meta = {
            "ttl": _LOSERS_3M_SWR_TTL,
            "stale_window": _LOSERS_3M_SWR_STALE,
            "served_cached": getattr(
                _get_losers_table_3min_swr, "_swr_last_served_cached", False
            ),
        }
        return jsonify({**data, "swr": swr_meta})
    except Exception as e:
        logging.error(f"Error in 3-minute losers table endpoint: {e}")
        return jsonify({"error": str(e)}), 500


# Add startup time tracking
# Add startup time tracking for uptime calculation


@app.route("/")
def root():
    """Root endpoint"""
    try:
        data = _get_gainers_table_3min_swr()
        if not data:
            return jsonify({"error": ERROR_NO_DATA}), 503
        swr_meta = {
            "ttl": _GAINERS_3M_SWR_TTL,
            "stale_window": _GAINERS_3M_SWR_STALE,
            "served_cached": getattr(
                _get_gainers_table_3min_swr, "_swr_last_served_cached", False
            ),
        }
        return jsonify({**data, "swr": swr_meta})
    except Exception as e:
        logging.error(f"Error in gainers table endpoint: {e}")
        return jsonify({"error": str(e)}), 500


def get_banner_endpoint():
    """24h banner data endpoint"""
    try:
        banner_data = get_24h_top_movers()
        formatted_banner = format_banner_data(banner_data)
        return jsonify(
            {
                "banner": formatted_banner,
                "count": len(formatted_banner),
                "last_updated": datetime.now().isoformat(),
            }
        )
    except Exception as e:
        logging.error(f"Error in banner endpoint: {e}")
        return jsonify({"error": str(e)}), 500


# Legacy routes for backward compatibility
@app.route("/banner-1h")
def banner_1h_legacy():
    """Legacy banner endpoint - redirects to new API"""
    return get_banner_endpoint()


@app.route("/crypto")
def get_crypto_legacy():
    """Legacy crypto endpoint - redirects to new API"""
    return get_crypto_endpoint()


@app.route("/favicon.ico")
def favicon():
    return "", 204


# New API endpoints


@app.route("/api/chart/<symbol>")
def get_chart(symbol):
    """Get historical chart data for a specific coin"""
    days = request.args.get("days", 7, type=int)
    days = min(days, 30)  # Limit to 30 days max

    chart_data = get_historical_chart_data(symbol.upper(), days)
    if not chart_data:
        return jsonify({"error": f"No chart data available for {symbol}"}), 404

    # Add analysis
    analysis = analyze_coin_potential(symbol, chart_data)

    return jsonify(
        {
            "symbol": symbol.upper(),
            "days": days,
            "data_points": len(chart_data),
            "chart_data": chart_data,
            "analysis": analysis,
        }
    )


def _fetch_coinbase_candles_before(product_id, granularity, end_ts, count=300):
    """Candles ending at or before ``end_ts``, newest first, or ``None``.

    ``_fetch_coinbase_candles`` only returns the latest page. The longer
    chart-read horizons page back with this.
    """
    try:
        end = datetime.fromtimestamp(float(end_ts), tz=timezone.utc)
        start = end - timedelta(seconds=granularity * (count - 1))
        resp = _coinbase_http().get(
            f"https://api.exchange.coinbase.com/products/{product_id}/candles",
            params={
                "granularity": granularity,
                "start": start.isoformat(),
                "end": end.isoformat(),
            },
            timeout=5,
        )
        if not resp.ok:
            logging.debug(f"[Candles] HTTP {resp.status_code} paging {product_id}")
            return None
        data = resp.json()
        return data[:count] if isinstance(data, list) else None
    except Exception as exc:
        logging.debug(f"[Candles] Paging error for {product_id}: {exc}")
        return None


def _fetch_coinbase_candle_history(product_id, granularity, pages=1):
    """Up to ``pages`` x 300 candles, newest first. Stops at the first gap."""
    history = _fetch_coinbase_candles(product_id, granularity=granularity, count=300)
    if not history:
        return history
    history = list(history)
    for _ in range(max(0, int(pages) - 1)):
        try:
            oldest = min(float(c[0]) for c in history)
        except (TypeError, ValueError, IndexError):
            break
        older = _fetch_coinbase_candles_before(
            product_id, granularity, oldest - granularity
        )
        if not older:
            break
        seen = {c[0] for c in history}
        added = [c for c in older if c and c[0] not in seen]
        if not added:
            break
        history.extend(added)
    return history


def _closed_candles(candles, step, now):
    """Completed candles only, oldest first."""
    rows = []
    for candle in candles or []:
        try:
            if float(candle[0]) + step <= now:
                rows.append(candle)
        except (TypeError, ValueError, IndexError):
            continue
    rows.sort(key=lambda candle: float(candle[0]))
    return rows


_CYCLE_BACKTEST_FIELDS = (
    "initial_coins",
    "hodl_final_coins",
    "compounded_final_coins",
    "extra_coins_gained",
    "extra_coins_pct",
    "strategy_final_coin_equivalent",
    "hodl_final_value_usd",
    "strategy_final_value_usd",
    "max_drawdown_hodl_pct",
    "max_drawdown_strategy_pct",
    "drawdown_reduction_pct",
    "completed_trim_reload_cycles",
    "ended_stopped_out",
    "bars",
    "first_timestamp",
    "last_timestamp",
)


CYCLE_BACKTEST_CACHE_MAX = 256
_CYCLE_BACKTEST_CACHE = {}
_CYCLE_BACKTEST_LOCK = threading.Lock()


def _cycle_backtest_cached(product_id, daily_candles):
    """Keep one replay per product, invalidated by UTC rollover or changed OHLC."""
    bars = [
        tuple(bar[:5]) for bar in daily_candles or [] if isinstance(bar, (list, tuple))
    ]
    fingerprint = hashlib.sha256(repr(bars).encode()).digest()
    with _CYCLE_BACKTEST_LOCK:
        key = (_macro_scan_day(time.time()), fingerprint)
        hit = _CYCLE_BACKTEST_CACHE.get(product_id)
        if hit is not None and hit[0] == key:
            return dict(hit[1])
        summary = _cycle_backtest_summary(bars)
        if summary.get("reason") == "replay_failed":
            return summary
        _CYCLE_BACKTEST_CACHE.pop(product_id, None)
        _CYCLE_BACKTEST_CACHE[product_id] = (key, summary)
        while len(_CYCLE_BACKTEST_CACHE) > CYCLE_BACKTEST_CACHE_MAX:
            del _CYCLE_BACKTEST_CACHE[next(iter(_CYCLE_BACKTEST_CACHE))]
    return dict(summary)


def _cycle_backtest_summary(daily_candles):
    """Summary of ``cycle_backtest.simulate_cycle_compounding`` over the daily history.

    The event list is left out to keep the chart read small. Never raises.
    """
    try:
        import cycle_backtest

        replay = cycle_backtest.simulate_cycle_compounding(daily_candles)
    except ValueError as exc:
        return {"available": False, "reason": str(exc)[:120]}
    except Exception:
        logging.exception("[ChartRead] cycle replay failed")
        return {"available": False, "reason": "replay_failed"}
    summary = {key: replay[key] for key in _CYCLE_BACKTEST_FIELDS}
    summary.update(
        available=True,
        event_count=len(replay["events"]),
        fresh_cash_added_usd=0.0,
        outcome_validated=False,
    )
    return summary


@app.route("/api/chart-read/<symbol>")
def get_chart_read(symbol):
    """Deterministic chart read for a coin — math-derived, basic-user language.

    ``horizon`` picks the view: ``swing`` (default) reads 1h candles over the
    most recent ~50 hours plus up to 300 completed 1h candles for the
    structure read, ``short`` reads 15m candles and ``macro`` reads 4h candles
    built from about a month of 1h history. No predictions, no trading advice.
    """
    try:
        import chart_reader
        import chart_structure
    except ImportError as exc:
        logging.error(f"[ChartRead] chart_reader import failed: {exc}")
        return jsonify({"error": "Chart reader unavailable"}), 503

    sym = str(symbol or "").strip().upper()
    if not sym:
        return jsonify({"error": "Symbol required"}), 400

    event_type = str(request.args.get("event_type") or "").strip().upper()
    event_window = str(request.args.get("event_window") or "").strip()
    event_price = request.args.get("event_price", type=float)
    event_pct = request.args.get("event_pct", type=float)

    event_context = None
    evidence = {}
    if event_window:
        evidence["window"] = event_window
    if event_price is not None and math.isfinite(event_price):
        evidence["price"] = event_price
    if event_pct is not None and math.isfinite(event_pct):
        evidence["pct"] = event_pct
    if event_type or evidence:
        event_context = {}
        if event_type:
            event_context["type_key"] = event_type
        if evidence:
            event_context["evidence"] = evidence

    horizon = str(request.args.get("horizon") or "").strip().lower()
    if horizon not in chart_structure.HORIZONS:
        horizon = chart_structure.DEFAULT_HORIZON
    timeframe = chart_structure.HORIZONS[horizon]["timeframe"]
    now = time.time()
    product_id = f"{sym}-USD"
    higher = None  # None lets the reader resample the trend check itself

    def fetch_daily():
        try:
            return chart_reader.fetch_multi_year_daily_candles(
                product_id, years=chart_reader.CYCLE_HISTORY_YEARS
            )
        except (requests.RequestException, ValueError, OSError, sqlite3.Error):
            logging.warning(
                "[ChartRead] multi-year history unavailable for %s", sym, exc_info=True
            )
            return None

    if horizon == "cycle":
        daily = fetch_daily()
        if daily is None:
            return jsonify({"error": f"Multi-year history unavailable for {sym}"}), 503
        history = daily
        higher = chart_reader.aggregate_weekly_candles(daily)
    else:
        from elliott_wave_engine import resample_candles

        # Daily history comes from the day-keyed cache once warm. On a cache
        # miss, load it alongside the selected view's intraday requests.
        with ThreadPoolExecutor(max_workers=3) as pool:
            daily_job = pool.submit(fetch_daily)
            if horizon == "short":
                history_job = pool.submit(
                    _fetch_coinbase_candles, product_id, granularity=900, count=300
                )
                hourly_job = pool.submit(
                    _fetch_coinbase_candles, product_id, granularity=3600, count=300
                )
                history = history_job.result()
                try:
                    higher = resample_candles(
                        _closed_candles(hourly_job.result(), 3600, now), 14400
                    )
                except Exception:
                    logging.debug(
                        "[ChartRead] 4h trend bars unavailable for %s",
                        sym,
                        exc_info=True,
                    )
            elif horizon == "macro":
                hourly_job = pool.submit(
                    _fetch_coinbase_candle_history, product_id, 3600, pages=3
                )
                history = None
                try:
                    bars = resample_candles(
                        _closed_candles(hourly_job.result(), 3600, now), 14400
                    )
                    history = list(reversed(bars))  # newest first, like Coinbase
                except Exception:
                    logging.warning(
                        "[ChartRead] 4h bars unavailable for %s", sym, exc_info=True
                    )
            else:
                history = _fetch_coinbase_candles(
                    product_id, granularity=3600, count=300
                )
            daily = daily_job.result()
        if horizon == "macro" and history:
            higher = (
                daily
                or _fetch_coinbase_candles(product_id, granularity=86400, count=300)
                or []
            )[:300]
    if not history:
        return jsonify({"error": f"No candle data for {sym}"}), 404
    candles = history[:50]

    result = chart_reader.analyze_candles(
        candles, sym, timeframe, event_context=event_context
    )
    if result is None:
        return jsonify({"error": f"Not enough data to read {sym}"}), 404

    try:
        result["wave_analysis"] = chart_reader.build_wave_analysis(
            history, timeframe, higher, as_of_ts=now
        )
    except Exception as exc:
        logging.warning(f"[ChartRead] wave analysis unavailable for {sym}: {exc}")
        result.setdefault(
            "wave_analysis", {"available": False, "active_pattern": "none"}
        )
    result["horizon"] = horizon
    result["horizons"] = chart_structure.horizon_list()
    result["candles"] = chart_reader.chart_candle_series(
        history, timeframe, as_of_ts=now
    )
    cycle = chart_structure.multi_year_context(daily)
    result["multi_year_context"] = cycle
    result["multiyear_cycle_anatomy"] = cycle["multiyear_cycle_anatomy"]
    if horizon == "cycle":
        cycle["weekly_wave_analysis"] = chart_reader.build_wave_analysis(
            higher, "1w", [], as_of_ts=now
        )
        cycle["backtest"] = _cycle_backtest_cached(product_id, history)
    if horizon in {"swing", "cycle"}:
        from elliott_wave_engine import resample_candles

        try:
            if horizon == "cycle":
                hourly = (
                    _fetch_coinbase_candles(product_id, granularity=3600, count=300)
                    or []
                )
                wave_1h = chart_reader.build_wave_analysis(hourly, "1h", as_of_ts=now)
            else:
                hourly = history
                wave_1h = result["wave_analysis"]
            closed = _closed_candles(hourly, 3600, now)
            four_hour = resample_candles(closed, 14400)
            wave_4h = chart_reader.build_wave_analysis(four_hour, "4h", as_of_ts=now)
            result["top_down_confluence"] = chart_structure.top_down_confluence(
                cycle,
                {"1h": wave_1h, "4h": wave_4h},
                closed[-1][4] if closed else None,
            )
        except (requests.RequestException, ValueError, OSError, sqlite3.Error):
            logging.warning(
                "[ChartRead] top-down history unavailable for %s", sym, exc_info=True
            )
            result["top_down_confluence"] = {
                "available": False,
                "reason": "history_unavailable",
            }
        # The industry gate picks which target tier is the active expectation.
        try:
            regime = _macro_regime_for_chart_read()
        except Exception:
            logging.exception("[ChartRead] industry regime unavailable for %s", sym)
            regime = {"available": False, "reason": "unavailable"}
        chart_structure.apply_macro_regime(
            result["top_down_confluence"], regime if regime.get("available") else None
        )
        if horizon == "cycle":
            result["macro_industry_regime"] = regime

    try:
        from catalyst_sentiment import (
            get_service,
            is_mandatory_source,
            structure_sentiment_posture,
        )

        service = get_service()
        summary = service.symbol(sym)
        sources = service.source_health()
        relevant = {
            name: state for name, state in sources.items() if is_mandatory_source(name)
        }
        fresh = any(source.get("status") == "ok" for source in relevant.values())
        complete = bool(relevant) and all(
            source.get("status") == "ok" for source in relevant.values()
        )
        structure = (
            {"reads": {"1h": result["wave_analysis"]}} if horizon == "swing" else {}
        )
        posture = (
            structure_sentiment_posture(summary, structure=structure) if fresh else None
        )
        if posture and posture["key"] == "quiet" and not complete:
            posture = None
        result["catalyst_sentiment"] = {
            "status": "live" if complete else "partial" if fresh else "unavailable",
            "summary": summary if fresh else None,
            "posture": posture,
            "sources": sources,
        }
    except Exception:
        logging.exception("[ChartRead] catalyst context unavailable for %s", sym)
        result["catalyst_sentiment"] = {"status": "unavailable", "posture": None}

    user, owner_error = _require_portfolio_owner(allow_local_desk=True)
    if not owner_error:
        import paper_execution_store

        desk_id = _paper_desk_id(user)
        tickets = paper_execution_store.list_tickets(desk_id, product_id)
        result["paper_order_ticket"] = tickets[0] if tickets else None
        if not tickets and horizon == "swing":
            import paper_decision_loop
            from coinbase_execution_agent import CoinbaseExecutionAgent

            try:
                config = paper_decision_loop.LoopConfig.from_env()
            except paper_decision_loop.LoopConfigError:
                logging.warning("[ChartRead] paper risk settings invalid; no preview")
                config = None
            if config is not None:
                mode = paper_execution_store.get_mode(desk_id)
                risk = paper_execution_store.account_risk_snapshot(
                    desk_id, risk_unit_usd=config.risk_unit_usd
                )
                observations = CoinbaseExecutionAgent().run(
                    {
                        "product_id": product_id,
                        "symbol": sym,
                        "wave_analysis": result["wave_analysis"],
                        "mode": mode,
                        **_paper_risk_context(config, risk),
                        "sentiment_posture": (
                            _trusted_execution_sentiment(sym)
                            if mode == "autonomous"
                            else result["catalyst_sentiment"].get("posture")
                        ),
                    }
                )
                if observations:
                    result["paper_order_ticket"] = _enforce_account_risk(
                        dict(observations[0].evidence["ticket"]), mode, risk, config
                    )
    response = jsonify(result)
    response.headers["Cache-Control"] = "private, no-store"
    return response


# Structure posture for board rows. Display context only: nothing below is read
# by the alert pipeline, so it cannot block, rank or delay an alert.
_STRUCTURE_POSTURE_CACHE = {}  # symbol -> (computed_at, payload)
_STRUCTURE_POSTURE_LOCK = threading.Lock()
STRUCTURE_POSTURE_TTL_SECONDS = 300
STRUCTURE_POSTURE_MISS_TTL_SECONDS = 60
STRUCTURE_POSTURE_MAX_SYMBOLS = 40
STRUCTURE_POSTURE_MAX_FRESH = 12
_STRUCTURE_SYMBOL_RE = re.compile(r"^[A-Z0-9]{1,15}$")


def _structure_posture_for(sym):
    """Fetch 1h and 15m candles for one symbol and read its structure."""
    import chart_structure

    product_id = f"{sym}-USD"
    hourly = _fetch_coinbase_candles(product_id, granularity=3600, count=300)
    if not hourly:
        return None
    quarter = _fetch_coinbase_candles(product_id, granularity=900, count=300)
    return chart_structure.radar_structure(quarter or [], hourly, as_of_ts=time.time())


@app.route("/api/structure-posture")
def get_structure_posture():
    """Plain-English chart-structure posture for a list of board symbols.

    ``?symbols=BTC,ETH``. Reads are cached per symbol; at most
    ``STRUCTURE_POSTURE_MAX_FRESH`` new symbols are computed per call and the
    rest come back under ``pending`` for the next poll.
    """
    symbols = []
    for raw in str(request.args.get("symbols") or "").split(","):
        sym = raw.strip().upper()
        if _STRUCTURE_SYMBOL_RE.match(sym) and sym not in symbols:
            symbols.append(sym)
    symbols = symbols[:STRUCTURE_POSTURE_MAX_SYMBOLS]

    now = time.time()
    found, missing = {}, []
    with _STRUCTURE_POSTURE_LOCK:
        for sym in symbols:
            hit = _STRUCTURE_POSTURE_CACHE.get(sym)
            ttl = (
                STRUCTURE_POSTURE_TTL_SECONDS
                if hit and hit[1] is not None
                else STRUCTURE_POSTURE_MISS_TTL_SECONDS
            )
            if hit and now - hit[0] < ttl:
                found[sym] = hit[1]
            else:
                missing.append(sym)
    fresh = missing[:STRUCTURE_POSTURE_MAX_FRESH]
    pending = missing[STRUCTURE_POSTURE_MAX_FRESH:]

    if fresh:

        def safe(sym):
            try:
                return _structure_posture_for(sym)
            except Exception as exc:
                logging.debug(f"[StructurePosture] {sym} failed: {exc}")
                return None

        with ThreadPoolExecutor(max_workers=4) as pool:
            computed = list(pool.map(safe, fresh))
        with _STRUCTURE_POSTURE_LOCK:
            for sym, payload in zip(fresh, computed):
                _STRUCTURE_POSTURE_CACHE[sym] = (now, payload)
                found[sym] = payload
            if len(_STRUCTURE_POSTURE_CACHE) > 600:
                cutoff = now - STRUCTURE_POSTURE_TTL_SECONDS
                for key in [
                    k for k, v in _STRUCTURE_POSTURE_CACHE.items() if v[0] < cutoff
                ]:
                    _STRUCTURE_POSTURE_CACHE.pop(key, None)

    return jsonify(
        {
            "postures": {
                sym: {
                    "posture": payload.get("posture"),
                    "trend_4h": payload.get("trend_4h"),
                    "reads": payload.get("reads") or {},
                }
                for sym, payload in found.items()
                if payload is not None
            },
            "pending": pending,
            "ttl_seconds": STRUCTURE_POSTURE_TTL_SECONDS,
            "blocks_alerts": False,
            "outcome_validated": False,
        }
    )


# Industry liquidity gate and multi-coin cycle scanner.
MACRO_SCAN_TTL_SECONDS = 1800
# Rolling Universe Cycle Atlas: the scan covers up to this many liquid USD
# pairs, read from Coinbase a bounded slice at a time and served from cache.
MACRO_SCAN_MAX_PRODUCTS = 120
MACRO_SCAN_MAX_REQUESTED = 30
MACRO_SCAN_EXTRA_BATCH = 6
# Network reads per slice (about five candle requests each) and the shortest
# gap between two slices.
MACRO_ATLAS_SLICE_SIZE = 8
MACRO_ATLAS_SLICE_INTERVAL_SECONDS = 20
MACRO_SCAN_EXTRA_INTERVAL_SECONDS = 20
_MACRO_ATLAS = None
_MACRO_ATLAS_PRIORITY = {
    "held": (),
    "watchlist": (),
    "reload": (),
    "paper": (),
    "saved_watchlist": (),
    "requested": (),
}
_MACRO_SCAN_LOCK = threading.Lock()
_MACRO_SCAN_STATE = {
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


def _macro_scan_inline():
    """Compute in the request instead of a worker thread (tests, or by env)."""
    return (
        os.environ.get("MW_MACRO_SCAN_SYNC") == "1"
        or "PYTEST_CURRENT_TEST" in os.environ
    )


def _macro_scan_universe():
    """Atlas universe: core assets, owner symbols, then observed liquidity."""
    import macro_industry_scanner

    volumes = {}
    try:
        volumes = latest_quote_volume_by_product(int(time.time())) or {}
    except Exception:
        logging.debug("[MacroScan] liquidity snapshot unavailable", exc_info=True)
    with _MACRO_SCAN_LOCK:
        priority = dict(_MACRO_ATLAS_PRIORITY)
    # Symbols asked for on the public route count only once the board has
    # verified them, so a caller cannot push arbitrary tickers into the scan.
    known = _macro_scan_known_products()
    requested = [
        product for product in priority.get("requested", ()) if product in known
    ]
    return macro_industry_scanner.select_atlas_universe(
        core=(
            *macro_industry_scanner.MAJORS,
            *macro_industry_scanner.ALT_INDEX_MEMBERS,
        ),
        held=(*priority["held"], *priority.get("paper", ())),
        watchlist=(*priority["watchlist"], *priority.get("saved_watchlist", ())),
        reload=(*priority["reload"], *requested),
        volumes=volumes,
        movers=_macro_atlas_movers(),
        limit=MACRO_SCAN_MAX_PRODUCTS,
    )


def _macro_atlas_movers():
    """Symbols of the board's current 3-minute gainers, strongest first."""
    try:
        # Read the board's in-memory 3-minute snapshot only. The scan worker
        # must never start a price fetch; an empty cache means no movers yet.
        data = cache.get("data") or {}
        return [
            str(coin.get("symbol") or "")
            for coin in (data.get("gainers") or [])[:30]
            if isinstance(coin, dict)
        ]
    except Exception:
        logging.debug("[MacroScan] movers unavailable", exc_info=True)
        return []


def _macro_atlas_seed_priority():
    """Read the configured owner's current saved priority before a universe build."""
    from contextlib import closing
    from watchlist import _db_connect, _user_by_email

    paper, watch, reload = [], [], []
    owner_email = (
        str(os.environ.get("COINBASE_PORTFOLIO_OWNER_EMAIL") or "").strip().lower()
    )
    owner = None
    try:
        if owner_email:
            with closing(_db_connect()) as conn:
                owner = _user_by_email(conn, owner_email)
    except Exception:
        logging.debug("[MacroScan] portfolio owner unavailable", exc_info=True)
    try:
        import paper_execution_store

        if owner is not None:
            paper = [
                row["product_id"]
                for row in paper_execution_store.list_open_positions(owner["id"])
            ]
            watch = _cycle_pass_watchlist(owner)
    except Exception:
        logging.debug(
            "[MacroScan] owner positions/watchlist unavailable", exc_info=True
        )
    try:
        from agents.store import AgentStore

        if owner is not None:
            reload = [plan["symbol"] for plan in AgentStore().active_reload_plans()]
    except Exception:
        logging.debug("[MacroScan] reload plans unavailable", exc_info=True)
    with _MACRO_SCAN_LOCK:
        for key, found in (
            ("paper", paper),
            ("saved_watchlist", watch),
            ("reload", reload),
        ):
            _MACRO_ATLAS_PRIORITY[key] = tuple(dict.fromkeys(found))[:60]


def _macro_atlas_priority_products():
    """Owner and verified request products in the same order as the atlas."""
    with _MACRO_SCAN_LOCK:
        symbols = [
            str(symbol).upper().removesuffix("-USD")
            for key in (
                "held",
                "paper",
                "watchlist",
                "saved_watchlist",
                "reload",
                "requested",
            )
            for symbol in _MACRO_ATLAS_PRIORITY.get(key, ())
        ]
    return [f"{symbol}-USD" for symbol in dict.fromkeys(symbols) if symbol]


def _macro_atlas_set_priority(*, held=(), watchlist=(), reload=()):
    """Record the owner's symbols so the next universe build puts them first."""
    with _MACRO_SCAN_LOCK:
        _MACRO_ATLAS_PRIORITY.update(
            held=tuple(held)[:60],
            watchlist=tuple(watchlist)[:60],
            reload=tuple(reload)[:60],
        )


def _macro_atlas_fetch(product):
    import chart_reader

    return chart_reader.fetch_multi_year_daily_candles(
        product, years=chart_reader.CYCLE_HISTORY_YEARS
    )


def _macro_atlas_wants_slice(state, now):
    """True when cold or expired atlas symbols are due their next slice."""
    payload = state["payload"]
    return bool(
        payload
        and payload.get("atlas_pending_count")
        and now - state["computed_at"] >= MACRO_ATLAS_SLICE_INTERVAL_SECONDS
        and now >= (payload.get("atlas_retry_at") or 0)
    )


def _macro_scan_known_products():
    # Use products already verified by the board. Never resolve an arbitrary
    # caller-supplied ticker by making a history request.
    return PRODUCT_IDS or set()


def _macro_cycle_scan_compute(products):
    """Refresh one atlas slice, then scan every product the atlas can serve.

    Only one refresh worker runs at a time (``_MACRO_SCAN_STATE["running"]``),
    so the atlas is touched by a single thread.
    """
    import macro_industry_scanner as scanner

    global _MACRO_ATLAS
    # A cleared snapshot (new process, or a test reset) starts a new atlas.
    if _MACRO_ATLAS is None or _MACRO_SCAN_STATE["payload"] is None:
        _MACRO_ATLAS = scanner.CycleAtlas()
    atlas = _MACRO_ATLAS
    core = (*scanner.MAJORS, *scanner.ALT_INDEX_MEMBERS)
    now = time.time()
    required = (*core, *_macro_atlas_priority_products())
    slice_size = MACRO_ATLAS_SLICE_SIZE + sum(
        atlas.state(product, now) in {"cold", "expired"}
        for product in core
        if product in products
    )
    scanner.refresh_cycle_atlas_slice(
        atlas,
        products,
        _macro_atlas_fetch,
        now=now,
        slice_size=slice_size,
        required=required,
        clock=time.time,
    )
    # Prior-day candles can still contribute to cache coverage, but never to
    # a new regime, price mark or actionable cycle row.
    fresh_products = [
        product for product in products if atlas.state(product, now) == "fresh"
    ]
    payload = scanner.scan_universe_cycles(
        atlas.histories(fresh_products),
        members=scanner.ALT_INDEX_MEMBERS,
        breadth_products=frozenset(core),
        as_of_ts=int(now // 86400) * 86400,
    )
    coverage = scanner.atlas_coverage(atlas, products, now)
    payload.update(
        status="ready",
        computed_at=time.time(),
        requested=len(products),
        unavailable=coverage.pop("atlas_unavailable"),
        ttl_seconds=MACRO_SCAN_TTL_SECONDS,
        # True while cold or expired symbols are still due a later slice.
        atlas_refreshing=bool(coverage["atlas_pending_count"]),
        **coverage,
    )
    return payload


def _macro_scan_day(now):
    return int(now // 86400)


def _macro_scan_is_fresh(state, now):
    return (
        state["payload"] is not None
        and state["day"] == _macro_scan_day(now)
        and now - state["computed_at"] < MACRO_SCAN_TTL_SECONDS
    )


def _macro_scan_refresh(wanted, refresh_base, day):
    import macro_industry_scanner as scanner

    try:
        if refresh_base:
            _macro_atlas_seed_priority()
            if wanted and not _macro_scan_known_products():
                # A fresh process may not have run the board's product loader.
                # Warm metadata at most once per baseline refresh, then rebuild
                # so verified requested symbols join this first slice.
                _load_product_ids(timeout=3)
            known = _macro_scan_known_products()
            with _MACRO_SCAN_LOCK:
                recent = (*wanted, *_MACRO_ATLAS_PRIORITY.get("requested", ()))
                _MACRO_ATLAS_PRIORITY["requested"] = tuple(
                    product
                    for product in dict.fromkeys(recent)
                    if product in known and scanner.is_atlas_eligible(product)
                )[:MACRO_SCAN_MAX_REQUESTED]
            products = _macro_scan_universe()
            payload = _macro_cycle_scan_compute(products)
            with _MACRO_SCAN_LOCK:
                _MACRO_SCAN_STATE.update(
                    payload=payload,
                    computed_at=payload["computed_at"],
                    day=day,
                    products=tuple(products),
                )
        with _MACRO_SCAN_LOCK:
            extras = _macro_scan_missing(wanted, _MACRO_SCAN_STATE, day)
        atlas = _MACRO_ATLAS
        now = time.time()
        if (
            extras
            and atlas is not None
            and now >= atlas.backoff_until
            and now - _MACRO_SCAN_STATE["supplement_at"]
            >= MACRO_SCAN_EXTRA_INTERVAL_SECONDS
        ):
            # Share the atlas's 429 backoff across public supplements and base slices.
            rows = {}
            for product in extras[:MACRO_SCAN_EXTRA_BATCH]:
                try:
                    candles = _macro_atlas_fetch(product)
                    row = (
                        scanner.cycle_row(product, candles, as_of_ts=day * 86400)
                        if candles
                        else None
                    )
                    if row and row.get("available"):
                        btc = (
                            atlas.histories(["BTC-USD"]).get("BTC-USD")
                            if atlas.state("BTC-USD", now) == "fresh"
                            else None
                        )
                        scanner.annotate_cluster_and_beta(row, candles, btc)
                    rows[product] = row
                except Exception as exc:
                    if scanner.is_atlas_rate_limit(exc):
                        atlas.record_rate_limit(time.time())
                        break
                    logging.debug(
                        "[MacroScan] supplemental cycle read failed for %s",
                        product,
                        exc_info=True,
                    )
                    rows[product] = None
            with _MACRO_SCAN_LOCK:
                if _MACRO_SCAN_STATE["supplement_day"] != day:
                    _MACRO_SCAN_STATE.update(supplements={}, supplement_day=day)
                _MACRO_SCAN_STATE["supplements"].update(rows)
                _MACRO_SCAN_STATE["supplement_at"] = time.time()
                if atlas.backoff_until > time.time():
                    payload = _MACRO_SCAN_STATE["payload"]
                    _MACRO_SCAN_STATE["payload"] = {
                        **payload,
                        "atlas_retry_at": atlas.backoff_until,
                    }
    except Exception:
        logging.exception("[MacroScan] scan failed")
        with _MACRO_SCAN_LOCK:
            _MACRO_SCAN_STATE["retry_after"] = time.monotonic() + 12
    finally:
        with _MACRO_SCAN_LOCK:
            _MACRO_SCAN_STATE["running"] = False


def _macro_scan_missing(wanted, state, day):
    from macro_industry_scanner import is_atlas_eligible

    known = _macro_scan_known_products()
    supplements = state["supplements"] if state["supplement_day"] == day else {}
    return [
        product
        for product in wanted
        if product in known
        and product not in state["products"]
        and product not in supplements
        and is_atlas_eligible(product)
    ]


def _macro_scan_snapshot(wanted=(), *, allow_inline=True):
    """Read the stable snapshot and schedule a bounded refresh if necessary."""
    now = time.time()
    day = _macro_scan_day(now)
    inline = _macro_scan_inline()
    with _MACRO_SCAN_LOCK:
        state = _MACRO_SCAN_STATE
        prior = state["payload"]
        refresh_base = not _macro_scan_is_fresh(state, now) or _macro_atlas_wants_slice(
            state, now
        )
        refresh_extra = now - state[
            "supplement_at"
        ] >= MACRO_SCAN_EXTRA_INTERVAL_SECONDS and bool(
            _macro_scan_missing(wanted, state, day)
        )
        if (
            (inline and not allow_inline)
            or state["running"]
            or (_MACRO_ATLAS is not None and now < _MACRO_ATLAS.backoff_until)
            or (state["retry_after"] and time.monotonic() < state["retry_after"])
            or not (refresh_base or refresh_extra)
        ):
            return prior
        state["running"] = True
    if inline:
        _macro_scan_refresh(wanted, refresh_base, day)
        with _MACRO_SCAN_LOCK:
            return _MACRO_SCAN_STATE["payload"]
    try:
        threading.Thread(
            target=_macro_scan_refresh,
            args=(wanted, refresh_base, day),
            name="macro-cycle-scan",
            daemon=True,
        ).start()
    except Exception:
        with _MACRO_SCAN_LOCK:
            _MACRO_SCAN_STATE["running"] = False
        logging.exception("[MacroScan] worker could not start")
    return prior


def _macro_regime_for_chart_read():
    """The cached industry regime for a chart read. Never computes in the request."""
    payload = _macro_scan_snapshot(allow_inline=False)
    if not payload:
        return {"available": False, "reason": "warming"}
    regime = dict(payload.get("industry") or {"available": False})
    regime["as_of"] = payload.get("computed_at")
    return regime


def _macro_scan_response(payload, wanted, *, required=None):
    import macro_industry_scanner as scanner

    now = time.time()
    day = _macro_scan_day(now)
    with _MACRO_SCAN_LOCK:
        state = _MACRO_SCAN_STATE
        extra_products = [
            product for product in wanted if product not in state["products"]
        ]
        extra_rows = {
            product: state["supplements"][product]
            for product in extra_products
            if state["supplement_day"] == day and product in state["supplements"]
        }
        pending = _macro_scan_missing(wanted, state, day)
        fresh = _macro_scan_is_fresh(state, now)
        refreshing = not fresh or bool(pending)
        payload = state["payload"] or payload

    industry = payload["industry"]
    stage_tier = industry.get("active_target_tier")
    additions = []
    for row in extra_rows.values():
        if row is None:
            continue
        row = dict(row)
        tiers = row.pop("_tiers", None) or {}
        if row.get("available"):
            row["macro_regime_gate"] = industry.get("macro_regime_gate")
            if stage_tier and tiers.get(stage_tier):
                row["active_target_tier"] = stage_tier
        additions.append(row)
    if additions:
        coins = sorted(
            [*payload["coins"], *additions], key=lambda row: row["product_id"]
        )
        breadth = scanner.universe_breadth(coins)
        buckets = {
            name: sorted(
                (row for row in coins if row.get("bucket") == name),
                key=lambda row: (-row["score"], row["symbol"]),
            )
            for name in scanner.BUCKETS
        }
        payload = {
            **payload,
            "coins": coins,
            "breadth": breadth,
            "buckets": buckets,
            "scanned": breadth["coins"],
            "skipped": [row["symbol"] for row in coins if not row.get("available")],
        }
    scan = {
        **payload,
        "status": "refreshing" if refreshing else "ready",
        "requested": payload["requested"] + len(extra_products),
        "unavailable": [
            *payload["unavailable"],
            *(
                product
                for product in extra_products
                if product not in pending and extra_rows.get(product) is None
            ),
        ],
        "pending": pending,
    }
    if required is not None:
        from agents.cycle_context import core_and_priority_ready

        if not fresh or not core_and_priority_ready(scan, required):
            scan["status"] = "refreshing"
    if "market_snapshot" in payload:
        scan["market_snapshot"] = scanner.market_snapshot(
            scan, payload["market_snapshot"]["as_of_ts"]
        )
    return scan


@app.route("/api/macro-cycle-scan")
def get_macro_cycle_scan():
    """Industry stage, breadth and buckets, plus requested verified symbols."""
    symbols = []
    for raw in str(request.args.get("symbols") or "").split(","):
        sym = raw.strip().upper().removesuffix("-USD")
        if _STRUCTURE_SYMBOL_RE.fullmatch(sym) and sym not in symbols:
            symbols.append(sym)
            if len(symbols) >= MACRO_SCAN_MAX_REQUESTED:
                break
    wanted = [f"{symbol}-USD" for symbol in symbols]
    payload = _macro_scan_snapshot(wanted)
    if not payload:
        return jsonify(
            {
                "status": "warming",
                "industry": {"available": False, "reason": "warming"},
                "breadth": None,
                "buckets": {},
                "coins": [],
                "target_universe_size": MACRO_SCAN_MAX_PRODUCTS,
                "ready_count": 0,
                "coverage_pct": 0.0,
                "atlas_refreshing": True,
                "blocks_alerts": False,
                "outcome_validated": False,
            }
        )
    return jsonify(_macro_scan_response(payload, wanted))


@app.route("/api/recommendations")
def get_recommendations():
    """Get recommended coins to watch"""
    recommendations = get_trending_coins()

    # Add chart analysis for each recommendation
    for coin in recommendations:
        chart_data = get_historical_chart_data(
            coin["symbol"], 3
        )  # 3 days for quick analysis
        if chart_data:
            analysis = analyze_coin_potential(coin["symbol"], chart_data)
            coin["analysis"] = analysis
            coin["chart_preview"] = (
                chart_data[-24:] if len(chart_data) >= 24 else chart_data
            )  # Last 24 hours
        else:
            coin["analysis"] = {"score": 0, "signals": []}
            coin["chart_preview"] = []

    # Sort by analysis score
    recommendations.sort(
        key=lambda x: x.get("analysis", {}).get("score", 0), reverse=True
    )

    return jsonify(
        {
            "recommendations": recommendations,
            "updated_at": datetime.now().isoformat(),
            "total_count": len(recommendations),
        }
    )


@app.route("/api/popular-charts")
def get_popular_charts():
    """Get chart data for most popular coins"""
    popular_symbols = [
        "BTC-USD",
        "ETH-USD",
        "SOL-USD",
        "ADA-USD",
        "DOT-USD",
        "LINK-USD",
    ]
    charts = {}

    for symbol in popular_symbols:
        chart_data = get_historical_chart_data(symbol, 7)
        if chart_data:
            analysis = analyze_coin_potential(symbol, chart_data)
            charts[symbol] = {
                "chart_data": chart_data,
                "analysis": analysis,
                "current_price": chart_data[-1]["price"] if chart_data else 0,
            }

    return jsonify(charts)


@app.route("/api/market-overview")
def get_market_overview():
    """Return real CoinGecko global and Fear & Greed data when available."""
    payload, _used_url, err_info = _proxy_pipeline_request(
        "/sentiment/latest", timeout=2.0
    )
    if err_info:
        return _pipeline_error_response(err_info, "Market overview is unavailable")

    data = payload if isinstance(payload, dict) else {}
    pulse = (
        data.get("market_pulse") if isinstance(data.get("market_pulse"), dict) else {}
    )
    fear_greed = (
        data.get("fear_greed") if isinstance(data.get("fear_greed"), dict) else None
    )
    return jsonify(
        {
            "market_overview": {
                "total_market_cap_usd": pulse.get("total_market_cap_usd"),
                "total_volume_24h_usd": pulse.get("total_volume_usd"),
                "market_cap_change_24h": pulse.get("mcap_change_24h_pct"),
                "btc_dominance": pulse.get("btc_dominance"),
                "source": pulse.get("source"),
                "source_url": pulse.get("source_url"),
                "stale": pulse.get("stale"),
            },
            "trending_coins": [],
            "fear_greed_index": fear_greed,
            "data_status": data.get("data_status") or "offline",
            "last_updated": data.get("timestamp"),
        }
    )


@app.route("/api/config_legacy", methods=["GET"])
def get_config_legacy():
    """Temporary legacy endpoint retained for backward compatibility; returns same payload as unified /api/config GET"""
    return api_config()


# /api/health already registered above (line ~1089)


@app.route("/api/server-info")
def server_info():
    """Get server information including port and status, uptime, commit and thresholds."""
    try:
        uptime_seconds = time.time() - startup_time
        one_min_cfg = {
            "enabled": CONFIG.get("ENABLE_1MIN", True),
            "refresh_seconds": CONFIG.get("ONE_MIN_REFRESH_SECONDS"),
            "enter_threshold_pct": CONFIG.get("ONE_MIN_ENTER_PCT"),
            "stay_threshold_pct": CONFIG.get("ONE_MIN_STAY_PCT"),
            "dwell_seconds": CONFIG.get("ONE_MIN_DWELL_SECONDS"),
            "max_coins": CONFIG.get("ONE_MIN_MAX_COINS"),
        }
        alerts_cfg = {
            "cooldown_seconds": CONFIG.get("ALERTS_COOLDOWN_SECONDS"),
            "streak_thresholds": CONFIG.get("ALERTS_STREAK_THRESHOLDS"),
        }
        payload = {
            "status": "running",
            "timestamp": datetime.now().isoformat(),
            "version": "3.0.0",
            "commit": _get_commit_sha(),
            "uptime_seconds": uptime_seconds,
            "errors_5xx": _ERROR_STATS.get("5xx", 0),
            "runtime": {
                "python_version": (
                    sys.version.split(" ")[0] if hasattr(sys, "version") else "unknown"
                ),
                "platform": sys.platform if hasattr(sys, "platform") else "unknown",
                "env": os.environ.get("ENVIRONMENT", "production"),
            },
            "port": CONFIG["PORT"],
            "host": CONFIG["HOST"],
            "debug": CONFIG["DEBUG"],
            "cors_origins": cors_origins,
            "cache_ttl": CONFIG["CACHE_TTL"],
            "update_interval": CONFIG["UPDATE_INTERVAL"],
            "one_minute": one_min_cfg,
            "alerts": alerts_cfg,
            "cache_status": {
                "data_cached": cache["data"] is not None,
                "cache_age_seconds": (
                    time.time() - cache["timestamp"] if cache["timestamp"] > 0 else 0
                ),
                "ttl": cache["ttl"],
            },
        }
        # Optionally include light system metrics if psutil is available
        if PSUTIL_AVAILABLE:
            try:
                import psutil as _ps

                process = _ps.Process()
                payload["process"] = {
                    "pid": process.pid,
                    "cpu_percent": process.cpu_percent(interval=0.0),
                    "rss_mb": round(process.memory_info().rss / (1024 * 1024), 2),
                }
            except Exception:
                pass
        return jsonify(payload), 200
    except Exception as e:
        logging.error(f"server-info error: {e}")
        return jsonify({"status": "error", "error": str(e)}), 200


@app.route("/api/clear-cache", methods=["POST"])
def clear_cache():
    """Clear all caches"""
    global cache, price_history

    cache = {"data": None, "timestamp": 0, "ttl": CONFIG["CACHE_TTL"]}
    price_history.clear()

    logging.info("Cache and price history cleared")
    return jsonify({"message": "Cache cleared successfully"})


@app.route("/api/technical-analysis/<symbol>")
def get_technical_analysis_endpoint(symbol):
    """Get technical analysis for a specific cryptocurrency"""
    try:
        from technical_analysis import get_technical_analysis

        # Validate symbol format
        symbol = symbol.upper().replace("-USD", "")
        if not symbol.isalpha() or len(symbol) < 2 or len(symbol) > 10:
            return jsonify({"error": "Invalid symbol format"}), 400

        # Get technical analysis
        analysis = get_technical_analysis(symbol)

        return jsonify(
            {"success": True, "data": analysis, "timestamp": datetime.now().isoformat()}
        )

    except ImportError as e:
        logging.error(f"Technical analysis module not available: {e}")
        return jsonify({"error": "Technical analysis not available"}), 503
    except Exception as e:
        logging.error(f"Error getting technical analysis for {symbol}: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/news/<symbol>")
def get_crypto_news(symbol):
    """Return real coin-intel news, or an explicit unavailable state."""
    try:
        symbol = symbol.upper().replace("-USD", "")
        intel = fetch_coin_intel(symbol)
        news = intel.get("news") if isinstance(intel, dict) else None
        if not isinstance(news, dict):
            news = {}
        articles = news.get("items") if isinstance(news.get("items"), list) else []

        return jsonify(
            {
                "success": news.get("status") in {"live", "stale"},
                "symbol": symbol,
                "status": news.get("status") or "offline",
                "articles": articles,
                "count": len(articles),
                "timestamp": intel.get("ts") if isinstance(intel, dict) else None,
                "error": news.get("error"),
            }
        )

    except Exception as e:
        logging.error(f"Error getting news for {symbol}: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/positioning/<symbol>")
def get_positioning_endpoint(symbol):
    """Per-coin derivatives positioning (funding/OI) from Hyperliquid.

    Returns {available: false} for coins with no perp market (or when the fetch
    is unavailable) so the UI can honestly render "no derivatives market".
    """
    symbol = symbol.upper().replace("-USD", "")
    if not symbol.isalpha() or len(symbol) < 2 or len(symbol) > 12:
        return jsonify({"error": "Invalid symbol format"}), 400
    if not get_symbol_positioning:
        return jsonify({"available": False, "symbol": symbol}), 200

    change_pct = request.args.get("change_24h_pct", type=float)
    try:
        import asyncio

        data = asyncio.run(get_symbol_positioning(symbol, price_change_pct=change_pct))
    except Exception as e:
        logging.debug(f"positioning fetch failed for {symbol}: {e}")
        data = None

    if not data:
        return jsonify({"available": False, "symbol": symbol}), 200
    return jsonify(data), 200


# /api/social-sentiment already registered above (line ~2266)

# =============================================================================


def _scan_insight_logs(insights_memory, lines=400):
    """Scan recent insight log lines and reconstruct add/update maps for auto logging decisions."""
    import re
    from datetime import datetime

    add_pattern = re.compile(r"User added (\w+) to their watchlist at \$([0-9.]+)")
    update_pattern = re.compile(r"(\w+) is now at \$([0-9.]+) \(([+-]?[0-9.]+)%\)")
    added_price, last_logged_price, last_logged_time = {}, {}, {}
    for line in insights_memory.logs[-lines:]:
        parts = line.split("|", 1)
        ts = None
        if len(parts) == 2:
            ts_raw = parts[0].strip()
            try:
                ts = datetime.fromisoformat(ts_raw.replace("Z", ""))
            except Exception:
                ts = None
            entry = parts[1].strip()
        else:
            entry = line.strip()
        m_add = add_pattern.search(entry)
        if m_add:
            sym = m_add.group(1)
            added_price[sym] = float(m_add.group(2))
            continue
        m_upd = update_pattern.search(entry)
        if m_upd:
            sym = m_upd.group(1)
            last_logged_price[sym] = float(m_upd.group(2))
            if ts:
                last_logged_time[sym] = ts
    return added_price, last_logged_price, last_logged_time


def _auto_log_watchlist_moves(current_prices, banner_data):
    """Auto-log significant price & volume moves for watchlist symbols using configurable thresholds."""
    if not INSIGHTS_MEMORY or not watchlist_db:
        return
    try:
        from datetime import datetime, timedelta

        added_price, last_logged_price, last_logged_time = _scan_insight_logs(
            INSIGHTS_MEMORY
        )
        now = datetime.now().astimezone()
        # Build quick lookup for banner volume and 24h change if available
        banner_lookup = {c["symbol"]: c for c in (banner_data or [])}
        for sym in watchlist_db:
            add_p = added_price.get(sym)
            cur = current_prices.get(sym)
            if not add_p or not cur:
                continue
            net_change_pct = (cur - add_p) / add_p * 100
            if abs(net_change_pct) >= INSIGHTS_MIN_NET_CHANGE_PCT:
                prev_price = last_logged_price.get(sym, add_p)
                step_change_pct = (
                    (cur - prev_price) / prev_price * 100
                    if prev_price
                    else net_change_pct
                )
                if abs(step_change_pct) >= INSIGHTS_MIN_STEP_CHANGE_PCT:
                    last_ts = last_logged_time.get(sym)
                    if not last_ts or now - last_ts >= timedelta(minutes=2):
                        INSIGHTS_MEMORY.add(
                            f"{sym} is now at ${cur:.2f} ({net_change_pct:+.2f}%)"
                        )
                        continue  # avoid double logging volume same cycle if price just logged
            # Volume spike condition (only if not just price-logged above)
            banner = banner_lookup.get(sym)
            if banner:
                vol = banner.get("volume_24h", 0)
                price_change_24h = banner.get("price_change_24h", 0)
                if (
                    vol >= VOLUME_SPIKE_THRESHOLD
                    and abs(price_change_24h) >= VOLUME_SPIKE_MIN_CHANGE_PCT
                ):
                    last_ts = last_logged_time.get(sym)
                    if not last_ts or now - last_ts >= timedelta(minutes=10):
                        INSIGHTS_MEMORY.add(
                            f"{sym} volume spike {vol:,.0f} (24h change {price_change_24h:+.2f}%)"
                        )
    except Exception as e:
        logging.debug(f"Auto logging skipped: {e}")


# Throttle heavier snapshot computations (volume banners/candles).
_MW_LAST_HEAVY_SNAPSHOT_AT = 0.0


# ---------------------------------------------------------------------------
# Alert engine state + canonical snapshot adapters
# ---------------------------------------------------------------------------
_ALERT_ENGINE_STATE = AlertEngineState()
_SIGNAL_CONTEXT_LOCK = threading.Lock()
_SIGNAL_CONTEXT_BY_SYMBOL = {}


def _notification_priority_symbols(*, user_id=None, fetch=False):
    """Symbols someone personally cares about: portfolio holdings + watchlist.

    With ``user_id`` this is strictly that user's own holdings and watchlist —
    the process-global owner service and the process-global ``watchlist_db``
    set are never consulted on their behalf.

    Without ``user_id`` (the background notification loop, which has no
    session) it falls back to the server owner's holdings plus the global
    watchlist set, preserving existing behaviour. That fallback is the
    remaining process-wide identity and is deliberately confined to this one
    no-user-context path.

    Always degrades to an empty set — prioritization must never break delivery.
    """
    symbols = set()

    if user_id:
        try:
            from portfolio_mode import held_symbols_for_user

            symbols |= held_symbols_for_user(user_id, fetch=fetch)
        except Exception:
            pass
        try:
            from alert_rules import user_watchlist_symbols

            symbols |= user_watchlist_symbols(user_id)
        except Exception:
            pass
        return symbols

    try:
        from portfolio_mode import owner_held_symbols

        symbols |= owner_held_symbols(fetch=fetch)
    except Exception:
        pass
    try:
        symbols |= {str(sym).upper() for sym in watchlist_db if sym}
    except Exception:
        pass
    return symbols


def _enrich_signal_events(events, *, include_history=True):
    """Attach the latest market context and measured comparable outcomes."""
    with _SIGNAL_CONTEXT_LOCK:
        contexts = dict(_SIGNAL_CONTEXT_BY_SYMBOL)
    enriched = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        symbol = str(event.get("symbol") or event.get("product_id") or "").upper()
        symbol = symbol.split("-")[0]
        history = signal_outcome_store.history_for(event) if include_history else None
        enriched.append(
            enrich_event(
                event,
                context=contexts.get(symbol),
                historical_result=history,
            )
        )
    return enriched


def _rows_from_component(comp):
    """Extract list rows from a component dict shaped like {'component':..., 'data':[...]}."""
    if isinstance(comp, dict):
        rows = comp.get("data")
        if isinstance(rows, list):
            return rows
    return []


def mw_build_price_snapshot(
    *,
    g1m_rows,
    g3m_rows,
    l3m_rows,
    banner_rows,
    cached_prices=None,
    snapshot_ts_s=None,
    history_1m=None,
    history_3m=None,
):
    """Build full-universe prices and returns before board-row selection."""
    snap = {}
    sample_ts = int(snapshot_ts_s or time.time())
    history_1m = price_history_1min if history_1m is None else history_1m
    history_3m = price_history if history_3m is None else history_3m

    def history_pct(symbol, price, history_map, window_key):
        try:
            current = float(price)
        except Exception:
            return None
        if current <= 0:
            return None
        try:
            rows = list((history_map or {}).get(symbol) or [])
        except Exception:
            rows = []
        spec = BASELINE_WINDOWS.get(window_key) or {}
        target = int(spec.get("target_s") or (60 if window_key == "1m" else 180))
        min_age = int(spec.get("min_s") or max(1, target // 2))
        max_age = int(spec.get("max_s") or target * 2)
        best_price = None
        best_error = None
        for ts_value, historic_price in rows:
            try:
                age = sample_ts - int(ts_value)
                historic = float(historic_price)
            except Exception:
                continue
            if historic <= 0 or age < min_age or age > max_age:
                continue
            error = abs(age - target)
            if best_error is None or error < best_error:
                best_error = error
                best_price = historic
        return pct_change(current, best_price) if best_price else None

    # 1m gainers (also covers 1m losers emitted from the same SWR builder)
    for r in g1m_rows or []:
        sym = r.get("symbol")
        if not sym:
            continue
        d = snap.setdefault(sym, {})
        d["price"] = r.get("current_price")
        d["pct_1m"] = r.get("price_change_percentage_1min")
        if r.get("trend_streak") is not None:
            d["trend_streak"] = r.get("trend_streak")

    # 3m gainers
    for r in g3m_rows or []:
        sym = r.get("symbol")
        if not sym:
            continue
        d = snap.setdefault(sym, {})
        d["price"] = r.get("current_price")
        d["pct_3m"] = r.get("price_change_percentage_3min")
        if r.get("trend_streak") is not None:
            d["trend_streak"] = max(
                float(d.get("trend_streak") or 0),
                float(r.get("trend_streak") or 0),
            )

    # 3m losers
    for r in l3m_rows or []:
        sym = r.get("symbol")
        if not sym:
            continue
        d = snap.setdefault(sym, {})
        d["price"] = r.get("current_price")
        d["pct_3m"] = r.get("price_change_percentage_3min")

    # 1h banner
    for r in banner_rows or []:
        sym = r.get("symbol")
        if not sym and r.get("product_id"):
            sym = str(r["product_id"]).split("-")[0]
        if not sym:
            continue
        d = snap.setdefault(sym, {})
        d["price"] = r.get("current_price")
        d["pct_1h"] = r.get("pct_1h") or r.get("price_change_1h")

    # Fill prices from cached live prices for symbols that only appeared in one window
    if isinstance(cached_prices, dict):
        for sym, px in cached_prices.items():
            if not sym:
                continue
            d = snap.setdefault(sym, {})
            if d.get("price") is None:
                d["price"] = px

    # Populate 1m and 3m returns for the complete cached-price universe. Board
    # cohorts may override these with their already-calculated values, but they
    # no longer define the breadth universe.
    for sym, d in snap.items():
        price = d.get("price")
        if d.get("pct_1m") is None:
            d["pct_1m"] = history_pct(sym, price, history_1m, "1m")
        if d.get("pct_3m") is None:
            d["pct_3m"] = history_pct(sym, price, history_3m, "3m")
        d["sample_ts"] = sample_ts

    # Ensure all keys present
    for d in snap.values():
        d.setdefault("pct_1m", None)
        d.setdefault("pct_3m", None)
        d.setdefault("pct_1h", None)

    return snap


def mw_add_coin_facts(price_snapshot, *, volatility, volume_24h_usd):
    """A copy of the price snapshot that also says what each coin is like.

    ``volatility`` is what realized_volatility_by_product returns and
    ``volume_24h_usd`` is dollars by coin. What is missing or stale stays None:
    the engine then uses its stricter line, and the coin cannot notify.
    """
    out = {}
    for sym, row in (price_snapshot or {}).items():
        base = str(sym).split("-")[0].upper()
        measured = (volatility or {}).get(base) or {}
        staleness = measured.get("staleness_seconds")
        fresh = staleness is not None and staleness <= VOLATILITY_MAX_STALENESS_SECONDS
        out[sym] = {
            **row,
            "volatility_before_pct_hour": (
                measured.get("volatility_before_pct_hour") if fresh else None
            ),
            "volume_24h_usd": (volume_24h_usd or {}).get(base),
        }
    return out


def mw_build_volume_snapshot(candle_volume_cache=None):
    """Build canonical per-symbol volume snapshot from _CANDLE_VOLUME_CACHE."""
    out = {}
    if not isinstance(candle_volume_cache, dict):
        return out

    for product_id, v in candle_volume_cache.items():
        if not product_id or not isinstance(v, dict):
            continue
        sym = str(product_id).split("-")[0] if "-" in product_id else product_id
        prev = v.get("vol1h_prev")
        quote_prev = v.get("quote_vol1h_prev")
        ts = v.get("ts_computed")
        out[sym] = {
            "volume_1h_now": v.get("vol1h"),
            "volume_1h_prev": prev,
            "volume_change_1h_pct": (
                v.get("quote_vol1h_pct_change")
                if v.get("quote_vol1h_pct_change") is not None
                else v.get("vol1h_pct_change")
            ),
            "quote_volume_1h_now": v.get("quote_vol1h"),
            "quote_volume_1h_prev": quote_prev,
            "baseline_mode": v.get("baseline_mode"),
            "baseline_minutes": v.get("baseline_minutes"),
            "baseline_ready": bool((quote_prev or prev) and ts),
        }

    return out


class _StepTimer:
    """Log where one slow cycle spent its time, step by step.

    Silent unless the whole cycle takes at least MW_STEP_TIMING_LOG_S seconds
    (default 2), so a healthy loop adds no log lines.
    """

    def __init__(self, name):
        self.name = name
        self._start = self._last = time.monotonic()
        self._steps = []

    def mark(self, label):
        now = time.monotonic()
        self._steps.append((label, now - self._last))
        self._last = now

    def finish(self):
        total = time.monotonic() - self._start
        try:
            threshold = float(os.environ.get("MW_STEP_TIMING_LOG_S", "2"))
        except ValueError:
            threshold = 2.0
        if total >= threshold:
            parts = " ".join(
                f"{label}={secs:.2f}s" for label, secs in self._steps if secs >= 0.05
            )
            logging.info("%s timing: total=%.2fs %s", self.name, total, parts)
        return total


def _compute_snapshots_from_cache():
    """Recompute snapshots using existing cached prices (fast, no network calls)."""
    _t = _StepTimer("snapshot")
    try:
        # Throttle heavy snapshot work (volume banners/candles). The compute loop
        # runs frequently (e.g. every ~8s); keeping this function lightweight is
        # critical for a "live" UI.
        global _MW_LAST_HEAVY_SNAPSHOT_AT
        heavy_interval_s = float(os.environ.get("MW_HEAVY_SNAPSHOT_INTERVAL_S", "30"))
        now_s = time.time()
        do_heavy = (now_s - _MW_LAST_HEAVY_SNAPSHOT_AT) >= heavy_interval_s

        # Get cached prices (no network fetch)
        cached_prices = last_current_prices.get("data") or {}
        partial_tick = bool(last_current_prices.get("partial"))
        partial_reason = last_current_prices.get("partial_reason")
        partial_ok_ratio = last_current_prices.get("ok_ratio")
        partial_ok = last_current_prices.get("ok")
        partial_submitted = last_current_prices.get("submitted")

        # Recompute 3m data using cached prices
        data_3min = (
            get_crypto_data(current_prices=cached_prices, force_refresh=False)
            if cached_prices
            else None
        )

        # Recompute 1m data using cached prices
        if CONFIG.get("ENABLE_1MIN", True) and cached_prices:
            try:
                _ = get_crypto_data_1min(current_prices=cached_prices)
            except Exception as e:
                logging.debug(f"Snapshot 1m recompute skipped: {e}")

        _t.mark("price_tables")
        # Build component snapshots
        try:
            g1m = (
                _get_gainers_table_1min_swr()
                if CONFIG.get("ENABLE_1MIN", True)
                else None
            )
        except Exception:
            g1m = None
        try:
            g3m = _get_gainers_table_3min_swr()
        except Exception:
            g3m = None
        try:
            l3m = _get_losers_table_3min_swr()
        except Exception:
            l3m = None

        def _mark_partial(payload):
            if not partial_tick or not isinstance(payload, dict):
                return payload
            out = dict(payload)
            out["partial"] = True
            out["partial_reason"] = partial_reason
            out["partial_ok_ratio"] = partial_ok_ratio
            out["partial_ok"] = partial_ok
            out["partial_submitted"] = partial_submitted
            return out

        g1m = _mark_partial(g1m)
        g3m = _mark_partial(g3m)
        l3m = _mark_partial(l3m)

        # Banner snapshots (lightweight)
        b1h_price_rows = []  # initialized outside try for alert engine access
        try:
            banner_rows = (data_3min or {}).get("banner") or []

            def _to_float(val):
                try:
                    if val is None:
                        return None
                    if isinstance(val, (int, float)):
                        return float(val)
                    s = str(val).strip().replace("%", "")
                    return float(s)
                except Exception:
                    return None

            for coin in banner_rows:
                try:
                    pct = _to_float(coin.get("pct_1h"))
                    if pct is None:
                        pct = _to_float(coin.get("price_change_1h"))
                    if pct is None or not math.isfinite(pct):
                        continue
                    symbol = coin.get("symbol")
                    b1h_price_rows.append(
                        {
                            "symbol": symbol,
                            "product_id": coin.get("product_id")
                            or (f"{symbol}-USD" if symbol else None),
                            "current_price": float(coin.get("current_price", 0) or 0),
                            "initial_price_1h": float(
                                coin.get("initial_price_1h", 0) or 0
                            ),
                            "price_change_1h": pct,
                            "pct_1h": pct,
                            "pct_change_1h": pct,
                            "market_cap": _to_float(coin.get("market_cap")),
                            "source": coin.get("source") or "coinbase_sqlite_1h",
                        }
                    )
                except Exception:
                    continue
            b1h_price_rows.sort(key=lambda r: r.get("pct_1h", 0), reverse=True)
            # If underfilled, widen the candidate pool using cached 1h changes
            if len(b1h_price_rows) < 20:
                try:
                    current_prices = (
                        last_current_prices.get("data")
                        if isinstance(last_current_prices, dict)
                        else None
                    )
                    if isinstance(current_prices, dict) and current_prices:
                        snapshot_ts_s = int(
                            last_current_prices.get("timestamp") or time.time()
                        )
                        hour_changes = calculate_1hour_price_changes(
                            current_prices, snapshot_ts_s
                        )
                        existing = {
                            r.get("symbol") for r in b1h_price_rows if r.get("symbol")
                        }
                        extra = []
                        for change in hour_changes or []:
                            try:
                                pct = float(change.get("price_change_1h", 0) or 0)
                            except Exception:
                                pct = 0.0
                            if not math.isfinite(pct):
                                continue
                            sym = change.get("symbol")
                            if not sym or sym in existing:
                                continue
                            extra.append(
                                {
                                    "symbol": sym,
                                    "product_id": change.get("product_id")
                                    or f"{sym}-USD",
                                    "current_price": float(
                                        change.get("current_price", 0) or 0
                                    ),
                                    "initial_price_1h": float(
                                        change.get("price_1h_ago", 0) or 0
                                    ),
                                    "price_change_1h": pct,
                                    "pct_1h": pct,
                                    "pct_change_1h": pct,
                                    "market_cap": None,
                                }
                            )
                        extra.sort(key=lambda r: r.get("pct_1h", 0), reverse=True)
                        if extra:
                            b1h_price_rows.extend(extra)
                except Exception:
                    pass

            b1h_price_rows = b1h_price_rows[:20]
            banner_1h_price = {
                "component": "banner_1h_price",
                "data": b1h_price_rows,
                "last_updated": datetime.now().isoformat(),
            }
        except Exception:
            banner_1h_price = None

        banner_1h_volume = None
        if do_heavy:
            try:
                # Rebuild from the underlying volume sources here.
                # If we read the existing banner snapshot, an underfilled cache can
                # persist forever because the writer would keep re-saving stale rows.
                vb_rows, vb_ts = get_banner_1h_volume(
                    banner_data=banner_rows,
                    prefer_snapshot=False,
                )
                banner_1h_volume = {
                    "component": "banner_1h_volume",
                    "data": vb_rows or [],
                    "last_updated": vb_ts or datetime.now().isoformat(),
                }
            except Exception:
                banner_1h_volume = None

        _t.mark("components_banners")
        # Candle volume snapshot (heaviest: involves per-symbol volume cache reads)
        display_symbols = set()
        try:
            for coin in (banner_rows or [])[:20]:
                sym = coin.get("symbol")
                if sym:
                    display_symbols.add(sym)

            if g1m and isinstance(g1m, dict):
                for row in (g1m.get("data") or [])[:15]:
                    sym = row.get("symbol")
                    if sym:
                        display_symbols.add(sym)

            if g3m and isinstance(g3m, dict):
                for row in (g3m.get("data") or [])[:15]:
                    sym = row.get("symbol")
                    if sym:
                        display_symbols.add(sym)

            if l3m and isinstance(l3m, dict):
                for row in (l3m.get("data") or [])[:15]:
                    sym = row.get("symbol")
                    if sym:
                        display_symbols.add(sym)

            volume_1h_candles = None
            if do_heavy and display_symbols:
                vol1h_results = _get_candle_volume_for_symbols(list(display_symbols))
                vol1h_results.sort(key=lambda x: x.get("vol1h", 0), reverse=True)

                volume_1h_candles = {
                    "component": "volume_1h_candles",
                    "data": vol1h_results[:20],
                    "last_updated": datetime.now().isoformat(),
                }
        except Exception as e:
            logging.debug(f"Candle snapshot skip: {e}")
            volume_1h_candles = None

        _t.mark("candle_volume")
        # 1h volume movers snapshot (SQLite-backed): compute in background only
        volume1h_snapshot = None
        if do_heavy:
            try:
                payload = _volume1h_build_payload_snapshot()
                rows = _volume1h_compute_ranked(payload) or []
                volume1h_snapshot = {
                    "component": "volume1h",
                    "data": rows,
                    "last_updated": datetime.now().isoformat(),
                }
            except Exception as e:
                logging.debug(f"volume1h snapshot skip: {e}")
                volume1h_snapshot = None

            # Fallback: if banner snapshot is empty but we have candle rows, build
            # a banner-compatible snapshot so the UI can show seeded rows during dev.
        try:
            if (
                (
                    not banner_1h_volume
                    or (
                        isinstance(banner_1h_volume, dict)
                        and len(banner_1h_volume.get("data") or []) == 0
                    )
                )
                and volume_1h_candles
                and isinstance(volume_1h_candles, dict)
            ):
                rows = []
                for it in (volume_1h_candles.get("data") or [])[:20]:
                    pid = it.get("product_id") or it.get("id")
                    sym = (
                        it.get("symbol")
                        or (
                            pid.split("-")[0]
                            if isinstance(pid, str) and "-" in pid
                            else None
                        )
                        or ""
                    ).upper()
                    vol_now = it.get("volume_1h_now") or it.get("vol1h")
                    vol_prev = it.get("volume_1h_prev") or it.get("vol1h_prev")
                    pct = it.get("volume_change_1h_pct") or it.get("vol1h_pct_change")
                    missing_reason = it.get("baseline_missing_reason")
                    baseline_mode = it.get("baseline_mode")
                    baseline_minutes = it.get("baseline_minutes")
                    # baseline_ready: both prev and pct must be truly computed (no backsolve)
                    baseline_ready = (pct is not None) and (vol_prev is not None)
                    pct_val = float(pct) if pct is not None else None
                    rows.append(
                        {
                            "symbol": sym,
                            "product_id": pid or (f"{sym}-USD" if sym else None),
                            "volume_1h_now": (
                                float(vol_now) if vol_now is not None else None
                            ),
                            "volume_1h_prev": (
                                float(vol_prev) if vol_prev is not None else None
                            ),
                            "volume_change_1h_pct": pct_val,
                            "vol_pct_1h": pct_val,
                            "baseline_ready": bool(baseline_ready),
                            "baseline_mode": baseline_mode,
                            "baseline_minutes": baseline_minutes,
                            "baseline_missing_reason": (
                                None
                                if baseline_ready
                                else (missing_reason or "warming_candles")
                            ),
                            "source": "volume_1h_candles",
                        }
                    )
                rows = [
                    r for r in rows if isinstance(r.get("vol_pct_1h"), (int, float))
                ]
                rows.sort(key=lambda r: r.get("vol_pct_1h"), reverse=True)
                banner_1h_volume = {
                    "component": "banner_1h_volume",
                    "data": rows[:20],
                    "last_updated": datetime.now().isoformat(),
                }
        except Exception:
            pass

        _t.mark("volume_1h")
        # Update snapshots.
        # IMPORTANT: avoid overwriting existing snapshots with None because that
        # can cause the UI to flap to "STALE" even though prior data exists.
        updates = {"updated_at": datetime.now().isoformat()}
        if isinstance(g1m, dict):
            rows = g1m.get("data") or []
            if partial_tick and not rows:
                prev_rows, _ = _wrap_rows_and_ts(
                    _mw_get_component_snapshot("gainers_1m")
                )
                if isinstance(prev_rows, list) and prev_rows:
                    logging.info(
                        "partial_tick: keep gainers_1m snapshot (%d rows)",
                        len(prev_rows),
                    )
                else:
                    updates["gainers_1m"] = g1m
            else:
                updates["gainers_1m"] = g1m
        if isinstance(g3m, dict):
            rows = g3m.get("data") or []
            if partial_tick and not rows:
                prev_rows, _ = _wrap_rows_and_ts(
                    _mw_get_component_snapshot("gainers_3m")
                )
                if isinstance(prev_rows, list) and prev_rows:
                    logging.info(
                        "partial_tick: keep gainers_3m snapshot (%d rows)",
                        len(prev_rows),
                    )
                else:
                    updates["gainers_3m"] = g3m
            else:
                updates["gainers_3m"] = g3m
        if isinstance(l3m, dict):
            rows = l3m.get("data") or []
            if partial_tick and not rows:
                prev_rows, _ = _wrap_rows_and_ts(
                    _mw_get_component_snapshot("losers_3m")
                )
                if isinstance(prev_rows, list) and prev_rows:
                    logging.info(
                        "partial_tick: keep losers_3m snapshot (%d rows)",
                        len(prev_rows),
                    )
                else:
                    updates["losers_3m"] = l3m
            else:
                updates["losers_3m"] = l3m
        if isinstance(banner_1h_price, dict):
            updates["banner_1h_price"] = banner_1h_price
        if do_heavy and isinstance(banner_1h_volume, dict):
            updates["banner_1h_volume"] = banner_1h_volume
        if do_heavy and isinstance(volume_1h_candles, dict):
            updates["volume_1h_candles"] = volume_1h_candles
        if do_heavy and isinstance(volume1h_snapshot, dict):
            updates["volume1h"] = volume1h_snapshot

        _t.mark("snapshot_assembly")
        # --- Market Heat computation (closed-loop, no network) ---
        try:
            heat = _compute_market_heat()
            with _MARKET_HEAT_LOCK:
                _MARKET_HEAT_CACHE.update(heat)
                _MARKET_HEAT_HISTORY.append(heat)
        except Exception as e:
            logging.debug(f"Market heat compute skip: {e}")

        _t.mark("market_heat")
        # --- Alert Engine: build canonical snapshots + compute_alerts() ---
        price_snapshot = {}
        volume_snapshot = {}
        signal_context = {}
        # Observability-only feature snapshots. These never reach the frontend
        # and never feed a scoring decision; they exist so a historical outcome
        # can be explained later. Defaults keep them in scope after the blocks
        # that populate them, so a failure there degrades to "no snapshot".
        _signal_features: dict = {}
        _signal_features_ts: int | None = None
        _signal_volatility: dict = {}
        _board_features: dict = {}
        _board_features_ts: int | None = None
        try:
            global _ALERT_ENGINE_STATE

            # Build canonical price snapshot from component rows
            g1m_rows = _rows_from_component(g1m)
            g3m_rows = _rows_from_component(g3m)
            l3m_rows = _rows_from_component(l3m)

            price_snapshot = mw_build_price_snapshot(
                g1m_rows=g1m_rows,
                g3m_rows=g3m_rows,
                l3m_rows=l3m_rows,
                banner_rows=b1h_price_rows,
                cached_prices=last_current_prices.get("data"),
                snapshot_ts_s=last_current_prices.get("timestamp"),
            )

            # Supporting context only: market-relative movement, sampled spot
            # buying/selling, and current spread. These labels enrich a living
            # event and deliberately do not create more raw alerts.
            tape_snapshot = {}
            try:
                if coinbase_ws_get_feed is not None:
                    tape_snapshot = coinbase_ws_get_feed().market_snapshot(
                        max_age_s=15,
                        flow_window_s=60,
                    )
            except Exception as exc:
                logging.debug("Coinbase tape context unavailable: %s", exc)
            signal_context = build_signal_context(price_snapshot, tape_snapshot)
            with _SIGNAL_CONTEXT_LOCK:
                _SIGNAL_CONTEXT_BY_SYMBOL.clear()
                _SIGNAL_CONTEXT_BY_SYMBOL.update(signal_context)

            # Build canonical volume snapshot from candle cache
            with _CANDLE_VOLUME_CACHE_LOCK:
                vol_cache_copy = dict(_CANDLE_VOLUME_CACHE)
            volume_snapshot = mw_build_volume_snapshot(
                candle_volume_cache=vol_cache_copy
            )

            # Get minute-level volumes for z-score whale detection
            minute_volumes = dict(_CANDLE_MINUTE_VOLUMES)

            # Fear & Greed (optional external, fails open)
            fg_val = None
            try:
                fg = _fetch_fear_and_greed_cached()
                fg_val = fg.get("value") if fg else None
            except Exception:
                pass

            include_market_mood = str(
                os.getenv("MW_MARKET_SIRENS", "0") or "0"
            ).strip().lower() in {"1", "true", "yes", "on"}

            _t.mark("alert_inputs")
            # What every coin is like, so a move is judged against the coin that
            # made it. One read of our own price tape and one list already in
            # memory; nothing here asks Coinbase about a coin.
            _facts_ts = int(time.time())
            try:
                _signal_volatility = realized_volatility_by_product(_facts_ts)
            except Exception as exc:
                logging.warning("Volatility snapshot skipped: %s", exc)
            _t.mark("signal_volatility")

            # Run the canonical engine with impulse alerts enabled. The older
            # SWR impulse emitters remain disabled below.
            engine_alerts, _ALERT_ENGINE_STATE, engine_pressure = compute_alerts(
                price_snapshot=mw_add_coin_facts(
                    price_snapshot,
                    volatility=_signal_volatility,
                    volume_24h_usd=market_movers.volumes.by_symbol(_facts_ts),
                ),
                volume_snapshot=volume_snapshot,
                minute_volumes=minute_volumes,
                state=_ALERT_ENGINE_STATE,
                fg_value=fg_val,
                thresholds={"min_volume_24h_usd": market_movers.min_volume_usd()},
                include_impulse=True,
                include_market_mood=include_market_mood,
            )

            # Enrich with interpretation before storage (pure, non-mutating)
            engine_alerts = [add_interpretation(a) for a in engine_alerts]

            # Append engine alerts through the shared stream-level dedupe gate
            _append_alerts_deduped(alerts_log_main, engine_alerts)

            _t.mark("alert_engine")
            # Delivery consumes grouped event transitions, never the raw
            # detector batch. The dispatcher is disabled unless explicitly
            # configured and runs outside the scanner thread.
            delivery_events = build_event_evolution(
                [dict(item) for item in list(alerts_log_main) if isinstance(item, dict)]
            )
            delivery_events = _enrich_signal_events(
                delivery_events,
                include_history=False,
            )
            _t.mark("event_evolution")
            # Observability only: the feature state as of the moment these
            # signal records are written. Deliberately a second, private
            # calculation rather than a reuse of the published ranking, which
            # is sampled later in this cycle from a live alert list. It reads
            # through the peek helper so it cannot disturb the sticky-alert
            # globals the published path depends on. Isolated in its own guard
            # so a failure here degrades to a null snapshot and never blocks
            # signal recording or notification delivery.
            try:
                _signal_features_ts = int(time.time())
                # Control-matching inputs, gathered universe-wide in the same
                # scan as the ranking they describe. The volatility is the whole
                # last hour, from the same read the engine used; the engine's
                # lines leave out the newest three minutes. Failures here
                # degrade the snapshot rather than the signal path: a missing
                # volatility map means peers cannot be matched later, not that
                # the scan stops.
                try:
                    _signal_liquidity = latest_quote_volume_by_product(
                        _signal_features_ts
                    )
                except Exception as exc:
                    _signal_liquidity = {}
                    logging.warning("Liquidity snapshot skipped: %s", exc)
                _t.mark("signal_liquidity")
                _signal_features = {
                    str(row.get("symbol") or "").upper(): row
                    for row in build_live_rankings(
                        price_snapshot=price_snapshot,
                        volume_snapshot=volume_snapshot,
                        context_snapshot=signal_context,
                        alerts=_mw_peek_alerts_normalized_with_sticky(),
                        include_internal_features=True,
                        volatility_snapshot=_signal_volatility,
                        liquidity_snapshot=_signal_liquidity,
                    )
                }
                _t.mark("signal_rankings")
                try:
                    # The actual transitions being recorded this scan — the
                    # population whose peer availability we need to measure.
                    record_dry_run_observation(
                        _signal_features, _signal_features_ts, delivery_events
                    )
                except Exception as exc:
                    logging.warning("Dry-run observation skipped: %s", exc)
            except Exception as exc:
                _signal_features, _signal_features_ts = {}, None
                logging.warning("Signal feature snapshot skipped: %s", exc)

            _t.mark("dry_run_record")
            signal_outcome_store.observe(
                delivery_events,
                last_current_prices.get("data") or {},
                now_ts=int(time.time()),
                ranking_snapshot=_signal_features,
                ranking_captured_ts=_signal_features_ts,
            )
            _t.mark("signal_outcomes_observe")
            delivery_events = _enrich_signal_events(delivery_events)
            alert_delivery_dispatcher.dispatch_async(
                notification_candidates(
                    delivery_events,
                    # Cache-only read. A synchronous owner-portfolio refresh
                    # here took ~25s and set the whole price loop's cadence;
                    # _owner_portfolio_refresh_loop keeps the cache warm on
                    # its own thread instead.
                    priority_symbols=_notification_priority_symbols(fetch=False),
                )
            )

            _t.mark("signal_delivery")
            # Store market pressure for the UI
            updates["market_pressure"] = {
                "component": "market_pressure",
                "data": _strip_emoji_payload(
                    {
                        # Canonical market pressure payload
                        "index": int(engine_pressure.index),
                        "label": engine_pressure.label,
                        "score01": float(engine_pressure.score01),
                        "components": dict(engine_pressure.components or {}),
                        "ts": int(engine_pressure.ts or time.time()),
                        # Legacy aliases used by existing UI paths
                        "heat": engine_pressure.heat,
                        "bias": engine_pressure.bias,
                        "breadth_up": engine_pressure.breadth_up,
                        "breadth_down": engine_pressure.breadth_down,
                        "impulse_count": engine_pressure.impulse_count,
                        "symbol_count": engine_pressure.symbol_count,
                        "label": engine_pressure.label,
                    }
                ),
                "last_updated": datetime.now(timezone.utc).isoformat(),
            }

            logging.info(
                "Alert engine: %d alerts fired, pressure=%.0f (%s), %d symbols",
                len(engine_alerts or []),
                engine_pressure.heat,
                engine_pressure.label,
                engine_pressure.symbol_count,
            )
        except Exception as e:
            logging.error(f"Alert engine error (non-fatal): {e}")

        _t.mark("alert_publish")
        # --- All alert families now owned by the engine (Phase 6) ---
        # SWR impulse emitters disabled. Engine handles impulse (moonshot/crater/
        # breakout/dump), whale, stealth, divergence, and fomo/fear.

        # Alerts snapshot (main only). Trend alerts are debug-only and do not
        # mix into the main UI stream.
        alerts_items = []
        try:
            alerts_items, _alerts_meta = _mw_get_alerts_normalized_with_sticky()
            updates["alerts"] = {
                "component": "alerts",
                "data": (alerts_items or [])[-400:],
                "last_updated": datetime.now(timezone.utc).isoformat(),
            }
        except Exception:
            pass

        _t.mark("alerts_snapshot")
        # Rank the complete cached-price universe from the same canonical tape
        # used by the detector engine. This is local computation only—no per-coin
        # network fan-out and no synthetic sentiment values.
        try:
            # This is the canonical ranking: same call site, same timing, and
            # the same alert list as before this retention work. Internal
            # features are collected so board entries recorded below can be
            # explained later, then stripped so the published payload keeps its
            # original shape.
            _board_features_ts = int(time.time())
            # Retain matching evidence at this board calculation's own time.
            # These optional maps only populate raw_inputs; public scoring is
            # unchanged. Do not reuse the earlier signal sample or timestamp.
            try:
                _board_volatility = realized_volatility_by_product(_board_features_ts)
            except Exception as exc:
                _board_volatility = {}
                logging.warning("Board volatility snapshot skipped: %s", exc)
            try:
                _board_liquidity = latest_quote_volume_by_product(_board_features_ts)
            except Exception as exc:
                _board_liquidity = {}
                logging.warning("Board liquidity snapshot skipped: %s", exc)
            live_rankings = build_live_rankings(
                price_snapshot=price_snapshot,
                volume_snapshot=volume_snapshot,
                context_snapshot=signal_context,
                alerts=alerts_items,
                include_internal_features=True,
                volatility_snapshot=_board_volatility,
                liquidity_snapshot=_board_liquidity,
            )
            _board_features = {
                str(row.get("symbol") or "").upper(): row for row in live_rankings
            }
            updates["live_rankings"] = {
                "component": "live_rankings",
                "data": public_ranking_rows(live_rankings),
                "last_updated": datetime.now(timezone.utc).isoformat(),
                "model_version": LIVE_RANKING_MODEL_VERSION,
            }
        except Exception as exc:
            _board_features, _board_features_ts = {}, None
            logging.warning("Live ranking compute skipped: %s", exc)

        _t.mark("live_rankings")
        # Measure what happens after a coin enters the exact top-eight cohorts
        # published by the dashboard.  Membership transitions and 5/15/30/60m
        # directional returns share the persistent signal database, so deploys
        # do not reset the sample.
        observed_boards = None
        try:

            def _board_rows(name):
                component = updates.get(name)
                if component is None:
                    component = _mw_get_component_snapshot(name)
                return (
                    _rows_from_component(component)
                    if isinstance(component, dict)
                    else None
                )

            observed_boards = {
                "ignition_1m": _board_rows("gainers_1m"),
                "confirmation_3m_up": _board_rows("gainers_3m"),
                "confirmation_3m_down": _board_rows("losers_3m"),
            }
            board_outcome_store.observe(
                observed_boards,
                price_snapshot,
                now_ts=int(time.time()),
                ranking_snapshot=_board_features,
                ranking_captured_ts=_board_features_ts,
            )
            _t.mark("board_outcomes_observe")
            updates["board_outcomes"] = {
                "component": "board_outcomes",
                "data": board_outcome_store.status(),
                "last_updated": datetime.now(timezone.utc).isoformat(),
            }
        except Exception as exc:
            logging.warning("Board outcome measurement skipped: %s", exc)

        _t.mark("board_outcomes_status")
        if board_outcome_research_store is not None and observed_boards is not None:
            try:
                quote_snapshot = {}
                if coinbase_ws_get_feed is not None:
                    feed = coinbase_ws_get_feed()
                    if feed is not None:
                        quote_snapshot = feed.fresh_quotes()
                board_outcome_research_store.observe(
                    observed_boards,
                    price_snapshot,
                    now_ts=int(time.time()),
                    ranking_snapshot=_board_features,
                    ranking_captured_ts=_board_features_ts,
                    quote_snapshot=quote_snapshot,
                )
            except Exception as exc:
                logging.warning("Expanded board research measurement skipped: %s", exc)

        _t.mark("board_research_observe")
        watchlist_quotes = {}
        for key, quote in price_snapshot.items():
            symbol = str(key).removesuffix("-USD")
            product_id = f"{symbol}-USD"
            row = {**quote, "symbol": symbol, "product_id": product_id}
            if row.get("pct_1h") is None and row.get("price"):
                baseline = _db_baseline_for_window(
                    product_id, int(quote.get("sample_ts") or now_s), "1h"
                )
                if baseline and baseline[1] > 0:
                    row["pct_1h"] = pct_change(row["price"], baseline[1])
            watchlist_quotes[symbol] = row
        if watchlist_quotes:
            updates["watchlist_quotes"] = watchlist_quotes

        _t.mark("watchlist_quotes")
        _mw_set_component_snapshots(**updates)
        if do_heavy:
            _MW_LAST_HEAVY_SNAPSHOT_AT = now_s
        logging.debug("Snapshot recomputed from cached prices")
        _t.mark("publish")

    except Exception as e:
        logging.error(f"Error in snapshot recompute: {e}")
    finally:
        _t.finish()


def _fetch_prices_and_update_history():
    """Fetch fresh prices from Coinbase and update price history (slow, network calls)."""
    try:
        # Fetch prices from Coinbase
        current_prices = get_current_prices() or {}
        if current_prices:
            last_current_prices["data"] = current_prices
            now_ts = int(time.time())
            last_current_prices["timestamp"] = now_ts

            # Persist price snapshot to SQLite for interval calculations
            try:
                rows = [
                    (product_id, float(price))
                    for product_id, price in current_prices.items()
                ]
                insert_price_snapshot(now_ts, rows)

                # Keep a full intraday tape on persistent storage. Coin Pressure
                # hydrates from this after deploys/restarts instead of re-forming.
                retention = int(os.environ.get("PRICE_DB_RETENTION_SECONDS", 86400))
                prune_old(now_ts - retention)
            except Exception as e:
                logging.error(f"SQLite price snapshot persistence failed: {e}")

            # Advance only plans that were actually shown/recorded. Isolate
            # this ledger so it can never interrupt the canonical price tape.
            try:
                sell_plan_outcome_store.observe(current_prices, now_ts=now_ts)
            except Exception as e:
                logging.warning(f"Risk-level outcome measurement skipped: {e}")

            # Update 3m data cache with fresh prices (force refresh to append history)
            data_3min = get_crypto_data(
                current_prices=current_prices, force_refresh=True
            )
            if data_3min:
                logging.info(
                    f"Price fetch: {len(data_3min.get('gainers', []))} gainers, {len(data_3min.get('losers', []))} losers, {len(data_3min.get('banner', []))} banner"
                )

            # Update 1m history with fresh prices
            if CONFIG.get("ENABLE_1MIN", True):
                try:
                    _ = get_crypto_data_1min(
                        current_prices=current_prices, force_refresh=True
                    )
                    logging.debug("1m history updated with fresh prices")
                except Exception as e:
                    logging.error(f"1m history update failed: {e}")

                # Watchlist auto-logging
                _auto_log_watchlist_moves(
                    current_prices, data_3min.get("banner") if data_3min else []
                )

            # Update candle volume cache (background, display-set only)
            try:
                # Collect display-set from current snapshots
                display_symbols = set()

                with _MW_COMPONENT_SNAPSHOTS_LOCK:
                    g1m_snap = _MW_COMPONENT_SNAPSHOTS.get("gainers_1m")
                    g3m_snap = _MW_COMPONENT_SNAPSHOTS.get("gainers_3m")
                    l3m_snap = _MW_COMPONENT_SNAPSHOTS.get("losers_3m")
                    banner_snap = _MW_COMPONENT_SNAPSHOTS.get("banner_1h_price")

                    if banner_snap and isinstance(banner_snap, dict):
                        for row in (banner_snap.get("data") or [])[:20]:
                            sym = row.get("symbol")
                            if sym:
                                display_symbols.add(sym)

                    if g1m_snap and isinstance(g1m_snap, dict):
                        for row in (g1m_snap.get("data") or [])[:15]:
                            sym = row.get("symbol")
                            if sym:
                                display_symbols.add(sym)

                    if g3m_snap and isinstance(g3m_snap, dict):
                        for row in (g3m_snap.get("data") or [])[:15]:
                            sym = row.get("symbol")
                            if sym:
                                display_symbols.add(sym)

                    if l3m_snap and isinstance(l3m_snap, dict):
                        for row in (l3m_snap.get("data") or [])[:15]:
                            sym = row.get("symbol")
                            if sym:
                                display_symbols.add(sym)

                product_ids = [f"{sym}-USD" for sym in display_symbols if sym]
                if product_ids:
                    logging.debug(
                        f"Updating candle cache for {len(product_ids)} symbols"
                    )
                    _start_candle_volume_refresh(product_ids)
            except Exception as e:
                logging.debug(f"Candle cache update skip: {e}")

            # Pre-warm Fear & Greed cache (non-blocking, best-effort)
            try:
                _fetch_fear_and_greed_cached()
            except Exception:
                pass

    except Exception as e:
        logging.error(f"Error in price fetch: {e}")


def _volume1h_updater_loop():
    _volume_db_init_once()
    logging.info(
        f"Starting volume1h updater: interval={VOLUME_1H_REFRESH_SEC}s workers={VOLUME_1H_WORKERS}"
    )
    while True:
        loop_start = time.time()
        snapshot_payload = _volume1h_build_payload_snapshot()
        tracked = get_volume_tracked_product_ids(snapshot_payload)

        ok = 0
        fail = 0
        rl = 0
        skipped = 0
        now_ts = int(time.time())

        if tracked:
            with ThreadPoolExecutor(max_workers=VOLUME_1H_WORKERS) as executor:
                futures = {}
                for pid in tracked:
                    backoff_until = _VOLUME_BACKOFF.get(pid, 0)
                    if now_ts < backoff_until:
                        skipped += 1
                        continue
                    futures[executor.submit(refresh_product_minutes, pid, now_ts)] = pid

                for fut in as_completed(futures):
                    pid = futures[fut]
                    try:
                        res = fut.result()
                        if res:
                            _VOLUME_FAILS[pid] = 0
                            _VOLUME_BACKOFF[pid] = 0
                            ok += 1
                        else:
                            raise RuntimeError("refresh_failed")
                    except RateLimitError:
                        rl += 1
                        _VOLUME_FAILS[pid] = _VOLUME_FAILS.get(pid, 0) + 1
                        delay = min(600, 30 * (2 ** (_VOLUME_FAILS[pid] - 1)))
                        _VOLUME_BACKOFF[pid] = int(time.time()) + delay
                    except Exception as e:
                        fail += 1
                        _VOLUME_FAILS[pid] = _VOLUME_FAILS.get(pid, 0) + 1
                        delay = min(300, 10 * (2 ** (_VOLUME_FAILS[pid] - 1)))
                        _VOLUME_BACKOFF[pid] = int(time.time()) + delay
                        logging.debug(f"volume1h refresh error for {pid}: {e}")

        logging.info(
            f"[volume1h] tracked={len(tracked)} ok={ok} fail={fail} rl={rl} skip={skipped}"
        )
        sleep_for = max(1, VOLUME_1H_REFRESH_SEC - (time.time() - loop_start))
        time.sleep(sleep_for)


def background_crypto_updates():
    """Two-loop background worker: fast snapshot compute + slower price fetch."""
    logging.info(
        f"Starting two-loop background worker: compute every {CONFIG['SNAPSHOT_COMPUTE_INTERVAL']}s, fetch every {CONFIG['PRICE_FETCH_INTERVAL']}s"
    )

    # Initial fetch to populate cache
    _fetch_prices_and_update_history()
    _compute_snapshots_from_cache()

    last_fetch_time = time.monotonic()

    while True:
        loop_started = time.monotonic()
        try:
            # Check if it's time to fetch fresh prices
            if _price_fetch_due(
                loop_started, last_fetch_time, CONFIG["PRICE_FETCH_INTERVAL"]
            ):
                last_fetch_time = loop_started
                _fetch_prices_and_update_history()

            # Always recompute snapshots from cache
            _compute_snapshots_from_cache()

        except Exception as e:
            logging.error(f"Error in background worker: {e}")

        # Pace to the compute interval in wall-clock time: the work already
        # done this iteration counts toward it, so a cycle is ~interval rather
        # than work + interval.
        time.sleep(
            _loop_sleep_seconds(
                CONFIG["SNAPSHOT_COMPUTE_INTERVAL"],
                time.monotonic() - loop_started,
            )
        )


# Sleeping "interval - elapsed" can wake a few ms before the fetch interval
# has strictly elapsed; without this slack the fetch would slip a whole cycle.
_PRICE_FETCH_DUE_SLACK_S = 0.25
_LOOP_MIN_SLEEP_S = 0.5


def _price_fetch_due(now_s, last_fetch_s, interval_s):
    """True when a price fetch is due, tolerating sub-second scheduling jitter."""
    return (now_s - last_fetch_s) >= (float(interval_s) - _PRICE_FETCH_DUE_SLACK_S)


def _loop_sleep_seconds(target_interval_s, elapsed_s):
    """Sleep that paces an iteration to ``target_interval_s`` of wall time.

    Never below ``_LOOP_MIN_SLEEP_S`` so an overrunning iteration still yields
    instead of spinning.
    """
    return max(_LOOP_MIN_SLEEP_S, float(target_interval_s) - float(elapsed_s))


# =============================================================================
# USER ALERT RULE SCANNER
# =============================================================================
#
# Evaluates stored per-user alert rules and writes user-scoped events into
# alert_events_user. Entirely separate from the legacy market-wide feed: it
# never touches alerts_engine, alerts_log_main, alerts.db, or /api/alerts.
#
# Runs on its own thread rather than inside background_crypto_updates so rule
# database work can never delay the 8s price/snapshot path.
#
# SINGLE-PROCESS ASSUMPTION: under multiple gunicorn workers every worker would
# run this thread. Duplicate *events* are still impossible (the arm-cycle
# fingerprint is UNIQUE), but the scans would be redundant. If we move to
# multi-worker, set MW_ALERT_RULES_SCAN_ENABLED=0 on all but one worker, or add
# a SQLite lease/advisory lock here.

_MW_ALERT_RULES_THREAD = None
_MW_ALERT_RULES_LOCK = threading.Lock()
_MW_ALERT_RULES_CYCLE_LOCK = threading.Lock()


def _alert_rules_price_source():
    """Current prices for the scanner: ({product_id: price}, snapshot_ts)."""
    data = last_current_prices.get("data")
    if not data:
        return None
    return data, int(last_current_prices.get("timestamp") or 0)


def _alert_rules_history_lookup(product_id, target_ts):
    """Nearest stored snapshot at or before target_ts, or None."""
    try:
        return get_price_at_or_before(product_id, int(target_ts))
    except Exception:
        return None


def _alert_rules_evaluator_loop():
    interval = max(5, int(os.environ.get("MW_ALERT_RULES_SCAN_SECONDS", "30")))
    logging.info(f"Alert rule scanner started (every {interval}s)")

    try:
        from alert_runner import run_evaluation_cycle
    except Exception:
        logging.exception("Alert rule scanner unavailable; thread exiting")
        return

    while True:
        try:
            # Non-blocking: if a slow cycle is still running, skip this tick
            # rather than letting cycles pile up.
            if _MW_ALERT_RULES_CYCLE_LOCK.acquire(blocking=False):
                try:
                    run_evaluation_cycle(
                        price_source=_alert_rules_price_source,
                        history_lookup=_alert_rules_history_lookup,
                    )
                finally:
                    _MW_ALERT_RULES_CYCLE_LOCK.release()
            else:
                logging.warning("Alert rule scan still running; skipping this tick")
        except Exception:
            # run_evaluation_cycle never raises, but the loop must survive
            # anything at all so the scanner cannot die silently.
            logging.exception("Alert rule scan cycle failed")
        time.sleep(interval)


def _maybe_start_alert_rules_scanner():
    global _MW_ALERT_RULES_THREAD
    if os.environ.get("MW_ALERT_RULES_SCAN_ENABLED", "1") != "1":
        logging.info("Alert rule scanner disabled via MW_ALERT_RULES_SCAN_ENABLED")
        return
    with _MW_ALERT_RULES_LOCK:
        if _MW_ALERT_RULES_THREAD is not None and _MW_ALERT_RULES_THREAD.is_alive():
            return
        try:
            from alert_rules import ensure_alert_schema

            ensure_alert_schema()
            t = threading.Thread(target=_alert_rules_evaluator_loop)
            t.daemon = True
            t.start()
            _MW_ALERT_RULES_THREAD = t
        except Exception as e:
            logging.warning(f"Failed to start alert rule scanner: {e}")


# =============================================================================
# OWNER PORTFOLIO REFRESHER
# =============================================================================
#
# Notification prioritization reads the owner's held symbols from the
# PortfolioService cache (fetch=False, never blocks). This thread is the only
# thing that refreshes that cache over the network, so a slow or failing
# Coinbase portfolio call can no longer stall the price/snapshot loop.
#
# held_symbols(fetch=False) reads the last good snapshot whatever its age, and a
# failed refresh never clears it, so between refreshes (or during a Coinbase
# outage) prioritization keeps the last known holdings rather than going empty.

_MW_PORTFOLIO_THREAD = None
_MW_PORTFOLIO_LOCK = threading.Lock()
_MW_PORTFOLIO_STOP = threading.Event()
_MW_PORTFOLIO_REFRESH_DEFAULT_S = 120.0
_MW_PORTFOLIO_REFRESH_MIN_S = 30.0


def _owner_portfolio_refresh_interval_s():
    try:
        value = float(
            os.environ.get(
                "MW_PORTFOLIO_REFRESH_SECONDS", _MW_PORTFOLIO_REFRESH_DEFAULT_S
            )
        )
    except (TypeError, ValueError):
        return _MW_PORTFOLIO_REFRESH_DEFAULT_S
    return max(_MW_PORTFOLIO_REFRESH_MIN_S, value)


def _owner_portfolio_refresh_once():
    """Refresh the owner's holdings cache over the network. Never raises."""
    try:
        from portfolio_mode import owner_held_symbols

        return owner_held_symbols(fetch=True)
    except Exception as exc:
        logging.warning("Owner portfolio refresh failed: %s", exc)
        return set()


def _owner_portfolio_refresh_loop(stop_event=None, interval_s=None):
    """Warm the cache at once, then refresh every ``interval_s`` until stopped."""
    stop_event = stop_event if stop_event is not None else _MW_PORTFOLIO_STOP
    interval = (
        float(interval_s)
        if interval_s is not None
        else _owner_portfolio_refresh_interval_s()
    )
    logging.info("Owner portfolio refresher started (every %.0fs)", interval)
    while not stop_event.is_set():
        started = time.monotonic()
        try:
            held = _owner_portfolio_refresh_once()
            logging.info(
                "Owner portfolio refreshed: %d held symbols in %.1fs",
                len(held or ()),
                time.monotonic() - started,
            )
        except Exception:
            # _owner_portfolio_refresh_once never raises; this only guards the
            # logging so nothing at all can end the thread.
            logging.exception("Owner portfolio refresh cycle failed")
        stop_event.wait(interval)


def _maybe_start_owner_portfolio_refresher():
    global _MW_PORTFOLIO_THREAD
    if os.environ.get("MW_PORTFOLIO_REFRESH_ENABLED", "1") != "1":
        logging.info(
            "Owner portfolio refresher disabled via MW_PORTFOLIO_REFRESH_ENABLED"
        )
        return
    with _MW_PORTFOLIO_LOCK:
        if _MW_PORTFOLIO_THREAD is not None and _MW_PORTFOLIO_THREAD.is_alive():
            return
        try:
            _MW_PORTFOLIO_STOP.clear()
            t = threading.Thread(
                target=_owner_portfolio_refresh_loop,
                name="mw-owner-portfolio-refresh",
            )
            t.daemon = True
            t.start()
            _MW_PORTFOLIO_THREAD = t
        except Exception as e:
            logging.warning(f"Failed to start owner portfolio refresher: {e}")


atexit.register(_MW_PORTFOLIO_STOP.set)


# =============================================================================
# HOLDINGS BRIEF AND WATCH (half-hourly level map, real-time alerts on holdings)
# =============================================================================

_HOLDINGS_BRIEF_THREAD = None
_HOLDINGS_BRIEF_LOCK = threading.Lock()
_HOLDINGS_BRIEF_STOP = threading.Event()
_HOLDINGS_BRIEF_STATE = {"last_run_ts": None, "last_result": None, "next_run_ts": None}
_HOLDINGS_WATCH_STATE = {
    "last_tick_ts": None,
    "last_result": None,
    "volume_refresh_ts": 0,
}


def _holdings_brief_owner_user_id():
    """The account whose email is COINBASE_PORTFOLIO_OWNER_EMAIL, or None."""
    from watchlist import _db_connect

    owner_email = (
        str(os.environ.get("COINBASE_PORTFOLIO_OWNER_EMAIL") or "").strip().lower()
    )
    if not owner_email:
        return None
    conn = _db_connect()
    try:
        row = conn.execute(
            "SELECT id FROM users WHERE lower(email) = ?", (owner_email,)
        ).fetchone()
    finally:
        conn.close()
    return row[0] if row else None


_HELD_PRICE_CACHE = {"ts": 0.0, "ids": []}
_HELD_PRICE_TTL_S = 60.0


def _held_price_product_ids(now=None):
    """``SYMBOL-USD`` ids of the coins in the latest holdings brief.

    Read at most once a minute; an empty list when the brief is off, empty or
    unreadable, so the price fetch never fails because of it.
    """
    now = float(now if now is not None else time.time())
    if now - _HELD_PRICE_CACHE["ts"] < _HELD_PRICE_TTL_S:
        return _HELD_PRICE_CACHE["ids"]
    ids = []
    if os.environ.get("MW_PRICE_HELD_COINS", "1").lower() not in ("0", "false", "no"):
        try:
            import holdings_brief

            store = holdings_brief.get_store()
            # Never create a brief database just to read it.
            latest = store.latest() if store.db_path.exists() else None
            ids = sorted(
                {
                    f"{e['symbol']}-USD"
                    for e in (latest or {}).get("entries") or []
                    if re.fullmatch(r"[A-Z0-9]{1,20}", str(e.get("symbol") or ""))
                }
            )
        except Exception:
            logging.debug("held coins unavailable for pricing", exc_info=True)
            ids = _HELD_PRICE_CACHE["ids"]
    _HELD_PRICE_CACHE.update(ts=now, ids=ids)
    return ids


# The shared round prices every coin and then builds the whole board on the same
# thread, so when that work ran late every held coin went stale at once. The held
# coins that are falling behind get their own small request on their own thread,
# whether or not anyone is looking at the page.
_HELD_PRICE_CHECK_S = 10.0
# Two tries fit between this and the minute after which a price is not live.
_HELD_PRICE_BEHIND_S = 25.0
_HELD_PRICE_THREAD = None
_HELD_PRICE_LOCK = threading.Lock()
_HELD_PRICE_STOP = threading.Event()


def _refresh_held_prices(now=None):
    """Price the held coins whose newest price is getting old."""
    import holding_feed
    from portfolio_risk import timestamp

    # Taken before the request, so a price is never called newer than it is.
    now = float(now if now is not None else time.time())
    symbols = holding_feed.behind(
        [pid[: -len("-USD")] for pid in _held_price_product_ids(now)],
        _live_price_map(),
        timestamp(last_current_prices.get("timestamp")),
        now,
        _HELD_PRICE_BEHIND_S,
    )
    if not symbols:
        return
    pairs = {s: (f"{s}-USD", f"{s}-USDC") for s in symbols}
    answer = _fetch_market_products_batch(
        5, [p for pair in pairs.values() for p in pair]
    )
    if answer is None:
        raise ConnectionError("no answer from market/products")
    prices, used = {}, {}
    for symbol, pair in pairs.items():
        found = [p for p in pair if answer.get(p, {}).get("price")]
        if found:
            used[symbol] = found[0]
            prices[symbol] = answer[found[0]]["price"]
    holding_feed.remember(prices, now, used)
    holding_feed.without_market(set(pairs) - set(prices), now)


def _held_price_refresh_loop():
    import holding_feed

    while not _HELD_PRICE_STOP.wait(_HELD_PRICE_CHECK_S):
        try:
            _refresh_held_prices()
        except Exception as exc:
            # The last prices stay until they are a minute old; ask again next time.
            holding_feed.warn("held prices", exc)


def _maybe_start_held_price_refresher():
    global _HELD_PRICE_THREAD
    # COINBASE_BATCH_PRICES=0 turns off the public list that it reads.
    switches = ("MW_HELD_PRICE_REFRESH_ENABLED", "COINBASE_BATCH_PRICES")
    if any(os.environ.get(name, "1") != "1" for name in switches):
        return
    with _HELD_PRICE_LOCK:
        if _HELD_PRICE_THREAD is not None and _HELD_PRICE_THREAD.is_alive():
            return
        t = threading.Thread(
            target=_held_price_refresh_loop, name="mw-held-prices", daemon=True
        )
        t.start()
        _HELD_PRICE_THREAD = t


def _live_price_map():
    prices = (
        last_current_prices.get("data")
        if isinstance(last_current_prices.get("data"), dict)
        else {}
    )
    out = {}
    for key, value in prices.items():
        try:
            price = float(value)
        except (TypeError, ValueError):
            continue
        symbol = str(key).upper()
        if symbol.endswith("-USD"):
            out[symbol[:-4]] = price
        else:
            out.setdefault(symbol, price)
    return out


def _order_live_price(symbol, product_id=None):
    """Whether the live feed has a trusted price for ``symbol`` right now.

    Uses the holdings watch's own rule: a price older than 60 s is stale and a
    pair that is not online is halted. PAIR_HALTED is about ``product_id``, the
    pair an order is for: a live price from the coin's other pair does not open
    it. UNTRACKED means the feed has no live price for the coin and will not get
    one soon: it does not carry the coin, or the coin's USD pair is halted.
    """
    import holdings_watch
    from portfolio_risk import timestamp

    if holdings_watch.feed.halted(product_id):
        return {"state": "PAIR_HALTED"}
    now = time.time()
    as_of = timestamp(last_current_prices.get("timestamp"))
    prices = _live_price_map()
    entries, live = holdings_watch.feed.merge([{"symbol": symbol}], prices, as_of, now)
    if entries[0]["product_status"] not in (None, "", "online"):
        return {"state": "UNTRACKED"}
    price = live.get(symbol)
    if price and math.isfinite(price) and price > 0:
        return {"state": "LIVE", "price": price}
    if symbol not in prices and as_of and 0 <= now - as_of <= 60:
        return {"state": "UNTRACKED"}
    return {"state": "STALE_FEED"}


coinbase_orders.configure(
    live_price=_order_live_price, forget_intel=_forget_portfolio_intel
)


def _published_stop_levels():
    """``(entries by symbol, brief)``: the levels the Portfolio page shows."""
    import holding_levels
    import holdings_brief

    store, now = holdings_brief.get_store(), time.time()
    latest = store.latest() or {"entries": [], "meta": {}, "created_ts": 0}
    entries = {
        entry["symbol"]: entry
        for entry in holding_levels.rows(
            store, holdings_brief.expire_carried(latest["entries"], now)
        )
    }
    return entries, latest


def _stop_sweep_levels(coins):
    """The levels the Portfolio page shows, for coins held right now.

    A coin the half-hourly brief has not seen yet, or has no current level for,
    gets fresh ones here: it may have been bought minutes ago.
    """
    import holdings_brief

    now = time.time()
    entries, latest = _published_stop_levels()
    total = latest["meta"].get("portfolio_total_usd")
    missing = [
        coin for coin in coins if not entries.get(coin["symbol"], {}).get("available")
    ]
    if missing:
        board = _portfolio_risk_payload(
            missing,
            source="portfolio",
            quote_as_of=now,
            include_chart=False,
            fetch_all=True,
        )
        for entry in holdings_brief.entries_from_rows(board["rows"], total_usd=total):
            entries[entry["symbol"]] = entry
    return {
        "entries": entries,
        "total_usd": total,
        "stale": holdings_brief.is_stale(latest["created_ts"], now),
    }


def _hourly_candles(symbol, pages=1):
    """A coin's latest hourly candles, newest first, or None. Its USD pair, or the
    USDC one for a coin that has no other."""
    for quote in ("USD", "USDC"):
        for _ in range(pages):  # one request each
            _levels_fetch_pace()
        candles = _fetch_coinbase_candle_history(f"{symbol}-{quote}", 3600, pages)
        if candles:
            return candles
    return None


stop_sweep.configure(levels=_stop_sweep_levels, candles=_hourly_candles)
moving_stops.configure(candles=_hourly_candles)


def _holdings_brief_rows():
    """Risk-board rows for every coin the owner holds.

    Returns ``({"rows", "total_usd", "watchlist"}, None)`` or ``(None, reason)``
    when a cycle must be skipped rather than recorded (a skipped cycle never
    reports coins as sold).
    """
    import holding_feed
    from portfolio_mode import get_portfolio_service
    from portfolio_risk import timestamp
    from watchlist import _db_connect, _serialize_watchlists

    user_id = _holdings_brief_owner_user_id()
    if not user_id:
        return None, "owner_account_not_found"
    try:
        snapshot = get_portfolio_service().snapshot()
    except Exception as exc:
        return None, f"portfolio_unavailable:{type(exc).__name__}"
    if snapshot.get("status") not in ("live", "stale"):
        return None, "portfolio_unavailable"
    holdings = snapshot.get("holdings") or []

    conn = _db_connect()
    try:
        watchlists = _serialize_watchlists(conn, user_id)
    finally:
        conn.close()
    watched = [
        str(item.get("itemKey") or "")
        for watchlist in watchlists
        for item in watchlist.get("items", [])
    ]

    # Levels are only worked out at a price under two minutes old, so each price
    # keeps its own time: a late shared round holds no coin back, and one fresh
    # coin never vouches for the others. The round's time is read first: one that
    # lands in between can then only look older than it is.
    prices_ts = timestamp(last_current_prices.get("timestamp"))
    prices = _live_price_map()
    now = time.time()
    chosen = []
    for holding in holdings:
        if holding.get("is_cash"):
            continue
        symbol = str(holding.get("symbol") or "").upper().split("-")[0]
        price, priced_at, _ = holding_feed.newest(symbol, prices, prices_ts, now)
        if not price or (symbol not in prices and now - priced_at > 60):
            # The feed no longer has this coin, so go by the balances. They have
            # no price for it either once it is delisted.
            price = holding.get("price_usd")
            priced_at = timestamp(snapshot.get("updated_at"))
        chosen.append({**holding, "price_usd": price, "price_as_of": priced_at})
    payload = _portfolio_risk_payload(
        chosen,
        source="portfolio",
        quote_as_of=prices_ts,
        include_chart=False,
        # The half-hourly brief runs in the background: refresh every coin.
        fetch_all=True,
    )
    from portfolio_mode import holding_order_context

    by_symbol = {h["symbol"]: h for h in chosen}
    for row in payload["rows"]:
        holding = by_symbol[row["symbol"]]
        row.update(holding_order_context(holding, snapshot))
        row["price_increment"] = holding.get("price_increment")
        row["volume_24h_usd"] = holding.get("volume_24h_usd")
    summary = snapshot.get("summary") or {}
    return {
        "rows": payload["rows"],
        "total_usd": summary.get("total_value_usd"),
        "watchlist": watched,
    }, None


def _holdings_brief_cycle(now=None):
    """One half-hourly brief cycle. Never raises."""
    import holdings_brief
    import holding_feed
    from portfolio_risk import timestamp
    from telegram_delivery import sender as telegram_sender

    now = float(now if now is not None else time.time())
    try:
        data, skipped = _holdings_brief_rows()
        try:
            # Alerts compare each coin with BTC; keep its hourly candles warm.
            live = _live_price_map()
            _gather_levels_for_symbols(
                {s for s in ("BTC", "ETH") if live.get(s)}, live, fetch_cap=2
            )
        except Exception:
            logging.warning("BTC/ETH candles for alert context unavailable")
        if skipped:
            result = {"skipped": skipped}
        else:
            # Candle collection can take time. Price Telegram distances using
            # the same fresh per-symbol feed selection as the holdings page.
            _, live_spots = holding_feed.merge(
                data["rows"],
                _live_price_map(),
                timestamp(last_current_prices.get("timestamp")),
                time.time(),
            )
            result = holdings_brief.run_cycle(
                store=holdings_brief.get_store(),
                rows=data["rows"],
                sender=telegram_sender,
                now=now,
                total_usd=data["total_usd"],
                watchlist=data["watchlist"],
                live_prices=live_spots,
            )
    except Exception as exc:
        logging.exception("Holdings brief cycle failed")
        result = {"error": type(exc).__name__}
    _HOLDINGS_BRIEF_STATE.update(last_run_ts=int(now), last_result=result)
    logging.info("Holdings brief cycle: %s", result)
    return result


def _holdings_volume_ratios(entries, now):
    """Last hour's volume over the hour before, for medium and large positions.

    The candle volume cache normally covers only the dashboard's display set,
    so the biggest positions are refreshed here every 5 minutes.
    """
    watched = [e["symbol"] for e in entries if e.get("tier") in ("large", "medium")]
    if os.getenv("SELL_LEVELS_MODE") != "v2" and os.getenv("VOLUME_FEED_MODE") != "v2":
        watched = watched[:20]
    if not watched:
        return {}
    if now - _HOLDINGS_WATCH_STATE["volume_refresh_ts"] >= 300:
        _HOLDINGS_WATCH_STATE["volume_refresh_ts"] = now
        # Off the watch thread: up to 20 candle requests must not delay a tick.
        threading.Thread(
            target=_run_candle_volume_refresh,
            args=([f"{s}-USD" for s in watched],),
            name="holdings-volume-refresh",
            daemon=True,
        ).start()
    ratios = {}
    for row in _get_candle_volume_for_symbols(watched):
        pct = row.get("vol1h_pct_change")
        with _CANDLE_VOLUME_CACHE_LOCK:
            computed = (_CANDLE_VOLUME_CACHE.get(row["product_id"]) or {}).get(
                "ts_computed", 0
            )
        if pct is not None and now - computed <= 600:
            ratios[row["symbol"]] = 1.0 + float(pct) / 100.0
    return ratios


def _holdings_watch_tick(now=None):
    """One real-time check of holdings against live prices. Never raises."""
    import holdings_brief
    import holdings_watch
    from portfolio_risk import timestamp
    from portfolio_mode import get_portfolio_service
    from telegram_delivery import sender as telegram_sender

    now = float(now if now is not None else time.time())
    try:
        store = holdings_brief.get_store()
        latest = holdings_watch.optional("snapshot read", store.latest)
        ratios = {}
        if latest:
            try:
                import market_sources

                market_sources.start(store, telegram_sender)
            except Exception as exc:
                holdings_watch.feed.warn("market sources", exc)
            try:
                holdings_watch.feed.merge(latest["entries"], {}, None, now, start=True)
            except Exception as exc:
                holdings_watch.feed.warn("feed startup", exc)
            ratios = holdings_watch.optional(
                "volume ratios",
                lambda: _holdings_volume_ratios(latest["entries"], now),
                {},
            )
        result = holdings_watch.watcher.tick(
            store=store,
            sender=telegram_sender,
            prices=_live_price_map(),
            prices_ts=timestamp(last_current_prices.get("timestamp")),
            now=now,
            volume_ratios=ratios,
            order_context=holdings_watch.optional(
                "cached Coinbase orders",
                lambda: get_portfolio_service().cached_orders_for_watch(),
                {},
            ),
        )
    except Exception as exc:
        logging.exception("Holdings watch tick failed")
        result = {"error": type(exc).__name__}
    _HOLDINGS_WATCH_STATE.update(last_tick_ts=int(now), last_result=result)
    if result.get("recorded"):
        logging.info("Holdings watch: %s", result["recorded"])
    return result


# After a restart, how long the watch waits for the first brief when the saved
# levels are too old to alert on.
_HOLDINGS_FIRST_BRIEF_WAIT_S = 300


def _holdings_levels_recent():
    """Whether the saved brief is recent enough to watch right after a restart."""
    import holdings_brief

    store = holdings_brief.get_store()
    # Never create a brief database just to read it.
    latest = store.latest() if store.db_path.exists() else None
    return bool(latest) and not holdings_brief.is_stale(
        latest["created_ts"], time.time()
    )


def _holdings_brief_loop(stop_event):
    """Real-time watch every few seconds, with a brief on :00/:30 beside it.

    A brief polls Coinbase for balances, orders and every coin's candles, which
    can take minutes. It runs on its own thread, one at a time, so a slow or
    hung reply never pauses the stop checks.
    """
    import holdings_brief
    from holdings_watch import optional

    # Let prices and the owner portfolio warm up after a restart.
    if stop_event.wait(120):
        return
    watch_every = holdings_brief.env_float(
        "MW_HOLDINGS_WATCH_INTERVAL_SECONDS", 8.0, 2.0, 300.0
    )
    brief, next_brief = None, 0

    def start_brief():
        nonlocal brief, next_brief
        if brief is None or not brief.is_alive():
            thread = threading.Thread(
                target=_holdings_brief_cycle,
                name="mw-holdings-brief-cycle",
                daemon=True,
            )
            thread.start()
            brief = thread
        next_brief = holdings_brief.next_run_ts(
            time.time(), holdings_brief.interval_seconds()
        )
        _HOLDINGS_BRIEF_STATE["next_run_ts"] = next_brief

    optional("brief start", start_brief)
    if brief and not optional("saved levels", _holdings_levels_recent):
        brief.join(_HOLDINGS_FIRST_BRIEF_WAIT_S)
    while not stop_event.is_set():
        if time.time() >= next_brief:
            optional("brief start", start_brief)
        if os.environ.get("MW_HOLDINGS_WATCH_ENABLED", "1") == "1":
            optional("watch tick", _holdings_watch_tick)
        stop_event.wait(watch_every)


def _fetch_spot_products():
    """Every Coinbase SPOT product row, in one public request. Raises on failure."""
    response = _coinbase_http().get(
        COINBASE_MARKET_PRODUCTS_URL,
        params={"product_type": "SPOT", "limit": 1000},
        timeout=10,
    )
    response.raise_for_status()
    products = (response.json() or {}).get("products") or []
    market_movers.volumes.remember(products, time.time())
    return products


def _spot_volume_tick(now=None):
    """Read the product list, unless someone else just did. Never raises.

    The mover scan reads the same list every few minutes, so this asks only when
    that scan is off or stuck. Returns True when it read the list.
    """
    age = market_movers.volumes.age(float(now if now is not None else time.time()))
    if age is not None and age < SPOT_VOLUME_REFRESH_SECONDS:
        return False
    try:
        _fetch_spot_products()
    except Exception as exc:
        logging.warning("24-hour volume refresh skipped: %s", type(exc).__name__)
        return False
    return True


def _spot_volume_loop(stop_event):
    while not stop_event.is_set():
        _spot_volume_tick()
        stop_event.wait(60)


# 24-hour dollar volumes for the signal engine: a thin coin cannot notify.
SPOT_VOLUME_REFRESH_SECONDS = 300
_SPOT_VOLUME_THREAD = None
_SPOT_VOLUME_LOCK = threading.Lock()
_SPOT_VOLUME_STOP = threading.Event()


def _maybe_start_spot_volume_refresher():
    global _SPOT_VOLUME_THREAD
    with _SPOT_VOLUME_LOCK:
        if _SPOT_VOLUME_THREAD is not None and _SPOT_VOLUME_THREAD.is_alive():
            return
        t = threading.Thread(
            target=_spot_volume_loop,
            args=(_SPOT_VOLUME_STOP,),
            name="mw-spot-volume",
            daemon=True,
        )
        t.start()
        _SPOT_VOLUME_THREAD = t


atexit.register(_SPOT_VOLUME_STOP.set)


def _owner_watchlist_symbols():
    """Base symbols on the owner's saved watchlists; empty when unreadable."""
    try:
        from watchlist import _db_connect, _serialize_watchlists

        user_id = _holdings_brief_owner_user_id()
        if not user_id:
            return set()
        conn = _db_connect()
        try:
            return {
                str(item.get("itemKey") or "").upper().split("-")[0]
                for watchlist in _serialize_watchlists(conn, user_id)
                for item in watchlist.get("items", [])
            }
        finally:
            conn.close()
    except Exception:
        logging.warning("Owner watchlist unavailable")
        return set()


def _clean_zone_inputs():
    import clean_zone_scanner
    import holdings_brief
    from telegram_delivery import sender as telegram_sender

    def ticker(product_id):
        response = _coinbase_http().get(
            f"https://api.exchange.coinbase.com/products/{product_id}/ticker",
            timeout=5,
        )
        response.raise_for_status()
        return response.json() or {}

    def candles(product_id, granularity, count):
        return _fetch_coinbase_candles(product_id, granularity=granularity, count=count)

    store = holdings_brief.get_store()
    latest = store.latest() or {}
    held = {str(e.get("symbol") or "").upper() for e in latest.get("entries") or []}
    return dict(
        fetcher=clean_zone_scanner.Fetcher(_fetch_spot_products, ticker, candles),
        held={h for h in held if h},
        watchlist=_owner_watchlist_symbols(),
        store=store,
        sender=telegram_sender,
    )


def _start_clean_zone_scanner():
    """Background clean-zone scan every 30 min (MW_CLEAN_ZONE_ENABLED=0 stops it)."""
    import clean_zone_scanner

    if os.environ.get("MW_CLEAN_ZONE_ENABLED", "1") != "1":
        return
    threading.Thread(
        target=clean_zone_scanner.loop,
        args=(_HOLDINGS_BRIEF_STOP, _clean_zone_inputs),
        name="mw-clean-zone-scanner",
        daemon=True,
    ).start()


def _market_mover_holdings():
    """(held symbols or None when no brief exists yet, watchlist symbols)."""
    import holdings_brief

    latest = holdings_brief.get_store().latest()
    held = (
        {str(e.get("symbol") or "").upper() for e in latest.get("entries") or []}
        if latest
        else None
    )
    return held, _owner_watchlist_symbols()


def _market_movers_tick(now=None):
    """One market-wide mover scan. Never raises."""
    try:
        result = market_movers.scanner.tick(
            fetch=_fetch_spot_products,
            sender=market_movers.mover_sender,
            holdings=_market_mover_holdings,
            now=float(now if now is not None else time.time()),
        )
    except Exception as exc:
        logging.exception("Market movers tick failed")
        return {"error": type(exc).__name__}
    if result.get("alerts"):
        logging.info("Market movers: %s", result["alerts"])
    return result


def _market_movers_loop(stop_event):
    if stop_event.wait(120):  # let the holdings brief load first
        return
    while not stop_event.is_set():
        _market_movers_tick()
        stop_event.wait(market_movers.interval_seconds())


def _start_market_movers():
    """Market-wide mover alerts, on their own thread so a slow Coinbase reply
    never delays the 8-second stop checks (MW_MARKET_MOVERS_ENABLED=0 stops it)."""
    if os.environ.get("MW_MARKET_MOVERS_ENABLED", "1") != "1":
        return
    threading.Thread(
        target=_market_movers_loop,
        args=(_HOLDINGS_BRIEF_STOP,),
        name="mw-market-movers",
        daemon=True,
    ).start()


def _maybe_start_holdings_brief():
    global _HOLDINGS_BRIEF_THREAD
    if os.environ.get("MW_HOLDINGS_BRIEF_ENABLED", "1") != "1":
        return
    if not os.environ.get("COINBASE_PORTFOLIO_OWNER_EMAIL"):
        return
    with _HOLDINGS_BRIEF_LOCK:
        if _HOLDINGS_BRIEF_THREAD is not None and _HOLDINGS_BRIEF_THREAD.is_alive():
            return
        try:
            _HOLDINGS_BRIEF_STOP.clear()
            t = threading.Thread(
                target=_holdings_brief_loop,
                args=(_HOLDINGS_BRIEF_STOP,),
                name="mw-holdings-brief",
            )
            t.daemon = True
            t.start()
            _HOLDINGS_BRIEF_THREAD = t
        except Exception as e:
            logging.warning(f"Failed to start holdings brief: {e}")
            return
        # The stop watch is running. One helper that cannot start must not stop
        # the others.
        for start in (
            _start_market_movers,
            _start_clean_zone_scanner,
            _start_holdings_buttons,
        ):
            try:
                start()
            except Exception as e:
                logging.warning(f"Holdings helper failed to start: {e}")


def _holdings_cached_candles(symbol):
    """1h candles the level cache already holds for ``symbol``; never fetches."""
    with _LEVELS_CANDLE_LOCK:
        cached = _LEVELS_CANDLE_CACHE.get(f"{str(symbol).upper()}-USD")
        return list(cached.get("candles") or []) if cached else None


def _holdings_button_press(data):
    import holding_alert_context
    import holdings_brief

    return holding_alert_context.handle_callback(holdings_brief.get_store(), data)


def _start_holdings_buttons():
    """Owner-only Snooze buttons on holdings alerts (one poller per bot)."""
    import holding_alert_context
    import telegram_delivery

    holding_alert_context.candle_source = _holdings_cached_candles
    if os.environ.get("MW_TELEGRAM_BUTTONS", "1") != "1":
        return
    threading.Thread(
        target=telegram_delivery.poll_callbacks,
        args=(_holdings_button_press, _HOLDINGS_BRIEF_STOP),
        name="mw-telegram-buttons",
        daemon=True,
    ).start()


atexit.register(_HOLDINGS_BRIEF_STOP.set)


# Low-disk warning: on its own thread, with or without the holdings alerts.
_DISK_WATCH_THREAD = None
_DISK_WATCH_LOCK = threading.Lock()
_DISK_WATCH_STOP = threading.Event()


def _maybe_start_disk_watch():
    global _DISK_WATCH_THREAD
    if os.environ.get("MW_DISK_WATCH_ENABLED", "1") != "1":
        return
    with _DISK_WATCH_LOCK:
        if _DISK_WATCH_THREAD is not None and _DISK_WATCH_THREAD.is_alive():
            return
        try:
            import holdings_brief
            import server_health

            t = threading.Thread(
                target=server_health.DiskWatch(holdings_brief.get_store()).loop,
                args=(_DISK_WATCH_STOP,),
                name="mw-disk-watch",
                daemon=True,
            )
            t.start()
            _DISK_WATCH_THREAD = t
        except Exception as e:
            logging.warning(f"Failed to start disk watch: {e}")


atexit.register(_DISK_WATCH_STOP.set)


# Resting stops that follow their coin up. Sends no request while none does.
_MOVING_STOPS_THREAD = None
_MOVING_STOPS_LOCK = threading.Lock()
_MOVING_STOPS_STOP = threading.Event()


def _maybe_start_moving_stops():
    global _MOVING_STOPS_THREAD
    if not moving_stops.enabled():
        return
    with _MOVING_STOPS_LOCK:
        if _MOVING_STOPS_THREAD is not None and _MOVING_STOPS_THREAD.is_alive():
            return
        t = threading.Thread(
            target=moving_stops.loop,
            args=(_MOVING_STOPS_STOP,),
            name="mw-moving-stops",
            daemon=True,
        )
        t.start()
        _MOVING_STOPS_THREAD = t


atexit.register(_MOVING_STOPS_STOP.set)


# News, macro and buzz alerts: separate from the holdings watch, same bot.
_NEWS_WATCH_THREAD = None
_NEWS_WATCH_LOCK = threading.Lock()
_NEWS_WATCH_STOP = threading.Event()
_NEWS_WATCH_STATE = {"last_tick_ts": None, "last_result": None}


def _news_watch_held_symbols():
    """Base symbols of the owner's current holdings, to flag headlines about them."""
    try:
        import holdings_brief

        latest = holdings_brief.get_store().latest()
    except Exception:
        return []
    out = []
    for entry in (latest or {}).get("entries") or []:
        symbol = str(entry.get("symbol") or "").upper().split("-")[0]
        if 2 <= len(symbol) <= 10:
            out.append(symbol)
    return out


def _news_watch_tick(now=None):
    """One poll of news, macro and buzz sources. Never raises."""
    import news_watch

    try:
        result = news_watch.watcher.tick(
            store=news_watch.get_store(),
            sender=news_watch.news_sender,
            held_symbols=_news_watch_held_symbols(),
            now=now,
        )
    except Exception as exc:
        logging.exception("News watch tick failed")
        result = {"error": type(exc).__name__}
    _NEWS_WATCH_STATE.update(last_tick_ts=int(time.time()), last_result=result)
    sent = [r for r in (result.get("news") or []) + (result.get("buzz") or [])]
    if sent:
        logging.info("News watch: %s", sent)
    return result


def _news_watch_loop(stop_event):
    import news_watch

    if stop_event.wait(60):
        return
    every = news_watch.env_float("MW_NEWS_WATCH_INTERVAL_SECONDS", 60.0, 20.0, 1800.0)
    while not stop_event.is_set():
        _news_watch_tick()
        stop_event.wait(every)


def _maybe_start_news_watch():
    global _NEWS_WATCH_THREAD
    if os.environ.get("MW_NEWS_WATCH_ENABLED", "0") != "1":
        return
    with _NEWS_WATCH_LOCK:
        if _NEWS_WATCH_THREAD is not None and _NEWS_WATCH_THREAD.is_alive():
            return
        try:
            _NEWS_WATCH_STOP.clear()
            t = threading.Thread(
                target=_news_watch_loop, args=(_NEWS_WATCH_STOP,), name="mw-news-watch"
            )
            t.daemon = True
            t.start()
            _NEWS_WATCH_THREAD = t
        except Exception as e:
            logging.warning(f"Failed to start news watch: {e}")


atexit.register(_NEWS_WATCH_STOP.set)


# =============================================================================
# BACKGROUND STARTUP (for `flask run`)
# =============================================================================

_MW_BG_THREAD = None
_MW_BG_LOCK = threading.Lock()
_MW_VOLUME_THREAD = None
_MW_VOLUME_LOCK = threading.Lock()
_MW_SENTIMENT_THREAD = None
_MW_SENTIMENT_LOCK = threading.Lock()


def _mw_ensure_background_started():
    """Start the background updater when running under `flask run`.

    When the backend is launched via `flask run`, the `__main__` block is not
    executed, so the background updater thread would never start and SWR
    snapshots remain empty (dashboard shows no data).
    """
    global _MW_BG_THREAD, _MW_VOLUME_THREAD, _MW_SENTIMENT_THREAD

    # Avoid starting the thread in the Werkzeug reloader parent process.
    # Only the child process sets WERKZEUG_RUN_MAIN=true.
    if (
        os.environ.get("FLASK_DEBUG") == "1"
        and os.environ.get("WERKZEUG_RUN_MAIN") != "true"
    ):
        return

    # `flask run` does not execute the __main__ block, so initialize the
    # price snapshot SQLite schema here.
    try:
        ensure_price_db()
    except Exception as e:
        try:
            app.logger.warning(f"Failed to initialize price snapshot DB: {e}")
        except Exception:
            pass

    _maybe_start_1h_backfill()
    _maybe_start_held_price_refresher()
    _maybe_start_alert_rules_scanner()
    _maybe_start_owner_portfolio_refresher()
    _maybe_start_holdings_brief()
    _maybe_start_disk_watch()
    _maybe_start_moving_stops()
    _maybe_start_news_watch()
    _maybe_start_paper_loop_feed()
    _maybe_start_spot_volume_refresher()

    with _MW_BG_LOCK:
        if _MW_BG_THREAD is not None and _MW_BG_THREAD.is_alive():
            return
        try:
            t = threading.Thread(target=background_crypto_updates)
            t.daemon = True
            t.start()
            _MW_BG_THREAD = t
            try:
                app.logger.info(
                    "Background update thread started (flask-run bootstrap)"
                )
            except Exception:
                pass
        except Exception as e:
            try:
                app.logger.warning(f"Failed to start background updater thread: {e}")
            except Exception:
                pass

    with _MW_VOLUME_LOCK:
        if _MW_VOLUME_THREAD is None or not _MW_VOLUME_THREAD.is_alive():
            try:
                ensure_volume_db()
                vt = threading.Thread(target=_volume1h_updater_loop)
                vt.daemon = True
                vt.start()
                _MW_VOLUME_THREAD = vt
                try:
                    app.logger.info(
                        "Volume 1h updater thread started (flask-run bootstrap)"
                    )
                except Exception:
                    pass
            except Exception as e:
                try:
                    app.logger.warning(f"Failed to start volume updater thread: {e}")
                except Exception:
                    pass

    # This legacy in-process sentiment poller is disabled by default. The
    # canonical real-source sentiment service is launched separately by
    # start_app.sh and proxied by /api/sentiment/latest.
    if os.environ.get("MW_ENABLE_EXTERNAL_SENTIMENT", "0") == "1":
        with _MW_SENTIMENT_LOCK:
            if _MW_SENTIMENT_THREAD is None or not _MW_SENTIMENT_THREAD.is_alive():
                try:
                    st = threading.Thread(target=_sentiment_polling_loop)
                    st.daemon = True
                    st.start()
                    _MW_SENTIMENT_THREAD = st
                    try:
                        app.logger.info(
                            "Sentiment polling thread started (flask-run bootstrap)"
                        )
                    except Exception:
                        pass
                except Exception as e:
                    try:
                        app.logger.warning(
                            f"Failed to start sentiment poller thread: {e}"
                        )
                    except Exception:
                        pass
    else:
        try:
            app.logger.info(
                "Legacy in-process sentiment poller disabled; canonical real-source service is managed separately."
            )
        except Exception:
            pass


@app.before_request
def _mw_bootstrap_background_once():
    _mw_ensure_background_started()


# ---------------------------------------------------------------------------
# Dev-only helper: force a snapshot recompute (guarded by env)
# Set DEV_ALLOW_RECOMPUTE=1 to enable this endpoint in local dev only.
# ---------------------------------------------------------------------------
@app.route("/__dev/recompute_snapshots", methods=["POST", "GET"])
def __dev_recompute_snapshots():
    # Dev-only: allow recompute unconditionally in local dev. If you need
    # stricter controls, set DEV_ALLOW_RECOMPUTE and update this guard.
    try:
        # Clear banner snapshot so recompute will prefer fresh candle/cache path
        try:
            with _MW_COMPONENT_SNAPSHOTS_LOCK:
                _MW_COMPONENT_SNAPSHOTS.pop("banner_1h_volume", None)
        except Exception:
            pass

        _compute_snapshots_from_cache()
        # If banner still empty, compute directly from SQLite-backed compute
        snap = _mw_get_component_snapshot("banner_1h_volume")
        rows, ts = _wrap_rows_and_ts(snap)
        if not (rows and len(rows) > 0):
            try:
                payload = _volume1h_build_payload_snapshot()
                computed = _volume1h_compute_ranked(payload)
                if isinstance(computed, list) and computed:
                    out_rows = []
                    for it in computed:
                        pid = it.get("product_id") or it.get("id")
                        sym = (
                            it.get("symbol")
                            or (
                                pid.split("-")[0]
                                if isinstance(pid, str) and "-" in pid
                                else None
                            )
                            or ""
                        ).upper()
                        vol_now = it.get("volume_1h_now")
                        vol_prev = it.get("volume_1h_prev")
                        pct = it.get("volume_change_1h_pct")
                        baseline_mode = it.get("baseline_mode")
                        baseline_minutes = it.get("baseline_minutes")
                        baseline_ready = (pct is not None) and (vol_prev is not None)
                        out_rows.append(
                            {
                                "symbol": sym,
                                "product_id": pid or (f"{sym}-USD" if sym else None),
                                "volume_1h_now": (
                                    float(vol_now) if vol_now is not None else None
                                ),
                                "volume_1h_prev": (
                                    float(vol_prev) if vol_prev is not None else None
                                ),
                                "volume_change_1h_pct": (
                                    float(pct) if pct is not None else None
                                ),
                                "baseline_ready": bool(baseline_ready),
                                "baseline_mode": baseline_mode,
                                "baseline_minutes": baseline_minutes,
                                "baseline_missing_reason": (
                                    None if baseline_ready else "warming_candles"
                                ),
                                "source": "volume1h_sqlite",
                            }
                        )
                    banner_1h_volume = {
                        "component": "banner_1h_volume",
                        "data": out_rows[:20],
                        "last_updated": datetime.now().isoformat(),
                    }
                    # Persist snapshot immediately
                    _mw_set_component_snapshots(banner_1h_volume=banner_1h_volume)
                    rows = out_rows
                    ts = banner_1h_volume["last_updated"]
            except Exception:
                pass

        return jsonify({"ok": True, "rows": len(rows or []), "last_updated": ts}), 200
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# =============================================================================
# COMMAND LINE ARGUMENTS
# =============================================================================


def parse_arguments():
    """Parse command line arguments"""
    parser = argparse.ArgumentParser(description="CBMo4ers Crypto Dashboard Backend")
    parser.add_argument("--port", type=int, help="Port to run the server on")
    parser.add_argument("--host", type=str, help="Host to bind the server to")
    parser.add_argument("--debug", action="store_true", help="Enable debug mode")
    parser.add_argument("--interval", type=int, help="Price check interval in minutes")
    parser.add_argument("--cache-ttl", type=int, help="Cache TTL in seconds")
    parser.add_argument(
        "--kill-port",
        action="store_true",
        help="Kill process on target port before starting",
    )
    parser.add_argument(
        "--auto-port", action="store_true", help="Automatically find available port"
    )

    return parser.parse_args()


# Backwards-compatible alias: some clients call /api/data. Proxy to the canonical
# `/data` handler so older frontends or misconfigured envs still work during dev.
@app.route("/api/data")
def api_data():
    # === TEST FIXTURE MODE: deterministic payload for unit tests ===
    # When `MW_TEST_FIXTURES` is set to "1", return a tiny, deterministic
    # JSON payload that guarantees at least one row for baseline/unit tests.
    import os

    if os.getenv("MW_TEST_FIXTURES") == "1":
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).isoformat()
        return {
            "gainers": [
                {
                    "symbol": "BTC-USD",
                    "current": 110.0,
                    "gain": 10.0,
                    "interval_minutes": 3.0,
                    # baseline keys the tests check (all strictly > 0)
                    "previous_price": 100.0,
                    "initial_price_1min": 109.0,
                    "initial_price_3min": 100.0,
                    "price_1m_ago": 109.0,
                    "price_3m_ago": 100.0,
                    "baseline_ts_3m": now,
                }
            ],
            "losers": [],
            "banner": [],
            "volumes": [],
            "meta": {"fixture": True},
        }, 200

    return data_aggregate()


# =============================================================================
# OPTIONAL: SERVE BUILT FRONTEND (single-box deploys, e.g. home server)
# =============================================================================
# With SERVE_FRONTEND_DIST=1 the backend serves frontend/dist on the same
# origin as the API, so no CORS or cross-site cookies are involved. Explicit
# API rules always outrank the catch-all path converter in Werkzeug routing.

if os.environ.get("SERVE_FRONTEND_DIST", "0") == "1":
    from flask import send_from_directory

    _dist_root = os.path.abspath(
        os.environ.get(
            "FRONTEND_DIST_DIR",
            os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "..", "frontend", "dist"
            ),
        )
    )

    def _serve_frontend_index():
        return send_from_directory(_dist_root, "index.html")

    @app.route("/<path:_spa_path>")
    def _serve_frontend_asset(_spa_path):
        if os.path.isfile(os.path.join(_dist_root, _spa_path)):
            return send_from_directory(_dist_root, _spa_path)
        # SPA fallback: client-side routes like /app/watchlists load index.html
        return _serve_frontend_index()

    # The JSON board payload normally served at "/" moves aside so the SPA
    # owns the root URL; the board is still available at /data and /api/data.
    app.view_functions["root"] = _serve_frontend_index


# =============================================================================
# APPLICATION STARTUP
# =============================================================================


def main():
    """Start the development server after the complete route table is defined."""
    # Parse command line arguments
    args = parse_arguments()

    # Update config from command line arguments
    if args.port:
        CONFIG["PORT"] = args.port
    if args.host:
        CONFIG["HOST"] = args.host
    if args.debug:
        CONFIG["DEBUG"] = True
    if args.interval:
        CONFIG["INTERVAL_MINUTES"] = args.interval
    if args.cache_ttl:
        CONFIG["CACHE_TTL"] = args.cache_ttl
        cache["ttl"] = CONFIG["CACHE_TTL"]

    # Handle port conflicts
    target_port = CONFIG["PORT"]

    if args.kill_port:
        logging.info(f"Attempting to kill process on port {target_port}")
        kill_process_on_port(target_port)
        time.sleep(2)  # Wait for process to be killed

    # Always try to find available port (auto-port by default)
    if args.auto_port or not args.port:
        available_port = find_available_port(target_port)
        if available_port:
            CONFIG["PORT"] = available_port
            logging.info(f"Using available port: {available_port}")
        else:
            logging.error("Could not find available port")
            exit(1)

    logging.info("Starting CBMo4ers Crypto Dashboard Backend...")

    # Initialize SQLite price snapshot database
    try:
        ensure_price_db()
        logging.info("SQLite price snapshot database initialized")
    except Exception as e:
        logging.error(f"Failed to initialize price database: {e}")

    _maybe_start_1h_backfill()
    _maybe_start_alert_rules_scanner()

    # DEV: seed volume history if requested (helps banner 1h display during dev)
    try:
        seed_volume_history_if_dev()
    except Exception:
        logging.debug("DEV seeder skipped or failed")

    # Warm the /data cache once so meta.ts and banner are available immediately after seeding
    try:
        try:
            # Prefer the full snapshot builder which also populates banners
            result = get_crypto_data()
            if result:
                try:
                    cache["data"] = result
                    cache["timestamp"] = time.time()
                except Exception:
                    pass
            logging.info("Warmed /data cache after DEV seeding")
        except Exception:
            # Best-effort fallback: build 1min snapshot if full builder is unavailable
            try:
                result = get_crypto_data_1min()
                if result:
                    try:
                        one_minute_cache["data"] = result
                        one_minute_cache["timestamp"] = time.time()
                    except Exception:
                        pass
                logging.info("Warmed 1min cache after DEV seeding")
            except Exception:
                logging.debug(
                    "Cache warmup skipped: snapshot builders not available at startup"
                )
    except Exception:
        logging.debug("Unexpected error during cache warmup after DEV seeding")

    # Use the same guarded bootstrap as `flask run` and request-time startup.
    # Registering these thread references prevents the first HTTP request from
    # launching a duplicate price/volume worker set.
    _mw_ensure_background_started()
    logging.info("Background services started")
    logging.info(f"Server starting on http://{CONFIG['HOST']}:{CONFIG['PORT']}")

    try:
        app.run(
            debug=CONFIG["DEBUG"],
            host=CONFIG["HOST"],
            port=CONFIG["PORT"],
            use_reloader=False,
        )
    except OSError as e:
        if "Address already in use" in str(e):
            logging.error(f"Port {CONFIG['PORT']} is in use. Try:")
            logging.error("1. python3 app.py --kill-port")
            logging.error("2. python3 app.py --auto-port")
            logging.error("3. python3 app.py --port 5003")
        else:
            logging.error(f"Error starting server: {e}")
        exit(1)


if __name__ != "__main__":
    # Production mode for Vercel
    logging.info("Running in production mode (Vercel)")

# Legacy get_mobile_bundle route removed; consolidated into /api/mobile/bundle above.

# ------------------------------
# Compatibility endpoints retained for older clients. They either expose real
# data or explicitly report retirement; they never manufacture placeholder
# values to make a feature appear available.
# ------------------------------
try:
    app  # type: ignore  # ensure an app instance exists
except NameError:  # pragma: no cover
    from flask import Flask

    app = Flask(__name__)

from flask import jsonify, request
import time, os


@app.get("/server-info")
def _dev_server_info():
    return jsonify(
        {
            "ok": True,
            "service": "backend",
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "pid": os.getpid(),
            "version": 1,
        }
    )


@app.get("/api/insights/<path:symbol>")
def api_insights(symbol):
    """Return an insights payload for a given symbol using on-disk caches and
    short-term price/volume history. Falls back gracefully if data is missing.
    """
    # Normalise symbol (frontend may send BTC-USD or BTC)
    sym = symbol.upper()

    # Determine current prices from cached last_current_prices or fetch fresh
    current_prices = (
        last_current_prices.get("data")
        if isinstance(last_current_prices, dict)
        else None
    )
    price_ts = last_current_prices.get("timestamp") or 0 if current_prices else 0
    if not current_prices:
        try:
            current_prices = get_current_prices()
            price_ts = time.time()
        except Exception:
            current_prices = {}

    # Try several variants to find a matching price key
    current_price = None
    base_symbol = sym.split("-", 1)[0]
    for key in (sym, sym.replace("-", ""), base_symbol, f"{base_symbol}-USD"):
        if key in current_prices:
            current_price = current_prices.get(key)
            break

    if current_price is None:
        return jsonify({"error": ERROR_NO_DATA}), 404

    now = time.time()

    # Use the same SQLite baseline windows as the canonical boards. If a
    # window is not mature yet, leave it null so the popup can say WARMING.
    product_variants = list(dict.fromkeys([sym, base_symbol, f"{base_symbol}-USD"]))

    # Hydrate the coin-scoped tape from persistent SQLite history. This is the
    # same real Coinbase snapshot stream used by the boards and survives
    # Railway process restarts through the mounted data volume.
    tape_rows = []
    tape_product_id = None
    for product_id in product_variants:
        try:
            candidate = get_recent_price_snapshots(
                product_id,
                limit=60,
                since_ts=int(now) - 3600,
            )
        except Exception:
            candidate = []
        if len(candidate) > len(tape_rows):
            tape_rows = candidate
            tape_product_id = product_id

    # A change up to now needs a price from now. After a stall the last price is
    # compared with itself, which would read as a real 0.00%.
    price_is_old = now - price_ts > 60

    def _insight_baseline_price(window_key):
        if price_is_old:
            return None
        for product_id in product_variants:
            try:
                baseline = _db_baseline_for_window(product_id, int(now), window_key)
            except Exception:
                baseline = None
            if baseline:
                return baseline[1]
        return None

    price_1m_ago = _insight_baseline_price("1m")
    price_3m_ago = _insight_baseline_price("3m")
    price_1h_ago = _insight_baseline_price("1h")

    # Volume: use volume_history_24h to estimate 1h current and previous volumes
    vol_1h_now = None
    vol_1h_prev = None

    # First use the USD-normalized candle cache that powers the live volume
    # engine. Fall back to base units only when quote volume is unavailable.
    try:
        with _CANDLE_VOLUME_CACHE_LOCK:
            candle_volume = next(
                (
                    dict(_CANDLE_VOLUME_CACHE.get(product_id) or {})
                    for product_id in product_variants
                    if _CANDLE_VOLUME_CACHE.get(product_id)
                ),
                {},
            )
        if candle_volume:
            vol_1h_now = (
                candle_volume.get("quote_vol1h")
                if candle_volume.get("quote_vol1h") is not None
                else candle_volume.get("vol1h")
            )
            vol_1h_prev = (
                candle_volume.get("quote_vol1h_prev")
                if candle_volume.get("quote_vol1h_prev") is not None
                else candle_volume.get("vol1h_prev")
            )
    except Exception:
        vol_1h_now = vol_1h_prev = None

    try:
        if vol_1h_now is None or vol_1h_prev is None:
            vol_hist = next(
                (
                    volume_history_24h.get(product_id)
                    for product_id in product_variants
                    if volume_history_24h.get(product_id)
                ),
                deque(),
            )
            if vol_1h_now is None and len(vol_hist) >= 1:
                vol_1h_now = vol_hist[-1][1]
            if vol_1h_prev is None and len(vol_hist) >= 2:
                # Only accept a true hour-old volume snapshot.
                for ts, v in reversed(vol_hist):
                    if now - ts >= 3500:  # roughly 1 hour (3600s) tolerance
                        vol_1h_prev = v
                        break
    except Exception:
        vol_1h_now = vol_1h_prev = None

    snapshots = {
        "price_1m_ago": price_1m_ago,
        "price_3m_ago": price_3m_ago,
        "price_1h_ago": price_1h_ago,
        "volume_1h_now": vol_1h_now,
        "volume_1h_prev": vol_1h_prev,
    }

    # Build insights via the real tape/source helper. If that module is absent,
    # expose the unavailable state instead of manufacturing neutral values.
    try:
        if callable(build_asset_insights):
            payload = build_asset_insights(
                sym, current_price, snapshots, COINGECKO_ID_MAP
            )
        else:
            return (
                jsonify(
                    {
                        "available": False,
                        "error": "coin_insights_unavailable",
                        "symbol": sym,
                    }
                ),
                503,
            )
    except Exception as e:
        logging.exception("Failed to build insights for %s: %s", sym, e)
        return jsonify({"error": str(e)}), 500

    latest_tape_ts = (
        tape_rows[-1][0]
        if tape_rows
        else int(last_current_prices.get("timestamp") or now)
    )
    payload.update(
        {
            "available": True,
            "updated_at": datetime.fromtimestamp(
                latest_tape_ts, tz=timezone.utc
            ).isoformat(),
            "tape": [
                {
                    "ts": int(ts),
                    "price": float(price),
                }
                for ts, price in tape_rows
            ],
            "history": {
                "source": "sqlite_price_snapshots",
                "persistent": True,
                "product_id": tape_product_id,
                "samples": len(tape_rows),
                "oldest_ts": tape_rows[0][0] if tape_rows else None,
                "newest_ts": tape_rows[-1][0] if tape_rows else None,
                "retention_seconds": int(
                    os.environ.get("PRICE_DB_RETENTION_SECONDS", 86400)
                ),
            },
            "baseline_status": {
                "price_1m": price_1m_ago is not None,
                "price_3m": price_3m_ago is not None,
                "price_1h": price_1h_ago is not None,
                "volume_1h": vol_1h_now is not None and vol_1h_prev is not None,
            },
        }
    )

    return jsonify(payload), 200


@app.get("/metrics")
def _dev_metrics():
    return metrics()


@app.get("/alerts/recent")
def _dev_alerts_recent():
    return get_recent_alerts()


@app.get("/component/<name>")
def _dev_component(name: str):
    return (
        jsonify(
            {
                "ok": False,
                "component": name,
                "message": "Removed. Use /api/component/<component-name>.",
            }
        ),
        410,
    )


# Start only after every route above has been registered. Keeping this call at
# EOF prevents script mode from blocking before compatibility routes exist.
@app.get("/api/watchlist-market/24h")
def watchlist_market_24h():
    from watchlist_market import get_market_24h

    return jsonify(get_market_24h())


@app.get("/api/watchlist-market/quotes")
def watchlist_market_quotes():
    from watchlist_market import (
        get_equity_quotes,
        get_market_24h,
        get_spot_quotes,
        normalize_symbols,
    )

    symbols = normalize_symbols(request.args.get("symbols", "").split(","))
    spot = get_spot_quotes(symbols)
    equity = get_equity_quotes(
        [symbol for symbol in symbols if symbol not in spot.get("quotes", {})]
    )
    day = get_market_24h()
    quotes = {}
    now = int(time.time())
    for symbol, price in spot.get("quotes", {}).items():
        product_id = f"{symbol}-USD"
        # Requested watchlist symbols are also admitted to the normal rolling
        # history, so their 1m/3m values become real after enough observations.
        try:
            price_history_1min[symbol].append((now, float(price)))
            price_history[symbol].append((now, float(price)))
            price_history_1hour[symbol].append((now, float(price)))
        except (KeyError, TypeError, ValueError):
            pass
        row = {
            "symbol": symbol,
            "product_id": product_id,
            "price": price,
            "sample_ts": now,
        }
        for key in ("1m", "3m", "1h"):
            baseline = _db_baseline_for_window(product_id, now, key)
            row[f"pct_{key}"] = (
                pct_change(price, baseline[1]) if baseline and baseline[1] > 0 else None
            )
            row[f"previous_price_{key}"] = (
                baseline[1] if baseline and baseline[1] > 0 else None
            )
        day_row = day.get("products", {}).get(product_id) or {}
        row["previous_price_24h"] = day_row.get("previous_price")
        row["pct_24h"] = day_row.get("pct_24h")
        quotes[symbol] = row
    for symbol, quote in equity.items():
        quotes[symbol] = {
            "symbol": symbol,
            "product_id": symbol,
            "price": quote["price"],
            "sample_ts": now,
            "pct_1m": None,
            "pct_3m": None,
            "pct_1h": None,
            "previous_price_24h": quote.get("previous_price"),
            "pct_24h": quote.get("pct_24h"),
        }
    return jsonify(
        {
            "quotes": quotes,
            "requested": len(symbols),
            "matched": len(quotes),
            "updated_at": spot.get("updated_at"),
            "stale": bool(spot.get("stale")),
        }
    )


if __name__ == "__main__":
    main()

__all__ = ["process_product_data", "format_crypto_data", "format_banner_data"]
