"""Owner-only evidence log. Unverified claims never enter Telegram."""

import hashlib
import statistics
import html
import json
import os
import time
import uuid
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

import holding_limits as limits

background = ThreadPoolExecutor(max_workers=3)
gate = threading.Lock()
EMPTY = "No matching wire, .gov, or vetted social catalyst found in last 15m"


def links(urls):
    return list(
        dict.fromkeys(
            u
            for u in urls
            if isinstance(u, str)
            and u.startswith("https://")
            and urlsplit(u).hostname
            and not urlsplit(u).username
        )
    )[:5]


def _cap_since(since_ts):
    from holdings_brief import cap_since

    return cap_since(since_ts)


def external_urgent(store, now):
    with closing(store._connect()) as db:
        return db.execute(
            """SELECT count(*) FROM unified_alerts WHERE stream_type!='HOLDING'
            AND urgency='URGENT' AND sent_at_ms>?""",
            (int(_cap_since(now - 3600) * 1000),),
        ).fetchone()[0]


def publish(
    store,
    sender,
    category,
    title,
    symbols,
    urls,
    now,
    score=30,
    verified=False,
    social=False,
    corroborated=False,
    z=None,
    authors=None,
    badge=None,
):
    urls = links(urls)
    if not urls:
        return
    status = (
        "VERIFIED"
        if verified
        else "CORROBORATED" if corroborated and len(urls) > 1 else "UNVERIFIED"
    )
    rumor = status == "UNVERIFIED"
    if rumor:
        score = min(score, 39)
    origin = "SOCIAL" if social else "EXOGENOUS"
    rank = (
        "CRITICAL"
        if score >= 80
        else "HIGH" if score >= 60 else "MEDIUM" if score >= 40 else "DROP"
    )
    key = hashlib.sha256((category + urls[0]).encode()).hexdigest()
    t = int(now * 1000)
    shadow = (
        os.getenv("SOCIAL_ALERTS_MODE" if social else "MARKET_ALERTS_MODE", "shadow")
        != "active"
    )
    reason = (
        "RUMOR_FIREWALL"
        if rumor
        else "SHADOW_OBSERVATION" if shadow else "LOG_ONLY" if score < 60 else None
    )
    text = html.escape(title[:300]) + "\n" + "\n".join(html.escape(u) for u in urls[:2])
    with gate, closing(store._connect()) as db, db:
        if db.execute(
            "SELECT 1 FROM market_event_clusters WHERE cluster_id=?", (key,)
        ).fetchone():
            return
        if not reason:
            count = db.execute(
                "SELECT count(*) FROM unified_alerts WHERE sent_at_ms>? AND "
                + (
                    "urgency='URGENT'"
                    if score >= 80
                    else "stream_type!='HOLDING' AND urgency='MINOR'"
                ),
                (
                    int(
                        _cap_since((t - (3600000 if score >= 80 else 86400000)) / 1000)
                        * 1000
                    ),
                ),
            ).fetchone()[0]
            if count >= (12 if score >= 80 else 8):
                reason = "HOURLY_URGENT_CAP" if score >= 80 else "DAILY_CAP"
            elif (
                not sender.configured()
                or not sender.dispatch(text, "STOPS" if score >= 80 else "MACRO")[0]
            ):
                reason = "UNDELIVERED"
        chat, topic, mid = (sender.local.receipt if not reason else None) or (
            None,
            None,
            None,
        )
        db.execute(
            """INSERT INTO market_event_clusters
            (cluster_id,stream_origin,category,headline,verification_status,source_tier,lineage_count,
            is_rumor_capped,source_urls_json,importance_score,urgency_tier,affected_symbols_json,
            macro_shock_until_ms,first_seen_ms,updated_at_ms,z_score,unique_vetted_authors)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                key,
                origin,
                category,
                title[:300],
                status,
                4 if rumor else 1,
                2 if status == "CORROBORATED" else 1,
                int(rumor),
                json.dumps(urls),
                score,
                rank,
                json.dumps(symbols),
                t + 900000 if not social and score >= 60 else None,
                t,
                t,
                z,
                authors,
            ),
        )
        db.execute(
            """INSERT INTO unified_alerts
            (alert_id,stream_type,cluster_id,event_type,urgency,is_shadow_only,title_text,source_urls_json,
            suppressed_reason,created_at_ms,sent_at_ms,telegram_chat_id,telegram_topic_id,telegram_message_id,badge_tag)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                key,
                origin,
                key,
                category,
                "LOG_ONLY" if reason else "URGENT" if score >= 80 else "MINOR",
                int(shadow),
                title[:300],
                json.dumps(urls),
                reason,
                t,
                None if reason else t,
                chat,
                topic,
                mid,
                badge,
            ),
        )
        import holding_feed

        with holding_feed.lock:
            for s in symbols:
                p, stamp = holding_feed.quotes.get(s + "-USD", (None, 0))
                if p and now - stamp <= 60:
                    db.execute(
                        "INSERT INTO event_price_outcomes(alert_id,symbol,formula_tag,t0_ms,p_t0) VALUES(?,?,?,?,?)",
                        (key, s, "social" if social else "exo", t, p),
                    )
    return key


