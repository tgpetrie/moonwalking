import json
import sys
from email.utils import formatdate
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import news_watch as nw

NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for name in (
        "MW_NEWS_SENSITIVITY",
        "MW_NEWS_MAX_PER_DAY",
        "MW_NEWS_MAX_URGENT_PER_HOUR",
        "MW_NEWS_MAX_BUZZ_PER_DAY",
        "MW_NEWS_CATEGORY_COOLDOWN_SECONDS",
        "MW_NEWS_QUIET_HOURS",
        "MW_NEWS_MAX_AGE_SECONDS",
        "MW_NEWS_EXTRA_TOPICS",
    ):
        monkeypatch.delenv(name, raising=False)


def rss(items):
    body = "".join(
        f"<item><title>{title}</title><link>https://example.com/{abs(hash(title))}</link>"
        f"<pubDate>{formatdate(ts)}</pubDate></item>"
        for i, (title, ts) in enumerate(items)
    )
    return f'\ufeff<?xml version="1.0"?><rss><channel>{body}</channel></rss>'.encode(
        "utf-8"
    )


class FakeNet:
    def __init__(self):
        self.pages = {}

    def set(self, source, items):
        url = source.url if source.kind == "rss" else f"https://t.me/s/{source.url}"
        self.pages[url] = (200, rss(items))

    def set_json(self, url, payload):
        self.pages[url] = (200, json.dumps(payload).encode())

    def __call__(self, url):
        return self.pages.get(url, (404, b""))


class FakeSender:
    def __init__(self):
        self.sent = []

    def configured(self):
        return True

    def send_html(self, text):
        self.sent.append(text)
        return True, "sent"


FED = nw.Source(
    "fed", "Federal Reserve", "rss", "https://fed.test/feed", 1.5, 60, authority="fed"
)
CNBC = nw.Source("cnbc", "CNBC", "rss", "https://cnbc.test/feed", 1.0, 60)
BBC = nw.Source("bbc_world", "BBC World", "rss", "https://bbc.test/feed", 1.0, 60)
CRYPTO = nw.Source(
    "cointelegraph", "CoinTelegraph", "rss", "https://ct.test/feed", 0.85, 60
)


def make(tmp_path, sources=(FED, CNBC, BBC, CRYPTO)):
    net = FakeNet()
    watcher = nw.NewsWatcher(http_get=net, sources=sources)
    store = nw.NewsAlertStore(tmp_path / "news.sqlite")
    return net, watcher, store, FakeSender()


def prime(net, watcher, store, sender, now=NOW):
    for source in watcher.sources:
        net.pages.setdefault(
            source.url if source.kind == "rss" else f"https://t.me/s/{source.url}",
            (200, rss([("Old quiet headline about gardening", now - 600)])),
        )
    return watcher.tick(store=store, sender=sender, now=now)


def test_classifier_sorts_the_headlines_people_care_about():
    assert (
        nw.classify("Federal Reserve cuts interest rates by 50 basis points")[
            "category"
        ]
        == "fed"
    )
    assert nw.classify("Trump imposes 60% tariffs on China")["category"] == "policy"
    assert (
        nw.classify("Russia invades Moldova, NATO weighs Article 5")["category"]
        == "war"
    )
    assert nw.classify("SEC approves spot Solana ETF")["category"] == "crypto_policy"
    assert (
        nw.classify("Exchange hacked, $400M in bitcoin drained")["category"]
        == "crypto_shock"
    )
    assert nw.classify("CPI report shows inflation jumps to 4%")["category"] == "macro"
    assert nw.classify("Running shoes are booming") is None


def test_crypto_categories_need_crypto_context():
    # A stock-market SEC rule or a hospital breach is not a crypto alert.
    assert nw.classify("SEC rescinds 21-year-old rule for stock trades") is None
    assert nw.classify("Hospital chain breached, patient data stolen") is None


def test_held_coins_and_coinbase_raise_the_score():
    plain = nw.classify("Solana exchange hacked")["points"]
    held = nw.classify("Solana exchange hacked, $SOL drops", ["SOL"])
    assert held["held"] == ["SOL"] and held["points"] > plain
    assert nw.classify("Coinbase reports security incident")["points"] >= plain + 0.8


def test_first_poll_only_learns_what_is_already_out(tmp_path):
    net, watcher, store, sender = make(tmp_path)
    net.set(CNBC, [("Trump imposes 60% tariffs on China in surprise move", NOW - 60)])
    result = watcher.tick(store=store, sender=sender, now=NOW)
    assert result["news"] == [] and sender.sent == []


