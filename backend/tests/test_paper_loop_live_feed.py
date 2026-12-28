"""Slice 2A: allowlist closed-candle feed wired into the desk pass.

The feed fetches candles on its own thread and publishes evidence envelopes;
``_run_desk_pass`` copies them (and cache-only trusted sentiment postures)
into the paper loop's context. Everything stays paper: no order endpoint, no
credentials, ``order_submitted`` is False on every decision and ticket.
"""

import math
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as backend_app
import catalyst_sentiment
import chart_reader
import chart_structure
import paper_execution_store as store
import paper_loop_feed
import watchlist
from paper_loop_feed import PaperLoopFeed, clean_closed_candles
from trade_input_contract import validate_envelope

OWNER = {"id": 1, "email": "owner@example.test"}
PASS_URL = "/api/agents/run-cycle-pass"
LOOP_ENV = (
    "COINBASE_PAPER_LOOP_ENABLED",
    "COINBASE_PAPER_LOOP_MODE",
    "COINBASE_PAPER_LOOP_KILL_SWITCH",
    "COINBASE_PAPER_LOOP_ALLOWLIST",
    "COINBASE_PAPER_LOOP_OWNER_ID",
    "COINBASE_PAPER_LOOP_MAX_OPEN_RISK_R",
    "COINBASE_PAPER_DECISION_RETENTION_DAYS",
)


NOW = 1_699_992_000 + 450.0  # 2023-11-14 20:07:30 UTC, halfway through a 15m bar


@pytest.fixture(autouse=True)
def stopped_clock(monkeypatch):
    """Every test here runs at NOW, except where it brings its own clock.

    The feed, the fetch and the ledger each read the time. When a bar closed between
    two of those reads they disagreed about the newest closed bar, so these tests
    failed whenever a quarter hour passed inside one.
    """

    def clock():
        return NOW

    monkeypatch.setattr(time, "time", clock)
    # These took the real clock as a default argument when they were defined.
    for reader in (PaperLoopFeed.__init__, paper_loop_feed.build_product_evidence):
        monkeypatch.setitem(reader.__kwdefaults__, "clock", clock)


def _series(now, step, count=60, *, forming=True, duplicate=True, lag_bars=0):
    """Coinbase-shaped candles, newest first, closing at the newest boundary."""
    last_open = math.floor(now / step) * step - step * (1 + lag_bars)
    rows = [[last_open, 99.0, 103.0, 101.0, 102.0, 1.0]]
    rows += [
        [last_open - i * step, 98.0, 102.0, 99.0, 100.0, 1.0] for i in range(1, count)
    ]
    if forming:
        rows.insert(
            0, [last_open + step * (1 + lag_bars), 50.0, 200.0, 100.0, 150.0, 9.0]
        )
    if duplicate:
        rows.insert(2, list(rows[1]))
    return rows


def _fake_wave(candles, timeframe="1h", higher=None, *, as_of_ts=None):
    """A qualifying 1h C-zone reclaim over the closed bars it was given."""
    return {
        "available": True,
        "bias": "bullish",
        "active_pattern": "abc_in_progress",
        "status": "in_c_zone",
        "higher_tf_trend": "up",
        "outcome_validated": False,
        "wave_points": [{"label": "B", "price": 110}, {"label": "C", "price": 99}],
        "confluence_factors": [{"name": "ema_reclaim", "state": "present"}],
        "chart": {
            "candles": [list(c) for c in candles[-2:]],
            "granularity_seconds": 3600,
        },
    }


def _fake_structure(candles_15m, candles_1h, *, as_of_ts=None):
    read = {"active_pattern": "none", "status": "none", "bias": "neutral"}
    return {
        "posture": {"key": "reclaiming_zone", "tone": "constructive"},
        "trend_4h": "up",
        "reads": {tf: dict(read) for tf in ("15m", "1h", "4h")},
        "outcome_validated": False,
    }


