import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as backend_app
import watchlist


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("MW_PAPER_EXECUTION_DB", str(tmp_path / "paper.sqlite"))
    monkeypatch.setenv("COINBASE_PORTFOLIO_OWNER_EMAIL", "owner@example.test")
    monkeypatch.setattr(
        watchlist,
        "get_authenticated_user",
        lambda: {"id": 1, "email": "owner@example.test"},
    )
    monkeypatch.setattr(backend_app, "_mw_ensure_background_started", lambda: None)
    monkeypatch.setattr(
        backend_app, "_trusted_execution_sentiment", lambda symbol: None
    )
    monkeypatch.setitem(backend_app.app.config, "TESTING", True)
    return backend_app.app.test_client()


TICKET = {
    "product_id": "BTC-USD",
    "side": "buy",
    "intent_type": "entry",
    "entry_price": 100,
    "stop_trigger_price": 95,
    "stop_limit_price": 94,
    "target_price": 115,
    "base_size": 1,
    "rr_planned": 99,
}


def test_owner_only_mode_and_persisted_paper_approval(client, monkeypatch):
    monkeypatch.setattr(watchlist, "get_authenticated_user", lambda: None)
    assert client.get("/api/execution-agent/mode").status_code == 401
    monkeypatch.setattr(
        watchlist,
        "get_authenticated_user",
        lambda: {"id": 2, "email": "other@example.test"},
    )
    assert (
        client.post("/api/execution-agent/mode", json={"mode": "guardian"}).status_code
        == 403
    )
    monkeypatch.setattr(
        watchlist,
        "get_authenticated_user",
        lambda: {"id": 1, "email": "owner@example.test"},
    )
    assert (
        client.post("/api/execution-agent/mode", json={"mode": "invalid"}).status_code
        == 400
    )
    assert client.get("/api/execution-agent/mode").json["mode"] == "advisory"
    staged = client.post(
        "/api/execution-agent/tickets", json={"action": "stage", "ticket": TICKET}
    ).json["ticket"]
    assert staged["rr_planned"] == 2.5
    assert staged["status"] == "staged_for_approval"
    approved = client.post(
        "/api/execution-agent/tickets",
        json={"action": "approve", "ticket_id": staged["id"]},
    ).json
    assert approved["paper"] and approved["ticket"]["status"] == "approved_paper"
    assert (
        client.get("/api/execution-agent/tickets").json["tickets"][0]["status"]
        == "approved_paper"
    )
    assert (
        client.post(
            "/api/execution-agent/tickets",
            json={"action": "approve", "ticket_id": staged["id"]},
        ).status_code
        == 400
    )
    monkeypatch.setattr(
        watchlist,
        "get_authenticated_user",
        lambda: {"id": 3, "email": "owner@example.test"},
    )
    assert client.get("/api/execution-agent/tickets").json["tickets"] == []
    assert (
        client.post(
            "/api/execution-agent/tickets",
            json={"action": "approve", "ticket_id": staged["id"]},
        ).status_code
        == 404
    )


