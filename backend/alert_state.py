"""Additive migration and position state for the owner brief."""

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS holding_defense_state (
    symbol TEXT PRIMARY KEY,
    peak REAL NOT NULL,
    stop REAL NOT NULL
){strict};
CREATE TABLE IF NOT EXISTS holding_level_state (
    symbol TEXT PRIMARY KEY,
    product_id TEXT NOT NULL,
    active_mode TEXT NOT NULL DEFAULT 'shadow',
    tracked_units REAL NOT NULL,
    entry_ref_price REAL NOT NULL,
    high_since_entry REAL NOT NULL,
    support_50h REAL NOT NULL,
    high_50h REAL NOT NULL,
    atr_14h REAL NOT NULL,
    v1_calc_stop REAL NOT NULL,
    v1_first_trim REAL,
    v2_ratchet_stop REAL NOT NULL,
    v2_breakout_trim REAL,
    v2_breakout_mode INTEGER NOT NULL DEFAULT 0,
    active_stop REAL NOT NULL,
    stop_limit REAL NOT NULL,
    active_first_trim REAL,
    support_zone_low REAL NOT NULL,
    support_zone_high REAL NOT NULL,
    wide_risk INTEGER NOT NULL DEFAULT 0,
    median_24h_hourly_vol REAL NOT NULL DEFAULT 0.0,
    last_closed_candle_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
){strict};
CREATE TABLE IF NOT EXISTS market_event_clusters (
    cluster_id TEXT PRIMARY KEY,
    stream_origin TEXT NOT NULL,
    category TEXT NOT NULL,
    headline TEXT NOT NULL,
    canonical_url_hash TEXT,
    simhash64 TEXT,
    verification_status TEXT NOT NULL,
    source_tier INTEGER NOT NULL,
    lineage_count INTEGER NOT NULL DEFAULT 1,
    is_rumor_capped INTEGER NOT NULL DEFAULT 0,
    source_urls_json TEXT NOT NULL DEFAULT '[]',
    importance_score REAL NOT NULL,
    urgency_tier TEXT NOT NULL,
    z_score REAL,
    unique_vetted_authors INTEGER,
    sentiment_polarity TEXT,
    affected_symbols_json TEXT NOT NULL DEFAULT '[]',
    macro_shock_until_ms INTEGER,
    first_seen_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
){strict};
CREATE TABLE IF NOT EXISTS unified_alerts (
    alert_id TEXT PRIMARY KEY,
    stream_type TEXT NOT NULL,
    is_shadow_only INTEGER NOT NULL DEFAULT 0,
    symbol TEXT,
    cluster_id TEXT REFERENCES market_event_clusters(cluster_id),
    event_type TEXT NOT NULL,
    position_tier TEXT,
    urgency TEXT NOT NULL,
    is_worse_reping INTEGER NOT NULL DEFAULT 0,
    severity_metric REAL NOT NULL DEFAULT 0.0,
    price_at_trigger REAL,
    stop_at_trigger REAL,
    pct_to_stop REAL,
    badge_tag TEXT,
    title_text TEXT NOT NULL,
    why_context TEXT,
    why_status TEXT NOT NULL DEFAULT 'NOT_NEEDED',
    source_urls_json TEXT NOT NULL DEFAULT '[]',
    suppressed_reason TEXT,
    bundled_into_alert_id TEXT REFERENCES unified_alerts(alert_id),
    telegram_chat_id TEXT,
    telegram_topic_id INTEGER,
    telegram_message_id INTEGER,
    created_at_ms INTEGER NOT NULL,
    sent_at_ms INTEGER,
    edited_at_ms INTEGER
){strict};
CREATE TABLE IF NOT EXISTS alert_cooldowns (
    scope_key TEXT, event_type TEXT,
    last_alert_id TEXT,
    last_fired_ms INTEGER,
    cooldown_until_ms INTEGER,
    baseline_severity REAL,
    baseline_price REAL,
    stop_limit_breached INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (scope_key, event_type)
){strict};
CREATE TABLE IF NOT EXISTS event_price_outcomes (
    alert_id TEXT, symbol TEXT,
    formula_tag TEXT NOT NULL,
    t0_ms INTEGER,
    p_t0 REAL,
    spread_bps_t0 REAL,
    p_1m REAL,
    p_5m REAL,
    p_15m REAL,
    p_60m REAL,
    PRIMARY KEY (alert_id, symbol)
){strict};
CREATE INDEX IF NOT EXISTS alert_time ON unified_alerts(created_at_ms);
CREATE INDEX IF NOT EXISTS outcome_time ON event_price_outcomes(t0_ms);
"""


def migrate(db):
    db.executescript(
        SCHEMA.format(
            strict=" STRICT" if sqlite3.sqlite_version_info >= (3, 37) else ""
        )
    )

    existing = {r[1] for r in db.execute("PRAGMA table_info(holding_level_state)")}
    for name, definition in {
        "stop_state": "TEXT NOT NULL DEFAULT 'ARMED' CHECK(stop_state IN ('ARMED','BREACHED'))",
        "breached_at_ms": "INTEGER",
        "breach_followup_sent": "INTEGER NOT NULL DEFAULT 0",
        "breach_price": "REAL",
        "rebased_at_ms": "INTEGER",
    }.items():
        if name not in existing:
            db.execute(
                f"ALTER TABLE holding_level_state ADD COLUMN {name} {definition}"
            )


def evaluate_position_state(
    holding, live_quote, saved_levels, settings, now_ms, context
):
    p = live_quote.get("price")
    age = now_ms - (live_quote.get("ts_ms") or 0)
    halted = live_quote.get("product_status") not in (None, "", "online")
    stale = not p or p <= 0 or age > 60000 or age < 0
    state = (
        "PAIR_HALTED"
        if halted
        else (
            "LIVE"
            if not stale
            # Nothing trades there, so no feed can bring it up to date.
            else "NO_MARKET" if holding.get("no_market") else "STALE_FEED"
        )
    )
    row = dict(
        holding, **saved_levels, feed_state=state, near_stop=False, near_trim=False
    )
    if stale:
        return row
    value = (
        holding["quantity"] * p
        if holding.get("quantity") is not None
        else holding.get("value_usd")
    )
    total = context.get("total_usd")
    share = (
        value * 100 / total if total and value is not None else holding.get("share_pct")
    )
    tier = "small"
    for name, usd, pct in settings["tiers"]:
        if (value or 0) >= usd or (share or 0) >= pct:
            tier = name
            break
    row.update(price=p, value_usd=value, share_pct=share, tier=tier)
    rule = settings["rules"].get(tier) or {}
    for side, key in (("stop", "stop_trigger"), ("trim", "first_trim")):
        level = row.get(key) if row.get("available") else None
        d = (level - p) * 100 / p if level else None
        row[side + "_distance_pct"] = d
        if d is not None and not halted:
            gap = -d if side == "stop" else d
            row["near_" + side] = (
                0
                < gap
                <= rule.get("near_" + side + "_pct", 0) * settings["sensitivity"]
            )
    import holding_proximity as proximity

    if settings.get("level_mode", proximity.mode()) == "state" and not halted:
        lines = proximity.lines(row, p, tier, settings["sensitivity"])
        raw = proximity.classify(p, lines) if lines else None
        row["proximity_lines"] = lines
        row["proximity_raw"] = raw
        row["near_stop"] = raw == "NEAR_STOP"
        row["near_trim"] = raw == "NEAR_TRIM"
    return row
