from __future__ import annotations

from datetime import datetime, timezone

import pytest

try:
    from alert_events import (
        _family,
        build_event_evolution,
        derive_event_read,
        enrich_event,
        independent_sources,
        notification_candidates,
    )
    from alerts_engine import AlertType
except Exception:  # pragma: no cover
    from backend.alert_events import (
        _family,
        build_event_evolution,
        derive_event_read,
        enrich_event,
        independent_sources,
        notification_candidates,
    )
    from backend.alerts_engine import AlertType


NOW = 1_800_000_000_000


def _alert(
    offset_s: int,
    typ: str,
    *,
    severity: str = "medium",
    direction: str = "up",
    floor_met=True,
):
    """``floor_met`` is the engine's note on whether the coin trades enough.
    "missing" leaves it out, as in an alert saved before the engine wrote it."""
    note = {} if floor_met == "missing" else {"volume_floor_met": floor_met}
    ts_ms = NOW + (offset_s * 1000)
    return {
        "id": f"{typ}-{offset_s}",
        "symbol": "SOL-USD",
        "type": typ,
        "type_key": typ,
        "severity": severity,
        "direction": direction,
        "event_ts_ms": ts_ms,
        "expires_at": datetime.fromtimestamp(
            (ts_ms + 900_000) / 1000, tz=timezone.utc
        ).isoformat(),
        "evidence": {"pct_1m": 1.2, **note},
    }


def test_event_evolves_instead_of_publishing_disconnected_alerts():
    alerts = [
        _alert(0, "coin_volatility_expansion"),
        _alert(60, "breakout", severity="high"),
        _alert(120, "whale_move", severity="high"),
        _alert(180, "moonshot", severity="critical"),
        _alert(240, "coin_reversal_down", severity="high", direction="down"),
    ]

    events = build_event_evolution(alerts, now_ms=NOW + 250_000)

    assert len(events) == 1
    event = events[0]
    assert event["primary_state"] == "Reversal Risk"
    assert event["modifier"] == "Flow"
    assert [step["to"] for step in event["evolution"]] == [
        "Building",
        "Breakout",
        "Moonwalking",
        "Reversal Risk",
    ]
    assert event["alert_count"] == 5
    assert event["confidence"] >= 80


def test_repeated_same_state_increases_evidence_without_duplicate_transition():
    events = build_event_evolution(
        [_alert(0, "breakout"), _alert(30, "coin_persistent_gainer")],
        now_ms=NOW + 60_000,
    )

    assert len(events) == 1
    event = events[0]
    assert event["primary_state"] == "Breakout"
    assert [step["to"] for step in event["evolution"]] == ["Breakout"]
    assert event["alert_count"] == 2


def test_large_gap_starts_a_new_event_and_only_latest_is_active():
    events = build_event_evolution(
        [_alert(0, "breakout"), _alert(700, "coin_volatility_expansion")],
        now_ms=NOW + 720_000,
        gap_seconds=600,
    )

    assert len(events) == 1
    assert events[0]["primary_state"] == "Building"
    assert events[0]["alert_count"] == 1


# The strongest thing the Coinbase tape can say about one coin.
TAPE_ONLY = [
    _alert(0, "coin_volatility_expansion", severity="low"),
    _alert(30, "breakout", severity="high"),
    _alert(60, "whale_move", severity="high"),
    _alert(75, "coin_persistent_gainer", severity="high"),
    _alert(90, "moonshot", severity="critical"),
]


def _event(*alerts):
    (event,) = build_event_evolution(list(alerts), now_ms=NOW + 200_000)
    return event


def test_everything_the_engine_raises_is_one_source():
    """Price, momentum, flow, structure and unplaced types all read the same trades."""
    families = {_family({"type_key": kind.value}) for kind in AlertType} - {"social"}
    assert {"price", "momentum", "flow", "structure"} < families
    assert independent_sources(families) == 1
    assert independent_sources(["a_type_nobody_has_placed"]) == 1
    assert independent_sources([]) == 0


def test_social_is_never_a_source():
    assert independent_sources(["social"]) == 0
    assert independent_sources(["price", "social"]) == 1
    assert independent_sources(["derivatives", "social"]) == 1


@pytest.mark.parametrize(
    "last",
    [
        _alert(120, "coin_persistent_gainer", severity="critical"),
        _alert(120, "coin_reversal_down", severity="critical", direction="down"),
    ],
)
def test_one_source_never_reaches_critical_or_notify(last):
    event = _event(*TAPE_ONLY, last)

    assert event["confidence"] >= 90  # the points alone would have sent it
    assert len(event["families"]) >= 4
    assert event["evidence"]["independent_families"] == 1
    assert event["severity"] == "high"
    assert event["notify_eligible"] is False
    assert event["delivery_tier"] == "signal"
    assert notification_candidates([event]) == []
    # The lower bar for coins someone holds or watches must not switch it back on.
    assert notification_candidates([event], priority_symbols=["SOL"]) == []