def bundle(store, sender, event, now):
    if event["kind"] not in ("sharp_drop", "sharp_rise", "volume_spike"):
        return
    if limits.always_sent(event):  # an edit shows nothing new on the phone
        return
    with closing(store._connect()) as db:
        for row in db.execute(
            """SELECT a.*, c.affected_symbols_json FROM unified_alerts a
            JOIN market_event_clusters c USING(cluster_id) WHERE c.macro_shock_until_ms>?
            AND a.sent_at_ms IS NOT NULL AND a.telegram_message_id IS NOT NULL
            ORDER BY a.created_at_ms DESC""",
            (int(now * 1000) + 810000,),
        ):
            if event["symbol"] not in json.loads(row["affected_symbols_json"]):
                continue
            items = [
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT title_text FROM unified_alerts WHERE bundled_into_alert_id=? LIMIT 15",
                    (row["alert_id"],),
                )
            ]
            items.append(event["symbol"] + " " + event["kind"])
            body = (
                row["title_text"]
                + "\n"
                + "\n".join(json.loads(row["source_urls_json"])[:2])
                + "\nImpact: "
                + ", ".join(dict.fromkeys(items))
            )
            receipt = (
                row["telegram_chat_id"],
                row["telegram_topic_id"],
                row["telegram_message_id"],
            )
            if sender.dispatch(html.escape(body), "MACRO", receipt)[0]:
                return row["alert_id"]


def search(symbol, now):
    query = urlencode(
        dict(q="$" + symbol, mode="literal", sort_type="desc_chron", limit=25)
    )
    request = Request(
        "https://api.neynar.com/v2/farcaster/cast/search/?" + query,
        headers={"x-api-key": os.environ["NEYNAR_API_KEY"]},
    )
    with urlopen(request, timeout=2.5) as response:
        casts = json.load(response)["result"]["casts"]
    return [
        (
            c["text"],
            "https://warpcast.com/" + c["author"]["username"] + "/" + c["hash"][:10],
            str(c["author"]["fid"]),
        )
        for c in casts
        if 0
        <= now
        - datetime.fromisoformat(c["timestamp"].replace("Z", "+00:00")).timestamp()
        <= 900
    ]


def wire_coverage():
    # An empty social search cannot establish the absence of a wire or regulatory story.
    import market_sources

    return market_sources.covered(time.time())


