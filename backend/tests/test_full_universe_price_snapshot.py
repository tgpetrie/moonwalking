from __future__ import annotations

import ast
import logging
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app


def test_price_snapshot_computes_returns_for_cached_symbols_outside_board_rows():
    now = 1_800_000_000
    snapshot = app.mw_build_price_snapshot(
        g1m_rows=[],
        g3m_rows=[],
        l3m_rows=[],
        banner_rows=[],
        cached_prices={"AAA": 102.0, "BBB": 50.0},
        snapshot_ts_s=now,
        history_1m={
            "AAA": [(now - 60, 100.0)],
            "BBB": [(now - 60, 50.5)],
        },
        history_3m={
            "AAA": [(now - 180, 99.0)],
            "BBB": [(now - 180, 51.0)],
        },
    )

    assert round(snapshot["AAA"]["pct_1m"], 4) == 2.0
    assert round(snapshot["AAA"]["pct_3m"], 4) == round((102.0 - 99.0) / 99.0 * 100, 4)
    assert snapshot["BBB"]["pct_1m"] is not None
    assert snapshot["BBB"]["pct_3m"] is not None
    assert snapshot["AAA"]["sample_ts"] == now


def test_coin_facts_are_added_to_a_copy():
    """The scan publishes and stores the rows it passes on, so they stay as they are."""
    snapshot = {"AAA": {"price": 102.0}, "bbb-USD": {"price": 50.0}, "CCC": {}}
    with_facts = app.mw_add_coin_facts(
        snapshot,
        volatility={
            "AAA": {"volatility_before_pct_hour": 0.8, "staleness_seconds": 5},
            "BBB": {"volatility_before_pct_hour": 2.5, "staleness_seconds": 120},
        },
        volume_24h_usd={"AAA": 5_000_000.0, "BBB": 12_000.0},
    )
    assert with_facts == {
        "AAA": {
            "price": 102.0,
            "volatility_before_pct_hour": 0.8,
            "volume_24h_usd": 5e6,
        },
        "bbb-USD": {
            "price": 50.0,
            "volatility_before_pct_hour": 2.5,
            "volume_24h_usd": 12e3,
        },
        "CCC": {"volatility_before_pct_hour": None, "volume_24h_usd": None},
    }
    assert snapshot == {"AAA": {"price": 102.0}, "bbb-USD": {"price": 50.0}, "CCC": {}}


@pytest.mark.parametrize(
    "measured",
    [
        {"volatility_before_pct_hour": 0.8, "staleness_seconds": 121},
        {"volatility_before_pct_hour": 0.8},
    ],
)
def test_an_old_volatility_counts_as_unknown(measured):
    with_facts = app.mw_add_coin_facts(
        {"AAA": {}}, volatility={"AAA": measured}, volume_24h_usd=None
    )
    assert with_facts["AAA"] == {
        "volatility_before_pct_hour": None,
        "volume_24h_usd": None,
    }


def _live_scan_engine_call(**stubs):
    """Run the live scan's own lines from reading the facts to calling the engine."""
    source = Path(app.__file__).read_text(encoding="utf-8")
    scan = next(
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_compute_snapshots_from_cache"
    )

    def names(node):
        return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}

    block = next(
        node.body
        for node in ast.walk(scan)
        if isinstance(node, ast.Try)
        and any(
            isinstance(n, ast.Assign) and "_facts_ts" in names(n) for n in node.body
        )
    )
    first = next(i for i, n in enumerate(block) if "_facts_ts" in names(n))
    last = next(i for i, n in enumerate(block) if "compute_alerts" in names(n))
    seen = {}

    def compute_alerts(**inputs):
        seen.update(inputs)
        return [], None, None

    scope = {
        "time": time,
        "logging": logging,
        "_t": SimpleNamespace(mark=lambda label: None),
        "mw_add_coin_facts": app.mw_add_coin_facts,
        "compute_alerts": compute_alerts,
        "price_snapshot": {"AAA": {"price": 1.0}},
        "volume_snapshot": {},
        "minute_volumes": {},
        "fg_val": None,
        "include_market_mood": False,
        "_ALERT_ENGINE_STATE": None,
        "_signal_volatility": {},
        **stubs,
    }
    module = ast.Module(body=block[first : last + 1], type_ignores=[])
    exec(compile(module, "live_scan", "exec"), scope)
    return seen, scope


@pytest.mark.parametrize("volatility_works", [True, False])
def test_the_live_scan_tells_the_engine_what_each_coin_is_like(volatility_works):
    def volatility(now_ts):
        if not volatility_works:
            raise RuntimeError("database is locked")
        return {"AAA": {"volatility_before_pct_hour": 2.0, "staleness_seconds": 1}}

    asked = []
    seen, scope = _live_scan_engine_call(
        realized_volatility_by_product=volatility,
        market_movers=SimpleNamespace(
            volumes=SimpleNamespace(
                by_symbol=lambda now: asked.append(now) or {"AAA": 250_000.0}
            ),
            min_volume_usd=lambda: 200_000.0,
        ),
    )
    # A failed read never stops the scan: the coin is judged by the stricter line.
    assert seen["price_snapshot"]["AAA"] == {
        "price": 1.0,
        "volatility_before_pct_hour": 2.0 if volatility_works else None,
        "volume_24h_usd": 250_000.0,
    }
    # The floor is the one the mover alerts use.
    assert seen["thresholds"] == {"min_volume_24h_usd": 200_000.0}
    assert asked and abs(asked[0] - time.time()) < 60
    assert scope["price_snapshot"] == {"AAA": {"price": 1.0}}
