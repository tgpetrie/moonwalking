import json

import pytest
from defusedxml.common import DTDForbidden, EntitiesForbidden

import catalyst_sentiment
from catalyst_sentiment import (
    CatalystSentimentAgent,
    CatalystSentimentService,
    is_mandatory_source,
    parse_coingecko_trending,
    parse_rss,
    parse_telegram_html,
    structure_sentiment_posture,
)


@pytest.mark.parametrize("parser", [parse_rss])
@pytest.mark.parametrize(
    "document",
    [
        '<!DOCTYPE rss [<!ENTITY xxe SYSTEM "file:///secret">]><rss>&xxe;</rss>',
        "<!DOCTYPE rss><rss/>",
    ],
)
def test_xml_external_entities_and_doctype_are_rejected(parser, document):
    with pytest.raises((DTDForbidden, EntitiesForbidden)):
        parser(document, "fixture")


def test_trending_parses_rank_and_usd_change():
    rows = parse_coingecko_trending(
        {
            "coins": [
                {
                    "item": {
                        "symbol": "btc",
                        "name": "Bitcoin",
                        "score": 0,
                        "data": {"price_change_percentage_24h": {"usd": 3.2}},
                    }
                }
            ]
        }
    )
    assert rows[0]["symbol"] == "BTC"
    assert rows[0]["rank"] == 1
    assert rows[0]["change_24h_pct"] == 3.2


def test_telegram_preview_parses_message_and_timestamp():
    page = (
        '<div class="tgme_widget_message_wrap">'
        '<div data-post="channel/42"><div class="tgme_widget_message_text">'
        'Bitcoin &amp; ETH<br>news</div><time datetime="2026-01-01T00:00:00Z">'
        "</time></div></div>"
    )
    row = parse_telegram_html(page, "channel")[0]
    assert row["title"] == "Bitcoin & ETH news"
    assert row["url"] == "https://t.me/channel/42"
    assert row["ts"] is not None


def test_news_feed_parser_extracts_real_items():
    rss = (
        "<rss><channel><item><title>ETH launch</title>"
        "<link>https://example.test/2</link>"
        "<pubDate>Thu, 01 Jan 2026 00:00:00 GMT</pubDate>"
        "</item></channel></rss>"
    )
    assert parse_rss(rss, "news")[0]["title"] == "ETH launch"


@pytest.mark.parametrize(
    ("summary", "structure", "a1", "expected"),
    [
        ({"severe_negative": ["hack"]}, {}, False, "negative_catalyst_risk"),
        (
            {"hype": "high"},
            {
                "reads": {
                    "1h": {
                        "active_pattern": "impulse_complete",
                        "status": "complete",
                        "bias": "bullish",
                    }
                }
            },
            False,
            "crowded_euphoria_top",
        ),
        (
            {"catalyst_tone": "positive"},
            {
                "reads": {
                    "1h": {
                        "active_pattern": "abc_in_progress",
                        "status": "in_c_zone",
                        "bias": "bullish",
                    }
                }
            },
            False,
            "catalyst_dip_reclaim",
        ),
        (
            {"hype": "quiet"},
            {
                "reads": {
                    "1h": {
                        "active_pattern": "abc_in_progress",
                        "status": "in_c_zone",
                        "bias": "bullish",
                    }
                }
            },
            True,
            "stealth_strength",
        ),
        ({"trending_rank": 2}, {}, False, "trending_attention"),
        ({}, {}, False, "quiet"),
    ],
)
def test_structure_sentiment_postures(summary, structure, a1, expected):
    assert (
        structure_sentiment_posture(summary, structure=structure, a1_pass=a1)["key"]
        == expected
    )


def test_feed_cache_respects_ttl_and_reports_bad_xml():
    calls = []

    def get(url):
        calls.append(url)
        return 200, "<!DOCTYPE rss><rss/>"

    service = CatalystSentimentService(
        http_get=get, clock=lambda: 100, background=False
    )
    service._feed_specs = lambda: {
        "news:test": (
            "news",
            "https://example.test",
            lambda text: parse_rss(text, "test"),
        )
    }
    service.refresh_due()
    service.refresh_due()
    assert len(calls) == 1
    assert service.source_health()["news:test"]["status"] == "parse_error"


def test_scout_emits_agent_observation():
    agent = CatalystSentimentAgent()
    observations = agent.run(
        {"catalyst_sentiment": {"symbol": "BTC", "severe_negative": ["hack"]}}
    )
    assert observations[0].agent == "sentiment_scout"
    assert observations[0].severity == "warning"


