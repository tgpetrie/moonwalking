"""Durable forward-outcome measurement for Event Evolution transitions."""

from __future__ import annotations

from collections import Counter
from heapq import merge
from itertools import groupby
from pathlib import Path
from statistics import median
from typing import Any, Callable, Iterable
import logging
import math
import os
import sqlite3
import threading
import time

from alert_events import plain_read
from live_ranking import build_feature_snapshot
from outcome_gaps import HEARTBEAT_TABLE_SQL, INTERRUPTED, GapDetector, open_across_gap


logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "signal_outcomes.sqlite"
CHECKPOINTS = (
    (300, "return_5m"),
    (900, "return_15m"),
    (1800, "return_30m"),
    (3600, "return_60m"),
)

# --- Methodology versioning -------------------------------------------------
#
# Every row records the methodology that produced it.  A rate may only be
# published from rows whose methodology carries a control group; rows without
# one can never be made honest after the fact, because the matched-peer
# behaviour they would need was never recorded and the price tape holding it is
# pruned at 24h.
#
# Phase 0 collects no controls yet, so new rows are still uncontrolled and the
# publishable version is None: no rate is publishable from any row. Phase 1
# introduces "v2_peer_controlled" and moves both constants together.
LEGACY_METHODOLOGY_VERSION = "v1_uncontrolled"
COLLECTION_METHODOLOGY_VERSION = (
    os.getenv("MW_COLLECTION_METHODOLOGY") or LEGACY_METHODOLOGY_VERSION
)

# Table that will hold the matched-peer and placebo controls. Its absence is
# the structural proof that no row has a control behind it, and publication is
# gated on it existing rather than on a configuration string. Phase 0 does not
# create it, so Phase 0 cannot publish a rate by any configuration.
CONTROL_TABLE_NAME = "signal_controls"


def _sanitise_publishable(value: str | None) -> str | None:
    """Refuse to accept a version that is uncontrolled by definition.

    Without this, `MW_PUBLISHABLE_METHODOLOGY=v1_uncontrolled` would republish
    the entire legacy history — the precise outcome this module exists to
    prevent — from a single environment variable.
    """
    version = (value or "").strip()
    if not version:
        return None
    if version == LEGACY_METHODOLOGY_VERSION:
        raise ValueError(
            f"{LEGACY_METHODOLOGY_VERSION!r} can never be publishable: those rows "
            "have no control group and none can be reconstructed."
        )
    return version


PUBLISHABLE_METHODOLOGY_VERSION: str | None = _sanitise_publishable(
    os.getenv("MW_PUBLISHABLE_METHODOLOGY")
)

# Evidence gate.  These size the "still collecting" progress readout; they are
# not headline thresholds and no claim is made from them.
MARKET_PERIOD_SECONDS = 7200
EVIDENCE_GATE_MARKET_PERIODS = max(
    1, int(os.getenv("MW_EVIDENCE_GATE_MARKET_PERIODS", "100"))
)
EVIDENCE_GATE_SPAN_DAYS = max(1, int(os.getenv("MW_EVIDENCE_GATE_SPAN_DAYS", "14")))

# How many lines a coin's list of recent signals holds. A busy coin has a
# thousand or more behind it.
RECENT_SIGNAL_LINES = 100

# That list always speaks of the hour after a signal, also when
# MW_OUTCOME_HORIZON_SECONDS has signals graded over a longer window.
LISTED_SECONDS = 3600

# Shape returned for any category whose track has not cleared the evidence
# gate.  Every performance field is None by construction, so a learning
# category cannot render a percentage no matter what a client does with it.
_NULL_PERFORMANCE: dict[str, Any] = {
    "win_rate": None,
    "recent_win_rate": None,
    "recent_sample": None,
    "median_favorable_pct": None,
    "median_adverse_pct": None,
    "median_return": {"5m": None, "15m": None, "30m": None, "60m": None},
}


# What makes two outcomes the same signal: state, direction and read label.
SignalKey = tuple[str, str, str]


def _signal_key(row: Any) -> SignalKey:
    return row["primary_state"], row["direction"], row["read_label"]


def _number(value: Any) -> float | None:
    try:
        if value is None or isinstance(value, bool):
            return None
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except Exception:
        return None


