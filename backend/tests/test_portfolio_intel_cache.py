"""A Portfolio visit gets the last finished intel answer at once."""

import threading

import pytest

try:
    import app as backend_app
except Exception:  # pragma: no cover - fallback import path
    from backend import app as backend_app
import watchlist

OWNER = {"id": 7, "email": "owner@example.test"}


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def intel(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(backend_app.time, "monotonic", clock)
    monkeypatch.setenv("COINBASE_PORTFOLIO_OWNER_EMAIL", OWNER["email"])
    monkeypatch.setattr(watchlist, "get_authenticated_user", lambda: dict(OWNER))
    monkeypatch.setattr(backend_app, "_PORTFOLIO_INTEL_CACHE", {})
    monkeypatch.setattr(backend_app, "_PORTFOLIO_INTEL_BUILDING", {})
    state = {"builds": [], "release": threading.Event(), "block": False}
    state["release"].set()

    def fake_build(user, *, force=False):
        state["builds"].append(force)
        if state["block"]:
            assert state["release"].wait(5), "test never released the build"
        payload = {"holdings": [], "build": len(state["builds"])}
        with backend_app._PORTFOLIO_INTEL_LOCK:
            backend_app._PORTFOLIO_INTEL_CACHE[user["id"]] = (clock(), payload)
        return payload

    monkeypatch.setattr(backend_app, "_build_portfolio_intel", fake_build)
    state["clock"] = clock
    state["client"] = backend_app.app.test_client()
    return state


def _get(state, query=""):
    response = state["client"].get(f"/api/portfolio/intel{query}")
    assert response.status_code == 200
    return response.get_json()


def test_first_visit_builds_then_recent_visits_reuse_it(intel):
    first = _get(intel)
    assert first["build"] == 1 and first["cache"] == "fresh"
    intel["clock"].now += 10
    again = _get(intel)
    assert again["build"] == 1 and again["age_seconds"] == 10
    assert intel["builds"] == [False]


def test_an_older_answer_is_served_at_once_and_rebuilt_behind_it(intel):
    _get(intel)
    intel["clock"].now += 120
    intel["block"] = True
    intel["release"].clear()
    try:
        served = _get(intel)  # would hang here if the visit waited on the build
        assert served["build"] == 1
        assert served["cache"] == "background"
        assert served["age_seconds"] == 120
        _get(intel)  # a second visit does not start a second rebuild
        assert intel["builds"] == [False, False]
    finally:
        intel["release"].set()
        backend_app._PORTFOLIO_INTEL_BUILDING[OWNER["id"]].join(5)
    newer = _get(intel)
    assert newer["build"] == 2 and newer["cache"] == "fresh"


def test_refresh_button_always_rebuilds_and_waits(intel):
    _get(intel)
    forced = _get(intel, "?refresh=1")
    assert forced["build"] == 2 and forced["cache"] == "forced"
    assert intel["builds"] == [False, True]


def test_a_very_old_answer_is_not_shown(intel):
    _get(intel)
    intel["clock"].now += backend_app._PORTFOLIO_INTEL_MAX_AGE_S + 1
    assert _get(intel)["build"] == 2


def test_other_members_never_get_the_owners_answer(intel, monkeypatch):
    _get(intel)
    monkeypatch.setattr(
        watchlist,
        "get_authenticated_user",
        lambda: {"id": 8, "email": "b@example.test"},
    )
    assert intel["client"].get("/api/portfolio/intel").status_code == 403
