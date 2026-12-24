"""A failing or hung neighbour must not hold back a held coin's stop alert."""

import sqlite3
import threading
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
import requests

import app as backend_app
import holding_proximity
import holdings_brief
import holdings_watch
import market_movers
import portfolio_mode
import telegram_delivery

STOP = 0.0126
COIN = dict(
    symbol="LMTS",
    available=True,
    stop_trigger=0.0120,
    first_trim=0.0160,
    atr_pct=1.0,
    price_increment="0.0001",
    quantity=100_000,
)


class Sender:
    def __init__(self):
        self.sent = []

    def configured(self):
        return True

    def send_html(self, text):
        self.sent.append(text)
        return True, "sent"


@pytest.fixture
def live(tmp_path, monkeypatch):
    """The app's own watch tick on one coin with a protective stop. Only the
    prices, Telegram and the database path are replaced."""
    for name in ("MW_HOLDINGS_WATCH_ENABLED", "MW_WATCH_STOP_COOLDOWN_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MW_WATCH_PROXIMITY_MODE", "state")
    monkeypatch.setenv("SELL_LEVELS_MODE", "v1")
    monkeypatch.setenv("COINBASE_WS_ENABLED", "false")
    store = holdings_brief.HoldingsBriefStore(tmp_path / "brief.sqlite")
    store.record([COIN], [], now=time.time(), meta={"portfolio_total_usd": 10_000})
    with closing(store._connect()) as db, db:
        db.execute("INSERT INTO holding_defense_state VALUES('LMTS',0.0135,?)", (STOP,))
    sender = Sender()
    monkeypatch.setattr(holdings_brief, "_STORE", store)
    monkeypatch.setattr(telegram_delivery, "sender", sender)
    monkeypatch.setattr(holdings_watch, "watcher", holdings_watch.HoldingsWatcher())

    def play(*prices):
        """Tick once at each price. Returns the stop messages sent on the way."""
        before = len(sender.sent)
        for price in prices:
            monkeypatch.setattr(
                backend_app,
                "last_current_prices",
                {"data": {"LMTS-USD": price}, "timestamp": time.time()},
            )
            backend_app._holdings_watch_tick()
        return [t for t in sender.sent[before:] if "stop" in t.lower()]

    return SimpleNamespace(store=store, sender=sender, play=play)


class Hung:
    """A Coinbase call that hangs until released, then times out."""

    def __init__(self, error):
        self.error = error
        self.entered = threading.Event()
        self.release = threading.Event()

    def __call__(self, *_args, **_kwargs):
        self.entered.set()
        self.release.wait(30)
        raise self.error

    def during(self, target, check):
        """Run ``check`` while ``target`` is stuck in this call."""
        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        try:
            assert self.entered.wait(10)
            check()
            assert thread.is_alive()
        finally:
            self.release.set()
        thread.join(10)
        assert not thread.is_alive()


# --- market movers and Coinbase order polling -------------------------------


def test_a_hung_mover_scan_does_not_hold_back_a_stop_alert(live, tmp_path, monkeypatch):
    hung = Hung(requests.Timeout("Coinbase"))
    store = market_movers.MoverStore(tmp_path / "movers.sqlite")
    monkeypatch.setattr(market_movers, "scanner", market_movers.MoverScanner(store))
    monkeypatch.setattr(backend_app, "_fetch_spot_products", hung)
    scans = []

    def breach():
        assert len(live.play(0.0129, 0.0124)) == 1

    hung.during(lambda: scans.append(backend_app._market_movers_tick()), breach)
    assert scans == [{"skipped": "coinbase_unavailable"}]


def test_a_hung_order_poll_does_not_hold_back_a_stop_alert(live, monkeypatch):
    hung = Hung(
        portfolio_mode.CoinbaseRequestError("Coinbase did not respond in time.")
    )
    empty = lambda: portfolio_mode.PageResult([])
    service = portfolio_mode.PortfolioService(
        SimpleNamespace(
            get_key_permissions=lambda: {"can_view": True},
            list_accounts=empty,
            list_fills=empty,
            list_open_orders=hung,
        )
    )
    monkeypatch.setattr(portfolio_mode, "_SERVICE", service)

    def breach():
        (text,) = live.play(0.0129, 0.0124)
        assert "Coinbase stop order status unknown" in text

    hung.during(service.snapshot, breach)


@pytest.mark.parametrize(
    "module, name",
    [
        (portfolio_mode, "get_portfolio_service"),
        (backend_app, "_holdings_volume_ratios"),
    ],
)
def test_a_failing_coinbase_read_costs_only_its_own_detail(
    live, monkeypatch, module, name
):
    def fail(*_args, **_kwargs):
        raise requests.ConnectionError("Coinbase")

    monkeypatch.setattr(module, name, fail)
    assert len(live.play(0.0129, 0.0124)) == 1


def test_a_message_that_cannot_be_laid_out_is_sent_plain(live, monkeypatch):
    def fail(*_args, **_kwargs):
        raise ValueError("bad order row")

    monkeypatch.setattr(holdings_watch, "format_message", fail)
    (text,) = live.play(0.0129, 0.0124)
    assert "LMTS is at or below its stop" in text and "0.0124" in text


# --- a full or locked database ----------------------------------------------