def test_autonomous_block_cannot_be_approved_and_guardian_cannot_trust_client_held_flag(
    client, monkeypatch
):
    client.post("/api/execution-agent/mode", json={"mode": "autonomous"})
    blocked = client.post(
        "/api/execution-agent/tickets", json={"action": "stage", "ticket": TICKET}
    ).json["ticket"]
    assert blocked["status"] == "blocked_by_circuit_breaker"
    assert "open_positions_unavailable" not in blocked["block_reasons"]
    assert "sentiment_posture_unavailable" in blocked["block_reasons"]
    assert (
        client.post(
            "/api/execution-agent/tickets",
            json={"action": "approve", "ticket_id": blocked["id"]},
        ).status_code
        == 400
    )
    client.post("/api/execution-agent/mode", json={"mode": "guardian"})
    import portfolio_mode

    class Portfolio:
        def snapshot(self):
            return {
                "status": "stale",
                "holdings": [{"product_id": "BTC-USD", "available_quantity": 1}],
            }

    monkeypatch.setattr(portfolio_mode, "get_portfolio_service", lambda: Portfolio())
    sell = dict(
        TICKET, side="sell", intent_type="protective_stop_limit", position_held=True
    )
    preview = client.post(
        "/api/execution-agent/tickets", json={"action": "preview", "ticket": sell}
    ).json["ticket"]
    assert preview["status"] == "staged_for_approval"
    monkeypatch.setattr(
        Portfolio,
        "snapshot",
        lambda self: {
            "status": "live",
            "holdings": [{"product_id": "BTC-USD", "available_quantity": 1}],
        },
    )
    preview = client.post(
        "/api/execution-agent/tickets", json={"action": "preview", "ticket": sell}
    ).json["ticket"]
    assert preview["status"] == "auto_approved_guardian"
    sell["base_size"] = 2
    preview = client.post(
        "/api/execution-agent/tickets", json={"action": "preview", "ticket": sell}
    ).json["ticket"]
    assert preview["status"] == "staged_for_approval"


def test_chart_includes_paper_ticket_only_for_owner(client, monkeypatch):
    ticket = client.post(
        "/api/execution-agent/tickets", json={"action": "stage", "ticket": TICKET}
    ).json["ticket"]
    candles = [[1_700_000_000 + i * 3600, 90, 110, 100, 105, 10] for i in range(60)]
    monkeypatch.setattr(
        backend_app, "_fetch_coinbase_candles", lambda *args, **kwargs: candles[::-1]
    )
    import chart_reader

    monkeypatch.setattr(
        chart_reader, "fetch_multi_year_daily_candles", lambda product, years=3: []
    )
    import catalyst_sentiment

    class Unavailable:
        def symbol(self, symbol):
            return {}

        def source_health(self):
            return {}

    monkeypatch.setattr(catalyst_sentiment, "get_service", lambda: Unavailable())
    assert (
        client.get("/api/chart-read/BTC").json["paper_order_ticket"]["id"]
        == ticket["id"]
    )
    monkeypatch.setattr(watchlist, "get_authenticated_user", lambda: None)
    assert "paper_order_ticket" not in client.get("/api/chart-read/BTC").json


