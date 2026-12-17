"""Local, owner-scoped paper ticket state. This store never contacts Coinbase."""

from __future__ import annotations

import json
import math
import os
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import time
import uuid

from coinbase_execution_agent import (
    DEFAULT_ACCOUNT_EQUITY_USD,
    DEFAULT_RISK_PER_TRADE_PCT,
    VALID_MODES,
)


@contextmanager
def _connect():
    path = Path(
        os.environ.get("MW_PAPER_EXECUTION_DB")
        or Path(__file__).resolve().parent / "data" / "paper_execution.sqlite"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS paper_execution_modes (
                owner_id INTEGER PRIMARY KEY,
                mode TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS paper_execution_loop_controls (
                owner_id INTEGER PRIMARY KEY,
                kill_switch INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS paper_execution_tickets (
                id TEXT PRIMARY KEY,
                owner_id INTEGER NOT NULL,
                product_id TEXT NOT NULL,
                created_ts INTEGER NOT NULL,
                ticket_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS paper_execution_owner
            ON paper_execution_tickets(owner_id, created_ts DESC);
            CREATE TABLE IF NOT EXISTS paper_execution_positions (
                ticket_id TEXT PRIMARY KEY,
                owner_id INTEGER NOT NULL,
                product_id TEXT NOT NULL,
                quantity REAL NOT NULL,
                entry_price REAL NOT NULL,
                risk_usd REAL NOT NULL,
                opened_ts INTEGER NOT NULL,
                closed_ts INTEGER,
                exit_price REAL,
                realized_r REAL
            );
            CREATE INDEX IF NOT EXISTS paper_execution_positions_owner
            ON paper_execution_positions(owner_id, opened_ts DESC);
            -- One row per paper decision-loop evaluation. order_submitted is
            -- pinned to 0: this ledger can never record a live order.
            CREATE TABLE IF NOT EXISTS paper_execution_decisions (
                id TEXT PRIMARY KEY,
                owner_id INTEGER NOT NULL,
                idempotency_key TEXT NOT NULL,
                evaluated_ts INTEGER NOT NULL,
                product_id TEXT,
                producer TEXT,
                producer_version TEXT,
                contract_version TEXT,
                mode TEXT NOT NULL,
                verdict TEXT NOT NULL,
                reasons_json TEXT NOT NULL,
                evidence_cutoff_ts REAL,
                available_at_ts REAL,
                expires_at_ts REAL,
                readiness TEXT,
                ticket_id TEXT,
                order_submitted INTEGER NOT NULL DEFAULT 0
                    CHECK (order_submitted = 0),
                decision_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS paper_execution_decisions_owner
            ON paper_execution_decisions(owner_id, evaluated_ts DESC);
            CREATE INDEX IF NOT EXISTS paper_execution_decisions_product
            ON paper_execution_decisions(owner_id, product_id, evaluated_ts DESC);
            """
        )
        _migrate_decision_indexes(conn)
        _migrate_fees_column(conn)
        with conn:
            yield conn
    finally:
        conn.close()


_LEGACY_DECISION_INDEX = "paper_execution_decisions_once"
_DECISION_INDEXES = {
    # A setup (same owner, producer, product and candle cutoff) is previewed
    # at most once and staged at most once, however many passes see it. They
    # are separate so an advisory preview can later be upgraded to a staged
    # ticket by guardian or autonomous mode under the same key.
    "paper_execution_decisions_previewed_once": "verdict = 'previewed'",
    "paper_execution_decisions_staged_once": (
        "verdict IN ('staged_for_approval', 'auto_approved_paper')"
    ),
}


def _migrate_fees_column(conn):
    """Add the paper fees column to ledgers created before it existed."""
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(paper_execution_positions)")
    }
    if "fees_usd" in columns:
        return
    try:
        conn.execute(
            "ALTER TABLE paper_execution_positions "
            "ADD COLUMN fees_usd REAL NOT NULL DEFAULT 0"
        )
        conn.commit()
    except sqlite3.OperationalError:
        conn.rollback()  # another connection added it first


def _migrate_decision_indexes(conn):
    """Replace the single acted-once index with the preview and staged pair.

    Runs in one ``BEGIN IMMEDIATE`` transaction, so a concurrent connection
    either sees the old index or both new ones, never a ledger with neither.
    """
    present = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name=?",
            ("paper_execution_decisions",),
        )
    }
    if _LEGACY_DECISION_INDEX not in present and set(_DECISION_INDEXES) <= present:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(f"DROP INDEX IF EXISTS {_LEGACY_DECISION_INDEX}")
        for name, where in _DECISION_INDEXES.items():
            conn.execute(
                f"CREATE UNIQUE INDEX IF NOT EXISTS {name} "
                f"ON paper_execution_decisions(idempotency_key) WHERE {where}"
            )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _load_ticket(text):
    """A stored ticket. Paper only: ``order_submitted`` is always False, even
    on a legacy row whose JSON says otherwise."""
    ticket = json.loads(text)
    ticket["order_submitted"] = False
    return ticket


def _dump_ticket(ticket):
    """Ticket JSON for storage, with ``order_submitted`` forced False."""
    ticket["order_submitted"] = False
    return json.dumps(ticket, allow_nan=False)


def _read_mode(conn, owner_id):
    row = conn.execute(
        "SELECT mode FROM paper_execution_modes WHERE owner_id=?", (owner_id,)
    ).fetchone()
    return row["mode"] if row and row["mode"] in VALID_MODES else "advisory"


def get_mode(owner_id):
    with _connect() as conn:
        return _read_mode(conn, owner_id)


def _read_kill_switch(conn, owner_id):
    row = conn.execute(
        "SELECT kill_switch FROM paper_execution_loop_controls WHERE owner_id=?",
        (owner_id,),
    ).fetchone()
    return bool(row and row[0])


def get_loop_kill_switch(owner_id):
    with _connect() as conn:
        return _read_kill_switch(conn, owner_id)


def set_loop_kill_switch(owner_id, engaged):
    """Stop the paper decision loop from staging anything for this owner."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO paper_execution_loop_controls(owner_id, kill_switch) VALUES(?, ?) "
            "ON CONFLICT(owner_id) DO UPDATE SET kill_switch=excluded.kill_switch",
            (owner_id, 1 if engaged else 0),
        )


def set_mode(owner_id, mode):
    if mode not in VALID_MODES:
        raise ValueError("Invalid execution mode")
    with _connect() as conn:
        conn.execute(
            "INSERT INTO paper_execution_modes(owner_id, mode) VALUES(?, ?) "
            "ON CONFLICT(owner_id) DO UPDATE SET mode=excluded.mode",
            (owner_id, mode),
        )


def list_tickets(owner_id, product_id=None):
    with _connect() as conn:
        if product_id:
            rows = conn.execute(
                "SELECT ticket_json FROM paper_execution_tickets "
                "WHERE owner_id=? AND product_id=? ORDER BY created_ts DESC, rowid DESC LIMIT 100",
                (owner_id, product_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT ticket_json FROM paper_execution_tickets "
                "WHERE owner_id=? ORDER BY created_ts DESC, rowid DESC LIMIT 100",
                (owner_id,),
            ).fetchall()
    return [_load_ticket(row["ticket_json"]) for row in rows]


def list_broker_tickets(owner_id):
    """Every ticket a broker pass must look at, oldest first, with no cap.

    That is each unfilled approved ticket and each ticket whose position is
    still open. ``list_tickets`` is a recent-history view and stops at 100.
    """
    with _connect() as conn:
        rows = conn.execute(
            "SELECT t.ticket_json, p.ticket_id IS NOT NULL AS is_open "
            "FROM paper_execution_tickets t "
            "LEFT JOIN paper_execution_positions p ON p.ticket_id=t.id "
            "WHERE t.owner_id=? AND ((p.ticket_id IS NULL AND "
            "json_extract(t.ticket_json, '$.status') IN "
            "('approved_paper', 'auto_approved_autonomous')) "
            "OR (p.ticket_id IS NOT NULL AND p.closed_ts IS NULL)) "
            "ORDER BY t.created_ts, t.rowid",
            (owner_id,),
        ).fetchall()
    return [(_load_ticket(row[0]), bool(row[1])) for row in rows]


def mark_broker_checked(owner_id, ticket_id, bar_ts):
    """Remember the newest candle the broker has checked for a ticket."""
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT ticket_json FROM paper_execution_tickets WHERE owner_id=? AND id=?",
            (owner_id, ticket_id),
        ).fetchone()
        if row is None:
            raise LookupError("Paper ticket not found")
        ticket = _load_ticket(row[0])
        if ticket.get("status") not in {
            "approved_paper",
            "auto_approved_autonomous",
            "filled_paper",
        }:
            return  # closed or cancelled by someone else in the meantime
        ticket["broker_checked_bar_ts"] = bar_ts
        conn.execute(
            "UPDATE paper_execution_tickets SET ticket_json=? WHERE owner_id=? AND id=?",
            (_dump_ticket(ticket), owner_id, ticket_id),
        )


def stage_ticket(owner_id, ticket):
    record = dict(
        ticket,
        id=str(uuid.uuid4()),
        paper=True,
        order_submitted=False,
        created_ts=int(time.time()),
        reference_price_source="operator_supplied_paper_ticket",
    )
    with _connect() as conn:
        conn.execute(
            "INSERT INTO paper_execution_tickets VALUES (?, ?, ?, ?, ?)",
            (
                record["id"],
                owner_id,
                record["product_id"],
                record["created_ts"],
                _dump_ticket(record),
            ),
        )
    return record


DEFAULT_RISK_UNIT_USD = DEFAULT_ACCOUNT_EQUITY_USD * DEFAULT_RISK_PER_TRADE_PCT / 100.0


def account_risk_snapshot(owner_id, *, risk_unit_usd=DEFAULT_RISK_UNIT_USD, now=None):
    """The owner's exposure in one account R, as the decision loop sees it.

    The same figures the loop's guardrails use: open positions plus unexpired
    buy reservations (staged, approved and auto-approved, each counted once),
    their stop risk, and today's UTC realized P&L in USD and in account R.

    The position, reservation and realized-P&L queries share one read
    transaction, so a fill committed between them cannot move a ticket from
    "reserved" to "open" unseen and drop its exposure from the snapshot.
    """
    with _connect() as conn:
        return _risk_snapshot(conn, owner_id, risk_unit_usd, now)


def _risk_snapshot(conn, owner_id, risk_unit_usd, now):
    owns_transaction = not conn.in_transaction
    if owns_transaction:
        conn.execute("BEGIN")
    try:
        now = time.time() if now is None else now
        return _loop_risk_metrics(conn, owner_id, now, risk_unit_usd)
    finally:
        if owns_transaction and conn.in_transaction:
            conn.rollback()


def list_open_positions(owner_id):
    """Open paper positions, oldest first, as ``{symbol, product_id, quantity, ...}``."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT ticket_id, product_id, quantity, entry_price, opened_ts "
            "FROM paper_execution_positions WHERE owner_id=? AND closed_ts IS NULL "
            "ORDER BY opened_ts, ticket_id",
            (owner_id,),
        ).fetchall()
    return [
        {
            "symbol": row["product_id"].split("-")[0],
            "product_id": row["product_id"],
            "quantity": row["quantity"],
            "entry_price": row["entry_price"],
            "ticket_id": row["ticket_id"],
            "opened_ts": row["opened_ts"],
            "source": "paper",
        }
        for row in rows
    ]


def list_positions(owner_id, *, limit=500):
    """Paper positions, newest first, open and closed, with fees and net R.

    ``limit=None`` returns the whole ledger (totals must not be truncated).
    """
    with _connect() as conn:
        rows = conn.execute(
            "SELECT ticket_id, product_id, quantity, entry_price, risk_usd, opened_ts, "
            "closed_ts, exit_price, realized_r, fees_usd FROM paper_execution_positions "
            "WHERE owner_id=? ORDER BY opened_ts DESC, ticket_id LIMIT ?",
            (owner_id, -1 if limit is None else int(limit)),
        ).fetchall()
    return [dict(row) for row in rows]


def stage_evaluated_ticket(
    owner_id, evaluator, *, risk_unit_usd=DEFAULT_RISK_UNIT_USD, now=None
):
    """Evaluate and reserve a manual ticket under one write lock.

    ``evaluator(metrics, mode)`` gets the account-risk snapshot (see
    ``account_risk_snapshot``) and the owner's stored mode, both read inside
    ``BEGIN IMMEDIATE``. Two concurrent stages cannot both spend the last of
    the risk budget, and a switch to advisory or guardian that committed
    before this lock was taken always applies to this ticket.
    """
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        now = time.time() if now is None else now
        _expire_stale_reservations(conn, owner_id, now)
        ticket = evaluator(
            _loop_risk_metrics(conn, owner_id, now, risk_unit_usd),
            _read_mode(conn, owner_id),
        )
        record = dict(
            ticket,
            id=str(uuid.uuid4()),
            paper=True,
            order_submitted=False,
            created_ts=int(now),
            reference_price_source="operator_supplied_paper_ticket",
        )
        conn.execute(
            "INSERT INTO paper_execution_tickets VALUES (?, ?, ?, ?, ?)",
            (
                record["id"],
                owner_id,
                record["product_id"],
                record["created_ts"],
                _dump_ticket(record),
            ),
        )
        return record


STAGED_DECISION_VERDICTS = ("staged_for_approval", "auto_approved_paper")
ACTED_DECISION_VERDICTS = ("previewed", *STAGED_DECISION_VERDICTS)
_RESERVING_TICKET_STATUSES = (
    "staged_for_approval",
    "approved_paper",
    "auto_approved_autonomous",
)
# Tickets that were never staged do not start a symbol cooldown.
_NON_STAGED_TICKET_STATUSES = frozenset(
    {"blocked_by_circuit_breaker", "rejected", "preview_only"}
)
_DECISION_TEXT_FIELDS = (
    "producer",
    "producer_version",
    "contract_version",
    "readiness",
)
_DECISION_TS_FIELDS = ("evidence_cutoff_ts", "available_at_ts", "expires_at_ts")


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _sql_text(value):
    return value if isinstance(value, str) else None


def _json_safe(value, _depth=0):
    """Copy with non-finite floats replaced by None, so ledger JSON always encodes."""
    if _depth > 64:
        return None
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _json_safe(v, _depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v, _depth + 1) for v in value]
    return value


def ticket_expired(ticket, now):
    """True once a ticket's evidence window has closed (manual tickets never expire)."""
    expires = _finite(ticket.get("evidence_expires_at_ts"))
    return expires is not None and now >= expires


def _expire_stale_reservations(conn, owner_id, now):
    """Mark unfilled tickets whose evidence has expired, releasing their risk."""
    expired = []
    for row in conn.execute(
        "SELECT t.id, t.ticket_json FROM paper_execution_tickets t "
        "LEFT JOIN paper_execution_positions p ON p.ticket_id=t.id "
        "WHERE t.owner_id=? AND p.ticket_id IS NULL",
        (owner_id,),
    ).fetchall():
        ticket = _load_ticket(row[1])
        if ticket.get("status") in _RESERVING_TICKET_STATUSES and ticket_expired(
            ticket, now
        ):
            ticket.update(
                status="expired_paper",
                expired_from_status=ticket.get("status"),
                expired_ts=int(now),
            )
            conn.execute(
                "UPDATE paper_execution_tickets SET ticket_json=? WHERE owner_id=? AND id=?",
                (_dump_ticket(ticket), owner_id, row[0]),
            )
            expired.append(row[0])
    return expired


def stop_risk_usd(ticket, *, quantity=None, entry=None):
    """USD lost if price reaches the stop limit, from price and size levels.

    Size is ``base_size``/``size`` or, failing that, ``notional_usd / entry``.
    Returns ``None`` when the levels are not all present.
    """
    entry = entry if entry is not None else _finite(ticket.get("entry_price"))
    stop = _finite(ticket.get("stop_limit_price"))
    size = quantity
    if size is None:
        size = _finite(ticket.get("base_size")) or _finite(ticket.get("size"))
    if size is None:
        notional = _finite(ticket.get("notional_usd"))
        if notional is not None and entry:
            size = notional / entry
    if entry is None or stop is None or size is None or entry <= 0 or size <= 0:
        return None
    return size * abs(entry - stop)


def _reserved_risk_usd(ticket, risk_unit_usd):
    """Never less than the levels imply, whatever ``actual_risk_usd`` claims.

    A caller-supplied ``actual_risk_usd`` can only raise the figure. Without
    usable levels to check it against (missing, a zero-distance stop, or a
    buy stop at or above entry), a reservation counts as at least one full R.
    """
    computed = stop_risk_usd(ticket)
    stored = _finite(ticket.get("actual_risk_usd"))
    entry = _finite(ticket.get("entry_price"))
    stop = _finite(ticket.get("stop_limit_price"))
    degenerate = (
        computed is None
        or computed <= 0
        or (
            str(ticket.get("side") or "").lower() == "buy"
            and entry is not None
            and stop is not None
            and stop >= entry
        )
    )
    candidates = [v for v in (computed, stored) if v is not None and v > 0]
    if degenerate or not candidates:
        candidates.append(risk_unit_usd)
    return max(candidates)


def _loop_risk_metrics(conn, owner_id, now, risk_unit_usd):
    """Exposure for the decision loop's guardrails, all in one account R.

    One account R is ``risk_unit_usd`` (account equity times risk per
    trade). Today's realized P&L (UTC day, in USD) and the stop risk of every
    open position, approved reservation and ticket awaiting approval (USD)
    are both divided by that same unit. A trade's own R multiple
    (``realized_r`` on the position) is kept for analytics only.
    """
    day_start = int(now // 86400) * 86400
    open_count = 0
    open_risk_usd = 0.0
    for row in conn.execute(
        "SELECT p.risk_usd, p.quantity, p.entry_price, t.ticket_json "
        "FROM paper_execution_positions p "
        "LEFT JOIN paper_execution_tickets t ON t.id=p.ticket_id AND t.owner_id=p.owner_id "
        "WHERE p.owner_id=? AND p.closed_ts IS NULL",
        (owner_id,),
    ):
        open_count += 1
        computed = stop_risk_usd(
            json.loads(row[3]) if row[3] else {},
            quantity=_finite(row[1]),
            entry=_finite(row[2]),
        )
        open_risk_usd += max(_finite(row[0]) or 0.0, computed or 0.0)
    for row in conn.execute(
        "SELECT t.ticket_json FROM paper_execution_tickets t "
        "LEFT JOIN paper_execution_positions p ON p.ticket_id=t.id "
        "WHERE t.owner_id=? AND p.ticket_id IS NULL",
        (owner_id,),
    ):
        ticket = _load_ticket(row[0])
        if (
            ticket.get("side") != "buy"
            or ticket.get("status") not in _RESERVING_TICKET_STATUSES
            or ticket_expired(ticket, now)
        ):
            continue
        open_count += 1
        open_risk_usd += _reserved_risk_usd(ticket, risk_unit_usd)
    realized_usd = conn.execute(
        "SELECT COALESCE(SUM((exit_price - entry_price) * quantity - fees_usd), 0) "
        "FROM paper_execution_positions "
        "WHERE owner_id=? AND closed_ts>=? AND closed_ts<?",
        (owner_id, day_start, day_start + 86400),
    ).fetchone()[0]
    unit = risk_unit_usd if risk_unit_usd > 0 else float("nan")
    return {
        "open_positions": open_count,
        "risk_unit_usd": risk_unit_usd,
        "daily_realized_usd": float(realized_usd),
        "open_risk_usd": open_risk_usd,
        "daily_realized_r": float(realized_usd) / unit,
        "open_risk_r": open_risk_usd / unit,
    }


def _last_action_ts(conn, owner_id, product_id, *, upgrading_key=None):
    """Newest staged paper ticket or acted-on loop decision for this product.

    Tickets that were blocked or never staged do not count, so a rejected
    attempt cannot start or extend a cooldown. Cancelled, expired, filled
    and closed tickets were staged, so they still do. The advisory preview of
    ``upgrading_key`` itself is left out: it is the setup being upgraded, not
    an earlier action on the symbol.
    """
    stamps = []
    for row in conn.execute(
        "SELECT created_ts, ticket_json FROM paper_execution_tickets "
        "WHERE owner_id=? AND product_id=?",
        (owner_id, product_id),
    ):
        status = json.loads(row[1]).get("status")
        if status not in _NON_STAGED_TICKET_STATUSES:
            stamps.append(row[0])
    decision_ts = conn.execute(
        "SELECT MAX(evaluated_ts) FROM paper_execution_decisions "
        "WHERE owner_id=? AND product_id=? AND verdict IN (?, ?, ?) "
        "AND NOT (verdict='previewed' AND idempotency_key IS ?)",
        (owner_id, product_id, *ACTED_DECISION_VERDICTS, upgrading_key),
    ).fetchone()[0]
    if decision_ts is not None:
        stamps.append(decision_ts)
    return max(stamps) if stamps else None


def evaluate_and_record_decision(
    owner_id, idempotency_key, product_id, evaluator, *, now=None, risk_unit_usd
):
    """Run one loop evaluation under a single write lock and record it.

    Inside the ``BEGIN IMMEDIATE`` transaction this expires stale
    reservations, then hands ``evaluator(state)`` the stored mode and kill
    switch as they are now, this key's staged decision (``prior_staged``) and
    advisory preview (``prior_preview``), the risk metrics and the symbol's
    last action time (leaving out this key's own preview, so an upgrade from
    advisory is not held back by the cooldown it would otherwise start).
    When the returned decision carries a ``ticket`` it is staged in the same
    transaction. Two passes racing on the same setup cannot both stage it:
    the second sees the first as ``prior_staged``, and the partial unique
    indexes back that up (one preview and one staged decision per key).
    """
    product_id = _sql_text(product_id)
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        # Sampled after the write lock is held: a pass that waited on another
        # writer must judge expiry, cooldown and the UTC day as of now.
        now = time.time() if now is None else now
        expired = _expire_stale_reservations(conn, owner_id, now)

        def prior(*verdicts):
            row = conn.execute(
                "SELECT decision_json FROM paper_execution_decisions "
                f"WHERE idempotency_key=? AND verdict IN ({','.join('?' * len(verdicts))}) "
                "ORDER BY evaluated_ts, rowid LIMIT 1",
                (idempotency_key, *verdicts),
            ).fetchone()
            return json.loads(row[0]) if row else None

        prior_staged = prior(*STAGED_DECISION_VERDICTS)
        prior_preview = prior("previewed")
        state = {
            "now": now,
            "stored_mode": _read_mode(conn, owner_id),
            "kill_switch": _read_kill_switch(conn, owner_id),
            "prior_staged": prior_staged,
            "prior_preview": prior_preview,
            "prior": prior_staged or prior_preview,
            "metrics": _loop_risk_metrics(conn, owner_id, now, risk_unit_usd),
            "last_action_ts": (
                _last_action_ts(
                    conn, owner_id, product_id, upgrading_key=idempotency_key
                )
                if product_id
                else None
            ),
            "expired_ticket_ids": expired,
        }
        decision = dict(evaluator(state))
        decision_id = str(uuid.uuid4())
        decision.update(
            id=decision_id,
            owner_id=owner_id,
            idempotency_key=idempotency_key,
            evaluated_ts=int(now),
            order_submitted=False,
            paper=True,
        )
        if expired:
            decision["expired_ticket_ids"] = expired
        ticket = decision.pop("ticket", None)
        if ticket is not None:
            record = dict(
                ticket,
                id=str(uuid.uuid4()),
                paper=True,
                created_ts=int(now),
                order_submitted=False,
                source="paper_decision_loop",
                decision_id=decision_id,
                idempotency_key=idempotency_key,
                reference_price_source="chart_read_closed_bar",
            )
            conn.execute(
                "INSERT INTO paper_execution_tickets VALUES (?, ?, ?, ?, ?)",
                (
                    record["id"],
                    owner_id,
                    record["product_id"],
                    record["created_ts"],
                    _dump_ticket(record),
                ),
            )
            decision["ticket_id"] = record["id"]
            decision["ticket"] = record
        envelope = decision.get("envelope")
        envelope = envelope if isinstance(envelope, dict) else {}
        conn.execute(
            "INSERT INTO paper_execution_decisions(id, owner_id, idempotency_key, evaluated_ts, "
            "product_id, producer, producer_version, contract_version, mode, verdict, reasons_json, "
            "evidence_cutoff_ts, available_at_ts, expires_at_ts, readiness, ticket_id, "
            "order_submitted, decision_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?)",
            (
                decision_id,
                owner_id,
                idempotency_key,
                int(now),
                product_id,
                *(_sql_text(envelope.get(name)) for name in _DECISION_TEXT_FIELDS[:3]),
                str(decision["mode"]),
                str(decision["verdict"]),
                json.dumps([str(r) for r in decision.get("reasons") or []]),
                *(_finite(envelope.get(name)) for name in _DECISION_TS_FIELDS),
                _sql_text(envelope.get("readiness")),
                _sql_text(decision.get("ticket_id")),
                json.dumps(_json_safe(decision), allow_nan=False, default=str),
            ),
        )
        return decision


def list_decisions(owner_id, product_id=None, limit=100):
    with _connect() as conn:
        if product_id:
            rows = conn.execute(
                "SELECT decision_json FROM paper_execution_decisions WHERE owner_id=? AND product_id=? "
                "ORDER BY evaluated_ts DESC, rowid DESC LIMIT ?",
                (owner_id, product_id, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT decision_json FROM paper_execution_decisions WHERE owner_id=? "
                "ORDER BY evaluated_ts DESC, rowid DESC LIMIT ?",
                (owner_id, int(limit)),
            ).fetchall()
    return [json.loads(row[0]) for row in rows]


_LIVE_TICKET_STATUSES = frozenset(
    {*_RESERVING_TICKET_STATUSES, "auto_approved_guardian"}
)


def prune_decisions(owner_id, *, older_than_ts, now=None):
    """Delete this owner's ledger rows evaluated before ``older_than_ts``.

    A decision is kept, however old, while its ticket is live: an open paper
    position, or an unfilled ticket (staged, approved or auto-approved) whose
    evidence has not expired. Every decision that survives (live or recent)
    also keeps its ``upgraded_from_decision_id`` ancestors. Tickets themselves
    are never deleted, so the symbol cooldowns they carry are unaffected.
    Returns the rows deleted.
    """
    cutoff = _finite(older_than_ts)
    if cutoff is None:
        raise ValueError("older_than_ts must be a finite timestamp")
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        now = time.time() if now is None else now
        live_tickets = {
            row[0]
            for row in conn.execute(
                "SELECT ticket_id FROM paper_execution_positions "
                "WHERE owner_id=? AND closed_ts IS NULL",
                (owner_id,),
            )
        }
        live_decisions = set()
        for row in conn.execute(
            "SELECT t.id, t.ticket_json FROM paper_execution_tickets t "
            "LEFT JOIN paper_execution_positions p ON p.ticket_id=t.id "
            "WHERE t.owner_id=? AND p.ticket_id IS NULL",
            (owner_id,),
        ):
            ticket = _load_ticket(row[1])
            if ticket.get("status") in _LIVE_TICKET_STATUSES and not ticket_expired(
                ticket, now
            ):
                live_tickets.add(row[0])
        for row in conn.execute(
            "SELECT ticket_json FROM paper_execution_tickets WHERE owner_id=?",
            (owner_id,),
        ):
            ticket = _load_ticket(row[0])
            if ticket.get("id") in live_tickets and ticket.get("decision_id"):
                live_decisions.add(ticket["decision_id"])
        rows = conn.execute(
            "SELECT id, ticket_id, evaluated_ts, decision_json "
            "FROM paper_execution_decisions WHERE owner_id=?",
            (owner_id,),
        ).fetchall()
        decision_json = {row[0]: row[3] for row in rows}
        keep = {
            row[0]
            for row in rows
            if row[2] >= cutoff or row[0] in live_decisions or row[1] in live_tickets
        }
        # A surviving decision keeps the preview it was upgraded from (and that
        # preview's own ancestors), so no upgraded_from_decision_id dangles.
        pending = list(keep)
        while pending:
            try:
                parent = json.loads(decision_json[pending.pop()]).get(
                    "upgraded_from_decision_id"
                )
            except (TypeError, ValueError, AttributeError):
                continue
            if isinstance(parent, str) and parent in decision_json:
                if parent not in keep:
                    keep.add(parent)
                    pending.append(parent)
        doomed = [(row[0],) for row in rows if row[0] not in keep]
        conn.executemany(
            "DELETE FROM paper_execution_decisions WHERE id=?",
            doomed,
        )
        return len(doomed)


def _positive_number(value, name):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"{name} must be a positive finite number")
    return float(value)


def _fee_number(value, name):
    if value is None:
        return 0.0
    number = _finite(value)
    if number is None or number < 0:
        raise ValueError(f"{name} must be a finite number of zero or more")
    return number


def fill_ticket(
    owner_id,
    ticket_id,
    price,
    *,
    now=None,
    fee_usd=0.0,
    price_source="operator_supplied_paper_fill",
    details=None,
    respect_kill_switch=False,
):
    """Fill an approved buy ticket. ``fee_usd`` is the entry fee, counted
    against the trade's realized R; ``details`` are recorded on the ticket."""
    price = _positive_number(price, "fill_price")
    fee_usd = _fee_number(fee_usd, "fee_usd")
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        # Read the clock only once the write lock is ours (see approve_ticket).
        now = time.time() if now is None else now
        if respect_kill_switch and _read_kill_switch(conn, owner_id):
            raise ValueError("The kill switch is on; nothing can be filled")
        row = conn.execute(
            "SELECT ticket_json FROM paper_execution_tickets WHERE owner_id=? AND id=?",
            (owner_id, ticket_id),
        ).fetchone()
        if row is None:
            raise LookupError("Paper ticket not found")
        ticket = _load_ticket(row[0])
        if ticket.get("side") != "buy" or ticket.get("status") not in {
            "approved_paper",
            "auto_approved_autonomous",
        }:
            raise ValueError("Only approved unfilled buy tickets can be filled")
        if ticket_expired(ticket, now):
            raise ValueError("Paper ticket evidence has expired; it cannot be filled")
        limit = _positive_number(ticket.get("entry_price"), "entry_price")
        stop = _positive_number(ticket.get("stop_limit_price"), "stop_limit_price")
        quantity = _positive_number(
            ticket.get("base_size") or ticket.get("size"), "base_size"
        )
        if price > limit or price <= stop:
            raise ValueError(
                "Fill price must be at or below the buy limit and above the stop"
            )
        filled_ts = int(now)
        conn.execute(
            "INSERT INTO paper_execution_positions(ticket_id,owner_id,product_id,quantity,entry_price,risk_usd,opened_ts,fees_usd) VALUES(?,?,?,?,?,?,?,?)",
            (
                ticket_id,
                owner_id,
                ticket["product_id"],
                quantity,
                price,
                quantity * (price - stop),
                filled_ts,
                fee_usd,
            ),
        )
        ticket["status"] = "filled_paper"
        ticket["fill_price"] = price
        ticket["filled_ts"] = filled_ts
        ticket["entry_fee_usd"] = fee_usd
        ticket["fill_price_source"] = price_source
        ticket.update(details or {})
        conn.execute(
            "UPDATE paper_execution_tickets SET ticket_json=? WHERE owner_id=? AND id=?",
            (_dump_ticket(ticket), owner_id, ticket_id),
        )
        return ticket


def close_position(
    owner_id,
    ticket_id,
    price,
    *,
    now=None,
    fee_usd=0.0,
    price_source="operator_supplied_paper_fill",
    details=None,
):
    """Close a position. ``fee_usd`` is the exit fee; realized R is net of it
    and of the entry fee recorded when the ticket was filled."""
    price = _positive_number(price, "exit_price")
    fee_usd = _fee_number(fee_usd, "fee_usd")
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        # Read after the lock, so closed_ts lands in the UTC day it closed in.
        now = time.time() if now is None else now
        row = conn.execute(
            "SELECT * FROM paper_execution_positions WHERE owner_id=? AND ticket_id=?",
            (owner_id, ticket_id),
        ).fetchone()
        if row is None:
            raise LookupError("Paper position not found")
        if row["closed_ts"] is not None:
            raise ValueError("Paper position already closed")
        total_fees = float(row["fees_usd"] or 0.0) + fee_usd
        closed_ts = int(now)
        ticket = _load_ticket(
            conn.execute(
                "SELECT ticket_json FROM paper_execution_tickets WHERE owner_id=? AND id=?",
                (owner_id, ticket_id),
            ).fetchone()[0]
        )
        # R is measured against the planned risk (limit to stop). A fill that
        # gapped down close to the stop has almost no distance left, and
        # dividing by that would turn one ordinary trade into a huge R.
        risk = max(
            float(row["risk_usd"]), stop_risk_usd(ticket, quantity=row["quantity"]) or 0
        )
        realized = ((price - row["entry_price"]) * row["quantity"] - total_fees) / risk
        conn.execute(
            "UPDATE paper_execution_positions SET closed_ts=?, exit_price=?, realized_r=?, fees_usd=? WHERE owner_id=? AND ticket_id=?",
            (closed_ts, price, realized, total_fees, owner_id, ticket_id),
        )
        ticket.update(
            status="closed_paper",
            exit_price=price,
            realized_r=realized,
            closed_ts=closed_ts,
            fees_usd=total_fees,
            exit_price_source=price_source,
        )
        ticket.update(details or {})
        conn.execute(
            "UPDATE paper_execution_tickets SET ticket_json=? WHERE owner_id=? AND id=?",
            (_dump_ticket(ticket), owner_id, ticket_id),
        )
        return ticket


def approve_ticket(owner_id, ticket_id, *, now=None):
    """Approve a staged ticket. ``now`` is a test clock; by default the wall
    clock is read after the write lock is held, so a call that waited on
    another writer cannot approve a ticket that expired while it waited."""
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        now = time.time() if now is None else now
        row = conn.execute(
            "SELECT ticket_json FROM paper_execution_tickets WHERE owner_id=? AND id=?",
            (owner_id, ticket_id),
        ).fetchone()
        if row is None:
            raise LookupError("Paper ticket not found")
        ticket = _load_ticket(row["ticket_json"])
        if ticket.get("status") != "staged_for_approval":
            raise ValueError("Only staged tickets can be approved")
        if ticket_expired(ticket, now):
            raise ValueError("Paper ticket evidence has expired; it cannot be approved")
        ticket["status"] = "approved_paper"
        ticket["approved_ts"] = int(now)
        conn.execute(
            "UPDATE paper_execution_tickets SET ticket_json=? WHERE owner_id=? AND id=?",
            (_dump_ticket(ticket), owner_id, ticket_id),
        )
    return ticket


def cancel_ticket(owner_id, ticket_id):
    """Release an unfilled paper reservation, without touching an exchange."""
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT ticket_json FROM paper_execution_tickets WHERE owner_id=? AND id=?",
            (owner_id, ticket_id),
        ).fetchone()
        if row is None:
            raise LookupError("Paper ticket not found")
        ticket = _load_ticket(row[0])
        if ticket.get("status") not in {
            "staged_for_approval",
            "approved_paper",
            "auto_approved_autonomous",
            "auto_approved_guardian",
        }:
            raise ValueError("Only unfilled paper tickets can be cancelled")
        ticket["status"] = "cancelled_paper"
        conn.execute(
            "UPDATE paper_execution_tickets SET ticket_json=? WHERE owner_id=? AND id=?",
            (_dump_ticket(ticket), owner_id, ticket_id),
        )
        return ticket