def test_a_second_source_can_reach_critical_and_notify():
    event = _event(*TAPE_ONLY, _alert(120, "open_interest_surge", severity="high"))

    assert event["evidence"]["independent_families"] == 2
    assert event["severity"] == "critical"
    (sent,) = notification_candidates([event])
    assert sent["delivery_tier"] == "notify"


def test_a_held_coin_still_gets_the_lower_bar_with_a_second_source():
    event = _event(_alert(0, "breakout"), _alert(30, "open_interest_surge"))

    assert 65 <= event["confidence"] < 85
    assert notification_candidates([event]) == []
    (sent,) = notification_candidates([event], priority_symbols=["SOL-USD"])
    assert sent["priority"] == "holding"
    assert sent["notify_reason"] == "holding_priority"


@pytest.mark.parametrize("floor_met", [False, None, "missing", "yes"])
def test_a_coin_not_known_to_trade_enough_notifies_nobody(floor_met):
    thin = [{**alert, "evidence": {"pct_1m": 1.2}} for alert in TAPE_ONLY]
    event = _event(
        *thin, _alert(120, "open_interest_surge", severity="high", floor_met=floor_met)
    )

    # Two sources and all the points: only the volume stands in the way.
    assert event["evidence"]["independent_families"] == 2
    assert event["confidence"] >= 90
    assert event["evidence"]["volume_floor_met"] is (
        False if floor_met is False else None
    )
    assert event["notify_eligible"] is False
    assert notification_candidates([event]) == []
    assert notification_candidates([event], priority_symbols=["SOL"]) == []
    # It is kept from the phone, not from the app.
    assert event["severity"] == "critical"


@pytest.mark.parametrize(
    "older, newer, met",
    [
        (True, False, False),
        (False, True, True),
        (True, None, None),
        (False, "missing", False),
        (True, "missing", True),
    ],
)
def test_the_newest_answer_about_the_volume_speaks_for_the_event(older, newer, met):
    event = _event(
        _alert(0, "breakout", severity="high", floor_met=older),
        _alert(30, "open_interest_surge", severity="high", floor_met=newer),
    )
    assert event["evidence"]["volume_floor_met"] is met
    told = notification_candidates([event], priority_symbols=["SOL"])
    assert bool(told) is (met is True)


def test_a_social_alert_does_not_speak_for_the_volume():
    event = _event(
        _alert(0, "breakout", severity="high", floor_met=False),
        _alert(30, "open_interest_surge", severity="high", floor_met=False),
        _alert(60, "social_spike", severity="high", floor_met=True),
    )
    assert event["evidence"]["volume_floor_met"] is False
    assert notification_candidates([event], priority_symbols=["SOL"]) == []


@pytest.mark.parametrize("gone", ["families", "evidence"])
def test_an_event_marked_for_notifying_still_has_to_pass_the_gate(gone):
    event = _event(*TAPE_ONLY, _alert(120, "open_interest_surge", severity="high"))
    assert event["notify_eligible"] is True
    assert len(notification_candidates([event])) == 1
    assert notification_candidates([{**event, gone: None}]) == []


def test_the_points_and_the_stored_label_did_not_move():
    """Graded signals are grouped by that label, and it depends on the points."""
    event = _event(
        _alert(0, "breakout", severity="high"),
        _alert(30, "whale_move", severity="high"),
    )

    assert event["confidence_components"] == {
        "state": 66,
        "severity": 6,
        "independent_families": 4,
        "modifiers": 3,
        "persistence": 2,
    }
    assert event["confidence"] == 81
    assert event["the_read"]["label"] == "CONTINUATION FAVORED"


def test_people_read_priority_and_no_claim_of_confirmation():
    event = _event(*TAPE_ONLY)
    assert event["message"] == (
        "SOL Building -> Breakout -> Moonwalking, on heavy trading "
        f"(5 detections, priority {event['confidence']})"
    )


@pytest.mark.parametrize("state", ["Breakout", "Moonwalking"])
def test_the_strongest_read_keeps_its_stored_name_but_promises_nothing(state):
    read = derive_event_read(
        state=state,
        confidence=92,
        direction="up",
        families=["price", "flow"],
        modifiers=["Flow"],
        evidence={"pct_1m": 0.9},
    )

    # Graded signals are grouped by this name, so it must never change.
    assert read["label"] == "CONTINUATION FAVORED"
    assert read["tone"] == "neutral"
    assert read["condition"] is None
    assert read["summary"].endswith("Nothing yet shows it will keep going.")
    said = str(read["summary"]).lower()
    assert not any(word in said for word in ("agree", "confirm", "favor", "strong"))
    assert read["is_directional_advice"] is False
    assert "buy" not in str(read).lower()
    assert "sell" not in str(read).lower()
    assert read["history"]["status"] == "collecting"


