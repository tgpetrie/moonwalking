# Clean-zone scanner

`backend/clean_zone_scanner.py` looks for buy setups at well-tested support on
liquid Coinbase books, for the single-page cockpit. It is read-only: it never
places, prepares or sizes an order, and the setups are chart reads, not proven
to predict anything.

## What it scans

Every 30 minutes (`MW_CLEAN_ZONE_INTERVAL_SECONDS`, 900 to 3600) a background
thread, started beside the holdings brief, takes Coinbase's public spot product
list and keeps a book only if:

- it is a USD book, or a USDC book for a coin with no USD book;
- its status is `online` and it is not trading-disabled, cancel-only,
  limit-only, post-only, view-only or in auction mode;
- the coin is not a stablecoin or wrapped coin, and not one the owner holds
  (from the latest holdings brief);
- its 24-hour USD volume is at least `MW_CLEAN_ZONE_MIN_VOLUME_USD` ($2M; on a
  quiet Sunday in December 2026 that was 25 books, against 14 at $5M);
- its bid-ask spread is at most `MW_CLEAN_ZONE_MAX_SPREAD_BPS` (25 bps).

The `MW_CLEAN_ZONE_MAX_CANDIDATES` (40) highest-volume books that pass are read
on 15-minute candles (about three days) and daily candles (60 days). This is
roughly 120 public requests a scan, paced 0.3 s apart. A test run on 15 books
took 17 s.

## The two setups

**Support spring.** A support zone is at least three 15-minute swing lows
within about a third of an ATR of each other. The setup needs all of these:

- In the last two hours, price undercuts the zone by 0.1 to 1.5 ATR (deeper is
  a breakdown, not a spring).
- Price then closes back inside the zone.
- The sweep or the two bars after it trade at least 1.5× the median volume.

**Clean retest.** The daily trend is up: the close is above a rising 20-day EMA,
the same rule as `chart_structure.trend_state`. The setup also needs:

- The zone has held at least three times, with no 15-minute close below it
  since it formed.
- Price has come back to it in the last hour.

A coin with a negative event in the last 24 hours is dropped. Negative means
any of these:

- category `EXPLOIT` or `DEPEG`;
- a headline mentioning hack, delisting, lawsuit, outage, halt, investigation
  or bankruptcy;
- the crowd blow-off badge.

These events come from the event log in `context_enrichment`, verified or not.

## What each setup returns

- `buy_zone`
  - spring: the zone low up to the reclaim;
  - retest: the zone itself.
- `stop`
  - spring: half an ATR under the spring low;
  - retest: one ATR under the zone.
- `trim_1`, `trim_2`: the next 15-minute swing highs at least 1R above the zone,
  or 2R and 3R when there are none.
- `reward_risk`: from the middle of the buy zone to `trim_1`. Setups under 1.5R
  are dropped.
- `grade`:
  - A+ needs 2.5R and at least four touches, plus one of: a retest, spring
    volume of 2× or more, or a daily uptrend;
  - A is 2R;
  - B is anything else.
- `why`: plain-English lines.
- Also returned: `volume_24h_usd`, `spread_bps`, `on_watchlist`, `daily_trend`
  and the support zone.

## Endpoint

`GET /api/clean-zone-springs` (owner only, because it leaves out held coins)
returns the latest scan and never starts one:

- `setups`, `universe`, `checked`, `skipped` (counts by reason), `filters`,
  `alerts`, `scanned_ts`.
- `?grade=A` keeps A and A+; `?grade=A+` keeps A+ only.

## Alerts

`MW_CLEAN_ZONE_ALERTS=web_only` (default): nothing is sent; setups only appear
on the endpoint. `digest`: one Telegram message per scan with A+ setups only, at
most `MW_CLEAN_ZONE_DIGEST_MAX_PER_DAY` (2) a day and each coin at most once per
24 hours. It goes to the `DIGEST` topic and is recorded in `clean_zone_alerts`.

`MW_CLEAN_ZONE_ENABLED=0` stops the scanner.
