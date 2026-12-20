import json
import sqlite3
from contextlib import closing

import pytest

try:
    from board_outcomes import BoardOutcomeStore
except Exception:  # pragma: no cover
    from backend.board_outcomes import BoardOutcomeStore


@pytest.fixture(autouse=True)
def sparse_sampling(monkeypatch):
    """These tests sample only at the checkpoint marks to check the grading
    maths. The live tracker runs every ~10s, so silences this long would be
    collection gaps; gap handling is tested in test_outcome_gaps.py."""
    monkeypatch.setenv("MW_OUTCOME_GAP_SECONDS", str(7 * 86400))


def row(symbol="SOL", price=100.0, change=1.2):
    return {
        "symbol": symbol,
        "product_id": f"{symbol}-USD",
        "current_price": price,
        "change_1m": change,
        "change_3m": change,
    }


def test_records_one_entry_and_blocks_duplicate_reentry_during_episode_lockout(
    tmp_path,
):
    db_path = tmp_path / "board.sqlite"
    store = BoardOutcomeStore(db_path)
    boards = {
        "ignition_1m": [row()],
        "confirmation_3m_up": [],
        "confirmation_3m_down": [],
    }

    store.observe(boards, {"SOL-USD": 100.0}, now_ts=1_000)
    store.observe(boards, {"SOL-USD": 101.0}, now_ts=1_020)
    assert store.status()["total_entries"] == 1

    store.observe({**boards, "ignition_1m": []}, {"SOL-USD": 101.0}, now_ts=1_040)
    store.observe(boards, {"SOL-USD": 102.0}, now_ts=1_060)
    assert BoardOutcomeStore(db_path).status()["total_entries"] == 1

    store.observe({**boards, "ignition_1m": []}, {"SOL-USD": 102.0}, now_ts=1_080)
    store.observe(boards, {"SOL-USD": 103.0}, now_ts=4_681)
    assert BoardOutcomeStore(db_path).status()["total_entries"] == 2


