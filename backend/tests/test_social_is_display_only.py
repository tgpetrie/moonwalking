"""Social and sentiment are shown, never counted.

They stay that way until they beat a price-only baseline in the outcome log.
"""

import pytest

import alerts_engine
import app
from alert_events import build_event_evolution, derive_event_read, enrich_event
from live_ranking import build_live_rankings

NOW = 1_800_000_000_000
SOCIAL_KINDS = [
    "social_spike_1h",
    "social_divergence",
    "social_breakout",
    "sentiment_reversal_down",
    "engagement_surge_1h",
]


def _alert(offset_s, kind, *, severity="high", direction="up", pct=1.2, floor_met=True):
    return {
        "id": f"{kind}-{offset_s}",
        "symbol": "SOL-USD",
        "type_key": kind,
        "severity": severity,
        "direction": direction,
        "event_ts_ms": NOW + offset_s * 1000,
        "rule_version": "market",
        "evidence": {"pct_1m": pct, "volume_floor_met": floor_met},
    }


def _loud(offset_s, kind):
    """A social alert that disagrees with the market about everything."""
    alert = _alert(
        offset_s, kind, severity="critical", direction="down", pct=-9, floor_met=False
    )
    return {**alert, "rule_version": "social"}


# Two real sources and 81 points, 4 under the bar for notifying. The points social
# used to add would carry it over.
MARKET = [_alert(0, "breakout"), _alert(60, "open_interest_surge")]


@pytest.mark.parametrize("kind", SOCIAL_KINDS)
@pytest.mark.parametrize("offset_s", [-300, 30, 90])
def test_social_changes_nothing_in_an_event_but_a_word(kind, offset_s):
    (market,) = build_event_evolution(MARKET, now_ms=NOW + 100_000)
    (both,) = build_event_evolution(
        [*MARKET, _loud(offset_s, kind)], now_ms=NOW + 100_000
    )

    assert both["modifiers"] == [*market["modifiers"], "Social"]
    assert {**both, "modifiers": market["modifiers"]} == market
    assert enrich_event(both)["the_read"] == enrich_event(market)["the_read"]


def test_social_attention_is_said_in_words():
    (event,) = build_event_evolution(
        [_alert(0, "breakout"), _loud(30, "social_spike_1h")], now_ms=NOW + 60_000
    )
    assert event["modifier"] == "Social"
    assert event["families"] == ["price"]
    assert event["message"] == (
        "SOL Breakout, with social attention (1 detection, priority 72)"
    )


def test_social_alone_makes_no_event():
    alone = [_loud(i, kind) for i, kind in enumerate(SOCIAL_KINDS)]
    assert build_event_evolution(alone, now_ms=NOW + 60_000) == []


def test_social_does_not_join_two_events_into_one():
    """Two market alerts 15 minutes apart are two events; ten is the limit."""
    (event,) = build_event_evolution(
        [
            _alert(0, "moonshot"),
            _loud(450, "social_spike_1h"),
            _alert(900, "whale_move"),
        ],
        now_ms=NOW + 910_000,
    )
    assert (event["primary_state"], event["alert_count"]) == ("Building", 1)


def test_social_confirms_nothing_in_the_read():
    def read(families, modifiers):
        return derive_event_read(
            state="Moonwalking",
            confidence=92,
            direction="up",
            families=families,
            modifiers=modifiers,
        )

    assert read(["price", "social"], ["Social"]) == read(["price"], [])


@pytest.mark.parametrize("kind", SOCIAL_KINDS)
def test_social_does_not_move_the_live_score(kind):
    def rows(*alerts):
        prices = {"SOL": {"price": 2, "pct_1m": 0.4, "pct_3m": 0.8}}
        return build_live_rankings(
            price_snapshot=prices, alerts=list(alerts), include_internal_features=True
        )

    assert rows(_loud(0, kind)) == rows()
    assert rows(_alert(0, "moonshot")) != rows()


def test_social_does_not_confirm_a_market_alert():
    def promotion(**other):
        ts_ms = app._utc_now_ts_ms()
        rows = [
            {
                "symbol": "SOL",
                "type_key": "breakout",
                "source": "internal_tape",
                "direction": "up",
                "event_ts_ms": ts_ms,
            },
            {"symbol": "SOL", "direction": "up", "event_ts_ms": ts_ms, **other},
        ]
        merged = app._coin_alerts_merge_dedupe(rows)
        labels = {
            row["type_key"]: row["promotion"]
            for row in app._coin_alerts_apply_promotions(merged)
        }
        return labels["breakout"]

    assert promotion(type_key="listing", source="coinpaprika") == "CONFIRMED"
    assert promotion(type_key="social_spike_1h", source="lunarcrush") == "TAPE-ONLY"


def test_fear_and_greed_does_not_change_what_is_raised_about_a_coin():
    def raised(fear_and_greed):
        alerts, _, pressure = alerts_engine.compute_alerts(
            price_snapshot={
                f"C{i}": {"price": 1.0, "pct_1m": 2.0, "pct_3m": 4.0} for i in range(20)
            },
            volume_snapshot={},
            minute_volumes={},
            state=alerts_engine.AlertEngineState(),
            fg_value=fear_and_greed,
        )
        return pressure.index, sorted(
            (alert["type"], alert["symbol"], alert["severity"]) for alert in alerts
        )

    assert raised(2) == raised(98) == raised(None)
    assert raised(None)[1]