class Fetcher:
    def __init__(self, **series_kwargs):
        self.calls = []
        self.kwargs = series_kwargs
        self.lag_15m = 0
        self.fail = set()
        self.test_thread = threading.current_thread()

    def __call__(self, product_id, granularity=60, count=70):
        # Once another test file has started the app's background updaters,
        # they fetch through this same function from their own pool threads.
        # Only the test itself and the loop's feed worker are the paper loop.
        thread = threading.current_thread()
        if thread is not self.test_thread and thread.name != "paper-loop-feed":
            return None
        self.calls.append((product_id, granularity, count))
        if granularity in self.fail:
            return None
        lag = self.lag_15m if granularity == 900 else 0
        return _series(time.time(), granularity, lag_bars=lag, **self.kwargs)


class CachedSentiment:
    """Records whether the paper path used the cache-only read."""

    def __init__(self, summary=None, sources=None):
        self.summary = summary if summary is not None else {"hype": "quiet"}
        self.sources = (
            sources
            if sources is not None
            else {
                "trending": {"status": "ok", "fresh_until": time.time() + 300},
                "news:outlet": {"status": "ok", "fresh_until": time.time() + 240},
                "fear_greed": {"status": "unavailable"},
                "optional_news:blog": {"status": "unavailable"},
                # Dead since 2026-11-13; it must not block autonomous paper trades.
                "reddit:Bitcoin": {"status": "unavailable"},
                "reddit": {"status": "not_configured", "fresh_until": None},
            }
        )
        self.cached = []

    def symbol(self, symbol, **kwargs):  # the desk's sentiment scout still uses this
        return {}

    def cached_symbol(self, symbol, **kwargs):
        self.cached.append(symbol)
        return dict(self.summary, symbol=symbol)

    def source_health(self):
        return self.sources

    def refresh_due(self, *, lead_s=0.0):
        self.lead_s = lead_s


@pytest.fixture
def desk(monkeypatch, tmp_path, macro_scan_state):
    for name in LOOP_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MW_AGENT_OBSERVATIONS_DB", str(tmp_path / "agents.sqlite"))
    monkeypatch.setenv("MW_SMART_ALERTS_DB", str(tmp_path / "smart.sqlite"))
    monkeypatch.setenv("MW_PAPER_EXECUTION_DB", str(tmp_path / "paper.sqlite"))
    monkeypatch.setenv("COINBASE_PORTFOLIO_OWNER_EMAIL", OWNER["email"])
    monkeypatch.setattr(watchlist, "_WATCHLIST_DB_PATH", tmp_path / "watchlist.sqlite")
    monkeypatch.setattr(watchlist, "get_authenticated_user", lambda: OWNER)
    monkeypatch.setattr(backend_app, "_mw_ensure_background_started", lambda: None)
    monkeypatch.setattr(
        backend_app, "last_current_prices", {"data": {}, "timestamp": 0}
    )
    # No usable cycle scan: the paper loop must not depend on the strategist.
    monkeypatch.setattr(backend_app, "_cycle_pass_scan", lambda wanted: None)
    monkeypatch.setattr(backend_app, "_cycle_pass_watchlist", lambda user: [])
    monkeypatch.setattr(backend_app, "_cycle_pass_portfolio_holdings", lambda: None)
    monkeypatch.setattr(chart_reader, "build_wave_analysis", _fake_wave)
    monkeypatch.setattr(chart_structure, "radar_structure", _fake_structure)
    fetcher = Fetcher()
    monkeypatch.setattr(backend_app, "_fetch_coinbase_candles", fetcher)
    sentiment = CachedSentiment()
    monkeypatch.setattr(catalyst_sentiment, "get_service", lambda: sentiment)
    monkeypatch.setitem(backend_app.app.config, "TESTING", True)
    backend_app._stop_paper_loop_feed()
    state = {
        "client": backend_app.app.test_client(),
        "fetcher": fetcher,
        "sentiment": sentiment,
    }
    yield state
    backend_app._stop_paper_loop_feed()


def _enable(monkeypatch, *, owner=1, allowlist="BTC-USD", mode="guardian"):
    monkeypatch.setenv("COINBASE_PAPER_LOOP_ENABLED", "1")
    monkeypatch.setenv("COINBASE_PAPER_LOOP_OWNER_ID", str(owner))
    monkeypatch.setenv("COINBASE_PAPER_LOOP_ALLOWLIST", allowlist)
    if mode:
        store.set_mode(owner, mode)