class _MarketPeriods:
    """Graded outcomes on any coin, counted per signal and market period.

    Counting them reads every finished row (35 s on a 3 GB store), so it runs
    on a background thread and a request takes the last finished count. The
    first pass covers the whole store. Later ones start at the period of the
    oldest window that was still open, because nothing before it can change.
    """

    REFRESH_SECONDS = 600
    RETRY_SECONDS = 60
    # One read per day of history, so no read holds the WAL open for long.
    SLICE_SECONDS = 86400
    # Small stores finish inside this, so their first request has the count.
    FIRST_PASS_WAIT_SECONDS = 1.0

    def __init__(self, connect: Callable[[], sqlite3.Connection]):
        self._connect = connect
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._counts: dict[SignalKey, Counter[int]] | None = None
        self._resume_period = 0
        self._due_at = 0.0

    def latest(self) -> dict[SignalKey, Counter[int]] | None:
        """The last finished count, or None while the first pass is running."""
        started = None
        with self._lock:
            idle = self._thread is None or not self._thread.is_alive()
            if idle and time.monotonic() >= self._due_at:
                started = self._thread = threading.Thread(
                    target=self._run, name="signal-market-periods", daemon=True
                )
                started.start()
            first_pass = self._counts is None
        if started is not None and first_pass:
            started.join(self.FIRST_PASS_WAIT_SECONDS)
        with self._lock:
            return self._counts

    def _run(self) -> None:
        wait = self.RETRY_SECONDS
        try:
            self.refresh()
            wait = self.REFRESH_SECONDS
        except Exception:
            logger.exception("Counting market-wide signal periods failed")
        finally:
            with self._lock:
                self._due_at = time.monotonic() + wait

    def refresh(self) -> None:
        # Copied, because a request may still be reading the last count. Without
        # the periods read again below, or their outcomes would be added twice.
        counts = {
            key: Counter({p: n for p, n in seen.items() if p < self._resume_period})
            for key, seen in (self._counts or {}).items()
        }
        conn = self._connect()
        try:
            resume_ts = conn.execute(
                "SELECT COALESCE("
                "(SELECT MIN(started_ts) FROM signal_outcomes WHERE complete = 0), "
                "(SELECT MAX(started_ts) FROM signal_outcomes WHERE complete = 1), 0)"
            ).fetchone()[0]
            start = self._resume_period * MARKET_PERIOD_SECONDS
            while True:
                start = conn.execute(
                    "SELECT MIN(started_ts) FROM signal_outcomes "
                    "WHERE complete = 1 AND started_ts >= ?",
                    (start,),
                ).fetchone()[0]
                if start is None:
                    break
                end = start + self.SLICE_SECONDS
                for row in conn.execute(
                    "SELECT primary_state, direction, read_label, "
                    f"started_ts / {MARKET_PERIOD_SECONDS} AS period, "
                    "COUNT(*) AS graded "
                    "FROM signal_outcomes WHERE complete = 1 "
                    "AND outcome != 'interrupted' "
                    "AND started_ts >= ? AND started_ts < ? "
                    "GROUP BY primary_state, direction, read_label, period",
                    (start, end),
                ):
                    signal = counts.setdefault(_signal_key(row), Counter())
                    signal[row["period"]] += row["graded"]
                start = end
        finally:
            conn.close()
        with self._lock:
            self._counts = counts
            self._resume_period = resume_ts // MARKET_PERIOD_SECONDS