def test_autonomous_risk_ledger_fill_close_and_daily_loss(client, monkeypatch):
    import paper_execution_store

    monkeypatch.setattr(
        backend_app, "_trusted_execution_sentiment", lambda symbol: "quiet"
    )
    client.post("/api/execution-agent/mode", json={"mode": "autonomous"})
    ticket = client.post(
        "/api/execution-agent/tickets", json={"action": "stage", "ticket": TICKET}
    ).json["ticket"]
    assert ticket["status"] == "auto_approved_autonomous"
    assert ticket["reference_price_source"] == "operator_supplied_paper_ticket"
    snapshot = paper_execution_store.account_risk_snapshot(1)
    # One account R is $10 (equity $1,000 x 1%); the ticket's stop risk is
    # 1 x (100 - 94) = $6.
    assert snapshot["open_positions"] == 1
    assert snapshot["open_risk_usd"] == pytest.approx(6)
    assert ticket["account_risk"]["candidate_risk_r"] == pytest.approx(0.6)
    assert (
        client.post(
            "/api/execution-agent/tickets",
            json={"action": "fill", "ticket_id": ticket["id"], "fill_price": 101},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/execution-agent/tickets",
            json={"action": "fill", "ticket_id": ticket["id"], "fill_price": 100},
        ).json["ticket"]["status"]
        == "filled_paper"
    )
    assert (
        client.post(
            "/api/execution-agent/tickets",
            json={"action": "fill", "ticket_id": ticket["id"], "fill_price": 100},
        ).status_code
        == 400
    )
    closed = client.post(
        "/api/execution-agent/tickets",
        json={"action": "close", "ticket_id": ticket["id"], "exit_price": 88},
    ).json["ticket"]
    # The trade's own R multiple is kept for analytics ...
    assert closed["realized_r"] == -2
    assert (
        closed["fill_price_source"]
        == closed["exit_price_source"]
        == "operator_supplied_paper_fill"
    )
    assert closed["created_ts"] <= closed["filled_ts"] <= closed["closed_ts"]
    # ... but the daily cap counts dollars in account R: -$12 is -1.2R.
    snapshot = paper_execution_store.account_risk_snapshot(1)
    assert snapshot["open_positions"] == 0
    assert snapshot["daily_realized_usd"] == pytest.approx(-12)
    assert snapshot["daily_realized_r"] == pytest.approx(-1.2)
    # -1.2R realized plus 0.6R at risk stays inside the 2R worst case.
    second = client.post(
        "/api/execution-agent/tickets", json={"action": "stage", "ticket": TICKET}
    ).json["ticket"]
    assert second["status"] == "auto_approved_autonomous"
    assert second["account_risk"]["worst_case_daily_r"] == pytest.approx(-1.8)
    client.post(
        "/api/execution-agent/tickets",
        json={"action": "fill", "ticket_id": second["id"], "fill_price": 100},
    )
    client.post(
        "/api/execution-agent/tickets",
        json={"action": "close", "ticket_id": second["id"], "exit_price": 92},
    )
    assert paper_execution_store.account_risk_snapshot(1)[
        "daily_realized_r"
    ] == pytest.approx(-2.0)
    blocked = client.post(
        "/api/execution-agent/tickets", json={"action": "stage", "ticket": TICKET}
    ).json["ticket"]
    assert blocked["status"] == "blocked_by_circuit_breaker"
    assert "max_daily_loss_reached" in blocked["block_reasons"]
    assert "daily_loss_cap_r_exceeded" in blocked["block_reasons"]
    assert (
        client.post(
            "/api/execution-agent/tickets",
            json={"action": "close", "ticket_id": ticket["id"], "exit_price": 100},
        ).status_code
        == 400
    )
    monkeypatch.setattr(
        watchlist,
        "get_authenticated_user",
        lambda: {"id": 3, "email": "owner@example.test"},
    )
    other = paper_execution_store.account_risk_snapshot(3)
    assert (
        other["open_positions"],
        other["daily_realized_r"],
        other["open_risk_usd"],
    ) == (0, 0, 0)
    assert (
        client.post(
            "/api/execution-agent/tickets",
            json={"action": "close", "ticket_id": ticket["id"], "exit_price": 100},
        ).status_code
        == 404
    )


def test_autonomous_reserves_approved_orders_within_the_worst_case_cap(
    client, monkeypatch
):
    monkeypatch.setattr(
        backend_app, "_trusted_execution_sentiment", lambda symbol: "quiet"
    )
    client.post("/api/execution-agent/mode", json={"mode": "autonomous"})
    stage = lambda: client.post(
        "/api/execution-agent/tickets", json={"action": "stage", "ticket": TICKET}
    ).json[
        "ticket"
    ]  # noqa: E731
    tickets = [stage() for _ in range(5)]
    # 3 x 0.6R reserved = 1.8R; a fourth would take the worst case to 2.4R.
    assert [t["status"] for t in tickets] == ["auto_approved_autonomous"] * 3 + [
        "blocked_by_circuit_breaker"
    ] * 2
    assert tickets[3]["block_reasons"] == ["daily_loss_cap_r_exceeded"]
    approved = client.get("/api/execution-agent/tickets").json["tickets"]
    approved = [t for t in approved if t["status"] == "auto_approved_autonomous"][1]
    assert (
        client.post(
            "/api/execution-agent/tickets",
            json={"action": "cancel", "ticket_id": approved["id"]},
        ).json["ticket"]["status"]
        == "cancelled_paper"
    )
    assert stage()["status"] == "auto_approved_autonomous"