def test_measures_cost_adjusted_directional_checkpoints_for_losers(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MW_BOARD_ROUND_TRIP_COST_PCT", "0")
    store = BoardOutcomeStore(tmp_path / "board.sqlite")
    boards = {
        "ignition_1m": [],
        "confirmation_3m_up": [],
        "confirmation_3m_down": [row(price=100.0, change=-1.5)],
    }
    store.observe(boards, {"SOL-USD": 100.0}, now_ts=10_000)
    store.observe(boards, {"SOL-USD": 99.0}, now_ts=10_300)
    store.observe(boards, {"SOL-USD": 98.0}, now_ts=10_900)
    store.observe(boards, {"SOL-USD": 97.0}, now_ts=11_800)
    store.observe(boards, {"SOL-USD": 96.0}, now_ts=13_600)

    summary = store.status()["boards"]["confirmation_3m_down"]
    assert summary["sample_size"] == 1
    assert summary["counts"]["continuation"] == 1
    assert summary["median_directional_return"] == {
        "5m": 1.0,
        "15m": 2.0,
        "30m": 3.0,
        "60m": 4.0,
    }


def test_classifies_reversal_and_whipsaw_without_overclaiming(tmp_path, monkeypatch):
    monkeypatch.setenv("MW_BOARD_ROUND_TRIP_COST_PCT", "0")
    store = BoardOutcomeStore(tmp_path / "board.sqlite")
    up = {
        "ignition_1m": [row("SOL")],
        "confirmation_3m_up": [],
        "confirmation_3m_down": [],
    }
    store.observe(up, {"SOL-USD": 100.0}, now_ts=20_000)
    store.observe(up, {"SOL-USD": 100.7}, now_ts=20_300)
    store.observe(up, {"SOL-USD": 99.2}, now_ts=20_900)

    summary = store.status()["boards"]["ignition_1m"]
    assert summary["sample_size"] == 1
    assert summary["counts"]["volatile"] == 1
    assert summary["status"] == "learning"
    assert summary["continuation_ci95"] is not None


def test_tracks_only_the_published_top_eight_by_default(tmp_path):
    store = BoardOutcomeStore(tmp_path / "board.sqlite")
    rows = [row(f"C{index}", 100 + index, 1 + index / 10) for index in range(10)]
    store.observe(
        {
            "ignition_1m": rows,
            "confirmation_3m_up": [],
            "confirmation_3m_down": [],
        },
        {f"C{index}-USD": 100 + index for index in range(10)},
        now_ts=30_000,
    )
    assert store.status()["total_entries"] == 8


def test_expanded_research_tracks_rank_16_and_sampled_quotes_in_its_own_table(tmp_path):
    db_path = tmp_path / "board.sqlite"
    legacy = BoardOutcomeStore(db_path)
    research = BoardOutcomeStore(
        db_path, table_name="board_outcomes_v3", visible_limit=16
    )
    boards = {"ignition_1m": [row(f"C{i}", 100) for i in range(17)]}
    prices = {f"C{i}-USD": 100 for i in range(17)}
    quotes = {
        "C15-USD": {"bid": 99, "ask": 101, "age_s": 1},
        "C14-USD": {"bid": 99, "ask": 101, "age_s": 16},
    }
    legacy.observe(boards, prices, now_ts=1000)
    research.observe(boards, prices, now_ts=1000, quote_snapshot=quotes)
    research.observe(
        boards, {**prices, "C15-USD": 101}, now_ts=1300, quote_snapshot=quotes
    )
    research.observe(boards, {**prices, "C15-USD": 110}, now_ts=1910)
    with closing(sqlite3.connect(db_path)) as con:
        assert con.execute(
            "SELECT max(entry_rank) FROM board_outcomes_v2"
        ).fetchone() == (8,)
        assert con.execute(
            "SELECT max(entry_rank) FROM board_outcomes_v3"
        ).fetchone() == (16,)
        entry, five, fifteen, peak, observations = con.execute(
            """SELECT quote_entry_json, quote_300s_json, quote_900s_json,
                      max_favorable_15m, price_observations_15m
               FROM board_outcomes_v3 WHERE entry_rank = 16"""
        ).fetchone()
        assert json.loads(entry) == {
            "bid": 99,
            "ask": 101,
            "age_s": 1,
            "observed_ts": 1000,
            "source": "coinbase_ticker_sample",
        }
        assert json.loads(five)["observed_ts"] == 1300
        assert fifteen is None
        assert peak == pytest.approx(1)
        assert observations == 1
        assert con.execute(
            "SELECT quote_entry_json FROM board_outcomes_v3 WHERE entry_rank = 15"
        ).fetchone() == (None,)


def test_matches_a_non_board_control_and_reports_cost_adjusted_excess(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MW_BOARD_ROUND_TRIP_COST_PCT", "0.20")
    store = BoardOutcomeStore(tmp_path / "board.sqlite")
    boards = {
        "ignition_1m": [row("SOL", 100.0, 1.2)],
        "confirmation_3m_up": [],
        "confirmation_3m_down": [],
    }
    prices = {
        "SOL": {"price": 100.0, "pct_1m": 1.2},
        "BTC": {"price": 100.0, "pct_1m": 0.8},
        "ETH": {"price": 100.0, "pct_1m": 0.3},
    }
    store.observe(boards, prices, now_ts=50_000)
    prices["SOL"]["price"] = 101.0
    prices["BTC"]["price"] = 100.6
    store.observe(boards, prices, now_ts=50_900)

    summary = store.status()["boards"]["ignition_1m"]
    assert summary["sample_size"] == 1
    assert summary["matched_sample_size"] == 1
    assert summary["median_directional_return"]["15m"] == 0.8
    assert summary["control"]["continuation_rate"] == 0.0
    assert summary["median_excess_return_vs_control"]["15m"] == 0.4
    assert summary["status"] == "learning"


def test_v2_status_preserves_but_excludes_legacy_samples(tmp_path):
    import sqlite3

    db_path = tmp_path / "board.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE board_outcomes (id INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO board_outcomes DEFAULT VALUES")
    conn.commit()
    conn.close()

    store = BoardOutcomeStore(db_path)
    result = store.status()
    assert result["model_version"] == "board-outcomes-v2"
    assert result["total_entries"] == 0
    assert result["legacy_entries_preserved"] == 1


def test_summary_query_reads_newest_rows_through_an_index(tmp_path):
    """status() runs on the price loop every 30 s; it must not sort a whole board."""
    store = BoardOutcomeStore(tmp_path / "board.sqlite")
    sql = (
        f"SELECT entered_ts FROM {store.table_name} WHERE board = ? "
        "AND outcome_15m IS NOT NULL AND outcome_15m != 'interrupted' "
        "ORDER BY entered_ts DESC LIMIT 5000"
    )
    with closing(sqlite3.connect(store.db_path)) as conn:
        names = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
        }
        plan = " ".join(
            r[-1] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, ("ignition_1m",))
        )
    assert f"idx_{store.table_name}_board_recent" in names
    assert "TEMP B-TREE" not in plan, plan


def test_index_is_added_to_an_existing_database(tmp_path):
    db_path = tmp_path / "board.sqlite"
    BoardOutcomeStore(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DROP INDEX idx_board_outcomes_v2_board_recent")
        conn.commit()
    BoardOutcomeStore(db_path)  # a restart on an older database
    with closing(sqlite3.connect(db_path)) as conn:
        names = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
        }
    assert "idx_board_outcomes_v2_board_recent" in names


def test_open_rows_are_read_through_the_partial_index(tmp_path, monkeypatch):
    """observe() runs every cycle; finding a board's open rows must not read
    the whole board (it took ~30 s a cycle once idx_board_recent existed)."""
    store = BoardOutcomeStore(tmp_path / "board.sqlite")
    seen = []
    real_connect = store._connect

    def tracing_connect():
        conn = real_connect()
        conn.set_trace_callback(seen.append)
        return conn

    monkeypatch.setattr(store, "_connect", tracing_connect)
    boards = {
        "ignition_1m": [row()],
        "confirmation_3m_up": [],
        "confirmation_3m_down": [],
    }
    store.observe(boards, {"SOL-USD": 100.0}, now_ts=1_000)

    open_row_sql = [s for s in seen if "exited_ts IS NULL" in s and "SELECT" in s]
    assert open_row_sql
    # On a small database SQLite picks this index by itself; on production's
    # it did not. Naming the index is what keeps the plan stable.
    for sql in open_row_sql:
        assert f"INDEXED BY idx_{store.table_name}_active" in sql, sql
    with closing(sqlite3.connect(store.db_path)) as conn:
        for sql in open_row_sql:
            plan = " ".join(r[-1] for r in conn.execute("EXPLAIN QUERY PLAN " + sql))
            assert f"idx_{store.table_name}_active" in plan, plan
