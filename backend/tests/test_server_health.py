"""Free disk space on the health payload, and the low-disk warning."""

import logging
import sqlite3
import threading
from types import SimpleNamespace

import pytest

import app as backend_app
import holdings_brief
import server_health

NOW = 1_800_000_000.0
HOUR = 3600


class Sender:
    def __init__(self):
        self.sent = []
        self.on = self.ok = True

    def configured(self):
        return self.on

    def send_html(self, text):
        self.sent.append(text)
        return (True, "sent") if self.ok else (False, "network:TimeoutError")


@pytest.fixture
def disk(monkeypatch):
    """``disk.free`` is the space left in GB; None makes the disk unreadable."""
    state = SimpleNamespace(free=100.0)

    def usage(_path):
        if state.free is None:
            raise PermissionError("disk")
        return SimpleNamespace(free=state.free * 1e9)

    monkeypatch.setattr(server_health.shutil, "disk_usage", usage)
    return state


@pytest.fixture
def store(tmp_path):
    store = holdings_brief.HoldingsBriefStore(tmp_path / "brief.sqlite")
    store._connect().close()
    return store


@pytest.fixture
def watch(store):
    return server_health.DiskWatch(store, Sender())


# --- the health payload -----------------------------------------------------


@pytest.mark.parametrize("free, shown", [(42.1234, 42.12), (0.4, 0.4), (None, None)])
def test_health_reports_free_disk_and_stays_ok(disk, monkeypatch, free, shown):
    monkeypatch.setattr(backend_app, "_mw_ensure_background_started", lambda: None)
    disk.free = free
    response = backend_app.app.test_client().get("/api/health")
    body = response.get_json()
    assert response.status_code == 200 and body["status"] == "ok"
    assert body["disk_free_gb"] == shown
    assert {"uptime_seconds", "errors_5xx"} <= set(body)


@pytest.mark.parametrize("folder", ["data", "not-there-yet/data"])
def test_the_real_disk_is_read(tmp_path, monkeypatch, folder):
    monkeypatch.setattr(server_health, "DATA_DIR", tmp_path / folder)
    (tmp_path / "data").mkdir()
    (tmp_path / "not-there-yet").mkdir()
    assert server_health.disk_free_gb() > 0


def test_a_folder_that_cannot_be_checked_is_not_an_error(monkeypatch):
    def denied():
        raise PermissionError("data")

    monkeypatch.setattr(server_health, "DATA_DIR", SimpleNamespace(exists=denied))
    assert server_health.disk_free_gb() is None


# --- the warning --------------------------------------------------------------


def test_warns_below_the_line_and_then_at_most_every_12_hours(watch, disk):
    disk.free = 1.5
    watch.check(NOW)
    assert watch.sender.sent == []  # on the line is not below it

    disk.free = 1.23
    watch.check(NOW)
    (text,) = watch.sender.sent
    assert "1.23 GB free" in text

    for minutes in range(5, 12 * 60, 5):
        # Dipping under the line again is no reason to repeat it either.
        disk.free = 1.6 if minutes % 60 == 0 else 1.1
        watch.check(NOW + minutes * 60)
    assert len(watch.sender.sent) == 1
    watch.check(NOW + 12 * HOUR)
    assert len(watch.sender.sent) == 2


def test_a_restart_does_not_repeat_the_warning(watch, store, disk):
    disk.free = 1.0
    watch.check(NOW)
    fresh = holdings_brief.HoldingsBriefStore(store.db_path)
    restarted = server_health.DiskWatch(fresh, Sender())
    restarted.check(NOW + HOUR)
    assert restarted.sender.sent == []
    restarted.check(NOW + 12 * HOUR)
    assert len(restarted.sender.sent) == 1


def test_a_clock_that_was_ahead_does_not_mute_it_for_longer(watch, disk):
    disk.free = 1.0
    watch.check(NOW + 90 * 24 * HOUR)
    watch.check(NOW)
    assert len(watch.sender.sent) == 2