def _warm_feed():
    feed = backend_app._start_paper_loop_feed(start_thread=False)
    assert feed is not None and not feed.running
    assert feed.run_due() == list(feed.products)
    return feed


def _run_pass(desk):
    response = desk["client"].post(PASS_URL, json={})
    assert response.status_code == 200
    return response.json


# ── end to end through the desk pass ───────────────────────────────────────


def test_feed_cycle_renews_sentiment_before_the_next_wake():
    from paper_loop_feed import IDLE_WAKE_SECONDS

    assert backend_app._PAPER_LOOP_SENTIMENT_LEAD_SECONDS > IDLE_WAKE_SECONDS


def test_guardian_desk_pass_stages_from_the_cached_feed_without_a_cycle_scan(
    desk, monkeypatch
):
    _enable(monkeypatch)
    _warm_feed()
    body = _run_pass(desk)
    assert body["cycle_scan"]["usable"] is False
    loop = body["paper_decision_loop"]
    assert loop["verdicts"] == {"staged_for_approval": 1}
    assert loop["context_envelopes"] == 1 and loop["order_submitted"] is False
    assert body["paper_loop_inputs"]["status"] == "attached"
    (decision,) = store.list_decisions(1)
    assert decision["order_submitted"] is False and decision["paper"] is True
    # Cutoff is the newest closed hour; the forming bar never got in.
    closed_hour = math.floor(time.time() / 3600) * 3600
    assert decision["envelope"]["evidence_cutoff_ts"] == closed_hour
    assert decision["envelope"]["expires_at_ts"] == closed_hour + 3600
    assert decision["context"][0]["producer"] == "chart_structure"
    assert decision["context"][0]["fresh"] is True
    (ticket,) = store.list_tickets(1)
    assert ticket["status"] == "staged_for_approval"
    assert ticket["source"] == "paper_decision_loop"
    assert ticket["order_submitted"] is False
    # A second pass on the same closed bar is an idempotent replay.
    again = _run_pass(desk)["paper_decision_loop"]
    assert again["verdicts"] == {"duplicate": 1}
    assert len(store.list_tickets(1)) == 1


def test_autonomous_desk_pass_uses_trusted_cache_only_sentiment(desk, monkeypatch):
    _enable(monkeypatch, mode="autonomous")
    _warm_feed()
    body = _run_pass(desk)
    assert body["paper_loop_inputs"]["sentiment_postures"] == ["BTC-USD"]
    assert body["paper_decision_loop"]["verdicts"] == {"auto_approved_paper": 1}
    assert desk["sentiment"].cached == ["BTC"]
    (ticket,) = store.list_tickets(1)
    assert ticket["status"] == "auto_approved_autonomous"
    assert ticket["order_submitted"] is False


@pytest.mark.parametrize(
    "summary,sources,reason",
    [
        # A mandatory source is down: no trusted posture, fail closed.
        (
            {"hype": "quiet"},
            {"trending": {"status": "ok"}, "news:outlet": {"status": "unavailable"}},
            "circuit_breaker:sentiment_posture_unavailable",
        ),
        # Cold sentiment cache: nothing to trust.
        ({"hype": "quiet"}, {}, "circuit_breaker:sentiment_posture_unavailable"),
        # The negative-catalyst veto holds even when every feed is down.
        (
            {"negative_catalyst_risk": True},
            {},
            "circuit_breaker:sentiment_posture_blocked",
        ),
    ],
)
def test_autonomous_desk_pass_fails_closed_without_trusted_sentiment(
    desk, monkeypatch, summary, sources, reason
):
    _enable(monkeypatch, mode="autonomous")
    desk["sentiment"].summary = summary
    desk["sentiment"].sources = sources
    _warm_feed()
    loop = _run_pass(desk)["paper_decision_loop"]
    assert loop["verdicts"] == {"rejected": 1}
    (decision,) = store.list_decisions(1)
    assert reason in decision["reasons"]
    assert store.list_tickets(1) == []