def test_fomc_statement_is_urgent_and_sent_once(tmp_path):
    net, watcher, store, sender = make(tmp_path)
    prime(net, watcher, store, sender)
    net.set(FED, [("Federal Reserve issues FOMC statement", NOW + 100)])
    result = watcher.tick(store=store, sender=sender, now=NOW + 120)
    assert [r["urgent"] for r in result["news"]] == [True]
    assert "Urgent · Fed / rates" in sender.sent[0]
    again = watcher.tick(store=store, sender=sender, now=NOW + 300)
    assert again["news"] == [] and len(sender.sent) == 1


def test_fed_minutes_do_not_alert(tmp_path):
    net, watcher, store, sender = make(tmp_path)
    prime(net, watcher, store, sender)
    net.set(
        FED,
        [("Minutes of the Board's discount rate meetings on October 19", NOW + 100)],
    )
    assert watcher.tick(store=store, sender=sender, now=NOW + 120)["news"] == []


def test_one_outlet_war_story_waits_for_corroboration_then_alerts_once(tmp_path):
    net, watcher, store, sender = make(tmp_path)
    prime(net, watcher, store, sender)
    title = "Romania accuses Russia of attacking three cargo ships in Black Sea"
    net.set(BBC, [(title, NOW + 100)])
    assert watcher.tick(store=store, sender=sender, now=NOW + 120)["news"] == []
    net.set(
        CNBC,
        [
            (
                "Russia attacking cargo ships off Romania, Romania accuses Moscow",
                NOW + 200,
            )
        ],
    )
    net.set(
        CRYPTO,
        [
            (
                "Bitcoin slips as Russia accused of attacking cargo ships off Romania",
                NOW + 220,
            )
        ],
    )
    result = watcher.tick(store=store, sender=sender, now=NOW + 400)
    assert len(result["news"]) == 1 and len(sender.sent) == 1
    assert "more" in sender.sent[0]


def test_old_headlines_are_ignored(tmp_path):
    net, watcher, store, sender = make(tmp_path)
    prime(net, watcher, store, sender)
    net.set(FED, [("Federal Reserve issues FOMC statement", NOW - 3 * 3600)])
    assert watcher.tick(store=store, sender=sender, now=NOW + 120)["news"] == []


def test_daily_cap_and_category_cooldown_hold_ordinary_alerts(tmp_path, monkeypatch):
    monkeypatch.setenv("MW_NEWS_MAX_PER_DAY", "1")
    net, watcher, store, sender = make(tmp_path)
    prime(net, watcher, store, sender)
    net.set(CNBC, [("Trump imposes 60% tariffs on China in surprise move", NOW + 100)])
    watcher.tick(store=store, sender=sender, now=NOW + 120)
    net.set(
        BBC,
        [("Senate passes crypto market structure bill in historic vote", NOW + 200)],
    )
    result = watcher.tick(store=store, sender=sender, now=NOW + 400)
    assert len(sender.sent) == 1
    assert result["news"][0]["delivery"].startswith("held:")


def test_quiet_hours_hold_ordinary_alerts_but_not_urgent(tmp_path, monkeypatch):
    monkeypatch.setattr(nw, "in_quiet_hours", lambda now, window=None: True)
    net, watcher, store, sender = make(tmp_path)
    prime(net, watcher, store, sender)
    net.set(CNBC, [("Trump imposes 60% tariffs on China in surprise move", NOW + 100)])
    net.set(FED, [("Federal Reserve issues FOMC statement", NOW + 100)])
    result = watcher.tick(store=store, sender=sender, now=NOW + 120)
    deliveries = sorted(r["delivery"] for r in result["news"])
    assert deliveries == ["held:quiet_hours", "sent"]


def test_quiet_hours_window_wraps_midnight():
    assert nw.in_quiet_hours(0, (23, 7)) in (True, False)  # smoke: no error
    from datetime import datetime

    late = datetime(2026, 12, 20, 23, 30).timestamp()
    noon = datetime(2026, 12, 20, 12, 0).timestamp()
    assert nw.in_quiet_hours(late, (23, 7)) and not nw.in_quiet_hours(noon, (23, 7))


