"""Volatility must not overstate sparsely-sampled coins.

A pair of closes three minutes apart is a three-minute return. Treating it as
a one-minute return and scaling the series by sqrt(60) inflates exactly the
coins with gappy tapes — which would then be matched as peers against
densely-sampled coins of genuinely different volatility.
"""

from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location

import pytest

import alerts_engine
import app


@pytest.fixture()
def price_db(tmp_path):
    import price_db as module

    # Flask's background workers can hold references to the production module.
    # Give this test an independent module and connection path.
    spec = spec_from_file_location("isolated_volatility_price_db", module.__file__)
    isolated = module_from_spec(spec)
    spec.loader.exec_module(isolated)
    isolated.DB_PATH = str(tmp_path / "prices.db")
    isolated.ensure_price_db()
    return isolated


def _fill(module, symbol, start_ts, prices, *, step=60):
    for i, price in enumerate(prices):
        module.insert_price_snapshot(start_ts + i * step, [(symbol, price)])


def test_gap_pairs_are_excluded_from_returns(price_db):
    now = 1_700_003_600
    start = now - 3600
    # 60 consecutive minutes of a steadily oscillating series.
    prices = [100.0 + (1.0 if i % 2 else -1.0) for i in range(60)]
    _fill(price_db, "DENSE", start, prices)

    result = price_db.realized_volatility_by_product(now)["DENSE"]
    assert result["volatility_pct_hour"] is not None
    assert result["skipped_gap_pairs"] == 0
    assert result["consecutive_returns"] == 58


def test_sparse_series_is_refused_rather_than_scaled(price_db):
    now = 1_700_003_600
    start = now - 3600
    # 50 observations but every one 3 minutes apart: enough raw observations to
    # pass the old count check, no consecutive pairs at all.
    for i in range(50):
        price_db.insert_price_snapshot(
            start + i * 180, [("SPARSE", 100.0 + (2.0 if i % 2 else -2.0))]
        )

    result = price_db.realized_volatility_by_product(now)["SPARSE"]
    assert result["volatility_pct_hour"] is None
    assert result["reason"] in (
        "insufficient_observations",
        "insufficient_consecutive_returns",
        "gap_exceeded",
    )
    assert result["consecutive_returns"] == 0


def test_unavailable_is_distinguishable_from_low_volatility(price_db):
    now = 1_700_003_600
    start = now - 3600
    _fill(price_db, "FLAT", start, [100.0] * 60)
    price_db.insert_price_snapshot(start + 60, [("THIN", 100.0)])

    results = price_db.realized_volatility_by_product(now)
    # A genuinely flat coin has zero volatility and no reason.
    assert results["FLAT"]["volatility_pct_hour"] == 0.0
    assert results["FLAT"]["reason"] is None
    assert results["FLAT"]["volatility_before_pct_hour"] == 0.0
    # A coin without data has no volatility and a reason saying why.
    assert results["THIN"]["volatility_pct_hour"] is None
    assert results["THIN"]["volatility_before_pct_hour"] is None
    assert results["THIN"]["reason"] == "insufficient_observations"


def test_duplicate_key_forms_do_not_split_a_symbol(price_db):
    """The tape carries both "AAVE" and "AAVE-USD"; keep the denser series."""
    now = 1_700_003_600
    start = now - 3600
    _fill(price_db, "AAVE", start, [100.0 + (i % 3) for i in range(60)])
    price_db.insert_price_snapshot(start + 60, [("AAVE-USD", 1000.0)])

    results = price_db.realized_volatility_by_product(now)
    assert "AAVE-USD" not in results
    assert results["AAVE"]["volatility_pct_hour"] is not None
    assert results["AAVE"]["observations"] == 59


def _wobble(minutes):
    return [100.0 + (0.05 if i % 2 else -0.05) for i in range(minutes)]


@pytest.mark.parametrize("minutes_ago, counted", [(0, False), (2, False), (4, True)])
def test_a_jump_counts_only_after_the_last_three_minutes(
    price_db, minutes_ago, counted
):
    now = 1_700_003_640  # a whole minute, so the newest close is one second old
    jump = [102.0] * (minutes_ago + 1)
    prices = _wobble(60 - len(jump)) + jump
    _fill(price_db, "AAA", now - 3600 + 59, prices)

    quiet, lively = 0.8, 2.0
    result = price_db.realized_volatility_by_product(now)["AAA"]
    assert result["volatility_pct_hour"] > lively
    if counted:
        assert result["volatility_before_pct_hour"] > lively
    else:
        assert 0 < result["volatility_before_pct_hour"] < quiet


@pytest.mark.parametrize("sign", [1, -1])
def test_a_turn_is_judged_by_the_hour_before_the_jump(price_db, sign):
    """A calm coin jumps 3% in a minute and gives back a third of it."""
    now = 1_700_003_640
    prices = _wobble(57) + [100.0, 100.0 + 3 * sign, 100.0 + 2 * sign]
    _fill(price_db, "AAA", now - 3600 + 59, prices)
    measured = price_db.realized_volatility_by_product(now)
    move = {
        "price": prices[-1],
        "pct_1m": (prices[-1] / prices[-2] - 1) * 100,
        "pct_3m": (prices[-1] / prices[-4] - 1) * 100,
    }

    def kinds(volatility):
        alerts, _, _ = alerts_engine.compute_alerts(
            price_snapshot=app.mw_add_coin_facts(
                {"AAA": move}, volatility=volatility, volume_24h_usd={"AAA": 5e6}
            ),
            volume_snapshot={},
            minute_volumes={},
            state=alerts_engine.AlertEngineState(),
        )
        return {alert["type"] for alert in alerts}

    turns = {"coin_fakeout", "coin_reversal_down" if sign > 0 else "coin_reversal_up"}
    assert turns & kinds(measured)
    # With the jump in the measure, the line would rise above the turn.
    whole = measured["AAA"]["volatility_pct_hour"]
    with_the_jump = {"AAA": {**measured["AAA"], "volatility_before_pct_hour": whole}}
    assert not turns & kinds(with_the_jump)