def test_autonomous_split_caps_block_the_fifth_on_open_positions(client, monkeypatch):
    monkeypatch.setenv("COINBASE_PAPER_LOOP_MAX_OPEN_RISK_R", "3.5")
    monkeypatch.setattr(
        backend_app, "_trusted_execution_sentiment", lambda symbol: "quiet"
    )
    client.post("/api/execution-agent/mode", json={"mode": "autonomous"})
    tickets = [
        client.post(
            "/api/execution-agent/tickets", json={"action": "stage", "ticket": TICKET}
        ).json["ticket"]
        for _ in range(5)
    ]
    assert [t["status"] for t in tickets] == ["auto_approved_autonomous"] * 4 + [
        "blocked_by_circuit_breaker"
    ]
    assert "max_open_positions_reached" in tickets[4]["block_reasons"]
    assert "max_open_risk_r_exceeded" not in tickets[4]["block_reasons"]
    assert tickets[3]["account_risk"]["open_and_candidate_risk_r"] == pytest.approx(2.4)


def test_autonomous_split_caps_block_on_open_risk(client, monkeypatch):
    monkeypatch.setenv("COINBASE_PAPER_LOOP_MAX_OPEN_RISK_R", "1")
    monkeypatch.setattr(
        backend_app, "_trusted_execution_sentiment", lambda symbol: "quiet"
    )
    client.post("/api/execution-agent/mode", json={"mode": "autonomous"})
    tickets = [
        client.post(
            "/api/execution-agent/tickets", json={"action": "stage", "ticket": TICKET}
        ).json["ticket"]
        for _ in range(2)
    ]
    assert tickets[0]["status"] == "auto_approved_autonomous"
    assert tickets[1]["block_reasons"] == ["max_open_risk_r_exceeded"]


def test_guardian_reservations_count_once_each_and_sells_are_not_capped(
    client, monkeypatch
):
    import paper_execution_store

    client.post("/api/execution-agent/mode", json={"mode": "guardian"})
    staged = [
        client.post(
            "/api/execution-agent/tickets", json={"action": "stage", "ticket": TICKET}
        ).json["ticket"]
        for _ in range(2)
    ]
    assert [t["status"] for t in staged] == ["staged_for_approval"] * 2
    assert "account_risk" not in staged[0]
    snapshot = paper_execution_store.account_risk_snapshot(1)
    assert snapshot["open_positions"] == 2
    assert snapshot["open_risk_usd"] == pytest.approx(12)
    client.post(
        "/api/execution-agent/tickets",
        json={"action": "approve", "ticket_id": staged[0]["id"]},
    )
    snapshot = paper_execution_store.account_risk_snapshot(1)
    assert (snapshot["open_positions"], snapshot["open_risk_usd"]) == (
        2,
        pytest.approx(12),
    )
    # Protective sells keep their own path even in autonomous mode at the cap.
    monkeypatch.setattr(
        backend_app, "_trusted_execution_sentiment", lambda symbol: "quiet"
    )
    client.post("/api/execution-agent/mode", json={"mode": "autonomous"})
    sell = dict(
        TICKET, side="sell", intent_type="protective_stop_limit", current_price=100
    )
    preview = client.post(
        "/api/execution-agent/tickets", json={"action": "preview", "ticket": sell}
    ).json["ticket"]
    assert "account_risk" not in preview