def test_restart_does_not_resend_a_story(tmp_path):
    net, watcher, store, sender = make(tmp_path)
    prime(net, watcher, store, sender)
    net.set(FED, [("Federal Reserve issues FOMC statement", NOW + 100)])
    watcher.tick(store=store, sender=sender, now=NOW + 120)
    # New process: primes on the current feed, then the same story shows up again elsewhere.
    net2 = FakeNet()
    net2.pages = dict(net.pages)
    fresh = nw.NewsWatcher(http_get=net2, sources=(FED, CNBC, BBC, CRYPTO))
    fresh.tick(store=store, sender=sender, now=NOW + 200)
    net2.set(CNBC, [("Federal Reserve issues FOMC statement on rates", NOW + 250)])
    fresh.tick(store=store, sender=sender, now=NOW + 400)
    assert len(sender.sent) == 1


def test_trending_buzz_needs_a_new_top_three_coin_with_a_big_move(tmp_path):
    net, watcher, store, sender = make(tmp_path, sources=())

    def trending(rows):
        return {
            "coins": [
                {
                    "item": {
                        "symbol": s,
                        "name": s,
                        "id": s.lower(),
                        "score": i,
                        "data": {"price_change_percentage_24h": {"usd": c}},
                    }
                }
                for i, (s, c) in enumerate(rows)
            ]
        }

    net.set_json(
        nw.cs.COINGECKO_TRENDING_URL, trending([("AAA", 5), ("BBB", 3), ("CCC", 1)])
    )
    watcher.tick(store=store, sender=sender, now=NOW)
    net.set_json(
        nw.cs.COINGECKO_TRENDING_URL, trending([("ZZZ", 45), ("AAA", 5), ("BBB", 3)])
    )
    result = watcher.tick(store=store, sender=sender, now=NOW + nw.TRENDING_TTL + 1)
    assert [b["title"] for b in result["buzz"]] == [
        "ZZZ jumps to #1 on CoinGecko trending"
    ]
    assert "Buzz" in sender.sent[0]


def test_fear_greed_alerts_on_entering_an_extreme(tmp_path):
    net, watcher, store, sender = make(tmp_path, sources=())
    net.set_json(
        nw.cs.FEAR_GREED_URL,
        {"data": [{"value": "30", "value_classification": "Fear", "timestamp": "1"}]},
    )
    watcher.tick(store=store, sender=sender, now=NOW)
    net.set_json(
        nw.cs.FEAR_GREED_URL,
        {
            "data": [
                {
                    "value": "12",
                    "value_classification": "Extreme Fear",
                    "timestamp": "2",
                }
            ]
        },
    )
    result = watcher.tick(store=store, sender=sender, now=NOW + nw.FEAR_GREED_TTL + 1)
    assert "extreme fear" in result["buzz"][0]["title"]


def test_topic_burst_needs_history_and_many_outlets(tmp_path):
    sources = tuple(
        nw.Source(f"s{i}", f"Outlet {i}", "rss", f"https://s{i}.test/feed", 1.0, 60)
        for i in range(5)
    )
    net, watcher, store, sender = make(tmp_path, sources=sources)
    for i, source in enumerate(sources):
        net.set(source, [(f"Quiet headline number {i} about gardening", NOW - 60)])
    watcher.tick(store=store, sender=sender, now=NOW)
    later = NOW + 4 * 3600
    for i, source in enumerate(sources):
        net.set(
            source, [(f"Iran story angle {i}: Tehran responds {i}", later - 300 + i)]
        )
    result = watcher.tick(store=store, sender=sender, now=later)
    assert [b["title"] for b in result["buzz"]] == ["everyone is talking about Iran"]


def test_messages_escape_html():
    story = nw.Story(
        key="k",
        title="<script>x</script> Fed cuts rates",
        url="https://a.test/?a=1&b=2",
        category="fed",
        points=3.0,
        first_ts=NOW,
        last_ts=NOW,
        words=frozenset(),
        outlets={"cnbc": 1.0},
        held=[],
    )
    text = nw.format_story(story, urgent=False, now=NOW + 300)
    assert "<script>" not in text and "&lt;script&gt;" in text
    assert 'href="https://a.test/?a=1&amp;b=2"' in text
    assert "Urgent" not in text and "5 min ago" in text


def test_news_sender_has_its_own_switch(monkeypatch):
    monkeypatch.setenv(
        "MW_TELEGRAM_BOT_TOKEN", "123456789:AAEexampleexampleexampleexample_x-1"
    )
    monkeypatch.setenv("MW_TELEGRAM_CHAT_ID", "987654321")
    monkeypatch.setenv("MW_NEWS_TELEGRAM_ENABLED", "0")
    monkeypatch.delenv("MW_HOLDINGS_TELEGRAM_ENABLED", raising=False)
    import telegram_delivery as td

    assert td.sender.configured() is True
    assert nw.news_sender.configured() is False
    assert "MW_NEWS_TELEGRAM_ENABLED" in nw.news_sender.status()["missing"]


