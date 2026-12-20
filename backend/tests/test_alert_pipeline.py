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
        self.store = b.HoldingsBriefStore(Path(folder.name)/"test.sqlite")
        self.e = dict(symbol="SOL", quantity=60, price=100, available=True, stop_trigger=96, first_trim=110)

    @patch.dict("os.environ", MW_WATCH_SENSITIVITY="2")
    def test_parity(self):
        self.assertIsNone(self.store.latest())
        for qty, tier, near in [(60,"large",True),(10,"medium",False),(1,"small",False)]:
            e = dict(self.e, quantity=qty)
            page = w.position(e,100,1,61,100000)
            self.assertEqual((page["tier"],page["near_stop"]), (tier,near))
            self.assertEqual(bool(w.evaluate([e],{"SOL":100},tape=w.PriceTape(),now=61,total_usd=100000)),near)
            self.assertEqual(w.position(e,100,1,62,None)["feed_state"],"STALE_FEED")
            e["product_status"]="offline"
            event, = w.evaluate([e],{"SOL":92},tape=w.PriceTape(),now=61)
            self.assertTrue(event["urgent"])
            self.assertEqual(event["kind"],"pair_halted")

    def test_drift(self):
        import holding_levels as levels
        from sell_side_intelligence import build_sell_plan
        with w.closing(self.store._connect()) as db, db:
            for p,a,expected in [(100,2,95),(95.2,2.5,90.2)]:
                plan = build_sell_plan(product_id="SOL-USD",current_price=p,levels=dict(support=97,atr=a,resistance=109))
                self.assertEqual(plan["stop"]["trigger_price"],expected)
                row = levels.advance(db,dict(self.e,stop_trigger=expected),p,(97,109,a,20,0),10)
                self.assertEqual(row["stop_trigger"],expected)
                self.assertEqual(row["v2_ratchet_stop"],95)
            with patch.dict("os.environ", SELL_LEVELS_MODE="v2"):
                self.assertEqual(levels.advance(db,row,94,(93,109,3,20,0),20)["stop_trigger"],95)
            event, = w.evaluate([self.e],{"SOL":94},tape=w.PriceTape(),now=1)
            levels.record(db,event,1,"SHADOW_OBSERVATION",True)
            levels.sample(db,{"SOL":92},61)
            self.assertEqual(tuple(db.execute("SELECT p_1m,p_5m FROM event_price_outcomes").fetchone()),(92,None))

    def test_seed(self):
        import holding_feed as f
        import json, io
        now=3600*60
        for seconds in (300,3600):
            bars = [[now-i*seconds,90,100,92,95,999 if i==0 else 5 if i<=12 else 1] for i in range(51)]
            with patch.object(f.urllib.request,"urlopen",return_value=io.BytesIO(json.dumps(bars).encode())):
                f.seed("TEST-USD",seconds,now)
        data,pair=f.history("TEST",now)
        self.assertEqual((data[2],data[3],pair),(10,3,(60,12)))
        self.assertEqual(len(f.buckets["TEST-USD"]),25)
        self.assertIsNone(f.history("TEST",now+600)[1])

    @patch.dict("os.environ", MW_TELEGRAM_BOT_TOKEN="123456:"+("A"*34), MW_TELEGRAM_CHAT_ID="99999",
                MARKET_ALERTS_MODE="active", NEYNAR_API_KEY="test")
    def test_context(self):
        import telegram_delivery as td
        import context_enrichment as c
        calls=[]
        def post(url,body):
            calls.append((url,body))
            return 200,dict(ok=True,result=dict(message_id=4))
        sender=td.TelegramSender(post)
        c.publish(self.store,sender,"SOCIAL_BURST","rumor",["SOL"],["https://example.org/post"],100,99,social=True)
        self.assertFalse(calls)
        self.assertEqual(c.recent(self.store)[0]["verification_status"],"UNVERIFIED")
        key=c.publish(self.store,sender,"MACRO","release",["SOL"],["https://example.org/a","https://example.net/b"],101,65,corroborated=True)
        event=dict(kind="sharp_drop",symbol="SOL",tier="large")
        self.assertEqual(c.bundle(self.store,sender,event,110),key)
        self.assertIsNone(c.bundle(self.store,sender,dict(event,kind="stop_hit"),110))
        self.assertIsNone(c.bundle(self.store,sender,event,191))
        with patch.object(c,"search",return_value=[]) as lookup, patch.object(c,"wire_coverage",return_value=True):
            c.enrich(self.store,sender,event,1100,key,"move",("99999",None,4))
            c.enrich(self.store,sender,event,1120,key,"move",("99999",None,4))
            self.assertEqual(lookup.call_count,1)
            self.assertTrue(calls[-1][0].endswith("editMessageText"))
            self.assertEqual(calls[-1][1]["message_id"],4)
            self.assertIn(c.EMPTY,calls[-1][1]["text"])

    def test_watch_end_to_end(self):
        from unittest.mock import Mock
        sender=Mock(spec=["configured","send_html"])
        sender.send_html.return_value=(True,"sent")
        watcher=w.HoldingsWatcher()
        self.store.record([dict(self.e,stop_limit=95.5)],[],now=1,meta={"portfolio_total_usd":50000})
        with patch.object(w.feed,"history",return_value=((97,110,2,20,0),(100,10))):
            for t,p in [(100,100),(111,94),(121,94)]:
                watcher.tick(store=self.store,sender=sender,prices={"SOL":p},prices_ts=t,now=t)
        with w.closing(self.store._connect()) as db:
            rows=db.execute("SELECT formula_tag, event_type FROM unified_alerts JOIN event_price_outcomes USING(alert_id)").fetchall()
            pairs=[tuple(r) for r in rows]
            self.assertIn(("v1","STOP_HIT"),pairs)
            self.assertIn(("v2_shadow","STOP_HIT"),pairs)
            self.assertEqual(pairs.count(("v1","STOP_HIT")),1)
            self.assertEqual(sender.send_html.call_count,len([r for r in pairs if r[0]=="v1"]))

    def test_no_keys(self):
        import context_enrichment as c
        with patch.dict("os.environ",{},clear=True), patch.object(c,"search") as lookup:
            c.enrich(self.store,None,dict(symbol="SOL"),100,"id","text",("1",None,1))
            lookup.assert_not_called()

    def test_reset_and_breakout(self):
        import holding_levels as levels
        data=(90,110,2,1,0)
        with w.closing(self.store._connect()) as db, db:
            initial=levels.advance(db,self.e,112,data,1)
            self.assertEqual(initial["v2_breakout_trim"],115)
            self.assertEqual(levels.advance(db,self.e,116,data,2)["v2_breakout_trim"],115)
            self.assertEqual(levels.advance(db,self.e,94,data,3)["v2_ratchet_stop"],112)
            self.assertEqual(levels.advance(db,dict(self.e,quantity=75),94,data,4)["v2_ratchet_stop"],89)
        self.assertEqual(levels.reset_floor(self.store,"SOL"),1)

    def test_halt_without_price(self):
        from unittest.mock import Mock
        sender=Mock(spec=["configured","send_html"])
        sender.send_html.return_value=(True,"sent")
        event,=w.evaluate([dict(self.e,product_status="offline")],{},tape=w.PriceTape(),now=10)
        w.deliver([event],sender=sender,store=self.store,now=10)
        self.assertIn("Trading unavailable",sender.send_html.call_args.args[0])