def test_decisions_record_which_source_withheld_the_posture(desk, monkeypatch):
    _enable(monkeypatch, mode="autonomous")
    desk["sentiment"].sources["news:outlet"] = {"status": "unavailable"}
    _warm_feed()
    body = _run_pass(desk)
    why = ["source:news:outlet:unavailable"]
    assert body["paper_loop_inputs"]["sentiment_withheld"] == {"BTC-USD": why}
    (decision,) = store.list_decisions(1)
    sentiment = decision["sentiment"]
    assert sentiment["posture_used"] is None
    assert sentiment["withheld_because"] == why
    assert sentiment["sources"]["reddit"] == "not_configured"
    assert sentiment["hype"] == "quiet"


def test_decisions_record_the_headline_behind_a_veto(desk, monkeypatch):
    _enable(monkeypatch, mode="autonomous")
    headline = {"title": "BTC exchange hacked", "tags": ["hack"]}
    desk["sentiment"].summary = {
        "severe_negative": ["hack"],
        "severe_headlines": [headline],
    }
    _warm_feed()
    body = _run_pass(desk)
    assert body["paper_loop_inputs"]["sentiment_withheld"] == {}
    (decision,) = store.list_decisions(1)
    assert decision["sentiment"]["posture_used"] == "negative_catalyst_risk"
    assert decision["sentiment"]["severe_headlines"] == [headline]


def test_stale_structure_is_not_trusted_for_autonomous_sentiment(desk, monkeypatch):
    # The 15m feed lags a bar: the structure envelope is stale, so the trusted
    # posture is withheld even though every feed is ok.
    _enable(monkeypatch, mode="autonomous")
    desk["fetcher"].lag_15m = 1
    feed = _warm_feed()
    entry = feed.snapshot()["BTC-USD"]
    posture = entry["trade_evidence"]["structure_posture"]
    assert posture["readiness"] == "stale"
    last_15m = math.floor(time.time() / 900) * 900 - 1800
    assert posture["evidence_cutoff_ts"] == last_15m + 900
    body = _run_pass(desk)
    assert body["paper_loop_inputs"]["sentiment_postures"] == []
    assert body["paper_loop_inputs"]["sentiment_withheld"] == {
        "BTC-USD": ["chart_structure_not_fresh"]
    }
    (decision,) = store.list_decisions(1)
    assert "circuit_breaker:sentiment_posture_unavailable" in decision["reasons"]


def test_inputs_name_products_whose_chart_read_cannot_be_used(desk, monkeypatch):
    _enable(monkeypatch, allowlist="BTC-USD,ETH-USD")
    feed = _warm_feed()

    def unusable():
        return backend_app._paper_loop_inputs({"id": 1}, {})["evidence_unusable"]

    assert unusable() == {}
    # The feed stops: its last entries stay attached but run out.
    real = time.time
    with monkeypatch.context() as later:
        later.setattr(time, "time", lambda: real() + 2 * 3600)
        assert unusable() == dict.fromkeys(("BTC-USD", "ETH-USD"), "evidence_expired")
    del feed._published["ETH-USD"]
    feed._published["BTC-USD"]["trade_evidence"]["chart_read"] = None
    assert unusable() == {
        "BTC-USD": "invalid:envelope_not_a_mapping",
        "ETH-USD": "not_fetched",
    }


def test_cold_cache_and_stopped_feed_keep_the_pass_idle(desk, monkeypatch):
    _enable(monkeypatch)
    body = _run_pass(desk)  # no feed at all
    assert body["paper_loop_inputs"] == {"status": "feed_not_running"}
    assert body["paper_decision_loop"]["status"] == "idle"
    backend_app._start_paper_loop_feed(start_thread=False)  # built, never refreshed
    body = _run_pass(desk)
    assert body["paper_loop_inputs"] == {"status": "cold_cache"}
    assert body["paper_decision_loop"] == {
        "status": "idle",
        "reason": "no_trade_evidence",
        "order_submitted": False,
    }
    assert store.list_decisions(1) == []


