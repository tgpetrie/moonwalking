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
        and "$690.00 now · stop $680.70" in s
        and "No Coinbase stop on this coin." in s
        for s in sender.messages
    )
    tick(1017, 679)
    assert any(
        "at or below its stop" in s
        and "$679.00 now · stop $680.70" in s
        and "breached" not in s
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


def ladder(entry, spot):
    """The four triggers from furthest to closest, or [] when there are none."""
    found = defense.tier_stops(entry, spot)
    return [found[tier][0] for tier in defense.STOP_TIERS if found]


# frontend/src/mvp/stopGuard.test.js holds the app to the same table.
@pytest.mark.parametrize(
    "stop, spot, change, expected",
    [
        # Price is through the saved stop, so Normal is the new level under it.
        (118.65, 117.87, {}, [113.07, 114.87, 115.77, 116.67]),
        # The saved stop still holds: Normal is that level, untouched.
        (118.65, 121, {}, [116.2, 118.65, 119.22, 119.8]),
        (118.65, 117.87, {"atr_48h": None}, [112.59, 114.57, 115.56, 116.55]),
        # Support right under the price: little room left to go closer, or none.
        (
            118.65,
            117.87,
            {"deep_structure_floor": 116.2},
            [113.07, 116.2, 116.43, 116.67],
        ),
        (
            118.65,
            117.87,
            {"hourly_atr": 0.5, "atr_48h": 2, "deep_structure_floor": 117},
            [109.87, 117.0, 117.0, 117.0],
        ),
        # The loss caps widen for Conservative only: $120 to $192, 8% to 12.8%.
        (
            118.65,
            117.87,
            {"quantity": 100, "tier": "large"},
            [115.95, 116.67, 116.67, 116.67],
        ),
        (
            118.65,
            117.87,
            {"hourly_atr": 6, "atr_48h": 6},
            [102.78, 108.44, 110.15, 111.87],
        ),
        # A quiet coin: every tier ends at the closest a stop may start.
        (
            118.65,
            117.87,
            {"hourly_atr": 0.01, "atr_48h": 0.01},
            [117.39, 117.39, 117.39, 117.39],
        ),
        # A small coin's stop is structural, so it can be the furthest already.
        (
            100.004,
            117.87,
            {"tier": "small", "deep_structure_floor": None},
            [100.0, 100.0, 108.33, 116.67],
        ),
        # No volatility on file: nothing to widen or tighten by.
        (
            118.65,
            117.87,
            {"hourly_atr": None, "atr_48h": None, "deep_structure_floor": 112},
            [112.0, 112.0, 112.0, 112.0],
        ),
        (
            118.65,
            117.87,
            {"hourly_atr": None, "atr_48h": None, "deep_structure_floor": 118},
            [],
        ),
        (None, 117.87, {}, []),
    ],
)
def test_the_app_and_the_server_agree_on_every_stop_tier(stop, spot, change, expected):
    assert ladder({**QNT, "active_stop": stop, **change}, spot) == expected


def test_each_tier_carries_the_same_limit_buffer():
    entry = {**AURORA, "active_stop": 0.026309}
    assert defense.tier_stops(entry, 0.025757) == {
        "conservative": (0.024357, 0.023991),
        "normal": (0.024882, 0.024508),
        "aggressive": (0.025144, 0.024766),
        "very_aggressive": (0.025407, 0.025025),
    }


def test_tiers_never_cross_and_always_rest_under_spot():
    offered = 0
    for spot in (0.00001, 0.00046, 0.025757, 1.04, 117.87, 61234.5):
        for step in (None, "0.01", "0.000001", "0.0000001"):
            for at in (0.5, 0.92, 0.9999, 1, 1.02, 3):
                for atr in (None, 0.0001, 0.01, 0.2, 2):
                    for floor in (None, 0.4, 0.99995, 1.5):
                        for tier in ("small", "large"):
                            entry = dict(
                                active_stop=spot * at,
                                quantity=5000,
                                tier=tier,
                                hourly_atr=atr and spot * atr,
                                atr_48h=atr and spot * atr * 1.1,
                                deep_structure_floor=floor and spot * floor,
                                price_increment=step,
                                volume_24h_usd=90_000,
                            )
                            found = defense.tier_stops(entry, spot)
                            if not found:
                                continue
                            offered += 1
                            levels = [found[t][0] for t in defense.STOP_TIERS]
                            assert levels == sorted(levels)
                            assert 0 < levels[0] and levels[-1] < spot
                            assert all(0 < low < high for high, low in found.values())
                            rungs = defense.stop_ladder(entry, spot, found)
                            assert set(found.values()) <= set(rungs)
                            assert rungs == sorted(set(rungs)) and len(rungs) <= 45
                            assert rungs[0][0] == levels[0] and rungs[-1][0] < spot
                            assert all(0 < low < high for high, low in rungs)
    assert offered > 3000


@pytest.mark.parametrize(
    "stop, step",
    [
        (118.65, None),
        (118.65, "0.01"),
        (118.65, "0.5"),
        (118.65, "5"),
        (113.4, "0.01"),
        (113.4, "0.1"),
    ],
)
def test_the_ladder_runs_from_the_widest_tier_to_the_closest_stop(stop, step):
    entry = {**QNT, "active_stop": stop, "price_increment": step}
    tiers = defense.tier_stops(entry, 117.87)
    ladder = defense.stop_ladder(entry, 117.87, tiers)
    levels = [level for level, _ in ladder]
    assert levels == sorted(set(levels)) and len(levels) <= 45
    assert set(tiers.values()) <= set(ladder)
    assert levels[0] == tiers["conservative"][0]
    # The closest a stop may start: 0.4% under the price, or one price step.
    # Without a price step a level has six digits.
    tick = float(step or 0.001)
    least = max(tick, 117.87 * 0.004)
    assert 117.87 - least - tick < levels[-1] <= 117.87 - least
    # Even steps, so the slider moves at one speed.
    gaps = [b - a for a, b in zip(levels, levels[1:])]
    assert max(gaps, default=0) < (117.87 - least - levels[0]) / 40 + tick * 1.01
    assert all(0 < limit < level for level, limit in ladder)


# frontend/src/mvp/stopGuard.test.js holds the app to the same table. Without a
# price step a limit keeps eight digits there, and all of them here.
@pytest.mark.parametrize(
    "entry, spot, count, first, middle, last, total",
    [
        (
            {**QNT, "active_stop": 118.65},
            117.87,
            43,
            [(113.07, 112.61), (113.17, 112.71), (113.28, 112.82)],
            (115.23, 114.76),
            [(117.29, 116.82), (117.39, 116.92)],
            4955.94,
        ),
        (
            {**QNT, "active_stop": 118.65},
            121,
            43,
            [(116.2, 115.73), (116.3, 115.83), (116.41, 115.94)],
            (118.46, 117.98),
            [(120.4, 119.91), (120.51, 120.02)],
            5090.93,
        ),
        (
            {**QNT, "active_stop": 118.65, "price_increment": None},
            117.87,
            44,
            [(113.07, 112.61772), (113.178, 112.725288), (113.286, 112.832856)],
            (115.342, 114.880632),
            [(117.29, 116.82084), (117.398, 116.928408)],
            5071.895,
        ),
        (
            {**QNT, "active_stop": 118.65, "price_increment": "0.5"},
            117.87,
            9,
            [(113, 112.5), (113.5, 113), (114, 113.5)],
            (115, 114.5),
            [(116.5, 116), (117, 116.5)],
            1035,
        ),
        (
            {**AURORA, "active_stop": 0.026309, "tier": "small"},
            0.025757,
            44,
            [(0.024357, 0.023991), (0.024389, 0.024023), (0.024421, 0.024054)],
            (0.025037, 0.024661),
            [(0.025621, 0.025236), (0.025653, 0.025268)],
            1.100638,
        ),
    ],
    ids=["stop passed", "stop holding", "no price step", "coarse step", "penny coin"],
)
def test_the_app_and_the_server_agree_on_the_whole_ladder(
    entry, spot, count, first, middle, last, total
):
    ladder = defense.stop_ladder(entry, spot, defense.tier_stops(entry, spot))
    assert len(ladder) == count
    assert (ladder[:3], ladder[count // 2], ladder[-2:]) == (first, middle, last)
    assert sum(stop for stop, _ in ladder) == pytest.approx(total)


def test_a_ladder_with_nowhere_to_go_is_one_stop():
    # No volatility on file, and closer already than any new stop may start.
    entry = {**QNT, "active_stop": 117.8, "hourly_atr": None, "atr_48h": None}
    tiers = defense.tier_stops(entry, 117.87)
    assert defense.stop_ladder(entry, 117.87, tiers) == [(117.8, 117.32)]
    # Price steps so coarse that one level is left.
    entry = {**QNT, "active_stop": 118.65, "price_increment": "5"}
    tiers = defense.tier_stops(entry, 117.87)
    assert defense.stop_ladder(entry, 117.87, tiers) == [(110, 105)]
    entry = {**QNT, "active_stop": 118.65, "price_increment": "50"}
    tiers = defense.tier_stops(entry, 117.87)
    assert [stop for stop, _ in defense.stop_ladder(entry, 117.87, tiers)] == [50.0]


# --- a size that changed since the last brief -------------------------------

SWING = {
    "available": True,
    "quantity": 10,
    "stop_trigger": 100.0,
    "active_stop": 100.0,
    "deep_structure_floor": 95.0,
    "hourly_atr": 1.0,
    "atr_48h": 1.2,
    "price_increment": "0.01",
}


def test_an_unchanged_size_keeps_the_saved_stop():
    row = defense.resize(SWING, 10, 5, 117.87)
    assert row["active_stop"] == 100.0
    assert (row["quantity"], row["share_pct"]) == (10, 5)
    # A smaller position never moves its stop down either.
    assert defense.resize(SWING, 2, 1, 117.87)["active_stop"] == 100.0


def test_a_bigger_position_pulls_the_stop_up_to_its_loss_cap():
    # $120 over 40 coins is $3 a coin.
    assert defense.resize(SWING, 40, 5, 117.87)["active_stop"] == 114.87
    # A saved stop above that stays.
    high = dict(SWING, active_stop=116.0)
    assert defense.resize(high, 40, 5, 117.87)["active_stop"] == 116.0


def test_a_coin_that_is_no_longer_small_starts_a_swing_stop():
    small = {k: v for k, v in SWING.items() if k not in SMALL_ONLY}
    assert "active_stop" not in defense.resize(small, 2, 0.5, 117.87)
    for quantity, share in ((20, 0.5), (2, 3)):
        row = defense.resize(small, quantity, share, 117.87)
        assert row["deep_structure_floor"] == 100.0
        assert row["active_stop"] == defense.next_stop(row, 117.87)[0]


def test_a_coin_without_a_level_stays_without_one():
    row = defense.resize({"available": False, "reason": "none"}, 20, 5, 117.87)
    assert defense.tier_stops(row, 117.87) == {}


SMALL_ONLY = ("active_stop", "deep_structure_floor")


def test_risk_counts_what_the_portfolio_page_counts():
    """Each resting stop at its limit, the rest at the limit under the level,
    after the account's own fee (frontend/src/mvp/orderProtection.js)."""
    stop = {"stop_price": 90, "limit_price": 89, "order_type": "stop_limit"}
    entry = {
        "quantity": 10,
        "fee_rate": 0.01,
        "volume_24h_usd": 9_000_000,
        "stop_orders": [dict(stop, covered_pct_of_holding=50)],
    }
    # A liquid coin's limit sits 0.4% under its 80 level.
    expected = 5 * (100 - 89 * 0.99) + 5 * (100 - 80 * 0.996 * 0.99)
    assert defense.risk_to_stops(entry, 100, 80) == pytest.approx(expected)
    text = brief.risk_text(entry, 100, 80)
    assert f"~${expected:,.0f} at risk after fees" in text

    # A bracket's limit is its take-profit, so its stop counts at the trigger.
    bracket = dict(stop, order_type="bracket", limit_price=130)
    entry["stop_orders"] = [dict(bracket, covered_pct_of_holding=100)]
    assert defense.risk_to_stops(entry, 100) == pytest.approx(10 * (100 - 90 * 0.99))

    # Reached, or at or above the price: it holds nothing back any more.
    entry["stop_orders"] = [
        dict(stop, covered_pct_of_holding=100, stop_triggered=True),
        dict(stop, covered_pct_of_holding=100, stop_price=100),
    ]
    level_only = 10 * (100 - 80 * 0.996 * 0.99)
    assert defense.risk_to_stops(entry, 100, 80) == pytest.approx(level_only)
    assert defense.risk_to_stops(entry, 100) is None

    # Until the account's rate is known, the page's 0.6% stands in.
    del entry["fee_rate"]
    assert defense.risk_to_stops(entry, 100, 80) == pytest.approx(
        10 * (100 - 80 * 0.996 * 0.994)
    )


def test_a_passed_stop_counts_to_the_new_one_under_the_price():
    fresh = defense.next_stop(AURORA, 0.025757)
    dollars = defense.risk_to_stops(AURORA, 0.025757, fresh[0])
    text = brief.risk_text(AURORA, 0.025757, 0.026309)
    assert text.splitlines()[1].endswith(f"~${dollars:,.0f} at risk after fees")


def test_order_context_carries_what_the_count_needs():
    from portfolio_mode import holding_order_context

    order = {
        "protects_downside": True,
        "stop_price": 90,
        "limit_price": 89,
        "order_type": "stop_limit",
        "covered_pct_of_holding": 100,
        "stop_triggered": False,
    }
    holding = {"orders_known": True, "open_orders": [order]}
    context = holding_order_context(
        holding, {"status": "live", "fee_rate": 0.01, "updated_at": "now"}
    )
    assert context["fee_rate"] == 0.01
    assert context["stop_orders"] == [
        {k: order[k] for k in order if k != "protects_downside"}
    ]
    row = dict(zec_row(), **context)
    assert brief.entries_from_rows([row])[0]["fee_rate"] == 0.01
    assert holding_order_context(holding, {"status": "stale"})["fee_rate"] is None