def test_vip_mentions_weight_cross_tier_and_security_warning():
    from catalyst_sentiment import build_universe, summarize_symbol, match_vips

    universe = build_universe(["BTC"])
    items = [
        {
            "source": "news",
            "title": "BTC launch by Vitalik Buterin",
            "ts": 100,
            "id": "1",
        },
        {
            "source": "news",
            "title": "BTC hack discussed by @zachxbt",
            "ts": 100,
            "id": "2",
        },
    ]
    summary = summarize_symbol("BTC", items, universe=universe, now=101)
    assert summary["weighted_positive"] == pytest.approx(1.8 * 1.5)
    assert summary["weighted_negative"] == pytest.approx(3 * 1.5)
    assert summary["cross_tier_confluence"]
    assert summary["negative_catalyst_risk"]
    assert structure_sentiment_posture(summary)["key"] == "negative_catalyst_risk"
    assert match_vips("@cobie123 BTC") == []
    assert not summarize_symbol("ETH", items, universe=universe, now=101)[
        "vip_mentions"
    ]
    mention = summarize_symbol(
        "BTC",
        [{"source": "news", "title": "BTC discussed by ZackXBT", "ts": 100}],
        universe=universe,
        now=101,
    )
    assert structure_sentiment_posture(mention)["key"] == "negative_catalyst_risk"


class _Reply:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body

    @property
    def text(self):
        return json.dumps(self._body)


def _reddit_env(monkeypatch, client_id="id", value="x"):
    monkeypatch.setenv("REDDIT_CLIENT_ID", client_id)
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", value)


def test_reddit_reads_the_official_api_with_the_owners_app(monkeypatch):
    _reddit_env(monkeypatch)
    logins, reads = [], []
    listing = {
        "data": {
            "children": [
                {
                    "data": {
                        "name": "t3_1",
                        "title": "Bitcoin &amp; ETH update",
                        "author": "someone",
                        "created_utc": 100.0,
                        "permalink": "/r/Bitcoin/comments/1/x/",
                    }
                },
                {"data": {"title": "Daily thread", "author": "AutoModerator"}},
            ]
        }
    }

    def post(url, **kwargs):
        logins.append((url, kwargs["auth"]))
        return _Reply(200, {"access_token": "tok", "expires_in": 3600})

    def get(url, **kwargs):
        reads.append((url, kwargs["headers"].get("Authorization")))
        assert kwargs["allow_redirects"] is ("reddit" not in url)
        return _Reply(200, listing if "reddit" in url else {})

    monkeypatch.setattr(catalyst_sentiment.requests, "post", post)
    monkeypatch.setattr(catalyst_sentiment.requests, "get", get)
    service = CatalystSentimentService(clock=lambda: 200.0, background=False)
    service.refresh_due()
    health = service.source_health()
    assert [
        health[f"reddit:{s}"]["status"] for s in catalyst_sentiment.REDDIT_SUBS
    ] == ["ok"] * 4
    assert len(logins) == 1  # one login serves all four subreddits
    for url, auth in reads:  # the token goes to Reddit's API and nowhere else
        assert (auth == "Bearer tok") is url.startswith("https://oauth.reddit.com/")
    (post_row,) = service._feeds["reddit:Bitcoin"].items
    assert post_row["title"] == "Bitcoin & ETH update" and post_row["ts"] == 100.0
    assert post_row["url"] == "https://www.reddit.com/r/Bitcoin/comments/1/x/"


def test_reddit_is_optional_and_says_when_it_is_not_set_up(monkeypatch):
    monkeypatch.delenv("REDDIT_CLIENT_ID", raising=False)
    service = CatalystSentimentService(http_get=lambda url: (500, ""), background=False)
    assert not [name for name in service._feed_specs() if "reddit" in name]
    service.refresh_due()
    assert service.source_health()["reddit"]["status"] == "not_configured"
    assert not is_mandatory_source("reddit") and not is_mandatory_source(
        "reddit:solana"
    )
    assert is_mandatory_source("telegram:unfolded") and is_mandatory_source("trending")


def test_a_refused_reddit_login_only_marks_reddit_unavailable(monkeypatch):
    _reddit_env(monkeypatch)
    monkeypatch.setattr(
        catalyst_sentiment.requests, "post", lambda url, **kw: _Reply(403, {})
    )
    service = CatalystSentimentService(background=False)
    assert service._default_get("https://oauth.reddit.com/r/Bitcoin/new") == (401, "")