def test_owner_mismatch_attaches_nothing(desk, monkeypatch):
    # The loop is configured for the local paper desk; the signed-in owner is 1.
    _enable(monkeypatch, owner=-1)
    store.set_mode(1, "guardian")
    _warm_feed()
    body = _run_pass(desk)
    assert body["paper_loop_inputs"] == {"status": "owner_mismatch"}
    assert body["paper_decision_loop"]["status"] == "idle"
    assert store.list_decisions(1) == [] and store.list_decisions(-1) == []
    assert store.list_tickets(1) == [] and store.list_tickets(-1) == []


def test_local_paper_desk_owner_gets_its_own_inputs(desk, monkeypatch):
    _enable(monkeypatch, owner=-1)
    _warm_feed()
    context = {}
    attached = backend_app._paper_loop_inputs({"id": -1}, context)
    assert attached["status"] == "attached"
    assert [env["producer"] for env in context["trade_evidence"]] == [
        "chart_reader",
        "chart_structure",
    ]
    structure_expires = context["trade_evidence"][1]["expires_at_ts"]
    news_expires = desk["sentiment"].sources["news:outlet"]["fresh_until"]
    assert context["sentiment_postures"] == {
        "BTC-USD": {
            "key": "quiet",
            "expires_at_ts": min(structure_expires, news_expires),
        }
    }
    assert backend_app._paper_loop_inputs({"id": 1}, {}) == {"status": "owner_mismatch"}


def test_disabled_loop_starts_no_worker_and_does_no_extra_work(desk, monkeypatch):
    assert backend_app._start_paper_loop_feed() is None
    assert backend_app._PAPER_LOOP_FEED is None
    body = _run_pass(desk)
    assert "paper_decision_loop" not in body and "paper_loop_inputs" not in body
    assert desk["fetcher"].calls == []
    assert desk["sentiment"].cached == []


def test_background_updaters_are_not_counted_as_paper_loop_fetches():
    fetcher, results = Fetcher(), []
    updater = threading.Thread(
        target=lambda: results.append(fetcher("AAA-USD", granularity=60))
    )
    updater.start()
    updater.join(5)
    assert results == [None] and fetcher.calls == []
    assert fetcher("BTC-USD", granularity=900)
    assert fetcher.calls == [("BTC-USD", 900, 70)]