def test_expired_loop_reservation_releases_its_risk(client):
    import time
    import paper_execution_store as store

    now = time.time()
    base = {
        "product_id": "BTC-USD",
        "side": "buy",
        "status": "auto_approved_autonomous",
        "entry_price": 100,
        "stop_limit_price": 94,
        "base_size": 1,
    }
    store.stage_evaluated_ticket(
        1, lambda risk, mode: dict(base, evidence_expires_at_ts=now - 1)
    )
    assert store.account_risk_snapshot(1)["open_positions"] == 0
    store.stage_evaluated_ticket(
        1, lambda risk, mode: dict(base, evidence_expires_at_ts=now + 3600)
    )
    snapshot = store.account_risk_snapshot(1)
    assert (snapshot["open_positions"], snapshot["open_risk_usd"]) == (
        1,
        pytest.approx(6),
    )
    # The next stage marks the expired one so it can never be filled.
    seen = []
    store.stage_evaluated_ticket(
        1,
        lambda risk, mode: seen.append(risk)
        or dict(base, status="staged_for_approval"),
    )
    assert seen[0]["open_positions"] == 1
    statuses = sorted(t["status"] for t in store.list_tickets(1))
    assert statuses == [
        "auto_approved_autonomous",
        "expired_paper",
        "staged_for_approval",
    ]


def test_misconfigured_risk_settings_refuse_preview_and_stage(client, monkeypatch):
    import paper_execution_store

    monkeypatch.setenv("COINBASE_PAPER_LOOP_MAX_DAILY_LOSS_R", "nan")
    for action in ("preview", "stage"):
        response = client.post(
            "/api/execution-agent/tickets", json={"action": action, "ticket": TICKET}
        )
        assert response.status_code == 503
        assert "COINBASE_PAPER_LOOP_MAX_DAILY_LOSS_R" in response.json["error"]
    assert paper_execution_store.list_tickets(1) == []


def _chart_fallback_setup(monkeypatch):
    candles = [[1_700_000_000 + i * 3600, 90, 110, 100, 105, 10] for i in range(60)]
    monkeypatch.setattr(
        backend_app, "_fetch_coinbase_candles", lambda *args, **kwargs: candles[::-1]
    )
    import chart_reader

    monkeypatch.setattr(
        chart_reader, "fetch_multi_year_daily_candles", lambda product, years=3: []
    )
    import catalyst_sentiment

    class Unavailable:
        def symbol(self, symbol):
            return {}

        def source_health(self):
            return {}

    monkeypatch.setattr(catalyst_sentiment, "get_service", lambda: Unavailable())


def test_chart_fallback_preview_reads_the_shared_account_risk_snapshot(
    client, monkeypatch
):
    import paper_execution_store

    _chart_fallback_setup(monkeypatch)
    calls = []
    real = paper_execution_store.account_risk_snapshot

    def spy(owner_id, **kwargs):
        calls.append((owner_id, kwargs))
        return real(owner_id, **kwargs)

    monkeypatch.setattr(paper_execution_store, "account_risk_snapshot", spy)
    assert client.get("/api/chart-read/BTC").status_code == 200
    assert calls == [(1, {"risk_unit_usd": 10.0})]
    calls.clear()
    monkeypatch.setenv("COINBASE_PAPER_LOOP_MAX_OPEN_POSITIONS", "2.5")
    body = client.get("/api/chart-read/BTC").json
    assert calls == []
    assert body["paper_order_ticket"] is None


def test_autonomous_sell_uses_calculated_rr(client, monkeypatch):
    monkeypatch.setattr(
        backend_app, "_trusted_execution_sentiment", lambda symbol: "quiet"
    )
    client.post("/api/execution-agent/mode", json={"mode": "autonomous"})
    ticket = dict(
        TICKET,
        side="sell",
        intent_type="protective_stop_limit",
        current_price=100,
        rr_planned=99,
    )
    result = client.post(
        "/api/execution-agent/tickets", json={"action": "preview", "ticket": ticket}
    ).json["ticket"]
    assert result["rr_planned"] == 2.5
    assert result["status"] == "auto_approved_autonomous"