class FlakySender(FakeSender):
    def __init__(self, fail_times):
        super().__init__()
        self.fail_times = fail_times

    def send_html(self, text):
        if self.fail_times:
            self.fail_times -= 1
            return False, "http429"
        return super().send_html(text)


def test_opposite_decisions_and_different_coins_are_different_stories():
    t = nw.tokens
    assert not nw.same_story(
        t("SEC approves spot Bitcoin ETF application"),
        t("SEC rejects spot Solana ETF application"),
    )
    assert not nw.same_story(
        t("SEC approves spot Bitcoin ETF application today"),
        t("SEC approves spot Solana ETF application today"),
    )
    assert nw.same_story(
        t("SEC approves spot Solana ETF application"),
        t("SEC approves first spot Solana ETF application in historic move"),
    )


def test_held_coin_matches_by_name():
    verdict = nw.classify("Solana exchange hacked", ["SOL"])
    assert verdict["held"] == ["SOL"]


def test_failed_delivery_is_retried(tmp_path):
    net, watcher, store, _ = make(tmp_path)
    sender = FlakySender(fail_times=1)
    prime(net, watcher, store, sender)
    net.set(FED, [("Federal Reserve issues FOMC statement", NOW + 100)])
    first = watcher.tick(store=store, sender=sender, now=NOW + 120)
    assert first["news"][0]["delivery"] == "failed:http429" and sender.sent == []
    second = watcher.tick(store=store, sender=sender, now=NOW + 200)
    assert second["news"][0]["delivery"] == "sent" and len(sender.sent) == 1
    watcher.tick(store=store, sender=sender, now=NOW + 300)
    assert len(sender.sent) == 1


def test_restart_still_sends_the_urgent_follow_up(tmp_path):
    net, watcher, store, sender = make(tmp_path)
    store.record(
        now=NOW - 600,
        kind="news",
        category="war",
        urgent=False,
        score=3.2,
        title="Russia invades Moldova in overnight assault",
        outlets=["BBC World"],
        url=None,
        delivery="sent",
    )
    prime(net, watcher, store, sender)
    net.set(BBC, [("Russia invades Moldova in overnight assault", NOW + 100)])
    net.set(
        CNBC,
        [("Russia invades Moldova in overnight assault, markets slide", NOW + 110)],
    )
    net.set(
        CRYPTO,
        [("Bitcoin falls as Russia invades Moldova in overnight assault", NOW + 120)],
    )
    result = watcher.tick(store=store, sender=sender, now=NOW + 200)
    assert [r["delivery"] for r in result["news"]] == ["sent"]
    assert "update" in sender.sent[0] and "Urgent" in sender.sent[0]


def test_story_out_at_startup_stays_quiet_when_other_outlets_copy_it(tmp_path):
    net, watcher, store, sender = make(tmp_path)
    net.set(FED, [("Federal Reserve issues FOMC statement", NOW - 300)])
    watcher.tick(store=store, sender=sender, now=NOW)
    net.set(CNBC, [("Federal Reserve issues FOMC statement", NOW + 100)])
    watcher.tick(store=store, sender=sender, now=NOW + 200)
    assert sender.sent == []


def test_expired_reports_do_not_corroborate_a_fresh_copy(tmp_path):
    wg = nw.Source(
        "watcherguru", "Watcher.Guru", "rss", "https://wg.test/feed", 1.2, 60
    )
    net, watcher, store, sender = make(tmp_path, sources=(wg, CNBC))
    prime(net, watcher, store, sender)
    later = NOW + 2 * 3600
    title = "Houthis strike Saudi gas plant near Jeddah port"
    assert (
        nw.classify(title)["points"] * 1.2 + 0.8 >= nw.alert_line()
    )  # would alert if fresh
    net.set(wg, [("Houthis strike Saudi gas plant near Jeddah port", NOW + 100)])
    watcher.tick(store=store, sender=sender, now=NOW + 120)
    net.set(CNBC, [("Houthis strike Saudi gas plant near Jeddah port", later)])
    result = watcher.tick(store=store, sender=sender, now=later + 30)
    assert result["news"] == [] and sender.sent == []