def test_misconfigured_loop_starts_no_worker(desk, monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setenv("COINBASE_PAPER_LOOP_MAX_DAILY_LOSS_R", "nan")
    assert backend_app._start_paper_loop_feed(start_thread=False) is None
    body = _run_pass(desk)
    assert body["paper_loop_inputs"] == {"status": "invalid_config"}
    assert body["paper_decision_loop"]["reason"] == "invalid_config"
    assert desk["fetcher"].calls == []


def test_feed_thread_starts_and_stops_cleanly(desk, monkeypatch):
    _enable(monkeypatch)
    feed = backend_app._start_paper_loop_feed()
    try:
        deadline = time.monotonic() + 5
        while "BTC-USD" not in feed.snapshot() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert feed.running and "BTC-USD" in feed.snapshot()
    finally:
        backend_app._stop_paper_loop_feed()
    assert not feed.running and backend_app._PAPER_LOOP_FEED is None


def _feed_workers():
    return [t for t in threading.enumerate() if t.name == "paper-loop-feed"]


def test_stop_that_times_out_never_lets_a_second_worker_start(desk, monkeypatch):
    _enable(monkeypatch)
    entered, release = threading.Event(), threading.Event()

    def blocked_fetch(product_id, granularity=60, count=70):
        entered.set()
        release.wait(10)
        return None

    monkeypatch.setattr(backend_app, "_fetch_coinbase_candles", blocked_fetch)
    feed = backend_app._start_paper_loop_feed()
    try:
        assert entered.wait(5), "worker never reached the fetch"
        worker = feed._thread
        assert _feed_workers() == [worker]

        # The feed on its own: a timed-out stop keeps the live handle.
        assert feed.stop(timeout=0.1) is False
        assert feed.stopping and not feed.running and feed._thread is worker
        assert feed.start() is feed
        assert feed._thread is worker and _feed_workers() == [worker]

        # Through the app: the global stays registered, nothing new starts.
        assert backend_app._stop_paper_loop_feed(timeout=0.1) is False
        assert backend_app._PAPER_LOOP_FEED is feed
        assert backend_app._start_paper_loop_feed() is None
        monkeypatch.setattr(backend_app, "_is_test_runtime", lambda: False)
        # Its timer would outlive this test and tick in the middle of another one.
        monkeypatch.setattr(backend_app, "_maybe_start_paper_loop_ticker", lambda: None)
        backend_app._maybe_start_paper_loop_feed()
        assert backend_app._PAPER_LOOP_FEED is feed
        assert feed._thread is worker and _feed_workers() == [worker]
    finally:
        release.set()
    assert backend_app._stop_paper_loop_feed() is True
    assert backend_app._PAPER_LOOP_FEED is None and not worker.is_alive()
    assert _feed_workers() == []


# ── feed internals ─────────────────────────────────────────────────────────


def test_clean_closed_candles_dedupes_orders_and_drops_forming_and_bad_bars():
    now = 10 * 3600 + 30
    raw = [
        [10 * 3600, 1, 2, 1, 2, 1],  # forming
        [9 * 3600, 1, 2, 1, 2, 1],
        [9 * 3600, 5, 6, 5, 6, 5],  # duplicate open: first (newest copy) wins
        [7 * 3600, 1, 2, 1, 2, 1],
        [8 * 3600, 1, 2, 1, 2, 1],
        [8 * 3600 + 60, 1, 2, 1, 2, 1],  # off the hour grid
        [6 * 3600, 1, float("nan"), 1, 2, 1],  # non-finite
        [5 * 3600, 1, 2],  # short row
        "junk",
    ]
    clean = clean_closed_candles(
        raw, 3600, now, closed_filter=backend_app._closed_candles
    )
    assert [c[0] for c in clean] == [7 * 3600, 8 * 3600, 9 * 3600]
    assert clean[-1][1] == 1.0


def _feed(fetcher, clock, **kwargs):
    return PaperLoopFeed(["BTC-USD"], fetcher, clock=clock, **kwargs)


def test_feed_fetches_and_reads_outside_the_cache_lock(monkeypatch):
    seen = []
    feed = None

    def fetch(product, granularity, count):
        seen.append(("fetch", feed._lock.locked()))
        return _series(time.time(), granularity)

    def wave(*args, **kwargs):
        seen.append(("wave", feed._lock.locked()))
        return _fake_wave(*args, **kwargs)

    def structure(*args, **kwargs):
        seen.append(("structure", feed._lock.locked()))
        return _fake_structure(*args, **kwargs)

    monkeypatch.setattr(chart_reader, "build_wave_analysis", wave)
    monkeypatch.setattr(chart_structure, "radar_structure", structure)
    feed = _feed(fetch, time.time)
    assert feed.refresh("BTC-USD") is True
    assert {name for name, _ in seen} == {"fetch", "wave", "structure"}
    assert not any(locked for _, locked in seen)
    # Readers get a copy: mutating it cannot change the published entry.
    snapshot = feed.snapshot()
    snapshot["BTC-USD"]["trade_evidence"]["chart_read"]["readiness"] = "mutated"
    assert (
        feed.snapshot()["BTC-USD"]["trade_evidence"]["chart_read"]["readiness"]
        == "ready"
    )


def test_feed_requests_300_bars_and_refetches_1h_only_after_a_new_hour(monkeypatch):
    monkeypatch.setattr(chart_reader, "build_wave_analysis", _fake_wave)
    monkeypatch.setattr(chart_structure, "radar_structure", _fake_structure)
    clock = {"now": 100 * 3600 + 905.0}
    calls = []

    def fetch(product, granularity, count):
        calls.append((granularity, count))
        return _series(clock["now"], granularity, forming=False, duplicate=False)

    feed = _feed(fetch, lambda: clock["now"])
    assert feed.refresh("BTC-USD") is True
    assert calls == [(3600, 300), (900, 300)]
    clock["now"] += 900  # a new quarter, same hour
    calls.clear()
    assert feed.refresh("BTC-USD") is True
    assert calls == [(900, 300)]
    clock["now"] += 3600  # a new hour has closed
    calls.clear()
    feed.refresh("BTC-USD")
    assert calls == [(3600, 300), (900, 300)]


def test_feed_schedules_after_each_close_and_backs_off_on_a_miss(monkeypatch):
    monkeypatch.setattr(chart_reader, "build_wave_analysis", _fake_wave)
    monkeypatch.setattr(chart_structure, "radar_structure", _fake_structure)
    clock = {"now": 100 * 3600 + 10.0}
    lag = {"15m": 1}

    def fetch(product, granularity, count):
        return _series(
            clock["now"],
            granularity,
            forming=False,
            duplicate=False,
            lag_bars=lag["15m"] if granularity == 900 else 0,
        )

    feed = _feed(fetch, lambda: clock["now"], settle_seconds=5)
    assert feed.run_due() == ["BTC-USD"]
    # The newest 15m bar is missing: retry in 5s, then 10s, never past the close.
    assert feed._next_due["BTC-USD"] == clock["now"] + 5
    clock["now"] += 5
    feed.run_due()
    assert feed._next_due["BTC-USD"] == clock["now"] + 10
    clock["now"] += 10
    assert feed.run_due() == ["BTC-USD"]
    lag["15m"] = 0
    clock["now"] += 20
    feed.run_due()
    boundary = math.floor(clock["now"] / 900) * 900 + 900 + 5
    assert feed._next_due["BTC-USD"] == boundary
    assert feed._retries["BTC-USD"] == 0
    assert feed.run_due() == []  # not due until the next close


def test_feed_retries_are_bounded_per_boundary(monkeypatch):
    monkeypatch.setattr(chart_reader, "build_wave_analysis", _fake_wave)
    monkeypatch.setattr(chart_structure, "radar_structure", _fake_structure)
    clock = {"now": 100 * 3600 + 10.0}
    feed = _feed(lambda *a: None, lambda: clock["now"])
    for _ in range(paper_loop_feed.MAX_RETRIES_PER_BOUNDARY):
        feed.run_due()
        assert feed._next_due["BTC-USD"] < 100 * 3600 + 905
        clock["now"] = feed._next_due["BTC-USD"]
    feed.run_due()
    assert (
        feed._next_due["BTC-USD"] == 100 * 3600 + 900 + paper_loop_feed.SETTLE_SECONDS
    )
    assert feed.snapshot() == {}  # nothing published on a total miss


def test_feed_survives_a_failing_fetch_and_keeps_the_last_good_entry(monkeypatch):
    monkeypatch.setattr(chart_reader, "build_wave_analysis", _fake_wave)
    monkeypatch.setattr(chart_structure, "radar_structure", _fake_structure)
    fetcher = Fetcher()
    feed = _feed(fetcher, time.time)
    assert feed.refresh("BTC-USD") is True
    good = feed.snapshot()["BTC-USD"]

    def boom(*args):
        raise RuntimeError("network down")

    feed._fetch = boom
    feed._next_due["BTC-USD"] = 0
    assert feed.run_due() == ["BTC-USD"]
    assert feed._retries["BTC-USD"] == 1
    assert feed.snapshot()["BTC-USD"] == good


def test_real_reads_produce_contract_valid_envelopes():
    # Real build_wave_analysis and radar_structure over synthetic bars: whatever
    # the readiness, both envelopes satisfy the v1 contract.
    now = time.time()
    hourly = clean_closed_candles(_series(now, 3600, count=300), 3600, now)
    quarter = clean_closed_candles(_series(now, 900, count=300), 900, now)
    entry = paper_loop_feed.build_product_evidence(
        "ETH-USD", hourly, quarter, read_as_of=now
    )
    chart_read = entry["trade_evidence"]["chart_read"]
    posture = entry["trade_evidence"]["structure_posture"]
    assert validate_envelope(chart_read)[1] == []
    assert validate_envelope(posture)[1] == []
    assert posture["evidence_cutoff_ts"] == quarter[-1][0] + 900
    assert chart_read["available_at_ts"] >= now
    assert chart_read["provenance"]["outcome_validated"] is False


def test_feed_never_touches_order_or_account_endpoints(monkeypatch):
    urls = []

    class Http:
        def get(self, url, **kwargs):
            urls.append(url)

            class Response:
                status_code = 200
                ok = True

                def json(self):
                    return _series(time.time(), kwargs["params"]["granularity"])

            return Response()

        def post(self, *args, **kwargs):  # pragma: no cover - must never run
            raise AssertionError("the paper feed must never POST")

    monkeypatch.setattr(backend_app, "_coinbase_http", lambda: Http())
    monkeypatch.setattr(chart_reader, "build_wave_analysis", _fake_wave)
    monkeypatch.setattr(chart_structure, "radar_structure", _fake_structure)
    feed = PaperLoopFeed(["BTC-USD", "ETH-USD"], backend_app._paper_loop_fetch_candles)
    feed.run_due()
    assert urls and all(
        url.startswith("https://api.exchange.coinbase.com/products/")
        and url.endswith("/candles")
        for url in urls
    )


# ── review of ce67702f ──────────────────────────────────────────────────────


def test_refresh_that_straddles_a_close_reschedules_right_after_it(monkeypatch):
    monkeypatch.setattr(chart_reader, "build_wave_analysis", _fake_wave)
    monkeypatch.setattr(chart_structure, "radar_structure", _fake_structure)
    close = 100 * 3600 + 900  # a UTC 15m close
    clock = {"now": close - 1.0}  # :14:59

    def fetch(product, granularity, count):
        rows = _series(clock["now"], granularity, forming=False, duplicate=False)
        if granularity == 900 and clock["now"] < close:
            clock["now"] = close + 1.0  # the fetch finishes at :15:01
        return rows

    feed = _feed(fetch, lambda: clock["now"], settle_seconds=5)
    assert feed.run_due() == ["BTC-USD"]
    # The :15:00 bar was not in that fetch: refresh once it has settled, not
    # at :30:05.
    assert feed._next_due["BTC-USD"] == close + 5
    assert feed._retries["BTC-USD"] == 0
    clock["now"] = close + 5
    assert feed.run_due() == ["BTC-USD"]
    # Now the bar that closed at :15:00 is published.
    assert feed.snapshot()["BTC-USD"]["last_closed_15m_open"] == close - 900
    assert feed._next_due["BTC-USD"] == close + 900 + 5


def test_refresh_that_crosses_an_hour_close_refetches_the_hour(monkeypatch):
    monkeypatch.setattr(chart_reader, "build_wave_analysis", _fake_wave)
    monkeypatch.setattr(chart_structure, "radar_structure", _fake_structure)
    hour = 101 * 3600
    clock = {"now": hour - 1.0}
    calls = []

    def fetch(product, granularity, count):
        calls.append((clock["now"], granularity))
        rows = _series(clock["now"], granularity, forming=False, duplicate=False)
        if granularity == 900 and clock["now"] < hour:
            clock["now"] = hour + 2.0
        return rows

    feed = _feed(fetch, lambda: clock["now"], settle_seconds=5)
    feed.run_due()
    assert feed._next_due["BTC-USD"] == hour + 5
    clock["now"] = hour + 5
    calls.clear()
    feed.run_due()
    assert [g for _, g in calls] == [3600, 900]  # the new hour bar is fetched
    assert feed.snapshot()["BTC-USD"]["last_closed_1h_open"] == hour - 3600


def test_posture_that_lapses_before_the_in_lock_clock_is_withheld(desk, monkeypatch):
    # Inputs are gathered with sentiment good for 30s; the pass then reads a
    # clock 60s later inside the ledger's lock.
    _enable(monkeypatch, mode="autonomous")
    desk["sentiment"].sources["news:outlet"]["fresh_until"] = time.time() + 30

    class Later:
        @staticmethod
        def time():
            return time.time() + 60

    _warm_feed()
    monkeypatch.setattr(store, "time", Later)
    body = _run_pass(desk)
    assert body["paper_loop_inputs"]["sentiment_postures"] == ["BTC-USD"]
    (decision,) = store.list_decisions(1)
    assert decision["verdict"] == "rejected"
    assert "circuit_breaker:sentiment_posture_unavailable" in decision["reasons"]
    assert store.list_tickets(1) == []