def test_trusted_sentiment_requires_fresh_feeds_and_all_chart_degrees(monkeypatch):
    import catalyst_sentiment

    reads = {
        tf: {"active_pattern": "none", "status": "none", "bias": "neutral"}
        for tf in ("15m", "1h", "4h")
    }

    class Service:
        def symbol(self, symbol):
            return {"hype": "quiet"}

        def source_health(self):
            return {
                "trending": {"status": "ok"},
                "optional_news:blog": {"status": "unavailable"},
            }

    monkeypatch.setattr(catalyst_sentiment, "get_service", lambda: Service())
    monkeypatch.setattr(
        backend_app, "_structure_posture_for", lambda symbol: {"reads": reads}
    )
    assert backend_app._trusted_execution_sentiment("BTC") == "quiet"
    reads.pop("15m")
    assert backend_app._trusted_execution_sentiment("BTC") is None
    monkeypatch.setattr(
        Service, "symbol", lambda self, symbol: {"negative_catalyst_risk": True}
    )
    assert backend_app._trusted_execution_sentiment("BTC") == "negative_catalyst_risk"


def test_autonomous_reservations_are_atomic_under_concurrency(client):
    from concurrent.futures import ThreadPoolExecutor
    import paper_execution_store as store

    def stage():
        return store.stage_evaluated_ticket(
            1,
            lambda risk, mode: {
                "product_id": "BTC-USD",
                "side": "buy",
                "status": (
                    "auto_approved_autonomous"
                    if risk["open_positions"] < 4
                    else "blocked_by_circuit_breaker"
                ),
            },
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: stage(), range(8)))
    assert (
        sum(ticket["status"] == "auto_approved_autonomous" for ticket in results) == 4
    )
    assert store.account_risk_snapshot(1)["open_positions"] == 4


# ── review of ce67702f: [P1] mode is re-read inside the stage's write lock ──


@pytest.mark.parametrize("downgrade", ["advisory", "guardian"])
def test_mode_downgrade_before_the_lock_applies_to_the_stage(
    client, monkeypatch, downgrade
):
    import paper_execution_store

    client.post("/api/execution-agent/mode", json={"mode": "autonomous"})

    def sentiment_then_downgrade(symbol):
        # Runs after the route read "autonomous", before BEGIN IMMEDIATE.
        paper_execution_store.set_mode(1, downgrade)
        return "quiet"

    monkeypatch.setattr(
        backend_app, "_trusted_execution_sentiment", sentiment_then_downgrade
    )
    ticket = client.post(
        "/api/execution-agent/tickets", json={"action": "stage", "ticket": TICKET}
    ).json["ticket"]
    assert ticket["status"] == "staged_for_approval"
    assert "account_risk" not in ticket
    (stored,) = paper_execution_store.list_tickets(1)
    assert stored["status"] == "staged_for_approval"


def test_stage_evaluator_receives_the_in_lock_mode(client):
    import paper_execution_store as store

    store.set_mode(1, "guardian")
    seen = []
    store.stage_evaluated_ticket(
        1,
        lambda risk, mode: seen.append(mode)
        or {"product_id": "BTC-USD", "side": "buy", "status": "staged_for_approval"},
    )
    assert seen == ["guardian"]


# ── review of ce67702f: [P2] one read transaction for the risk snapshot ─────


def test_snapshot_cannot_miss_a_fill_committed_between_its_queries(client, monkeypatch):
    import threading
    from contextlib import contextmanager
    import paper_execution_store as store

    reserved = store.stage_ticket(
        1,
        {
            "product_id": "BTC-USD",
            "side": "buy",
            "status": "auto_approved_autonomous",
            "entry_price": 100,
            "stop_limit_price": 94,
            "base_size": 1,
        },
    )
    real_connect = store._connect
    armed = {"proxy": True, "fill": None}

    def fill():
        store.fill_ticket(1, reserved["id"], 100)

    class Interleaving:
        """After the open-positions query, a fill tries to commit."""

        def __init__(self, conn):
            self._conn = conn

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def execute(self, sql, *args):
            cursor = self._conn.execute(sql, *args)
            if "p.closed_ts IS NULL" in sql and armed["fill"] is None:
                armed["fill"] = threading.Thread(target=fill)
                armed["fill"].start()
                armed["fill"].join(0.5)  # commits now unless a snapshot holds it
            return cursor

    @contextmanager
    def connect():
        with real_connect() as conn:
            if armed["proxy"]:
                armed["proxy"] = False
                yield Interleaving(conn)
            else:
                yield conn

    monkeypatch.setattr(store, "_connect", connect)
    snapshot = store.account_risk_snapshot(1)
    armed["fill"].join(15)
    assert not armed["fill"].is_alive()
    # Reserved when the snapshot began: counted once, never dropped.
    assert snapshot["open_positions"] == 1
    assert snapshot["open_risk_usd"] == pytest.approx(6)
    after = store.account_risk_snapshot(1)
    assert (after["open_positions"], after["open_risk_usd"]) == (1, pytest.approx(6))
    assert store.list_tickets(1)[0]["status"] == "filled_paper"


