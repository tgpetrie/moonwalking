"""Clean-zone scanner: universe filters, spring/retest detection, alert caps."""

import json
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clean_zone_scanner as cz
import holdings_brief as hb

T0 = 1_800_000_000 - 1_800_000_000 % 86_400
STEP = 900


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for name in (
        "MW_CLEAN_ZONE_MIN_VOLUME_USD",
        "MW_CLEAN_ZONE_MAX_SPREAD_BPS",
        "MW_CLEAN_ZONE_MAX_CANDIDATES",
        "MW_CLEAN_ZONE_ALERTS",
        "MW_CLEAN_ZONE_DIGEST_MAX_PER_DAY",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def store(tmp_path):
    return hb.HoldingsBriefStore(tmp_path / "cz.sqlite")


# --- synthetic charts ------------------------------------------------------------


def _bar(i, close, low=None, high=None, volume=100.0):
    low = close - 0.05 if low is None else low
    high = close + 0.05 if high is None else high
    return [T0 + i * STEP, low, high, close, close, volume]


def _range_bars(n=200, floor=10.0, top=11.5, period=40):
    """Price swinging between ``floor`` and ``top``: lows touch the floor each cycle."""
    mid, amp = (floor + top) / 2, (top - floor) / 2
    out = []
    for i in range(n):
        close = mid - amp * math.cos(2 * math.pi * i / period)
        out.append(
            _bar(i, close, low=max(close - 0.05, floor - 0.0), high=close + 0.05)
        )
    return out


def _spring(depth=0.15, volume=300.0):
    bars = _range_bars(200)
    # Drift down into the zone, undercut it, then reclaim on volume.
    n = len(bars)
    tail = [
        _bar(n, 10.12),
        _bar(n + 1, 10.06),
        _bar(n + 2, 10.03, low=10.0 - depth, high=10.08),
        _bar(n + 3, 10.10, low=10.0 - depth + 0.02, high=10.14, volume=volume),
        _bar(n + 4, 10.12),
        _bar(n + 5, 10.14),
        _bar(n + 6, 10.15),
        _bar(n + 7, 10.16),
    ]
    return bars + tail


def _daily(up=True, n=60):
    out = []
    for i in range(n):
        close = 50 * (1.01**i if up else 0.99**i)
        out.append(
            [T0 - (n - i) * 86_400, close * 0.98, close * 1.02, close, close, 1e6]
        )
    return out


# --- universe -------------------------------------------------------------------


def _product(pid, price=10.0, quote_volume=20_000_000, **extra):
    return {
        "product_id": pid,
        "product_type": "SPOT",
        "status": "online",
        "price": str(price),
        "approximate_quote_24h_volume": str(quote_volume),
        **extra,
    }


def test_universe_keeps_liquid_unrestricted_books_only():
    rows = cz.universe(
        [
            _product("AAA-USD"),
            _product("AAA-USDC"),  # same coin: USD book wins
            _product("BBB-USDC"),  # USDC only: kept
            _product("CCC-USD", quote_volume=100_000),  # thin
            _product("USDT-USD"),  # stablecoin
            _product("HELD-USD"),  # held
            _product("DDD-USD", limit_only=True),
            _product("EEE-USD", status="delisted"),
            _product("FFF-EUR"),
        ],
        held={"HELD"},
    )
    assert [(r["symbol"], r["product_id"]) for r in rows] == [
        ("AAA", "AAA-USD"),
        ("BBB", "BBB-USDC"),
    ]


def test_spread_in_basis_points():
    assert cz.spread_bps(99.9, 100.1) == pytest.approx(20.0)
    assert cz.spread_bps(None, 1) is None and cz.spread_bps(2, 1) is None


# --- detection ------------------------------------------------------------------


def test_support_spring_is_found_with_levels():
    setups = cz.detect(_spring())
    springs = [s for s in setups if s["setup"] == "support_spring"]
    assert len(springs) == 1
    s = springs[0]
    assert s["support"]["touches"] >= 3
    assert s["stop"] < 10.0 - 0.15  # under the spring low
    assert s["buy_zone"]["low"] <= 10.1 <= s["buy_zone"]["high"] + 0.2
    assert s["trim_1"] == pytest.approx(11.55, abs=0.06)  # the range top
    assert s["trim_2"] > s["trim_1"]
    assert s["reward_risk"] >= 2.5 and s["grade"] in ("A", "A+")
    assert s["volume_x"] >= 1.5
    assert any("closed back inside" in line for line in s["why"])


def test_too_deep_an_undercut_is_a_breakdown_not_a_spring():
    assert not [
        s for s in cz.detect(_spring(depth=1.2)) if s["setup"] == "support_spring"
    ]


def test_reclaim_without_volume_is_not_a_spring():
    assert not [
        s for s in cz.detect(_spring(volume=100.0)) if s["setup"] == "support_spring"
    ]


def test_clean_retest_needs_a_daily_uptrend():
    bars = _range_bars(220)  # ends near the floor of the range
    while bars[-1][4] > 10.1:  # trim to a bar back at support
        bars.pop()
    up = [s for s in cz.detect(bars, _daily(up=True)) if s["setup"] == "clean_retest"]
    assert len(up) == 1
    assert up[0]["stop"] < up[0]["buy_zone"]["low"]
    assert up[0]["why"][0].startswith("Daily trend is up")
    down = cz.detect(bars, _daily(up=False))
    assert not [s for s in down if s["setup"] == "clean_retest"]


def test_too_little_history_finds_nothing():
    assert cz.detect(_range_bars(30)) == []


# --- scan -----------------------------------------------------------------------


def _fetcher(books, charts):
    return cz.Fetcher(
        products=lambda: [_product(pid) for pid in books],
        ticker=lambda pid: books[pid],
        candles=lambda pid, g, n: charts[pid] if g == cz.GRANULARITY else _daily(),
        pause=0,
    )


def _cluster(store, symbol, headline, category="LISTING"):
    with store._connect() as db:
        db.execute(
            """INSERT INTO market_event_clusters (cluster_id, stream_origin, category,
            headline, verification_status, source_tier, lineage_count, is_rumor_capped,
            source_urls_json, importance_score, urgency_tier, affected_symbols_json,
            first_seen_ms, updated_at_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "c-" + symbol,
                "EXOGENOUS",
                category,
                headline,
                "UNVERIFIED",
                4,
                1,
                1,
                "[]",
                30,
                "DROP",
                json.dumps([symbol]),
                int(T0 * 1000),
                int(T0 * 1000),
            ),
        )


def test_scan_filters_spread_and_negative_catalysts(store):
    books = {
        "AAA-USD": {"bid": 10.09, "ask": 10.10},
        "BBB-USD": {"bid": 10.0, "ask": 10.2},  # 200 bps
        "CCC-USD": {"bid": 10.09, "ask": 10.10},
        "HELD-USD": {"bid": 10.09, "ask": 10.10},
    }
    charts = {pid: _spring() for pid in books}
    _cluster(store, "CCC", "CCC bridge exploit drains funds")
    result = cz.scan(
        _fetcher(books, charts), held={"HELD"}, watchlist={"AAA"}, store=store, now=T0
    )
    assert [s["symbol"] for s in result["setups"]] == ["AAA"]
    assert result["setups"][0]["on_watchlist"] is True
    assert result["skipped"] == {"wide_spread": 1, "negative_catalyst": 1}
    assert result["filters"]["held_excluded"] == ["HELD"]
    assert result["alerts"]["mode"] == "web_only"


# --- alert frequency --------------------------------------------------------------


class Sender:
    def __init__(self):
        self.sent = []

    def configured(self):
        return True

    def dispatch(self, text, topic, edit=None, markup=None):
        self.sent.append((topic, text))
        return True, "sent"


def _setups(*symbols, grade="A+"):
    return [
        dict(
            symbol=s,
            setup="support_spring",
            grade=grade,
            reward_risk=3.0,
            buy_zone=dict(low=10.0, high=10.1),
            stop=9.8,
            trim_1=11.0,
            trim_2=11.5,
            why=["a", "Price dipped and reclaimed."],
        )
        for s in symbols
    ]


def test_web_only_by_default_sends_nothing(store):
    assert cz.pick_for_digest(store, _setups("AAA"), T0) == []


def test_digest_caps_two_a_plus_a_day_and_one_per_coin(store, monkeypatch):
    monkeypatch.setenv("MW_CLEAN_ZONE_ALERTS", "digest")
    sender = Sender()
    picked = cz.pick_for_digest(store, _setups("AAA", "BBB", "CCC"), T0)
    assert [s["symbol"] for s in picked] == ["AAA", "BBB"]
    assert cz.send_digest(store, sender, picked, T0) == "sent"
    assert "Clean-zone setups · 2" in sender.sent[0][1]
    assert sender.sent[0][0] == "DIGEST"
    # Same day: cap reached.
    assert cz.pick_for_digest(store, _setups("CCC"), T0 + 3600) == []
    # Next day: room again, but AAA is still inside its 24 h cooldown window
    # only until T0 + 86400.
    later = cz.pick_for_digest(store, _setups("AAA", "CCC"), T0 + 86_401)
    assert [s["symbol"] for s in later] == ["AAA", "CCC"]


def test_digest_ignores_grades_below_a_plus(store, monkeypatch):
    monkeypatch.setenv("MW_CLEAN_ZONE_ALERTS", "digest")
    assert cz.pick_for_digest(store, _setups("AAA", grade="A"), T0) == []


def test_run_once_publishes_latest(store, monkeypatch):
    books = {"AAA-USD": {"bid": 10.09, "ask": 10.10}}
    result = cz.run_once(
        _fetcher(books, {"AAA-USD": _spring()}),
        held=set(),
        watchlist=set(),
        store=store,
        sender=Sender(),
        now=T0,
    )
    assert result["status"] == "ok" and cz.latest()["setups"] == result["setups"]
    assert result["alerts"]["sent"] is None


# --- endpoint -------------------------------------------------------------------


@pytest.fixture
def api(monkeypatch):
    import app as backend_app
    import watchlist

    monkeypatch.setattr(backend_app, "_mw_ensure_background_started", lambda: None)
    monkeypatch.setattr(watchlist, "get_authenticated_user", lambda: None)
    return backend_app.app.test_client()


def _sign_in(monkeypatch, owner):
    import portfolio_mode
    import watchlist

    monkeypatch.setattr(watchlist, "get_authenticated_user", lambda: {"id": 7})
    monkeypatch.setattr(portfolio_mode, "_is_portfolio_owner", lambda user_id: owner)


def test_endpoint_is_owner_only(api, monkeypatch):
    assert api.get("/api/clean-zone-springs").status_code == 401
    _sign_in(monkeypatch, owner=False)
    assert api.get("/api/clean-zone-springs").status_code == 403


def test_endpoint_serves_the_latest_scan_without_fetching(api, monkeypatch, store):
    _sign_in(monkeypatch, owner=True)
    calls = []
    fetcher = _fetcher(
        {"AAA-USD": {"bid": 10.09, "ask": 10.10}}, {"AAA-USD": _spring()}
    )
    cz.run_once(
        fetcher, held=set(), watchlist=set(), store=store, sender=Sender(), now=T0
    )
    monkeypatch.setattr(cz, "scan", lambda *a, **k: calls.append(1))
    payload = api.get("/api/clean-zone-springs").get_json()
    assert calls == []  # a request never triggers a scan
    assert payload["status"] == "ok" and payload["setups"][0]["symbol"] == "AAA"
    setup = payload["setups"][0]
    for key in ("buy_zone", "stop", "trim_1", "trim_2", "reward_risk", "why"):
        assert key in setup
    assert "no orders" in payload["note"]
    only_a_plus = api.get("/api/clean-zone-springs?grade=A%2B").get_json()["setups"]
    assert all(s["grade"] == "A+" for s in only_a_plus)


def test_rows_carry_the_keys_the_portfolio_cockpit_reads(store):
    books = {"AAA-USD": {"bid": 10.09, "ask": 10.10}}
    fetcher = cz.Fetcher(
        products=lambda: [
            _product("AAA-USD", base_increment="0.01", quote_increment="0.001")
        ],
        ticker=lambda pid: books[pid],
        candles=lambda pid, g, n: _spring() if g == cz.GRANULARITY else _daily(),
        pause=0,
    )
    row = cz.scan(fetcher, held=set(), store=store, now=T0)["setups"][0]
    # PR 73 CleanZoneRadar: symbol, setup_type, buy_zone, invalidation_stop,
    # touches, reward_risk, volume_24h_usd, spread_bps, increments.
    assert row["setup_type"] == "Support Spring" and row["type"] == "spring"
    assert row["invalidation_stop"] == row["stop"]
    assert row["touches"] == row["support_touches"] == row["support"]["touches"]
    assert row["base_increment"] == "0.01" and row["price_increment"] == "0.001"
    for key in ("symbol", "buy_zone", "reward_risk", "volume_24h_usd", "spread_bps"):
        assert row[key] is not None


def test_retest_is_labelled_for_the_cockpit():
    fields = cz.cockpit_fields(
        dict(setup="clean_retest", stop=1.0, support=dict(touches=4))
    )
    assert fields["setup_type"] == "Uptrend Retest" and fields["type"] == "retest"


def test_endpoint_honours_limit(api, monkeypatch, store):
    _sign_in(monkeypatch, owner=True)
    books = {p: {"bid": 10.09, "ask": 10.10} for p in ("AAA-USD", "BBB-USD")}
    cz.run_once(
        _fetcher(books, {p: _spring() for p in books}),
        held=set(),
        watchlist=set(),
        store=store,
        sender=Sender(),
        now=T0,
    )
    assert len(api.get("/api/clean-zone-springs").get_json()["setups"]) == 2
    assert len(api.get("/api/clean-zone-springs?limit=1").get_json()["setups"]) == 1
