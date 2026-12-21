"""Price baselines are found whichever spelling the coin was stored under.

The live tape writes bare symbols ("BTC") and the 1h candle backfill writes
product ids ("BTC-USD"). Watchlist quotes asked with "BTC-USD" only, so they
never saw the live tape and their 1m/3m changes were always unavailable.
"""

import app


def _store(rows):
    """Fake price_snapshots: {name: [(ts, price), ...]} sorted by ts."""

    def before(name, target_ts):
        hits = [r for r in rows.get(name, []) if r[0] <= target_ts]
        return hits[-1] if hits else None

    def after(name, target_ts):
        hits = [r for r in rows.get(name, []) if r[0] >= target_ts]
        return hits[0] if hits else None

    return before, after


def _patch(monkeypatch, rows):
    before, after = _store(rows)
    monkeypatch.setattr(app, "get_price_at_or_before", before)
    monkeypatch.setattr(app, "get_price_at_or_after", after)


NOW = 1_800_000_000


def test_product_id_lookup_finds_live_tape_stored_by_symbol(monkeypatch):
    _patch(monkeypatch, {"BTC": [(NOW - 60, 100.0), (NOW, 101.0)]})
    assert app._db_baseline_for_window("BTC-USD", NOW, "1m") == (NOW - 60, 100.0, 60)


def test_symbol_lookup_finds_backfill_stored_by_product_id(monkeypatch):
    _patch(monkeypatch, {"ETH-USD": [(NOW - 3600, 50.0)]})
    assert app._db_baseline_for_window("ETH", NOW, "1h") == (NOW - 3600, 50.0, 3600)


def test_requested_spelling_wins_when_it_has_a_baseline(monkeypatch):
    _patch(
        monkeypatch,
        {"SOL-USD": [(NOW - 60, 10.0)], "SOL": [(NOW - 61, 99.0)]},
    )
    assert app._db_baseline_for_window("SOL-USD", NOW, "1m")[1] == 10.0
    assert app._db_baseline_for_window("SOL", NOW, "1m")[1] == 99.0


def test_alternate_is_used_when_requested_spelling_is_out_of_window(monkeypatch):
    # Backfill rows under the product id stopped 5 minutes ago; the live tape
    # under the bare symbol is current.
    _patch(
        monkeypatch,
        {"ADA-USD": [(NOW - 300, 1.0)], "ADA": [(NOW - 58, 2.0), (NOW, 2.1)]},
    )
    assert app._db_baseline_for_window("ADA-USD", NOW, "1m") == (NOW - 58, 2.0, 58)


def test_no_rows_anywhere_is_none(monkeypatch):
    _patch(monkeypatch, {})
    assert app._db_baseline_for_window("ACH-USD", NOW, "1m") is None
    assert app._db_baseline_for_window("", NOW, "1m") is None


def test_key_variants():
    assert app._price_snapshot_key_variants("BTC-USD") == ["BTC-USD", "BTC"]
    assert app._price_snapshot_key_variants("BTC") == ["BTC", "BTC-USD"]
    assert app._price_snapshot_key_variants("") == []
