# Market mover alerts

`backend/market_movers.py` watches every coin tradable on Coinbase, held or
not, and sends a Telegram message when one pops off. It uses the same bot and
chat as the holdings alerts (`docs/HOLDINGS_BRIEF.md`) and runs on the same
server, on its own thread, so a slow Coinbase reply never delays stop checks.
Public data only, no orders.

## What alerts

One request to Coinbase's public `market/products` list every 150 seconds.

- **24h breakout:** Coinbase's 24h change clears +30%, +50%, +80% or +120%.
- **1h burst:** up 15% or more against the scanner's own price an hour ago. With
  less than an hour of history the message shows the real window, e.g. `(20m)`.

Skipped: pairs that are not `-USD` or `-USDC`; pairs that are offline, disabled,
cancel-only, view-only or in auction; stablecoins and fiat; coins under the 24h
volume floor. `-USD` and `-USDC` count as one coin: the pair over the floor
wins, then `-USD`. Limit-only pairs do alert, and the message says so.

## When it repeats

- Each 24h tier alerts once. Only a higher tier alerts again.
- 12 hours after a coin's last alert its remembered tier steps down to where the
  coin is now, so a fall and a second run alerts again. A coin that is simply
  still up does not.
- 24 hours after it, the tier is forgotten: a 24h gain is by then a new gain.
- A 1h burst needs 12 quiet hours for that coin.

Prices and tiers are kept in SQLite, so a restart does not repeat alerts. If
Coinbase is unreachable the scan is skipped. A rejected Telegram send is tried
again on the next scan; a send that timed out is tried three times at most.

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `MW_MARKET_MOVERS_ENABLED` | `1` | `0` stops the scanner and its messages |
| `MW_MOVER_MIN_VOLUME_USD` | `1000000` | 24h dollar-volume floor; market signals under it cannot notify either |
| `MW_MOVER_INTERVAL_SECONDS` | `150` | Seconds between scans (60 to 900) |
| `MW_MOVER_DB` | `backend/data/market_movers.sqlite` | Prices, tiers and sent alerts |
| `TELEGRAM_TOPIC_MOVERS_ID` | unset | Topic in a forum supergroup; General when unset |

It also needs what the holdings alerts need: `COINBASE_PORTFOLIO_OWNER_EMAIL`,
`MW_TELEGRAM_BOT_TOKEN`, `MW_TELEGRAM_CHAT_ID`, and `MW_HOLDINGS_BRIEF_ENABLED` on.

## Limits

The lines are fixed thresholds and are not outcome-tested. The floor hides real
moves in thin coins: on 2026-12-24 META was up 58% on about $217,000 of volume,
which the default floor skips.