def test_a_failed_message_is_tried_again_at_the_next_check(watch, disk):
    disk.free = 1.0
    watch.sender.ok = False
    watch.check(NOW)
    watch.sender.ok = True
    watch.check(NOW + 300)
    watch.check(NOW + 600)
    assert len(watch.sender.sent) == 2


def test_the_limit_holds_while_the_database_fails(watch, store, disk, monkeypatch):
    def full():
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(store, "_connect", full)
    disk.free = 0.0
    watch.check(NOW)
    watch.check(NOW + HOUR)
    assert len(watch.sender.sent) == 1


def test_it_does_not_create_the_holdings_database(tmp_path, disk):
    store = holdings_brief.HoldingsBriefStore(tmp_path / "none" / "brief.sqlite")
    watch = server_health.DiskWatch(store, Sender())
    disk.free = 1.0
    watch.check(NOW)
    watch.check(NOW + HOUR)
    assert len(watch.sender.sent) == 1 and not store.db_path.exists()


def test_without_telegram_the_log_gets_it_at_the_same_pace(watch, disk, caplog):
    disk.free = 1.0
    watch.sender.on = False
    with caplog.at_level(logging.WARNING):
        for hours in (0, 1, 11, 12):
            watch.check(NOW + hours * HOUR)
    assert watch.sender.sent == []
    assert [r.message for r in caplog.records] == ["Server disk low: 1.00 GB free"] * 2


@pytest.mark.parametrize("free", [None, 100.0])
def test_an_unreadable_or_roomy_disk_warns_nobody(watch, disk, free):
    disk.free = free
    watch.check(NOW)
    assert watch.sender.sent == []


# --- running it -----------------------------------------------------------------


def test_the_loop_outlives_a_check_that_raises(watch, monkeypatch):
    checks, waits = [], []

    def check(_now):
        checks.append(1)
        raise RuntimeError("check")

    stop = SimpleNamespace(is_set=lambda: len(checks) >= 3, wait=waits.append)
    monkeypatch.setattr(watch, "check", check)
    watch.loop(stop)
    assert len(checks) == 3 and waits == [300] * 3


@pytest.mark.parametrize("switch, started", [(None, 1), ("1", 1), ("0", 0)])
def test_it_runs_on_its_own_without_the_holdings_alerts(monkeypatch, switch, started):
    names = []

    class Thread:
        def __init__(self, target=None, args=(), name="", daemon=None):
            self.name = name

        def start(self):
            names.append(self.name)

        def is_alive(self):
            return True

    monkeypatch.delenv("COINBASE_PORTFOLIO_OWNER_EMAIL", raising=False)
    if switch is None:
        monkeypatch.delenv("MW_DISK_WATCH_ENABLED", raising=False)
    else:
        monkeypatch.setenv("MW_DISK_WATCH_ENABLED", switch)
    monkeypatch.setattr(backend_app, "_DISK_WATCH_THREAD", None)
    monkeypatch.setattr(backend_app, "_DISK_WATCH_STOP", threading.Event())
    monkeypatch.setattr(backend_app.threading, "Thread", Thread)
    for _ in range(2):  # every request calls it again
        backend_app._maybe_start_disk_watch()
    assert names == ["mw-disk-watch"] * started


def test_starting_the_server_starts_it(monkeypatch):
    calls = []
    for name in [n for n in vars(backend_app) if n.startswith("_maybe_start_")]:
        monkeypatch.setattr(backend_app, name, lambda name=name: calls.append(name))
    monkeypatch.setattr(backend_app, "ensure_price_db", lambda: None)
    monkeypatch.setattr(
        backend_app, "_MW_BG_THREAD", SimpleNamespace(is_alive=lambda: True)
    )
    monkeypatch.delenv("FLASK_DEBUG", raising=False)
    backend_app._mw_ensure_background_started()
    assert "_maybe_start_disk_watch" in calls
