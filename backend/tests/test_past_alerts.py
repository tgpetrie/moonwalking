import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import holding_levels as levels
import holdings_brief
from holdings_watch import closing

NOW = 1_800_000_000


def _event(symbol, kind, price, **extra):
    return {
        "symbol": symbol,
        "kind": kind,
        "tier": "large",
        "urgent": False,
        "price": price,
        "severity": 1.0,
        **extra,
    }


def _store(tmp_path, rows):
    """rows: (seconds ago, event, price an hour later, why it was not sent, shadow)"""
    store = holdings_brief.HoldingsBriefStore(tmp_path / "alerts.sqlite")
    with closing(store._connect()) as db, db:
        for ago, event, after, reason, shadow in rows:
            key = levels.record(db, event, NOW - ago, reason, shadow)
            db.execute(
                "UPDATE event_price_outcomes SET p_60m=? WHERE alert_id=?", (after, key)
            )
    return store


def test_lines_are_newest_first_with_the_hour_after_each(tmp_path):
    store = _store(
        tmp_path,
        [
            (
                9000,
                _event("SOL", "sharp_rise", 100.0, severity=1.62),
                98.0,
                "skipped:daily_cap",
                False,
            ),
            (100, _event("AMP", "near_stop", 2.0, stop_dist=0.84), None, None, False),
        ],
    )
    first, second = levels.past_alerts(store, NOW)
    assert (first["symbol"], first["words"], first["move_pct"]) == (
        "AMP",
        "0.8% above its suggested stop",
        None,
    )
    assert (
        second["words"],
        second["price"],
        second["price_after"],
        second["move_pct"],
    ) == ("rose 1.6% fast", 100.0, 98.0, -2.0)
    assert second["small"] is False


def test_repeats_within_an_hour_are_one_line_counting_from_the_first(tmp_path):
    store = _store(
        tmp_path,
        [
            (8000, _event("SOL", "trim_hit", 100.0), 101.0, None, False),
            (7000, _event("SOL", "trim_hit", 105.0), 90.0, None, False),
            (6000, _event("SOL", "stop_hit", 90.0), 91.0, None, False),
            (1000, _event("SOL", "trim_hit", 110.0), None, None, False),
        ],
    )
    lines = levels.past_alerts(store, NOW)
    assert [(line["kind"], line["count"], line["price"]) for line in lines] == [
        ("trim_hit", 1, 110.0),
        ("stop_hit", 1, 90.0),
        ("trim_hit", 2, 100.0),
    ]
    # Timed by the first, with the time of the latest beside it.
    assert [(NOW - line["ts"], NOW - line["last_ts"]) for line in lines] == [
        (1000, 1000),
        (6000, 6000),
        (8000, 7000),
    ]
    assert lines[-1]["move_pct"] == 1.0


def test_small_positions_are_marked_and_private_or_old_rows_left_out(tmp_path):
    store = _store(
        tmp_path,
        [
            (500, _event("DUST", "stop_hit", 1.0), 1.0, "skipped:small_holding", False),
            (400, _event("SOL", "stop_hit", 1.0), 1.0, "SHADOW_OBSERVATION", True),
            (300, _event("PORTFOLIO", "dip_digest", None), None, None, False),
            (8 * 86400, _event("OLD", "stop_hit", 1.0), 1.0, None, False),
        ],
    )
    (only,) = levels.past_alerts(store, NOW)
    assert (only["symbol"], only["small"]) == ("DUST", True)


def test_every_kind_the_watch_sends_has_words():
    for kind in (
        "SHARP_RISE",
        "SHARP_DROP",
        "VOLUME_SPIKE",
        "NEAR_STOP",
        "STOP_HIT",
        "TRIM_HIT",
        "NEAR_TRIM",
        "SUPPORT_BROKEN",
        "SUPPORT_HELD",
        "PAIR_HALTED",
    ):
        assert "_" not in levels._alert_words(kind, 1.0, 1.0)
    assert levels._alert_words("NEAR_STOP", 1.0, None) == "near stop"