def test_the_read_uses_explicit_invalidation_and_measured_history_when_supplied():
    read = derive_event_read(
        state="Moonwalking",
        confidence=92,
        direction="up",
        families=["price", "flow", "social"],
        modifiers=["Flow", "Social"],
        evidence={
            "invalidation_price": 0.081,
            "historical_result": {
                "sample_size": 83,
                "follow_through_rate": 0.64,
                # Readiness must be stated. Omitting it now means "learning",
                # so a rate can never be published by a payload that simply
                # forgot to say whether it had been measured.
                "measurement_status": "measured",
            },
        },
    )

    assert read["condition"] == "while price holds above $0.081"
    assert read["history"]["label"] == "64% of 83 comparable events followed through"


@pytest.mark.parametrize(
    "controls_active, label",
    [
        (False, "Success rate withheld — no matched control coins yet"),
        (True, "Track record still collecting — 12 of 100 market periods"),
        # Events stored before the field existed.
        (None, "Track record still collecting — 12 of 100 market periods"),
    ],
)
def test_the_read_promises_progress_only_while_controls_are_collected(
    controls_active, label
):
    history = {
        "measurement_status": "learning",
        "required_market_periods": 100,
        "market_periods": 12,
    }
    if controls_active is not None:
        history["matched_controls_active"] = controls_active
    read = derive_event_read(
        state="Breakout",
        confidence=84,
        direction="up",
        families=["price"],
        modifiers=[],
        evidence={"historical_result": history},
    )

    assert read["history"]["label"] == label
    assert read["history"]["status"] == "collecting"
    assert read["history"]["follow_through_rate"] is None


def test_the_read_surfaces_conflicting_evidence_instead_of_overstating_confidence():
    read = derive_event_read(
        state="Breakout",
        confidence=90,
        direction="up",
        families=["price", "flow"],
        modifiers=["Flow"],
        conflicting_directions=True,
    )

    assert read["label"] == "MIXED — NO CLEAR EDGE"
    assert read["tone"] == "neutral"


def test_the_read_keeps_near_flat_flow_direction_neutral():
    read = derive_event_read(
        state="Building",
        confidence=62,
        direction="down",
        families=["flow"],
        modifiers=["Flow"],
        evidence={"pct_3m": 0.0},
    )

    assert read["label"] == "QUIET FLOW BUILDING"
    assert "downside" not in read["summary"].lower()


def test_the_read_prefers_meaningful_current_price_move_over_stale_direction():
    read = derive_event_read(
        state="Reversal Risk",
        confidence=96,
        direction="up",
        families=["price", "flow", "structure"],
        modifiers=["Flow"],
        evidence={"pct_3m": -2.02},
    )

    assert read["label"] == "BREAKDOWN CONFIRMED"


def test_event_payload_contains_the_read():
    events = build_event_evolution(
        [
            _alert(0, "breakout", severity="high"),
            _alert(30, "whale_move", severity="high"),
        ],
        now_ms=NOW + 40_000,
    )

    assert events[0]["the_read"]["label"] == "CONTINUATION FAVORED"
    assert events[0]["the_read"]["history"]["status"] == "collecting"


def test_market_carried_context_prevents_overstated_continuation_read():
    event = build_event_evolution(
        [
            _alert(0, "breakout", severity="high"),
            _alert(30, "whale_move", severity="high"),
        ],
        now_ms=NOW + 40_000,
    )[0]

    enriched = enrich_event(
        event,
        context={
            "market_relation": "market_carried",
            "badges": [{"label": "MARKET CARRIED", "tone": "context"}],
        },
    )

    assert enriched["the_read"]["label"] == "MARKET-LED MOVE"
    assert enriched["context_badges"][0]["label"] == "MARKET CARRIED"


def test_spot_tape_can_supply_independent_confirmation():
    read = derive_event_read(
        state="Breakout",
        confidence=80,
        direction="up",
        families=["price"],
        modifiers=[],
        evidence={"pct_1m": 0.8},
        context={"spot_pressure": "buying"},
    )

    assert read["label"] == "CONTINUATION FAVORED"
    assert "Coinbase spot buying" in read["confirmations"]


def test_thin_liquidity_is_a_risk_note_not_a_new_directional_alert():
    read = derive_event_read(
        state="Building",
        confidence=55,
        direction="up",
        families=["flow"],
        modifiers=["Flow"],
        evidence={"pct_1m": 0.1},
        context={"liquidity": "thin"},
    )

    assert "Thin liquidity" in read["risk_note"]