class SignalOutcomeStore:
    """Record each published event transition and grade its next hour."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        collection_methodology: str | None = None,
        publishable_methodology: str | None = None,
    ):
        configured = os.getenv("MW_SIGNAL_OUTCOMES_DB")
        self.db_path = Path(db_path or configured or DEFAULT_DB_PATH)
        # Carried per-store rather than read from module globals so that any
        # caller electing to publish has to say so explicitly. A test or a
        # future phase opts in; nothing gets there by default.
        self.collection_methodology = (
            collection_methodology or COLLECTION_METHODOLOGY_VERSION
        )
        self.publishable_methodology = (
            _sanitise_publishable(publishable_methodology)
            if publishable_methodology is not None
            else PUBLISHABLE_METHODOLOGY_VERSION
        )
        self.target_pct = max(0.1, float(os.getenv("MW_OUTCOME_TARGET_PCT", "2.0")))
        self.adverse_pct = max(0.1, float(os.getenv("MW_OUTCOME_ADVERSE_PCT", "1.0")))
        self.horizon_seconds = max(
            300, int(os.getenv("MW_OUTCOME_HORIZON_SECONDS", "3600"))
        )
        self._gaps = GapDetector("signal_outcomes")
        self._init_lock = threading.Lock()
        self._history_lock = threading.Lock()
        self._history_cache: dict[
            tuple[str, str, str], tuple[float, dict[str, Any]]
        ] = {}
        self._market_periods = _MarketPeriods(self._connect)
        self.ensure_db()

    def _connect(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def ensure_db(self):
        with self._init_lock:
            conn = self._connect()
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS signal_outcomes (
                        signal_id TEXT PRIMARY KEY,
                        event_id TEXT NOT NULL,
                        product_id TEXT NOT NULL,
                        primary_state TEXT NOT NULL,
                        read_label TEXT NOT NULL,
                        direction TEXT NOT NULL,
                        confidence INTEGER NOT NULL,
                        started_ts INTEGER NOT NULL,
                        start_price REAL NOT NULL,
                        last_ts INTEGER NOT NULL,
                        last_price REAL NOT NULL,
                        return_5m REAL,
                        return_15m REAL,
                        return_30m REAL,
                        return_60m REAL,
                        max_favorable_pct REAL NOT NULL DEFAULT 0,
                        max_adverse_pct REAL NOT NULL DEFAULT 0,
                        target_hit_ts INTEGER,
                        adverse_hit_ts INTEGER,
                        outcome TEXT,
                        complete INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_signal_outcomes_compare "
                    "ON signal_outcomes(primary_state, direction, read_label, complete)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_signal_outcomes_open "
                    "ON signal_outcomes(complete, started_ts)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_signal_outcomes_product "
                    "ON signal_outcomes(product_id, complete)"
                )
                # Safe additive migration: no-op on a fresh DB; adds columns to
                # existing DBs without disturbing current rows (they remain NULL).
                existing = {
                    row[1] for row in conn.execute("PRAGMA table_info(signal_outcomes)")
                }
                for col_def in (
                    "feature_schema_version TEXT",
                    "feature_snapshot_json TEXT",
                    "methodology_version TEXT",
                    # Which rules raised the signal. NULL means it was stored
                    # before the rules were written down with each result.
                    "rule_version TEXT",
                    "event_rule_version TEXT",
                ):
                    if col_def.split()[0] in existing:
                        continue
                    try:
                        conn.execute(
                            f"ALTER TABLE signal_outcomes ADD COLUMN {col_def}"
                        )
                    except sqlite3.OperationalError as exc:
                        # Another server starting now added it a moment ago.
                        if "duplicate column" not in str(exc):
                            raise
                # Existing rows were graded without a control group.  Label them
                # rather than deleting them: they remain useful for research and
                # for measuring attrition, and are simply never publishable.
                conn.execute(
                    "UPDATE signal_outcomes SET methodology_version = ? "
                    "WHERE methodology_version IS NULL",
                    (LEGACY_METHODOLOGY_VERSION,),
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_signal_outcomes_methodology "
                    "ON signal_outcomes(methodology_version, complete)"
                )
                conn.execute(HEARTBEAT_TABLE_SQL)
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _product(event: dict[str, Any]) -> str:
        raw = str(event.get("product_id") or event.get("symbol") or "").upper()
        return raw if "-" in raw else f"{raw}-USD"

    @staticmethod
    def _event_price(event: dict[str, Any], prices: dict[str, Any]) -> float | None:
        product_id = SignalOutcomeStore._product(event)
        symbol = product_id.split("-")[0]
        parsed = _number(
            prices.get(product_id) if product_id in prices else prices.get(symbol)
        )
        return parsed if parsed is not None and parsed > 0 else None

    @staticmethod
    def _directional_return(direction: str, start: float, current: float) -> float:
        raw = ((current / start) - 1.0) * 100.0
        return -raw if str(direction).lower() == "down" else raw

    def observe(
        self,
        events: Iterable[dict[str, Any]],
        current_prices: dict[str, Any],
        *,
        now_ts: int | None = None,
        ranking_snapshot: dict[str, dict[str, Any]] | None = None,
        ranking_captured_ts: int | None = None,
    ) -> None:
        """Record new transitions and advance grading for open ones.

        ``ranking_snapshot`` maps bare symbol -> a build_live_rankings() row
        built with include_internal_features=True.  ``ranking_captured_ts`` is
        the instant that ranking calculation started; both are required
        together, because a snapshot dated by this method's own clock would
        misdate the state it claims to describe.  Snapshots are attached only
        to rows created by this call — the INSERT OR IGNORE below leaves an
        existing row, and its original snapshot, untouched.
        """
        now_ts = int(now_ts or time.time())
        prices = current_prices if isinstance(current_prices, dict) else {}
        rankings = ranking_snapshot if isinstance(ranking_snapshot, dict) else {}
        if ranking_captured_ts is None:
            rankings = {}
        conn = self._connect()
        try:
            # Measured before this cycle writes anything (see outcome_gaps).
            gap_start = self._gaps.gap_start(
                conn, now_ts, "SELECT MAX(last_ts) FROM signal_outcomes"
            )
            for event in events or []:
                if not isinstance(event, dict) or not event.get("id"):
                    continue
                price = self._event_price(event, prices)
                if price is None:
                    continue
                started_ts = now_ts
                read = (
                    event.get("the_read")
                    if isinstance(event.get("the_read"), dict)
                    else {}
                )
                product_id = self._product(event)
                symbol = product_id.split("-")[0]
                ranking_row = rankings.get(symbol)
                if ranking_row is not None:
                    feat_ver, feat_json = build_feature_snapshot(
                        ranking_row, int(ranking_captured_ts)
                    )
                else:
                    feat_ver, feat_json = None, None
                conn.execute(
                    """
                    INSERT OR IGNORE INTO signal_outcomes (
                        signal_id, event_id, product_id, primary_state, read_label,
                        direction, confidence, started_ts, start_price, last_ts, last_price,
                        feature_schema_version, feature_snapshot_json, methodology_version,
                        rule_version, event_rule_version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(event["id"]),
                        str(event.get("event_id") or event["id"]),
                        product_id,
                        str(event.get("primary_state") or "Building"),
                        str(read.get("label") or "UNCLASSIFIED"),
                        str(event.get("direction") or "neutral"),
                        int(_number(event.get("confidence")) or 0),
                        started_ts,
                        price,
                        now_ts,
                        price,
                        feat_ver,
                        feat_json,
                        self.collection_methodology,
                        event.get("rule_version"),
                        event.get("event_rule_version"),
                    ),
                )

            open_rows = conn.execute(
                "SELECT * FROM signal_outcomes WHERE complete = 0 AND started_ts <= ?",
                (now_ts,),
            ).fetchall()
            for row in open_rows:
                if open_across_gap(
                    int(row["started_ts"]), self.horizon_seconds, gap_start
                ):
                    # Its hour wasn't watched, so it can't be graded.
                    conn.execute(
                        "UPDATE signal_outcomes SET outcome = ?, complete = 1 "
                        "WHERE signal_id = ?",
                        (INTERRUPTED, row["signal_id"]),
                    )
                    continue
                product_id = str(row["product_id"])
                symbol = product_id.split("-")[0]
                current = _number(
                    prices.get(product_id)
                    if product_id in prices
                    else prices.get(symbol)
                )
                age = max(0, now_ts - int(row["started_ts"]))
                if current is None or current <= 0:
                    if age >= self.horizon_seconds:
                        target_hit = row["target_hit_ts"]
                        adverse_hit = row["adverse_hit_ts"]
                        won = target_hit is not None and (
                            adverse_hit is None or int(target_hit) < int(adverse_hit)
                        )
                        outcome = (
                            "followed_through" if won else "did_not_follow_through"
                        )
                        conn.execute(
                            "UPDATE signal_outcomes SET outcome = ?, complete = 1 "
                            "WHERE signal_id = ?",
                            (outcome, row["signal_id"]),
                        )
                    continue
                directional = self._directional_return(
                    row["direction"], float(row["start_price"]), current
                )
                max_favorable = float(row["max_favorable_pct"] or 0)
                max_adverse = float(row["max_adverse_pct"] or 0)
                target_hit = row["target_hit_ts"]
                adverse_hit = row["adverse_hit_ts"]
                if age <= self.horizon_seconds:
                    max_favorable = max(max_favorable, directional)
                    max_adverse = min(max_adverse, directional)
                    if target_hit is None and directional >= self.target_pct:
                        target_hit = now_ts
                    if adverse_hit is None and directional <= -self.adverse_pct:
                        adverse_hit = now_ts

                updates: dict[str, Any] = {
                    "last_ts": now_ts,
                    "last_price": current,
                    "max_favorable_pct": max_favorable,
                    "max_adverse_pct": max_adverse,
                    "target_hit_ts": target_hit,
                    "adverse_hit_ts": adverse_hit,
                }
                checkpoint = next(
                    (
                        (seconds, column)
                        for seconds, column in reversed(CHECKPOINTS)
                        if age >= seconds
                    ),
                    None,
                )
                if checkpoint is not None:
                    seconds, column = checkpoint
                    # Only on time: a price read long after the mark isn't
                    # that checkpoint's return.
                    if row[column] is None and age - seconds <= self._gaps.seconds:
                        updates[column] = directional
                if age >= self.horizon_seconds:
                    won = target_hit is not None and (
                        adverse_hit is None or int(target_hit) < int(adverse_hit)
                    )
                    updates["outcome"] = (
                        "followed_through" if won else "did_not_follow_through"
                    )
                    updates["complete"] = 1

                assignments = ", ".join(f"{key} = ?" for key in updates)
                conn.execute(
                    f"UPDATE signal_outcomes SET {assignments} WHERE signal_id = ?",
                    [*updates.values(), row["signal_id"]],
                )
            self._gaps.beat(conn, now_ts)
            conn.commit()
        finally:
            conn.close()
        with self._history_lock:
            self._history_cache.clear()

    def history_for(self, event: dict[str, Any]) -> dict[str, Any]:
        read = event.get("the_read") if isinstance(event.get("the_read"), dict) else {}
        state = str(event.get("primary_state") or "Building")
        direction = str(event.get("direction") or "neutral")
        read_label = str(read.get("label") or "UNCLASSIFIED")
        cache_key = (state, direction, read_label)
        with self._history_lock:
            cached = self._history_cache.get(cache_key)
            if cached and (time.monotonic() - cached[0]) < 30:
                return dict(cached[1])

        # Single chokepoint.  This method feeds the popup, the portfolio card,
        # alert evidence and event enrichment; returning a null rate here takes
        # every one of them to "collecting" at once, so no surface can quote an
        # uncontrolled number by having been missed.
        if not self.publication_enabled():
            result = self._learning_history()
            with self._history_lock:
                self._history_cache[cache_key] = (time.monotonic(), dict(result))
            return result

        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT outcome, max_favorable_pct, max_adverse_pct, started_ts
                FROM signal_outcomes
                WHERE complete = 1 AND outcome != 'interrupted'
                  AND methodology_version = ?
                  AND primary_state = ? AND direction = ? AND read_label = ?
                ORDER BY started_ts DESC LIMIT 500
                """,
                (self.publishable_methodology, state, direction, read_label),
            ).fetchall()
            if len(rows) < 5:
                rows = conn.execute(
                    """
                    SELECT outcome, max_favorable_pct, max_adverse_pct, started_ts
                    FROM signal_outcomes
                    WHERE complete = 1 AND outcome != 'interrupted'
                      AND methodology_version = ?
                      AND primary_state = ? AND direction = ?
                    ORDER BY started_ts DESC LIMIT 500
                    """,
                    (self.publishable_methodology, state, direction),
                ).fetchall()
        finally:
            conn.close()

        # Same evidence gate the scorecard applies. Without it a single
        # controlled row would publish a 100% rate to four surfaces at once.
        if not self._evidence_gate_met([dict(row) for row in rows]):
            result = self._learning_history()
            with self._history_lock:
                self._history_cache[cache_key] = (time.monotonic(), dict(result))
            return result

        sample_size = len(rows)
        wins = sum(1 for row in rows if row["outcome"] == "followed_through")
        favorable = [float(row["max_favorable_pct"] or 0) for row in rows]
        adverse = [float(row["max_adverse_pct"] or 0) for row in rows]
        result = {
            "sample_size": sample_size,
            "follow_through_rate": (wins / sample_size) if sample_size else None,
            "target_pct": self.target_pct,
            "adverse_pct": self.adverse_pct,
            "median_favorable_pct": round(median(favorable), 3) if favorable else None,
            "median_adverse_pct": round(median(adverse), 3) if adverse else None,
            "horizon_minutes": int(self.horizon_seconds / 60),
            "rule": "target_before_adverse_within_horizon",
            "methodology_version": self.publishable_methodology,
            "measurement_status": "measured",
        }
        with self._history_lock:
            self._history_cache[cache_key] = (time.monotonic(), dict(result))
        return result

    def _learning_history(self) -> dict[str, Any]:
        """History payload for a signal with no publishable evidence behind it.

        Deliberately keeps ``sample_size`` at 0 rather than reporting the
        legacy row count.  A large count beside a missing rate still reads as
        accumulated evidence, and none of those rows can ever back a rate.
        """
        return {
            "sample_size": 0,
            "follow_through_rate": None,
            "target_pct": self.target_pct,
            "adverse_pct": self.adverse_pct,
            "median_favorable_pct": None,
            "median_adverse_pct": None,
            "horizon_minutes": int(self.horizon_seconds / 60),
            "rule": "target_before_adverse_within_horizon",
            "methodology_version": self.publishable_methodology,
            "measurement_status": "learning",
            "required_market_periods": EVIDENCE_GATE_MARKET_PERIODS,
            "market_periods": 0,
            "matched_controls_active": self.controls_active(),
        }

    def _controls_available(self, conn=None) -> bool:
        """True only when the control tables physically exist."""
        owned = self._connect() if conn is None else None
        try:
            row = (
                (owned or conn)
                .execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name = ?",
                    (CONTROL_TABLE_NAME,),
                )
                .fetchone()
            )
        finally:
            if owned is not None:
                owned.close()
        return row is not None

    def controls_active(self, conn=None) -> bool:
        """Whether new outcomes are being graded beside matched controls.

        While this is False the controlled-period counters cannot move: only
        rows with a control count towards them. No surface may then say it is
        measuring against control coins, or show such a counter as progress.
        """
        if self.collection_methodology == LEGACY_METHODOLOGY_VERSION:
            return False
        return self._controls_available(conn)

    def publication_enabled(self, conn=None) -> bool:
        """Whether any rate may be published at all.

        Fail-closed by construction: a configured version is necessary but not
        sufficient. Controls must structurally exist, so no combination of
        environment variables can open a publishing path before the machinery
        that makes a rate meaningful has been built.
        """
        if not self.publishable_methodology:
            return False
        if self.publishable_methodology == LEGACY_METHODOLOGY_VERSION:
            return False
        return self._controls_available(conn)

    @staticmethod
    def _evidence_gate_met(entries: list[dict[str, Any]]) -> bool:
        """Per-category evidence gate: enough market periods over enough days.

        Row count is deliberately not a criterion — thousands of rows inside a
        handful of hours is the pseudo-replication that made the old numbers
        meaningless.
        """
        if not entries:
            return False
        periods = {int(e["started_ts"]) // MARKET_PERIOD_SECONDS for e in entries}
        if len(periods) < EVIDENCE_GATE_MARKET_PERIODS:
            return False
        oldest = min(int(e["started_ts"]) for e in entries)
        newest = max(int(e["started_ts"]) for e in entries)
        return (newest - oldest) / 86400.0 >= EVIDENCE_GATE_SPAN_DAYS

    def _publishable_counts(
        self, conn, product_id: str | None = None
    ) -> tuple[int, int, int]:
        """Return (rows, market_periods, span_days) over publishable rows only."""
        if self.publishable_methodology is None:
            return 0, 0, 0
        where = "complete = 1 AND outcome != 'interrupted' AND methodology_version = ?"
        params: list[Any] = [self.publishable_methodology]
        if product_id:
            where += " AND product_id = ?"
            params.append(product_id)
        row = conn.execute(
            f"SELECT COUNT(*), COUNT(DISTINCT started_ts / {MARKET_PERIOD_SECONDS}), "
            f"MIN(started_ts), MAX(started_ts) FROM signal_outcomes WHERE {where}",
            params,
        ).fetchone()
        rows = int(row[0] or 0)
        periods = int(row[1] or 0)
        span = 0
        if row[2] is not None and row[3] is not None:
            span = int(max(0, int(row[3]) - int(row[2])) / 86400)
        return rows, periods, span

    def complete_count(self) -> int:
        """Finished outcome rows, counted from the (complete, started_ts) index.

        status() also counts interrupted and research-only rows, and those
        filters read the whole table: 34 s on the Mac's 1.7 GB store, most of
        every portfolio intel build. A caller that only shows how many
        outcomes exist uses this instead (0.01 s there).
        """
        conn = self._connect()
        try:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM signal_outcomes WHERE complete = 1"
                ).fetchone()[0]
            )
        finally:
            conn.close()

    def status(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            total = int(
                conn.execute("SELECT COUNT(*) FROM signal_outcomes").fetchone()[0]
            )
            complete = int(
                conn.execute(
                    "SELECT COUNT(*) FROM signal_outcomes WHERE complete = 1"
                ).fetchone()[0]
            )
            excluded = int(
                conn.execute(
                    "SELECT COUNT(*) FROM signal_outcomes WHERE complete = 1 AND "
                    "(methodology_version IS NULL OR methodology_version != ?)",
                    (self.publishable_methodology or "",),
                ).fetchone()[0]
            )
            interrupted = int(
                conn.execute(
                    "SELECT COUNT(*) FROM signal_outcomes WHERE outcome = ?",
                    (INTERRUPTED,),
                ).fetchone()[0]
            )
            _, periods, span_days = self._publishable_counts(conn)
        finally:
            conn.close()
        return {
            "total": total,
            "complete": complete,
            "collecting": total - complete,
            # Finished without a grade because tracking stopped mid-hour.
            "interrupted": interrupted,
            "target_pct": self.target_pct,
            "adverse_pct": self.adverse_pct,
            "horizon_minutes": int(self.horizon_seconds / 60),
            "collection_methodology": self.collection_methodology,
            "publishable_methodology": self.publishable_methodology,
            # Surfaced so the exclusion is auditable, never as evidence for a
            # category: these rows have no control group and never will.
            "research_only_rows_excluded": excluded,
            "market_periods": periods,
            "required_market_periods": EVIDENCE_GATE_MARKET_PERIODS,
            "span_days": span_days,
            "required_span_days": EVIDENCE_GATE_SPAN_DAYS,
        }

    @staticmethod
    def _med(entries: list[dict[str, Any]], col: str) -> float | None:
        vals = [float(e[col]) for e in entries if e[col] is not None]
        return round(median(vals), 3) if vals else None

    @staticmethod
    def _build_signal_card(
        state: str, direction: str, label: str, entries: list[dict[str, Any]]
    ) -> dict[str, Any]:
        n = len(entries)
        wins = sum(1 for e in entries if e["outcome"] == "followed_through")
        recent = entries[:50]
        recent_n = len(recent)
        recent_wins = sum(1 for e in recent if e["outcome"] == "followed_through")
        med = SignalOutcomeStore._med
        return {
            "state": state,
            "direction": direction,
            "label": label,
            "sample_size": n,
            # Clients show a rate only on a track the server calls measured.
            "peer_status": "measured",
            "placebo_status": "learning",
            "peer_market_periods": len(
                {int(e["started_ts"]) // MARKET_PERIOD_SECONDS for e in entries}
            ),
            "placebo_market_periods": 0,
            "required_market_periods": EVIDENCE_GATE_MARKET_PERIODS,
            "win_rate": round(wins / n, 4),
            "recent_win_rate": round(recent_wins / recent_n, 4) if recent_n else None,
            "recent_sample": recent_n,
            "median_favorable_pct": med(entries, "max_favorable_pct"),
            "median_adverse_pct": med(entries, "max_adverse_pct"),
            "median_return": {
                "5m": med(entries, "return_5m"),
                "15m": med(entries, "return_15m"),
                "30m": med(entries, "return_30m"),
                "60m": med(entries, "return_60m"),
            },
            "oldest_ts": min((e["started_ts"] for e in entries), default=None),
            "newest_ts": max((e["started_ts"] for e in entries), default=None),
        }

    @staticmethod
    def _learning_card(
        state: str,
        direction: str,
        label: str,
        *,
        peer_market_periods: int = 0,
    ) -> dict[str, Any]:
        """A category the client can render without it carrying any claim.

        The taxonomy (state/direction/label) is not a performance statement, so
        it is safe to list.  Every number that could be read as evidence is
        None or zero, and the two tracks report progress separately because
        they fill at different rates.
        """
        return {
            "state": state,
            "direction": direction,
            "label": label,
            "sample_size": 0,
            "peer_status": "learning",
            "placebo_status": "learning",
            "peer_market_periods": peer_market_periods,
            # Placebo controls do not exist until Phase 2, so this track cannot
            # have made progress and must not imply that it has.
            "placebo_market_periods": 0,
            "required_market_periods": EVIDENCE_GATE_MARKET_PERIODS,
            "peer_coverage": None,
            "placebo_coverage": None,
            "peer_lift": None,
            "placebo_lift": None,
            "oldest_ts": None,
            "newest_ts": None,
            **{
                key: (dict(value) if isinstance(value, dict) else value)
                for key, value in _NULL_PERFORMANCE.items()
            },
        }

    def _cards_from_rows(
        self, rows: list[Any], min_samples: int, *, publishing: bool
    ) -> list[dict[str, Any]]:
        """Build category cards.

        Legacy rows contribute **taxonomy only** — the set of categories that
        exist, so a client can render progress for each. They never enter an
        aggregate. Mixing them in produced the reproducible contradiction of an
        overall rate of 0.0 sitting beside a category card reading 0.9.
        """
        taxonomy: list[tuple[str, str, str]] = []
        publishable_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        seen: set[tuple[str, str, str]] = set()
        for row in rows:
            key = _signal_key(row)
            if key not in seen:
                seen.add(key)
                taxonomy.append(key)
            if (
                publishing
                and row["methodology_version"] == self.publishable_methodology
            ):
                publishable_groups.setdefault(key, []).append(dict(row))

        cards: list[dict[str, Any]] = []
        for state, direction, label in taxonomy:
            entries = publishable_groups.get((state, direction, label), [])
            if (
                publishing
                and len(entries) >= min_samples
                and self._evidence_gate_met(entries)
            ):
                cards.append(
                    SignalOutcomeStore._build_signal_card(
                        state, direction, label, entries
                    )
                )
            else:
                cards.append(
                    SignalOutcomeStore._learning_card(
                        state,
                        direction,
                        label,
                        peer_market_periods=len(
                            {
                                int(e["started_ts"]) // MARKET_PERIOD_SECONDS
                                for e in entries
                            }
                        ),
                    )
                )
        cards.sort(
            key=lambda c: (-c["sample_size"], c["state"], c["direction"], c["label"])
        )
        return cards

    @property
    def _longest_window(self) -> int:
        """A price read longer than this after a signal came too late to use."""
        return self.horizon_seconds + self._gaps.seconds

    def _pending_after(self, now_ts: int | None) -> int:
        """Open windows that started by this time are overdue, not pending.

        The grader should have closed them already, so they finish interrupted.
        """
        return int(now_ts or time.time()) - self._longest_window

    def scorecard(
        self, *, min_samples: int = 5, now_ts: int | None = None
    ) -> dict[str, Any]:
        """Every coin's signals: published rates, plus how much has been graded.

        Loads publishable rows only. The list of signals and the graded counts
        come from the background count, and are missing until its first pass
        ends. Loading every finished row for them took 700 MB a request on a
        store of a million, and 7 s with the whole file already cached.
        """
        rows: list[Any] = []
        conn = self._connect()
        try:
            publishing = self.publication_enabled(conn)
            controls_active = self.controls_active(conn)
            if publishing:
                # The unary plus keeps this on the methodology index. Without it
                # SQLite walks every finished row to get them in order.
                rows = conn.execute(
                    """
                    SELECT primary_state, direction, read_label, outcome,
                           return_5m, return_15m, return_30m, return_60m,
                           max_favorable_pct, max_adverse_pct, started_ts,
                           methodology_version
                    FROM signal_outcomes
                    WHERE complete = 1 AND outcome != 'interrupted'
                      AND methodology_version = ?
                    ORDER BY +started_ts DESC
                    """,
                    (self.publishable_methodology,),
                ).fetchall()
            pending = conn.execute(
                "SELECT COUNT(*) FROM signal_outcomes "
                "WHERE complete = 0 AND started_ts > ?",
                (self._pending_after(now_ts),),
            ).fetchone()[0]
        finally:
            conn.close()

        total = len(rows)
        total_wins = sum(1 for r in rows if r["outcome"] == "followed_through")
        starts = [int(r["started_ts"]) for r in rows]
        gate_met = self._evidence_gate_met(rows)

        cards = self._cards_from_rows(rows, min_samples, publishing=publishing)
        listed = {(c["state"], c["direction"], c["label"]) for c in cards}
        graded = self._market_periods.latest()
        cards.extend(
            self._learning_card(*key)
            for key in sorted(graded or {})
            if key not in listed
        )

        return {
            "measurement_status": "measured" if (total and gate_met) else "learning",
            "total_graded": total,
            # The overall rate was the "21% average" every category was judged
            # against.  It stays None until it comes from controlled rows.
            "overall_win_rate": (
                round(total_wins / total, 4) if (total and gate_met) else None
            ),
            "target_pct": self.target_pct,
            "adverse_pct": self.adverse_pct,
            "horizon_minutes": int(self.horizon_seconds / 60),
            "publishable_methodology": self.publishable_methodology,
            # The count can be a few minutes older than the rows just read.
            "research_only_rows_excluded": (
                None
                if graded is None
                else max(0, sum(sum(n.values()) for n in graded.values()) - total)
            ),
            "market_periods": len({ts // MARKET_PERIOD_SECONDS for ts in starts}),
            "required_market_periods": EVIDENCE_GATE_MARKET_PERIODS,
            "span_days": (max(starts) - min(starts)) // 86400 if starts else 0,
            "required_span_days": EVIDENCE_GATE_SPAN_DAYS,
            "market_period_minutes": MARKET_PERIOD_SECONDS // 60,
            "matched_controls_active": controls_active,
            "market_wide_graded_periods": (
                None if graded is None else len(set().union(*graded.values()))
            ),
            "pending_open_windows": pending,
            "signal_types": cards,
        }

    def _price_path(self, row: Any, running: bool) -> dict[str, float | None]:
        """How far the price itself went after a signal, up being positive.

        The stored figures aren't like that. They are positive when the price
        went the signal's way, so for a down signal, when it fell.
        """
        side = -1.0 if row["direction"] == "down" else 1.0
        watched = row["last_ts"] - row["started_ts"]
        move = None
        if running:
            if watched > 0:  # a price has come in since
                move = (row["last_price"] / row["start_price"] - 1.0) * 100.0
        elif row["return_60m"] is not None and watched <= self._longest_window:
            # Rows from before outcome_gaps can hold a price here that was read
            # hours or days later, which is why the time is checked too.
            move = side * row["return_60m"]
        if move is None:
            return {"move_pct": None, "high_pct": None, "low_pct": None}
        if watched > LISTED_SECONDS + self._gaps.seconds:
            # The extremes were kept past the hour, so they may be from after it.
            return {"move_pct": round(move, 3), "high_pct": None, "low_pct": None}
        # That last price can be read just after the extremes stop being kept.
        reached = (side * row["max_favorable_pct"], side * row["max_adverse_pct"], move)
        return {
            "move_pct": round(move, 3),
            "high_pct": round(max(reached), 3),
            "low_pct": round(min(reached), 3),
        }

    def _recent_signals(
        self, open_rows: list[Any], finished_rows: list[Any], running_after: int
    ) -> tuple[list[dict[str, Any]], bool]:
        """What a coin's signals said and what its price did next, newest first.

        Signals that read alike share a line within one market period, which
        follows the first of them. Those still inside their hour get lines of
        their own, on top. The flag says whether older signals were left out.

        No line says whether a signal was right. That is a grade, and grades can
        be counted into the success rate this module withholds.
        """
        lines: list[dict[str, Any]] = []
        left_out = False
        newest_first = merge(
            open_rows, finished_rows, key=lambda row: row["started_ts"], reverse=True
        )
        for _, period in groupby(
            newest_first, key=lambda row: row["started_ts"] // MARKET_PERIOD_SECONDS
        ):
            if len(lines) >= RECENT_SIGNAL_LINES:
                left_out = True
                break
            alike: dict[tuple[str, bool], list[Any]] = {}
            for row in period:
                words = plain_read(
                    row["primary_state"], row["direction"], row["read_label"]
                )
                running = not row["complete"] and row["started_ts"] > running_after
                alike.setdefault((words, running), []).append(row)
            for (words, running), rows in alike.items():
                first = rows[-1]
                lines.append(
                    {
                        "words": words,
                        "running": running,
                        "count": len(rows),
                        "first_ts": first["started_ts"],
                        "last_ts": rows[0]["started_ts"],
                        "price": first["start_price"],
                        **self._price_path(first, running),
                    }
                )
        lines.sort(key=lambda line: (line["running"], line["first_ts"]), reverse=True)
        left_out = left_out or len(lines) > RECENT_SIGNAL_LINES
        return lines[:RECENT_SIGNAL_LINES], left_out

    def coin_scorecard(
        self, product_id: str, *, min_samples: int = 5, now_ts: int | None = None
    ) -> dict[str, Any]:
        """One coin's signals: the recent ones, and how much has been graded.

        ``recent_signals`` is what the price did after each one, never a grade.
        ``coin_graded_periods``, ``pending_open_windows`` and
        ``market_wide_graded_periods`` count every graded row, controlled or
        not. They show that collection is working. They are never evidence for
        a rate, which still comes from publishable rows only.
        """
        conn = self._connect()
        try:
            # The unary plus keeps both reads on the (product_id, complete)
            # index. Without it SQLite picks (complete, started_ts), and the
            # first one reads every finished row of every coin.
            finished_rows, open_rows = (
                conn.execute(
                    """
                    SELECT primary_state, direction, read_label, outcome, complete,
                           started_ts, start_price, last_ts, last_price,
                           return_5m, return_15m, return_30m, return_60m,
                           max_favorable_pct, max_adverse_pct, methodology_version
                    FROM signal_outcomes
                    WHERE product_id = ? AND complete = ?
                    ORDER BY +started_ts DESC
                    """,
                    (product_id, complete),
                ).fetchall()
                for complete in (1, 0)
            )
            publishing = self.publication_enabled(conn)
            controls_active = self.controls_active(conn)
        finally:
            conn.close()

        pending_after = self._pending_after(now_ts)
        past_the_hour = max(0, self.horizon_seconds - LISTED_SECONDS)
        recent_signals, older_signals_left_out = self._recent_signals(
            open_rows, finished_rows, pending_after + past_the_hour
        )
        # The list also shows signals nobody could grade. Nothing below may.
        rows = [
            row for row in finished_rows if row["outcome"] not in (None, INTERRUPTED)
        ]
        open_rows = [row for row in open_rows if row["started_ts"] > pending_after]

        coin_periods: dict[SignalKey, set[int]] = {}
        for row in rows:
            coin_periods.setdefault(_signal_key(row), set()).add(
                int(row["started_ts"]) // MARKET_PERIOD_SECONDS
            )
        open_windows = Counter(_signal_key(row) for row in open_rows)
        market_periods = self._market_periods.latest()

        cards = self._cards_from_rows(rows, min_samples, publishing=publishing)
        cards.extend(
            self._learning_card(*key) for key in open_windows if key not in coin_periods
        )
        for card in cards:
            key = (card["state"], card["direction"], card["label"])
            own = coin_periods.get(key, set())
            card["coin_graded_periods"] = len(own)
            card["pending_open_windows"] = open_windows[key]
            # The market count can be a few minutes old, so this coin's own
            # periods are added: the market never has fewer than one coin.
            card["market_wide_graded_periods"] = (
                None
                if market_periods is None
                else len(own.union(market_periods.get(key, ())))
            )
        cards.sort(
            key=lambda c: (
                -c["sample_size"],
                -c["coin_graded_periods"],
                -c["pending_open_windows"],
                c["state"],
                c["direction"],
                c["label"],
            )
        )
        all_coin_periods = set().union(*coin_periods.values())

        publishable = [
            r
            for r in rows
            if publishing and r["methodology_version"] == self.publishable_methodology
        ]

        return {
            "product_id": product_id,
            # Counts publishable outcomes only.  The popup prints this as
            # "N comparable outcomes", which reads as evidence, so it must not
            # include rows that can never back a rate.
            "total_outcomes": len(publishable),
            "target_pct": self.target_pct,
            "adverse_pct": self.adverse_pct,
            "horizon_minutes": int(self.horizon_seconds / 60),
            "measurement_status": (
                "measured"
                if (publishable and self._evidence_gate_met(publishable))
                else "learning"
            ),
            "publishable_methodology": self.publishable_methodology,
            "research_only_rows_excluded": len(rows) - len(publishable),
            "required_market_periods": EVIDENCE_GATE_MARKET_PERIODS,
            "market_period_minutes": MARKET_PERIOD_SECONDS // 60,
            "matched_controls_active": controls_active,
            "coin_graded_periods": len(all_coin_periods),
            "pending_open_windows": len(open_rows),
            "market_wide_graded_periods": (
                None
                if market_periods is None
                else len(all_coin_periods.union(*market_periods.values()))
            ),
            "signal_types": cards,
            "recent_signals": recent_signals,
            "older_signals_left_out": older_signals_left_out,
        }


store = SignalOutcomeStore()