def observe(store, sender, symbol, authors, event, now):
    """Use only measured lookup windows. Never count a missing sample as zero."""
    hour = int(now // 3600)
    with closing(store._connect()) as db, db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS social_samples (
            symbol TEXT, hour INTEGER, authors INTEGER, PRIMARY KEY(symbol,hour))"""
        )
        history = [
            r[0]
            for r in db.execute(
                """SELECT authors FROM social_samples WHERE
            symbol=? AND hour>=? AND hour<? AND hour%24=?""",
                (symbol, hour - 672, hour, hour % 24),
            )
        ]
        db.execute(
            "INSERT OR IGNORE INTO social_samples VALUES(?,?,?)",
            (symbol, hour, len(authors)),
        )
        if len(history) < 28 or len(authors) < 5:
            return
        z = (len(authors) - statistics.mean(history)) / max(
            1, statistics.stdev(history)
        )
        badge = None
        if (
            z >= 4.5
            and event.get("trim_dist") is not None
            and 0 <= event["trim_dist"] <= 1
        ):
            badge = "CROWD_BLOWOFF_RISK"
        elif (
            z >= 3.5
            and event.get("move_15m") is not None
            and abs(event["move_15m"]) < 1.5
        ):
            badge = "MOMENTUM_RADAR"
    if badge:
        publish(
            store,
            sender,
            "SOCIAL_BURST",
            symbol + " " + badge,
            [symbol],
            list(authors.values()),
            now,
            60,
            social=True,
            corroborated=True,
            z=z,
            authors=len(authors),
            badge=badge,
        )


def enrich(store, sender, event, now, key, text, receipt):
    s = event["symbol"]
    if (
        not receipt
        or not os.getenv("NEYNAR_API_KEY")
        or event["tier"] == "small"
        or event["kind"] not in ("sharp_drop", "sharp_rise", "volume_spike", "stop_hit")
    ):
        return
    import holding_alert_context

    # An edit without the keyboard would remove the Open/Snooze buttons.
    markup = holding_alert_context.buttons(event)
    with closing(store._connect()) as db, db:
        eligible = db.execute(
            """SELECT affected_symbols_json,headline,source_urls_json
            FROM market_event_clusters WHERE stream_origin='EXOGENOUS'
            AND verification_status!='UNVERIFIED' AND first_seen_ms>=? ORDER BY first_seen_ms DESC""",
            (int((now - 900) * 1000),),
        )
        for row in eligible:
            if s in json.loads(row[0]):
                why = "Related report: " + row[1] + " " + json.loads(row[2])[0]
                if sender.dispatch(
                    text + "\nWhy: " + html.escape(why), "", receipt, markup
                )[0]:
                    db.execute(
                        """UPDATE unified_alerts SET why_context=?,why_status='ENRICHED',
                        source_urls_json=?,edited_at_ms=? WHERE alert_id=?""",
                        (why, row[2], int(time.time() * 1000), key),
                    )
                return
        if not db.execute(
            """INSERT INTO alert_cooldowns(scope_key,event_type,cooldown_until_ms)
            VALUES(?,'lookup',?) ON CONFLICT(scope_key,event_type) DO UPDATE SET
            cooldown_until_ms=excluded.cooldown_until_ms WHERE cooldown_until_ms<=?""",
            (s, int((now + 900) * 1000), int(now * 1000)),
        ).rowcount:
            return
    try:
        results = search(s, now)
    except Exception:
        return
    if not results:
        observe(store, sender, s, {}, event, now)
    if results:
        vetted = set(os.getenv("NEYNAR_VETTED_FIDS", "").split(","))
        authors = {fid: url for _, url, fid in results if fid in vetted}
        for title, url, _ in results:
            publish(store, sender, "SOCIAL_BURST", title, [s], [url], now, social=True)
        observe(store, sender, s, authors, event, now)
        return
    if not wire_coverage():
        return
    if sender.dispatch(text + "\nWhy: " + EMPTY, "", receipt, markup)[0]:
        with closing(store._connect()) as db, db:
            db.execute(
                "UPDATE unified_alerts SET why_context=?,why_status='NO_CATALYST',edited_at_ms=? WHERE alert_id=?",
                (EMPTY, int(time.time() * 1000), key),
            )


def recent(store):
    with closing(store._connect()) as db:
        return [
            dict(r, urls=json.loads(r["source_urls_json"]))
            for r in db.execute(
                """
            SELECT a.alert_id,a.title_text,a.suppressed_reason,a.source_urls_json,a.why_context,
            a.created_at_ms,c.verification_status,o.formula_tag,o.p_t0,o.p_1m,o.p_5m,o.p_15m,o.p_60m,o.symbol
            FROM unified_alerts a LEFT JOIN market_event_clusters c USING(cluster_id)
            LEFT JOIN event_price_outcomes o USING(alert_id) ORDER BY a.created_at_ms DESC LIMIT 40"""
            )
        ]