def test_lead_renews_a_healthy_feed_before_it_goes_stale_but_not_a_failed_one():
    now, calls, status = [1000.0], [], [200]

    def get(url):
        calls.append(now[0])
        return status[0], "<rss/>"

    service = CatalystSentimentService(
        http_get=get, clock=lambda: now[0], background=False
    )
    service._feed_specs = lambda: {
        "news:test": ("news", "https://example.test", lambda text: [])
    }
    service.refresh_due()  # fresh for 300s
    now[0] = 1230.0
    service.refresh_due()
    assert len(calls) == 1  # without a lead it waits for the TTL
    service.refresh_due(lead_s=75)
    assert len(calls) == 2
    assert service.source_health()["news:test"]["fresh_until"] == 1530.0
    status[0], now[0] = 500, 1530.0
    service.refresh_due(lead_s=75)  # fails, backs off for 300s
    now[0] = 1800.0
    service.refresh_due(lead_s=75)
    assert len(calls) == 3  # the lead never shortens a failure backoff


DEC_2026 = 1797471785.0


@pytest.mark.parametrize(
    "title,vetoes",
    [
        # The retold 2019 theft that blocked BTC on 2026-12-17.
        (
            "How Hackers Stole 7,000 BTC From Binance in 2019. On May 7, 2019, "
            "hackers stole 7,000 BTC. Seven years later, a former member",
            False,
        ),
        ("Looking back at the 2014 Mt. Gox bitcoin hack", False),
        # Real or doubtful news must still veto.
        ("Bitcoin exchange hacked, 7,000 BTC stolen", True),
        ("Bitcoin falls after exchange hack, the largest since 2014", True),
        ("Hackers drain bitcoin wallet from 2013", True),
        ("Exchange hacked in 2019 loses BTC in another hack, seven years later", True),
        ("Bitcoin wallet drained in 2026 hack, years later than first thought", True),
        ("Bitcoin hack victims repaid, seven years later", True),
        # An old date that belongs to something else proves nothing.
        ("BTC exchange declares bankruptcy on anniversary of its 2019 launch", True),
        ("On anniversary of 2019 launch BTC exchange declares bankruptcy", True),
        ("Founded in 2019, BTC exchange files for bankruptcy years later", True),
        ("BTC exchange founded in 2019 hacked, seven years later", True),
        ("Looking back at its 2019 launch, BTC exchange declares bankruptcy", True),
        ("How hackers drained a bitcoin wallet from 2013, years later", True),
        ("Bitcoin exchange hacked on the anniversary of its 2019 launch", True),
        ("Looking back at the 2019 launch as BTC exchange declares bankruptcy", True),
        ("In 2019, BTC exchange launched only to be hacked seven years later", True),
        ("BTC exchange hacked in 2019-style attack, seven years later", True),
        # Explicitly current, whatever else the headline recalls.
        (
            "Bitcoin exchange hacked last night on the anniversary of the 2019 breach",
            True,
        ),
        (
            "Bitcoin exchange hacked minutes ago on the anniversary of the 2019 breach",
            True,
        ),
        # A comma after a year is prose; only 2019,500 is a grouped number.
        (
            "Looking back at the 2019 Bitcoin hack: exchange hacked in 2026, "
            "losing millions",
            True,
        ),
        ("Looking back at the Bitcoin hack of 2019, seven years later", False),
        # A repeat of the wording does not date a later event.
        (
            "In 2019, hackers stole 7,000 BTC. Years later, hackers hit a BTC "
            "exchange that began in 2019",
            True,
        ),
        ("In 2014, Mt. Gox filed for bankruptcy. BTC holders wait years later", False),
        # One old event does not excuse a second one.
        (
            "In 2019, hackers stole 7,000 BTC. Seven years later the exchange "
            "declares bankruptcy",
            True,
        ),
        ("In 2019, hackers stole 7,000 BTC. Years later, what we learned", False),
    ],
)
def test_only_a_clear_look_back_escapes_the_severe_veto(title, vetoes):
    from catalyst_sentiment import build_universe, summarize_symbol

    summary = summarize_symbol(
        "BTC",
        [{"source": "news", "title": title, "ts": DEC_2026, "id": "1"}],
        universe=build_universe(["BTC"]),
        now=DEC_2026 + 60,
    )
    assert bool(summary["severe_negative"]) is vetoes
