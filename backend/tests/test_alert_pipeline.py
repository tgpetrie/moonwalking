import unittest
import tempfile
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import holdings_watch as w
import holdings_brief as b
from unittest.mock import patch


class Pipeline(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = b.HoldingsBriefStore(Path(folder.name) / "test.sqlite")
        self.e = dict(
            symbol="SOL",
            quantity=60,
            price=100,
            available=True,
            stop_trigger=96,
            first_trim=110,
        )

    @patch.dict(
        "os.environ", MW_WATCH_SENSITIVITY="2", MW_WATCH_PROXIMITY_MODE="legacy"
    )
    def test_parity(self):
        self.assertIsNone(self.store.latest())
        for qty, tier, near in [
            (60, "large", True),
            (10, "medium", False),
            (1, "small", False),
        ]:
            e = dict(self.e, quantity=qty)
            page = w.position(e, 100, 1, 61, 100000)
            self.assertEqual((page["tier"], page["near_stop"]), (tier, near))
            self.assertEqual(
                bool(
                    w.evaluate(
                        [e], {"SOL": 100}, tape=w.PriceTape(), now=61, total_usd=100000
                    )
                ),
                near,
            )
            self.assertEqual(
                w.position(e, 100, 1, 62, None)["feed_state"], "STALE_FEED"
            )
            e["product_status"] = "offline"
            (event,) = w.evaluate([e], {"SOL": 92}, tape=w.PriceTape(), now=61)
            self.assertTrue(event["urgent"])
            self.assertEqual(event["kind"], "pair_halted")

    def test_drift(self):
        import holding_levels as levels
        from sell_side_intelligence import build_sell_plan

        with w.closing(self.store._connect()) as db, db:
            for p, a, expected in [(100, 2, 95), (95.2, 2.5, 90.2)]:
                plan = build_sell_plan(
                    product_id="SOL-USD",
                    current_price=p,
                    levels=dict(support=97, atr=a, resistance=109),
                )
                self.assertEqual(plan["stop"]["trigger_price"], expected)
                row = levels.advance(
                    db, dict(self.e, stop_trigger=expected), p, (97, 109, a, 20, 0), 10
                )
                self.assertEqual(row["stop_trigger"], expected)
                self.assertEqual(row["v2_ratchet_stop"], 95)
            with patch.dict("os.environ", SELL_LEVELS_MODE="v2"):
                self.assertEqual(
                    levels.advance(db, row, 94, (93, 109, 3, 20, 0), 20)[
                        "stop_trigger"
                    ],
                    95,
                )
            (event,) = w.evaluate(
                [self.e], {"SOL": 94}, tape=w.PriceTape(), now=1, level_mode="legacy"
            )
            levels.record(db, event, 1, "SHADOW_OBSERVATION", True)
            levels.sample(db, {"SOL": 92}, 61)
            self.assertEqual(
                tuple(
                    db.execute("SELECT p_1m,p_5m FROM event_price_outcomes").fetchone()
                ),
                (92, None),
            )

    def test_seed(self):
        import holding_feed as f
        import json, io

        now = 3600 * 60
        for seconds in (300, 3600):
            bars = [
                [
                    now - i * seconds,
                    90,
                    100,
                    92,
                    95,
                    999 if i == 0 else 5 if i <= 12 else 1,
                ]
                for i in range(51)
            ]
            with patch.object(
                f.urllib.request,
                "urlopen",
                return_value=io.BytesIO(json.dumps(bars).encode()),
            ):
                f.seed("TEST-USD", seconds, now)
        data, pair = f.history("TEST", now)
        self.assertEqual((data[2], data[3], pair), (10, 3, (60, 12)))
        self.assertEqual(len(f.buckets["TEST-USD"]), 37)
        self.assertIsNone(f.history("TEST", now + 600)[1])

    @patch.dict(
        "os.environ",
        MW_TELEGRAM_BOT_TOKEN="123456:" + ("A" * 34),
        MW_TELEGRAM_CHAT_ID="99999",
        MARKET_ALERTS_MODE="active",
        NEYNAR_API_KEY="test",  # pragma: allowlist secret
    )
    def test_context(self):
        import telegram_delivery as td
        import context_enrichment as c

        calls = []

        def post(url, body):
            calls.append((url, body))
            return 200, dict(ok=True, result=dict(message_id=4))

        sender = td.TelegramSender(post)
        c.publish(
            self.store,
            sender,
            "SOCIAL_BURST",
            "rumor",
            ["SOL"],
            ["https://example.org/post"],
            100,
            99,
            social=True,
        )
        self.assertFalse(calls)
        self.assertEqual(c.recent(self.store)[0]["verification_status"], "UNVERIFIED")
        key = c.publish(
            self.store,
            sender,
            "MACRO",
            "release",
            ["SOL"],
            ["https://example.org/a", "https://example.net/b"],
            101,
            65,
            corroborated=True,
        )
        event = dict(kind="sharp_drop", symbol="SOL", tier="medium")
        self.assertEqual(c.bundle(self.store, sender, event, 110), key)
        # A large holding's sharp drop is never tucked into an older message.
        event["tier"] = "large"
        self.assertIsNone(c.bundle(self.store, sender, event, 110))
        self.assertIsNone(
            c.bundle(self.store, sender, dict(event, kind="stop_hit"), 110)
        )
        self.assertIsNone(c.bundle(self.store, sender, event, 191))
        with patch.object(c, "search", return_value=[]) as lookup, patch.object(
            c, "wire_coverage", return_value=True
        ):
            c.enrich(self.store, sender, event, 1100, key, "move", ("99999", None, 4))
            c.enrich(self.store, sender, event, 1120, key, "move", ("99999", None, 4))
            self.assertEqual(lookup.call_count, 1)
            self.assertTrue(calls[-1][0].endswith("editMessageText"))
            self.assertEqual(calls[-1][1]["message_id"], 4)
            self.assertIn(c.EMPTY, calls[-1][1]["text"])

    def test_watch_end_to_end(self):
        from unittest.mock import Mock

        sender = Mock(spec=["configured", "send_html"])
        sender.send_html.return_value = (True, "sent")
        watcher = w.HoldingsWatcher()
        self.store.record(
            [dict(self.e, stop_limit=95.5)],
            [],
            now=1,
            meta={"portfolio_total_usd": 50000},
        )
        with patch.object(
            w.feed, "history", return_value=((97, 110, 2, 20, 0), (100, 10))
        ):
            for t, p in [(100, 100), (111, 94), (121, 94)]:
                watcher.tick(
                    store=self.store,
                    sender=sender,
                    prices={"SOL": p},
                    prices_ts=t,
                    now=t,
                )
        with w.closing(self.store._connect()) as db:
            rows = db.execute(
                "SELECT formula_tag, event_type FROM unified_alerts JOIN event_price_outcomes USING(alert_id)"
            ).fetchall()
            pairs = [tuple(r) for r in rows]
            self.assertIn(("v1", "STOP_HIT"), pairs)
            self.assertIn(("v2_shadow", "STOP_HIT"), pairs)
            self.assertEqual(pairs.count(("v1", "STOP_HIT")), 1)
            self.assertEqual(
                sender.send_html.call_count, len([r for r in pairs if r[0] == "v1"])
            )

    def test_no_keys(self):
        import context_enrichment as c

        with patch.dict("os.environ", {}, clear=True), patch.object(
            c, "search"
        ) as lookup:
            c.enrich(
                self.store, None, dict(symbol="SOL"), 100, "id", "text", ("1", None, 1)
            )
            lookup.assert_not_called()

    def test_reset_and_breakout(self):
        import holding_levels as levels

        data = (90, 110, 2, 1, 0)
        with w.closing(self.store._connect()) as db, db:
            initial = levels.advance(db, self.e, 112, data, 1)
            self.assertEqual(initial["v2_breakout_trim"], 115)
            self.assertEqual(
                levels.advance(db, self.e, 116, data, 2)["v2_breakout_trim"], 115
            )
            self.assertEqual(
                levels.advance(db, self.e, 94, data, 3)["v2_ratchet_stop"], 112
            )
            self.assertEqual(
                levels.advance(db, dict(self.e, quantity=75), 94, data, 4)[
                    "v2_ratchet_stop"
                ],
                89,
            )
        self.assertEqual(levels.reset_floor(self.store, "SOL"), 1)

    def test_halt_without_price(self):
        from unittest.mock import Mock

        sender = Mock(spec=["configured", "send_html"])
        sender.send_html.return_value = (True, "sent")
        (event,) = w.evaluate(
            [dict(self.e, product_status="offline")], {}, tape=w.PriceTape(), now=10
        )
        w.deliver([event], sender=sender, store=self.store, now=10)
        self.assertIn("Trading unavailable", sender.send_html.call_args.args[0])

    def watch_fixture(self):
        from unittest.mock import Mock

        self.store.record([self.e], [], now=1, meta={"portfolio_total_usd": 50000})
        sender = Mock(spec=["configured", "send_html"])
        sender.send_html.return_value = (True, "sent")
        watcher = w.HoldingsWatcher()

        def tick(now, price=94, ratio=1):
            return watcher.tick(
                store=self.store,
                sender=sender,
                prices={"SOL": price},
                prices_ts=now,
                now=now,
                volume_ratios={"SOL": ratio},
            )

        return sender, tick

    def test_locked_after_send(self):
        import sqlite3

        sender, tick = self.watch_fixture()
        with patch.object(
            self.store,
            "record_alert",
            side_effect=sqlite3.OperationalError("database is locked"),
        ):
            for t in (100, 108, 116):
                tick(t)
            self.assertEqual(sender.send_html.call_count, 1)
            self.assertTrue(self.store.pending_alerts)
            with patch.object(w, "max_urgent_per_hour", return_value=1):
                self.assertTrue(w.at_cap(self.store, True, 116))
        tick(124)
        self.assertFalse(self.store.pending_alerts)
        self.assertEqual(self.store.alerts_sent_since(0, urgent=True), 1)
        self.assertEqual(sender.send_html.call_count, 1)

    def test_bad_shadow_and_context(self):
        sender, tick = self.watch_fixture()
        with patch.object(w.levels, "compare", side_effect=RuntimeError), patch.object(
            w.context, "bundle", side_effect=RuntimeError
        ), patch.object(w.context, "external_urgent", side_effect=RuntimeError):
            self.assertEqual(tick(100)["recorded"][0]["kind"], "stop_hit")
            sender.send_html.assert_called_once()

    def test_volume_isolation(self):
        sender, tick = self.watch_fixture()
        with patch.object(
            w.feed, "history", return_value=((97, 110, 2, 5, 0), (100, 10))
        ):
            with patch.dict(
                "os.environ", SELL_LEVELS_MODE="shadow", VOLUME_FEED_MODE="v1"
            ):
                tick(100, 100)
            with patch.dict("os.environ", SELL_LEVELS_MODE="v1", VOLUME_FEED_MODE="v1"):
                tick(108, 100)
            sender.send_html.assert_not_called()
            with w.closing(self.store._connect()) as db:
                self.assertEqual(
                    db.execute(
                        "SELECT COUNT(*) FROM unified_alerts WHERE is_shadow_only AND event_type='VOLUME_SPIKE'"
                    ).fetchone()[0],
                    1,
                )
            with patch.dict("os.environ", VOLUME_FEED_MODE="v2"):
                tick(116, 100)
            sender.send_html.assert_called_once()

    def test_sparse_seed_headers(self):
        import io, json

        now = 300 * 100
        bars = [
            [now - i * 300 + 1, 1, 1, 1, 1, 2 if i <= 12 else 1]
            for i in range(1, 37)
            if i not in (3, 5, 6, 19)
        ]
        with patch.object(
            w.feed.urllib.request,
            "urlopen",
            return_value=io.BytesIO(json.dumps(bars).encode()),
        ) as call:
            w.feed.seed("GAP-USD", 300, now)
        headers = dict(call.call_args.args[0].header_items())
        self.assertEqual(headers["User-agent"], "Moonwalking-BHABIT/2.0")
        self.assertEqual(headers["Accept"], "application/json")
        self.assertEqual(w.feed.history("GAP", now)[1], (18, 11))
        self.assertIsNone(w.feed.history("GAP", now + 300)[1])

    def test_status_deltas(self):
        with patch.dict(w.feed.statuses, {}, clear=True), patch.object(
            w.feed, "heartbeat", 0
        ):
            w.feed.receive(
                {"events": [{"products": [{"id": "SOL-USD", "status": "offline"}]}]},
                100,
            )
            w.feed.receive({"channel": "heartbeats", "events": [{}]}, 300)
            entries, _ = w.feed.merge([self.e], {"SOL": 100}, 300, 300)
            self.assertEqual(entries[0]["product_status"], "offline")

    @patch.dict("os.environ", SELL_LEVELS_MODE="v2")
    def test_episode(self):
        sender, tick = self.watch_fixture()

        def bars(s, t):
            return (
                97 if t < 10 else 92,
                110,
                2,
                20,
                (t // 3600 - 1) * 3600000,
                (94, 94),
            ), None

        with patch.object(w.feed, "history", side_effect=bars):
            for t, p in [
                (1, 100),
                (10, 95.20),
                (20, 94.80),
                (1900, 94.80),
                (3700, 94.80),
            ]:
                tick(t, p)
            row = w.levels.rows(self.store, [self.e])[0]
            self.assertEqual((row["stop_state"], row["stop_trigger"]), ("BREACHED", 95))
            self.assertEqual(
                sum(a["kind"] == "stop_hit" for a in self.store.recent_alerts(20)), 1
            )
            tick(7205, 94.8)
            row = w.levels.rows(self.store, [self.e])[0]
            self.assertEqual((row["stop_state"], row["stop_trigger"]), ("ARMED", 90))
            self.assertEqual(row["rebased_at_ms"], 7205000)

    @patch.dict("os.environ", SELL_LEVELS_MODE="shadow")
    def test_shadow_followup_and_reclaim(self):
        sender, tick = self.watch_fixture()
        with patch.object(w.feed, "history", return_value=((97, 110, 2, 20, 0), None)):
            for t, p in enumerate([100, 94.95, 94.6, 93, 92, 95.4, 95.5, 94.95], 1):
                tick(t, p)
        with w.closing(self.store._connect()) as db:
            times = [
                r[0]
                for r in db.execute(
                    "SELECT created_at_ms FROM unified_alerts WHERE is_shadow_only=1 AND event_type='STOP_HIT' ORDER BY created_at_ms"
                )
            ]
            self.assertEqual(times, [2000, 3000, 8000])

    def test_depeg(self):
        import market_sources as m

        tracker = {}
        with patch.dict(m.feed.quotes), patch.dict(
            "os.environ", MARKET_ALERTS_MODE="shadow"
        ):
            for now in range(1800000000, 1800000061, 10):
                m.feed.quotes["USDC-USD"] = (0.99, now)
                m.depeg(
                    self.store,
                    None,
                    [dict(symbol="USDC/USD", bid=0.99, ask=0.991)],
                    tracker,
                    now,
                )
        with w.closing(self.store._connect()) as db:
            self.assertEqual(
                tuple(
                    db.execute(
                        "SELECT first_seen_ms,importance_score FROM market_event_clusters"
                    ).fetchone()
                ),
                (1800000060000, 85),
            )

    @patch.dict(
        "os.environ",
        MW_TELEGRAM_BOT_TOKEN="123456:" + ("A" * 34),
        MW_TELEGRAM_CHAT_ID="-100991234",
        TELEGRAM_TOPIC_STOPS_ID="1",
    )
    def test_topic_and_retry(self):
        import telegram_delivery as td
        from unittest.mock import Mock

        post = Mock(
            side_effect=[
                (200, {"ok": True}),
                (400, {"description": "Bad Request: message thread not found"}),
                (200, {"ok": True}),
                (400, {"description": "Bad Request: message is not modified"}),
                (429, {"parameters": {"retry_after": 50}}),
            ]
        )
        sender = td.TelegramSender(post)
        with patch.object(td.time, "sleep") as sleep, patch.object(
            td.threading, "Timer"
        ) as timer, patch.dict(td._backoff), patch.dict(td._next):
            self.assertTrue(sender.dispatch("a", "STOPS")[0])
            with patch.dict("os.environ", TELEGRAM_TOPIC_STOPS_ID="5"):
                self.assertTrue(sender.dispatch("b", "STOPS")[0])
            self.assertTrue(sender.dispatch("c", "", ("-100991234", None, 3))[0])
            self.assertEqual(sender.dispatch("d", "STOPS"), (True, "queued"))
            self.assertEqual(
                [c.args[1].get("message_thread_id") for c in post.call_args_list],
                [None, 5, None, None, None],
            )
            self.assertGreater(timer.call_args.args[0], 45)
            self.assertTrue(all(c.args[0] <= 1 for c in sleep.call_args_list))

    def test_shadow_retention(self):
        sender, tick = self.watch_fixture()
        old = 15 * 86400
        (event,) = w.evaluate(
            [self.e], {"SOL": 94}, tape=w.PriceTape(), now=10, level_mode="legacy"
        )
        with w.closing(self.store._connect()) as db, db:
            removed = w.levels.record(db, event, 10, "SHADOW_OBSERVATION", True)
            kept = w.levels.record(db, event, 10)
            recent = w.levels.record(db, event, old, "SHADOW_OBSERVATION", True)
        tick(old + 10, 100)
        with w.closing(self.store._connect()) as db:
            for table in ("unified_alerts", "event_price_outcomes"):
                ids = {r[0] for r in db.execute(f"SELECT alert_id FROM {table}")}
                self.assertNotIn(removed, ids)
                self.assertTrue({kept, recent} <= ids)

    def test_warning_counter(self):
        with patch.dict(w.feed.failures, clear=True), patch.dict(
            w.feed.last_warning, clear=True
        ), patch.object(w.feed.logging, "warning") as log:
            for _ in range(3):
                w.feed.warn("backfill", OSError())
            log.assert_called_once()
            self.assertEqual(w.feed.health()["backfill"], 3)
