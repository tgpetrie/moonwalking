"""The app's real loops start with the server's first request, never a test's."""

import pytest

import app as backend_app


def test_a_request_from_a_test_starts_no_loop():
    assert backend_app.app.test_client().get("/server-info").status_code == 200
    # Nor did a request from any test before this one.
    assert backend_app._MW_BG_THREAD is None
    assert backend_app._MW_VOLUME_THREAD is None


@pytest.fixture
def started(monkeypatch, real_startup):
    """A server that has had no request yet. Everything about its startup is real
    except the threads: this lists the loop each one would run."""
    loops = []

    class Thread:
        def __init__(self, target=None, args=(), name="", daemon=None):
            self.loop = target.__name__

        def start(self):
            loops.append(self.loop)

        def is_alive(self):
            return True

    for name in [n for n in vars(backend_app) if n.endswith("_THREAD")]:
        monkeypatch.setattr(backend_app, name, None)
    monkeypatch.setattr(backend_app, "_BACKFILL_1H_STARTED", False)
    monkeypatch.setattr(backend_app.threading, "Thread", Thread)
    monkeypatch.setattr(backend_app, "_mw_ensure_background_started", real_startup)
    for name in (
        "COINBASE_PORTFOLIO_OWNER_EMAIL",  # the owner's loops have their own tests
        "FLASK_DEBUG",
        "MW_ALERT_RULES_SCAN_ENABLED",
        "MW_PORTFOLIO_REFRESH_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)
    return loops


@pytest.mark.parametrize(
    "loop",
    [
        "background_crypto_updates",
        "_volume1h_updater_loop",
        "_alert_rules_evaluator_loop",
        "_owner_portfolio_refresh_loop",
        "_backfill_1h_baseline_thread",
        "_spot_volume_loop",
    ],
)
def test_the_first_request_to_the_server_starts_each_loop_once(started, loop):
    client = backend_app.app.test_client()
    for _ in range(2):  # every request asks for them
        assert client.get("/server-info").status_code == 200
    assert started.count(loop) == 1
