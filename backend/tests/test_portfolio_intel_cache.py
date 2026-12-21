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
    monkeypatch.setattr(backend_app, "_PORTFOLIO_INTEL_GENERATION", {})
    state = {
        "builds": [],
        "release": threading.Event(),
        "block": False,
        "snapshot_cache": "",
    }
    state["release"].set()

    def fake_build(user, *, force=False):
        state["builds"].append(force)
        if state["block"]:
            assert state["release"].wait(5), "test never released the build"
        payload = {"holdings": [], "build": len(state["builds"])}
        with backend_app._PORTFOLIO_INTEL_LOCK:
            backend_app._PORTFOLIO_INTEL_CACHE[user["id"]] = (
                clock(),
                payload,
                state["snapshot_cache"],
            )
        return {**payload, "_snapshot_cache": state["snapshot_cache"]}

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


def test_an_answer_built_on_refreshing_holdings_is_marked_and_redone(intel):
    intel["snapshot_cache"] = "background"
    first = _get(intel)
    assert first["cache"] == "background"  # the page keeps re-reading
    assert "_snapshot_cache" not in first
    intel["snapshot_cache"] = ""
    intel["clock"].now += backend_app._PORTFOLIO_INTEL_STALE_SNAPSHOT_REBUILD_S
    _get(intel)
    backend_app._PORTFOLIO_INTEL_BUILDING[OWNER["id"]].join(5)
    newer = _get(intel)
    assert newer["build"] == 2 and newer["cache"] == "fresh"


def test_a_build_started_before_a_cost_basis_edit_never_publishes(monkeypatch):
    import portfolio_mode

    monkeypatch.setattr(backend_app, "_PORTFOLIO_INTEL_CACHE", {})
    monkeypatch.setattr(backend_app, "_PORTFOLIO_INTEL_GENERATION", {})

    class EditDuringBuild:
        def snapshot_for_page(self):
            # The owner saves a cost basis while this build is running.
            backend_app._forget_portfolio_intel(OWNER["id"])
            return {"holdings": [{"symbol": "BTC", "price_usd": 1.0}]}

    monkeypatch.setattr(portfolio_mode, "get_portfolio_service", EditDuringBuild)
    monkeypatch.setattr(watchlist, "get_manual_cost_basis", lambda _uid: {})
    monkeypatch.setattr(watchlist, "sync_portfolio_to_watchlist", lambda *_a: None)
    for name in (
        "_gather_board_data_for_symbols",
        "_gather_levels_for_symbols",
        "_gather_positioning_for_symbols",
    ):
        monkeypatch.setattr(backend_app, name, lambda *_a, **_k: {})
    monkeypatch.setattr(backend_app, "build_event_evolution", lambda _e: [])
    monkeypatch.setattr(backend_app, "enrich_portfolio", lambda snap, **_k: dict(snap))

    built = backend_app._build_portfolio_intel(dict(OWNER))
    assert built["holdings"][0]["symbol"] == "BTC"  # the caller still gets it
    assert OWNER["id"] not in backend_app._PORTFOLIO_INTEL_CACHE  # but it is not kept

    class NoEdit:
        def snapshot_for_page(self):
            return {"holdings": [{"symbol": "ETH", "price_usd": 2.0}]}

    monkeypatch.setattr(portfolio_mode, "get_portfolio_service", NoEdit)
    backend_app._build_portfolio_intel(dict(OWNER))  # a build after the edit
    _, kept, _ = backend_app._PORTFOLIO_INTEL_CACHE[OWNER["id"]]
    assert kept["holdings"][0]["symbol"] == "ETH"
