import pytest

import holding_defense as defense
import holding_levels
import holdings_brief as brief
import holdings_watch as watch
from position_levels import compute_levels
from sell_side_intelligence import build_sell_plan


class Sender:
    def __init__(self):
        self.messages = []

    def configured(self):
        return True

    def send_html(self, message):
        self.messages.append(message)
        return True, "sent"


def zec_row(price=730.66, qty=2.19):
    plan = build_sell_plan(
        product_id="ZEC-USD",
        current_price=price,
        levels={
            "support": 587.30,
            "resistance": 844.44,
            "atr": 12.20142857,
            "atr_48h": 19.98625,
            "volatility_pct": 1.67,
        },
    )
    return dict(
        symbol="ZEC",
        quantity=qty,
        price_usd=price,
        price_increment="0.01",
        plan=plan,
        orders_known=True,
        stop_orders=[],
    )


@pytest.mark.parametrize("mode", ["v1", "shadow", "v2"])
def test_persisted_zec_defense_is_live_in_every_mode(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("SELL_LEVELS_MODE", mode)
    monkeypatch.setenv("MW_WATCH_PROXIMITY_MODE", "state")
    monkeypatch.setattr(
        watch.feed, "history", lambda s, now: ((587.3, 844.44, 12.2, 1, 0), None)
    )
    path = tmp_path / "brief.db"
    store = brief.HoldingsBriefStore(path)
    sender = Sender()

    def snapshot(t, rows):
        return brief.run_cycle(
            store=store, rows=rows, sender=sender, now=t, total_usd=20_000
        )

    def tick(t, price):
        return watch.HoldingsWatcher().tick(
            store=store, sender=sender, prices={"ZEC": price}, prices_ts=t, now=t
        )

    def published():
        return holding_levels.rows(store, store.latest()["entries"])[0]

    snapshot(1000, [zec_row()])
    assert published()["active_stop"] == 680.70
    assert published()["deep_structure_floor"] == 575.0986
    tick(1001, 730.66)
    tick(1009, 690)
    assert any(
        "above its stop" in s
        and "Spot $690.00 · Protect Stop $680.70 (-1.35% · ~$20 at risk)" in s
        and "UNPROTECTED — no Coinbase stop order" in s
        for s in sender.messages
    )
    tick(1017, 679)
    assert any(
        "at or below its stop" in s
        and "Spot $679.00 · Stop already breached ($680.70 passed)" in s
        for s in sender.messages
    )
    assert published()["stop_trigger"] == 680.70
    tick(1025, 750)
    assert published()["active_stop"] == 700.04
    store = brief.HoldingsBriefStore(path)
    snapshot(2000, [zec_row(718)])
    assert published()["active_stop"] == 700.04
    assert any(
        "sell levels moved" in s and "Protect Stop $700.04" in s
        for s in sender.messages
    )
    snapshot(3000, [])
    snapshot(4000, [zec_row()])
    assert published()["active_stop"] == 680.70


def test_large_risk_caps_and_medium_noise_room(tmp_path):
    store = brief.HoldingsBriefStore(tmp_path / "brief.db")
    sender = Sender()
    for i, (qty, expected) in enumerate([(10, 718.66), (1.5, 680.70), (1, 680.70)]):
        brief.run_cycle(store=store, rows=[], sender=sender, now=2 * i)
        brief.run_cycle(
            store=store,
            rows=[zec_row(qty=qty)],
            sender=sender,
            now=2 * i + 1,
            total_usd=50_000,
        )
        e = store.latest()["entries"][0]
        assert e["active_stop"] == expected
        assert (
            "Risk ceiling inside 2 hourly ATR" in brief.risk_text(e, 730.66, expected)
        ) == (qty == 10)
    row = zec_row(qty=1.5)
    row["plan"]["market_structure"]["atr_48h"] = 50
    brief.run_cycle(store=store, rows=[], sender=sender, now=10)
    brief.run_cycle(store=store, rows=[row], sender=sender, now=11, total_usd=50_000)
    assert store.latest()["entries"][0]["active_stop"] == 672.21


def test_trail_volatility_excludes_incomplete_and_missing_hours():
    rows = [[t * 3600, 90, 110, 100, 100, 1] for t in range(49)]
    rows.append([49 * 3600, 1, 200, 100, 150, 1])
    assert compute_levels(rows, 150, as_of=49 * 3600 + 10)["atr_48h"] == 20
    assert compute_levels(rows[1:], 150, as_of=49 * 3600 + 10)["atr_48h"] is None


def test_dollar_cap_applies_before_the_large_alert_tier(tmp_path):
    store = brief.HoldingsBriefStore(tmp_path / "brief.db")
    entry = _cycle(store, 1, zec_row(qty=3.5))
    assert entry["tier"] == "medium"
    assert entry["active_stop"] == 696.38
    assert (730.66 - entry["active_stop"]) * entry["quantity"] <= 120
    assert defense.next_stop(entry, 690)[0] == 655.71


def test_order_status_distinguishes_unknown_partial_and_triggered():
    e = {"quantity": 2, "orders_known": False}
    assert "status unknown" in brief.risk_text(e, 730, 680)
    e["stop_orders"] = [{"stop_price": 677, "covered_pct_of_holding": 40}]
    assert "armed: $677.00 (40% coverage)" in brief.risk_text(e, 730, 680)
    assert "trigger reached · check fill" in brief.risk_text(e, 670, 680)


def _cycle(store, now, row):
    brief.run_cycle(store=store, rows=[row], sender=Sender(), now=now, total_usd=50_000)
    return store.latest()["entries"][0]


def test_a_stop_near_structure_never_moves_down(tmp_path):
    store = brief.HoldingsBriefStore(tmp_path / "brief.db")
    row = zec_row(qty=1)
    row["plan"]["stop"]["trigger_price"] = 700
    assert _cycle(store, 1, row)["active_stop"] == 700
    lower = zec_row(710, qty=1)
    lower["plan"]["stop"]["trigger_price"] = 660
    assert _cycle(store, 2, lower)["active_stop"] == 700


def test_medium_loss_cap_is_eight_percent_and_flagged(tmp_path):
    store = brief.HoldingsBriefStore(tmp_path / "brief.db")
    row = zec_row(qty=1)
    row["plan"]["market_structure"].update(atr=35, atr_48h=40)
    e = _cycle(store, 1, row)
    assert e["tier"] == "medium" and e["active_stop"] == 672.21
    assert e["risk_capped"] is True
    assert "Risk ceiling inside 2 hourly ATR" in brief.risk_text(e, 730.66, 672.21)


def test_a_snapshot_from_before_the_rule_does_not_seed_a_tight_stop(tmp_path):
    store = brief.HoldingsBriefStore(tmp_path / "brief.db")
    (old,) = brief.entries_from_rows([zec_row()], total_usd=20_000)
    del old["atr_48h"], old["hourly_atr"]
    store.record([old], [], now=1000, meta={"portfolio_total_usd": 20_000})
    watch.HoldingsWatcher().tick(
        store=store, sender=Sender(), prices={"ZEC": 730.66}, prices_ts=1001, now=1001
    )
    assert _cycle(store, 2000, zec_row())["active_stop"] == 680.70


def test_missing_slow_average_holds_the_trail(tmp_path):
    store = brief.HoldingsBriefStore(tmp_path / "brief.db")
    assert _cycle(store, 1, zec_row())["active_stop"] == 680.70
    gap = zec_row(735)
    gap["plan"]["market_structure"]["atr_48h"] = None
    assert _cycle(store, 2, gap)["active_stop"] == 680.70


def test_the_limit_always_rests_below_the_stop():
    assert defense.stop_limit(706.24, 40_000_000, "0.01") == 703.41
    assert defense.stop_limit(0.01265, 90_000, "0.00001") == 0.01246
    assert defense.stop_limit(100.0) == pytest.approx(99.6)
    # A coarse price step may not round the two together or down to zero.
    for stop, step in ((0.0003, "0.0001"), (0.0001, "0.0001"), (1.04, "0.01")):
        assert 0 < defense.stop_limit(stop, None, step) < stop


# frontend/src/mvp/stopLimit.test.js holds the app to the same table.
@pytest.mark.parametrize(
    "volume, limit",
    [
        (None, 99.6),
        (1_000_000, 99.6),
        (999_999.99, 99.0),
        (250_000, 99.0),
        (249_999.99, 98.5),
        (0, 98.5),
    ],
)
def test_a_coin_that_trades_less_gets_more_room_to_fill(volume, limit):
    assert defense.stop_limit(100.0, volume, "0.01") == limit
    entry = dict(available=True, stop_trigger=100.0, volume_24h_usd=volume)
    assert defense.project(entry, None)["stop_limit"] == pytest.approx(limit)


def test_a_limit_already_on_a_price_step_stays_there():
    # The app shows 18.3348 too. In floats, 18.52 * 0.99 falls just under it.
    assert defense.stop_limit(18.52, 600_000, "0.0001") == 18.3348


def test_every_published_plan_carries_the_buffered_limit():
    entry = dict(
        available=True, stop_trigger=10.0, stop_limit=10.0, volume_24h_usd=100_000
    )
    assert defense.project(entry, None)["stop_limit"] == pytest.approx(9.85)
    state = {"stop": 11.0, "peak": 12.0}
    assert defense.project(entry, state)["stop_limit"] == pytest.approx(10.835)


# The two coins caught live on 2026-12-24, with made-up sizes.
AURORA = dict(
    symbol="AURORA",
    quantity=1000,
    deep_structure_floor=0.023575,
    hourly_atr=0.0003,
    atr_48h=0.00035,
    price_increment="0.000001",
    volume_24h_usd=90_000,
)
QNT = dict(
    symbol="QNT",
    quantity=10,
    tier="medium",
    deep_structure_floor=108.4,
    hourly_atr=1.1,
    atr_48h=1.2,
    price_increment="0.01",
    volume_24h_usd=9_000_000,
)


def test_a_passed_stop_is_labelled_and_replaced_by_one_under_spot():
    assert defense.next_stop(AURORA, 0.025757) == (0.024882, 0.024508)
    text = brief.risk_text(AURORA, 0.025757, 0.026309)
    assert "Spot $0.025757 · Stop already breached ($0.026309 passed)" in text
    assert "New stop under spot $0.024882 / limit $0.024508" in text
    assert "Protect Stop" not in text
    # A live alert's event has no 48h ATR, so it names the breach and stops there.
    event = {k: v for k, v in AURORA.items() if k != "atr_48h"}
    text = brief.risk_text(event, 0.025757, 0.026309)
    assert "Stop already breached ($0.026309 passed)" in text
    assert "New stop" not in text


# frontend/src/mvp/stopGuard.test.js holds the app to the same table.
@pytest.mark.parametrize(
    "change, expected",
    [
        ({}, (114.87, 114.41)),
        ({"hourly_atr": 2}, (113.87, 113.41)),
        ({"atr_48h": None}, (114.57, 114.11)),
        ({"deep_structure_floor": 116.2}, (116.2, 115.73)),
        ({"deep_structure_floor": 117}, (114.87, 114.41)),
        ({"deep_structure_floor": 118}, (114.87, 114.41)),
        ({"hourly_atr": 6, "atr_48h": 6}, (108.44, 108.0)),
        ({"quantity": 100, "tier": "large"}, (116.67, 116.2)),
        (
            {"hourly_atr": None, "atr_48h": None, "deep_structure_floor": 112},
            (112.0, 111.55),
        ),
        ({"hourly_atr": 0.01, "atr_48h": 0.01}, (117.39, 116.92)),
        ({"hourly_atr": None, "atr_48h": None, "deep_structure_floor": 118}, None),
    ],
)
def test_the_app_and_the_server_agree_on_the_next_stop(change, expected):
    assert defense.next_stop({**QNT, **change}, 117.87) == expected


def test_the_next_stop_always_rests_under_spot():
    offered = 0
    for spot in (0.00001, 0.00046, 0.025757, 1.04, 117.87, 61234.5):
        for step in (None, "0.01", "0.000001", "0.0000001"):
            for atr in (None, 0.0001, 0.01, 0.2, 2):
                for floor in (None, 0.4, 0.99995, 1, 1.5):
                    for tier in ("small", "large"):
                        found = defense.next_stop(
                            dict(
                                quantity=5000,
                                tier=tier,
                                hourly_atr=atr and spot * atr,
                                atr_48h=None,
                                deep_structure_floor=floor and spot * floor,
                                price_increment=step,
                                volume_24h_usd=90_000,
                            ),
                            spot,
                        )
                        if found:
                            offered += 1
                            assert 0 < found[1] < found[0] < spot
    assert offered > 500
