# News, macro and buzz alerts

`backend/news_watch.py` sends headline alerts to the same Telegram bot and chat
as the holdings alerts (`docs/HOLDINGS_BRIEF.md`), with its own switch, caps and
SQLite file (`backend/data/news_watch.sqlite`). Public feeds only, no API keys,
no trading. In a forum supergroup they go to the `TELEGRAM_TOPIC_MACRO_ID` topic
(General when unset). `MW_ALERT_CAP_RESET_TS` restarts these caps too.

## Sources (checked live 2026-12-20)

| Source | Kind | Weight | Fresh on 2026-12-20 |
| --- | --- | --- | --- |
| Federal Reserve monetary press releases | RSS | 1.5, authority for Fed decisions | yes (last FOMC statement 10 days old, as expected) |
| Watcher.Guru | Telegram preview | 1.2 | yes, under 1 h |
| Wu Blockchain | Telegram preview | 0.85 | yes, 6 h |
| CNBC top news | RSS | 1.0 | yes, minutes |
| BBC World | RSS | 1.0 | yes, 1 h |
| NPR Politics | RSS | 0.9 | yes, 2 h |
| CoinTelegraph, Decrypt, CoinDesk | RSS | 0.85 | yes (Decrypt and CoinDesk quiet on Sunday) |
| CoinGecko trending | JSON | buzz | yes |
| Fear & Greed (alternative.me) | JSON | buzz | yes |

Left out: Reddit (public feeds ended 2026-11-13), the `unfolded` Telegram channel
(41 h without a post), SEC feeds (they require a contact address in the user agent).

The Fed feed starts with a byte-order mark; it is decoded as `utf-8-sig`.

## How a headline becomes an alert

1. Keyword rules put it in one category: Fed / rates, Washington / policy,
   war / geopolitics, crypto regulation, crypto shock, macro data / markets.
   Crypto categories need a crypto word in the headline.
2. Points = strongest rule in that category + intensity words (emergency,
   surprise, crash, record...) + 0.8 if it mentions Coinbase + 1.0 if it names
   a coin you hold (from the latest holdings brief).
3. The same story from other outlets is merged. Score = points x best source
   weight + 0.8 per extra outlet (up to 3).
4. Score >= 3.0 alerts ("Heads up"); >= 4.6 is urgent. A Fed rate decision
   or FOMC statement from the Fed's own feed is always urgent.
5. A story alerts once. If it later turns urgent, one follow-up goes out.

Only headlines from the last 90 minutes count, and the first poll after a
restart only learns what is already out. Stories sent in the last 24 h are not
re-sent after a restart.

## Buzz

- Topic burst: a topic (Trump, the Fed, tariffs, China, Russia / Ukraine, Iran,
  Israel / Gaza, oil, crypto ETFs, stablecoins, Coinbase, Binance, a crypto hack,
  recession fears, plus `MW_NEWS_EXTRA_TOPICS`) in headlines from 4+ outlets in
  an hour and at least twice its normal hourly rate. Needs 3 h of history; one
  alert per topic per 6 h.
- A coin new to CoinGecko's top 3 trending with a 24 h move of 20% or more.
- Fear & Greed entering 15 or below / 85 or above, or moving 15+ points.

## Caps and settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `MW_NEWS_WATCH_ENABLED` | 0 | run the watcher; set 1 on the one server that should send (the Mac), so a second backend with the same token never doubles alerts |
| `MW_NEWS_TELEGRAM_ENABLED` | 1 | send news messages (holdings has its own switch) |
| `MW_NEWS_WATCH_INTERVAL_SECONDS` | 60 | loop interval; each source has its own refresh time (90 s to 5 min) |
| `MW_NEWS_SENSITIVITY` | 1.0 | above 1 alerts more, below 1 less (0.25 to 4) |
| `MW_NEWS_MAX_PER_DAY` | 12 | ordinary alerts per 24 h |
| `MW_NEWS_MAX_URGENT_PER_HOUR` | 6 | urgent ceiling |
| `MW_NEWS_MAX_BUZZ_PER_DAY` | 4 | buzz alerts per 24 h |
| `MW_NEWS_CATEGORY_COOLDOWN_SECONDS` | 1200 | gap between ordinary alerts of one category |
| `MW_NEWS_QUIET_HOURS` | unset | e.g. `23-7` (server local time) holds ordinary and buzz alerts; urgent still sends |
| `MW_NEWS_MAX_AGE_SECONDS` | 5400 | how old a headline may be |
| `MW_NEWS_EXTRA_TOPICS` | unset | comma list of extra buzz topics |

Held alerts are recorded with a `held:` reason so the page can show what was
skipped.

## Endpoints (owner only)

- `GET /api/news-alerts`: sources and their freshness, settings, counts, last 30 alerts.
- `POST /api/news-alerts/test` (JSON body): one test message, at most 3 an hour.

## Dry run

```
cd backend
python news_watch.py --hold BTC,SOL --all
```

Fetches every source once and prints each headline's score without sending.
`MW_NEWS_MAX_AGE_SECONDS=86400` widens the window to a day.

On 2026-12-20 a dry run over the last ~5 days of headlines would have sent two
alerts: the 2026-12-09 FOMC statement (urgent) and the Coinbase third-party
identity-provider incident (urgent, merged from 3 outlets).

## Limits

The rules are a filter, not a forecast: nothing is outcome-tested. Keyword
matching misses stories phrased oddly and can misfile some (a labour "strike"
scores as war, below the alert line on its own). Telegram channel previews are
public web pages and can change format.
