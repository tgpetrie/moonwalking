from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as backend_app
import signal_outcomes as so_module


def _make_temp_store(tmp_path, enable_controls):
    return enable_controls(
        so_module.SignalOutcomeStore(
            tmp_path / "outcomes.sqlite",
            collection_methodology="v_test_measured",
            publishable_methodology="v_test_measured",
        )
    )


def _insert_row(store, product_id, state, direction, label, n_wins, n_losses):
    conn = store._connect()
    try:
        for i in range(n_wins + n_losses):
            outcome = "followed_through" if i < n_wins else "did_not_follow_through"
            conn.execute(
                """
                INSERT INTO signal_outcomes (
                    signal_id, event_id, product_id, primary_state, read_label,
                    direction, confidence, started_ts, start_price, last_ts, last_price,
                    max_favorable_pct, max_adverse_pct, outcome, complete,
                    methodology_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    f"{product_id}-{state}-{i}",
                    f"evt-{i}",
                    product_id,
                    state,
                    label,
                    direction,
                    80,
                    1700000000 + i * 60,
                    50000.0,
                    1700000000 + i * 60 + 3600,
                    50000.0,
                    2.5 if outcome == "followed_through" else 0.3,
                    -0.5 if outcome == "followed_through" else -2.0,
                    outcome,
                    store.collection_methodology,
                ),
            )
        conn.commit()
    finally:
        conn.close()


def test_coin_history_route_returns_live_status(
    tmp_path, monkeypatch, relaxed_evidence_gate, enable_controls
):
    store = _make_temp_store(tmp_path, enable_controls)
    _insert_row(store, "BTC-USD", "Confirmed", "up", "STRONG_BUY", 10, 5)
    monkeypatch.setattr(backend_app, "signal_outcome_store", store)

    client = backend_app.app.test_client()
    resp = client.get("/api/coin-history/BTC-USD")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "live"
    assert data["product_id"] == "BTC-USD"
    assert data["total_outcomes"] == 15


def test_coin_history_route_normalizes_bare_symbol(
    tmp_path, monkeypatch, relaxed_evidence_gate, enable_controls
):
    store = _make_temp_store(tmp_path, enable_controls)
    _insert_row(store, "ETH-USD", "Confirmed", "up", "STRONG_BUY", 10, 5)
    monkeypatch.setattr(backend_app, "signal_outcome_store", store)

    client = backend_app.app.test_client()
    resp = client.get("/api/coin-history/ETH")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["product_id"] == "ETH-USD"
    assert data["total_outcomes"] == 15


def test_coin_history_route_no_history(
    tmp_path, monkeypatch, relaxed_evidence_gate, enable_controls
):
    store = _make_temp_store(tmp_path, enable_controls)
    monkeypatch.setattr(backend_app, "signal_outcome_store", store)

    client = backend_app.app.test_client()
    resp = client.get("/api/coin-history/UNKNOWN")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "live"
    assert data["total_outcomes"] == 0
    assert data["signal_types"] == []
    assert data["recent_signals"] == []


def test_coin_history_route_returns_what_has_been_graded(tmp_path, monkeypatch):
    """Production's setup: graded outcomes, and no matched controls."""
    store = so_module.SignalOutcomeStore(tmp_path / "outcomes.sqlite")
    _insert_row(store, "BTC-USD", "Breakout", "up", "CONTINUATION FAVORED", 3, 0)
    _insert_row(store, "ETH-USD", "Breakout", "up", "CONTINUATION FAVORED", 200, 0)
    store.observe(
        [{"id": "live-1", "product_id": "BTC-USD", "primary_state": "Building"}],
        {"BTC": 100},
    )
    monkeypatch.setattr(backend_app, "signal_outcome_store", store)

    data = backend_app.app.test_client().get("/api/coin-history/BTC").get_json()

    # Rows are a minute apart: three share one period, 200 cover two.
    assert data["coin_graded_periods"] == 1
    assert data["pending_open_windows"] == 1
    assert data["market_wide_graded_periods"] == 2
    assert data["matched_controls_active"] is False
    assert [
        (c["state"], c["coin_graded_periods"], c["pending_open_windows"])
        for c in data["signal_types"]
    ] == [("Breakout", 1, 0), ("Building", 0, 1)]
    assert all(c["win_rate"] is None for c in data["signal_types"])
    # The list the Coin Dossier shows: what is still running, then the rest.
    assert [
        (line["words"], line["running"], line["count"])
        for line in data["recent_signals"]
    ] == [
        ("Building signal", True, 1),
        ("Start of a rise, extended and unproven", False, 3),
    ]
    assert data["older_signals_left_out"] is False


def test_scorecard_route_returns_what_has_been_graded(tmp_path, monkeypatch):
    store = so_module.SignalOutcomeStore(tmp_path / "outcomes.sqlite")
    _insert_row(store, "BTC-USD", "Breakout", "up", "CONTINUATION FAVORED", 3, 0)
    _insert_row(store, "ETH-USD", "Breakout", "up", "CONTINUATION FAVORED", 200, 0)
    monkeypatch.setattr(backend_app, "signal_outcome_store", store)
    monkeypatch.setattr(
        backend_app.board_outcome_store, "status", lambda: {"boards": {}}
    )

    data = backend_app.app.test_client().get("/api/scorecard").get_json()

    assert data["status"] == "live"
    assert data["boards"] == {"boards": {}}
    signals = data["signals"]
    assert signals["market_wide_graded_periods"] == 2
    assert signals["research_only_rows_excluded"] == 203
    assert signals["matched_controls_active"] is False
    assert signals["overall_win_rate"] is None


def test_coin_history_route_degraded_on_exception(monkeypatch):
    def boom(product_id, **kwargs):
        raise RuntimeError("db exploded")

    monkeypatch.setattr(backend_app.signal_outcome_store, "coin_scorecard", boom)

    client = backend_app.app.test_client()
    resp = client.get("/api/coin-history/BTC")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "degraded"
    assert "error" in data