def test_snapshot_inside_a_caller_transaction_leaves_it_open(client):
    import paper_execution_store as store

    with store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        store._risk_snapshot(conn, 1, 10.0, None)
        assert conn.in_transaction


# ── review of ce67702f: [P2] manual tickets never claim a submitted order ───


@pytest.mark.parametrize("action", ["preview", "stage"])
def test_route_ignores_a_caller_supplied_order_submitted(client, monkeypatch, action):
    import paper_execution_store

    monkeypatch.setattr(
        backend_app, "_trusted_execution_sentiment", lambda symbol: "quiet"
    )
    client.post("/api/execution-agent/mode", json={"mode": "autonomous"})
    ticket = client.post(
        "/api/execution-agent/tickets",
        json={"action": action, "ticket": dict(TICKET, order_submitted=True)},
    ).json["ticket"]
    assert ticket["order_submitted"] is False
    for stored in paper_execution_store.list_tickets(1):
        assert stored["order_submitted"] is False


def test_legacy_order_submitted_rows_read_and_write_back_false(client):
    import json
    import sqlite3

    def raw(ticket_id):
        with sqlite3.connect(os.environ["MW_PAPER_EXECUTION_DB"]) as conn:
            row = conn.execute(
                "SELECT ticket_json FROM paper_execution_tickets WHERE id=?",
                (ticket_id,),
            ).fetchone()
        return json.loads(row[0])

    def make_legacy(ticket_id):
        # A row written before the paper-only invariant was enforced.
        ticket = raw(ticket_id)
        ticket["order_submitted"] = True
        with sqlite3.connect(os.environ["MW_PAPER_EXECUTION_DB"]) as conn:
            conn.execute(
                "UPDATE paper_execution_tickets SET ticket_json=? WHERE id=?",
                (json.dumps(ticket), ticket_id),
            )
        assert raw(ticket_id)["order_submitted"] is True

    def act(action, ticket_id, **extra):
        response = client.post(
            "/api/execution-agent/tickets",
            json={"action": action, "ticket_id": ticket_id, **extra},
        )
        assert response.status_code == 200, response.json
        return response.json["ticket"]

    ids = [
        client.post(
            "/api/execution-agent/tickets", json={"action": "stage", "ticket": TICKET}
        ).json["ticket"]["id"]
        for _ in range(2)
    ]
    for ticket_id in ids:
        make_legacy(ticket_id)
    listed = client.get("/api/execution-agent/tickets").json["tickets"]
    assert {t["id"] for t in listed} == set(ids)
    assert all(t["order_submitted"] is False for t in listed)

    approve_me, cancel_me = ids
    assert act("approve", approve_me)["order_submitted"] is False
    assert raw(approve_me)["order_submitted"] is False
    make_legacy(approve_me)
    filled = act("fill", approve_me, fill_price=100)
    assert filled["status"] == "filled_paper" and filled["order_submitted"] is False
    assert raw(approve_me)["order_submitted"] is False
    cancelled = act("cancel", cancel_me)
    assert cancelled["status"] == "cancelled_paper"
    assert cancelled["order_submitted"] is False
    assert raw(cancel_me)["order_submitted"] is False