# From well above the stop, and from just above it, where only the state change
# (not a recovery) reports the breach.
@pytest.mark.parametrize("before", [0.0129, 0.0127])
@pytest.mark.parametrize("readable", [True, False])
def test_a_breach_is_sent_once_while_the_database_fails(
    live, monkeypatch, readable, before
):
    live.play(before)
    connect = live.store._connect

    def failing():
        if not readable:
            raise sqlite3.OperationalError("disk I/O error")
        db = connect()
        db.execute("PRAGMA query_only=ON")
        return db

    with monkeypatch.context() as patch:
        patch.setattr(live.store, "_connect", failing)
        assert len(live.play(0.0124, 0.0124, 0.0127, 0.0125)) == 1
    assert live.play(0.0125) == []  # back to normal: recorded, not resent
    assert [a["kind"] for a in live.store.recent_alerts(20)].count("stop_hit") == 1
    fresh = holdings_brief.HoldingsBriefStore(live.store.db_path)
    assert holding_proximity.load(fresh)["LMTS"]["state"] == "STOP_HIT"


# --- the loop and its startup -------------------------------------------------


class Stop:
    """Ends the loop after ``ticks`` watch ticks, without sleeping."""

    def __init__(self, ticks):
        self.left = ticks

    def is_set(self):
        return self.left <= 0

    def wait(self, _seconds):
        return self.is_set()


@pytest.fixture
def loop(monkeypatch):
    """Runs the real loop around a given brief and tick. Returns their log."""

    def run(brief=lambda: None, tick=lambda: None, ticks=3):
        stop, log = Stop(ticks), []

        def logged_brief(now=None):
            log.append("brief")
            brief()
            log.append("brief done")

        def logged_tick(now=None):
            log.append("tick")
            stop.left -= 1
            tick()

        monkeypatch.setattr(backend_app, "_holdings_brief_cycle", logged_brief)
        monkeypatch.setattr(backend_app, "_holdings_watch_tick", logged_tick)
        monkeypatch.setenv("MW_HOLDINGS_WATCH_ENABLED", "1")
        thread = threading.Thread(
            target=backend_app._holdings_brief_loop, args=(stop,), daemon=True
        )
        thread.start()
        thread.join(10)
        return list(log)  # a brief released later still writes to its own

    return run


def _age_snapshot(store, seconds):
    with closing(store._connect()) as db, db:
        db.execute(
            "UPDATE holdings_brief_snapshots SET created_ts = created_ts - ?",
            (seconds,),
        )


def test_a_restart_watches_beside_a_hung_first_brief(live, loop):
    release = threading.Event()
    log = loop(brief=lambda: release.wait(30))
    release.set()
    assert log.count("tick") == 3 and "brief done" not in log


def test_without_recent_levels_the_first_brief_goes_first(live, loop):
    _age_snapshot(live.store, 6 * 3600)
    log = loop(brief=lambda: time.sleep(0.05))
    assert log[:3] == ["brief", "brief done", "tick"]


def test_a_hung_first_brief_is_not_waited_for_forever(live, loop, monkeypatch):
    _age_snapshot(live.store, 6 * 3600)
    monkeypatch.setattr(backend_app, "_HOLDINGS_FIRST_BRIEF_WAIT_S", 0.05)
    release = threading.Event()
    log = loop(brief=lambda: release.wait(30))
    release.set()
    assert log.count("tick") == 3 and "brief done" not in log


def test_the_loop_outlives_a_tick_that_raises(live, loop):
    def fail():
        raise RuntimeError("tick")

    assert loop(tick=fail).count("tick") == 3


def test_the_watch_runs_when_no_brief_thread_can_start(live, loop, monkeypatch):
    start = threading.Thread.start

    def no_briefs(thread):
        if thread.name == "mw-holdings-brief-cycle":
            raise RuntimeError("can't start new thread")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", no_briefs)
    monkeypatch.setattr(holdings_brief, "next_run_ts", lambda now, interval: 0)
    assert loop() == ["tick"] * 3


@pytest.mark.parametrize(
    "broken", ["_start_market_movers", "_start_clean_zone_scanner"]
)
def test_a_scanner_that_cannot_start_leaves_the_others_running(monkeypatch, broken):
    started = []

    class Thread:
        def __init__(self, target=None, args=(), name="", daemon=None):
            self.name = name

        def start(self):
            started.append(self.name)

        def is_alive(self):
            return True

    def fail():
        raise RuntimeError("can't start new thread")

    monkeypatch.setenv("COINBASE_PORTFOLIO_OWNER_EMAIL", "owner@example.com")
    monkeypatch.setenv("MW_MARKET_MOVERS_ENABLED", "1")
    for name in ("MW_HOLDINGS_BRIEF_ENABLED", "MW_CLEAN_ZONE_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(backend_app, "_HOLDINGS_BRIEF_THREAD", None)
    monkeypatch.setattr(backend_app, "_HOLDINGS_BRIEF_STOP", threading.Event())
    monkeypatch.setattr(backend_app.threading, "Thread", Thread)
    monkeypatch.setattr(backend_app, broken, fail)
    backend_app._maybe_start_holdings_brief()
    backend_app._maybe_start_holdings_brief()  # every request calls it again
    assert started[0] == "mw-holdings-brief"
    assert started.count("mw-holdings-brief") == 1
    scanners = {"mw-market-movers", "mw-clean-zone-scanner"} & set(started)
    assert len(scanners) == 1
