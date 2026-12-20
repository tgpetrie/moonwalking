# Holdings brief and live alerts

The owner's Portfolio page shows a **Holdings brief**: where the sell levels
are right now for every coin in the owner's Coinbase account, biggest position
first. Behind it, the backend watches those coins against live prices every
few seconds and sends a **Telegram** message at once when something big
happens or is about to happen, louder for bigger positions.

Only the portfolio owner (the account whose email matches
`COINBASE_PORTFOLIO_OWNER_EMAIL`) can see the brief or receive alerts. Alerts
go to one Telegram chat, set in the server's `.env`. Nothing can add another
recipient, and the bot ignores anything other people send it.

## What the levels are

The stop trigger, stop limit, first trim and support zone come from BHABIT's
sell-level formula (`sell_side_intelligence`, `sell_levels_v1`), the same as the
Risk Board. They describe recent price structure. **They are not proven to
predict anything**: the formula is recorded forward so it can be judged later,
but no backtest or live record supports it yet. Alerts are messages only. The
server never places, prepares or suggests an order.

## Two loops

| Loop | How often | What it does |
| --- | --- | --- |
| Brief | every 30 min, on :00 and :30 | Recomputes the level map for every held coin (needs candle history), records it, and shows it on the page. Sends Telegram only when a stop **moved** on a medium or large position. |
| Watch | every backend price cycle (about 8 s) | Checks each held coin's live price against the latest level map and its own recent moves. Alerts immediately. |

The watch skips a tick when the live price feed is more than 60 seconds old,
and does nothing until the first brief has run (about 2 minutes after a
restart).

## Position tiers

Each coin is placed in a tier by its live USD value **or** its share of the
portfolio, whichever qualifies first:

| Tier | Rule (defaults) | Alerts |
| --- | --- | --- |
| Large | ≥ $5,000 or ≥ 10% of the portfolio | Everything below, widest bands, lowest move and volume lines, "LOOK NOW" wording. Stop hit, near stop, trim hit and sharp drops are **urgent**. |
| Medium | ≥ $500 or ≥ 2% of the portfolio | Narrower bands, higher lines, "Heads up" wording. Only a stop hit is urgent. |
| Small | anything smaller | Page only, except a stop hit (urgent). |

Why these defaults: a 10% position moving 10% is a 1% hit to the whole
account, which is worth stopping for; under 2% (and under $500) a coin can
halve without changing the account much. Override with `MW_WATCH_LARGE_USD`,
`MW_WATCH_LARGE_SHARE_PCT`, `MW_WATCH_MEDIUM_USD` and
`MW_WATCH_MEDIUM_SHARE_PCT`.

## What triggers an alert

| Event | Large | Medium |
| --- | --- | --- |
| Stop hit: price at or below the stop trigger | urgent | urgent |
| Near stop: price within this % above the stop | 3% | 1.5% |
| First trim reached | urgent | yes |
| Near first trim: within this % below it | 2% | 1% |
| Sharp drop or rise over 5 or 15 minutes | 2 × normal move, floor 1.5% / 2.5% | 3 × normal move, floor 2.5% / 4% |
| Volume spike: last hour vs the hour before | 3× | 5× |

"Normal move" comes from the coin's own volatility: its hourly ATR as a share
of price, scaled to the window (`ATR% × √(minutes / 60)`). A coin that usually
swings 1% an hour alerts on a 2.5% drop in 15 minutes; one that swings 8% an
hour needs an 8% drop. The floor stops a sleepy coin from alerting on noise. A
coin with no ATR yet uses 1.5 × the floor. Sharp drops on large positions are
urgent; sharp rises never are. A coin whose levels are unavailable this cycle
is still watched for sharp moves and volume.

Volume uses the backend's candle volume cache. The watch refreshes it for up
to 20 medium and large positions every 5 minutes; a coin without volume data
is simply not checked for volume.

`MW_WATCH_SENSITIVITY` (default 1.0) scales every band and line at once: 2.0
alerts on half the move, 0.5 needs twice the move.

## Not spammy

- **Cooldown**: after an alert, the same coin and event stay quiet for 30
  minutes (`MW_WATCH_COOLDOWN_SECONDS`).
- **Escalation**: inside the cooldown a second message goes out only if things
  got materially worse, meaning the event's severity rose by 50% (deeper below
  the stop, a bigger move, more volume, or about a third closer to the stop).
  It is marked "worse than the last alert".
- **Caps**: minor alerts stop after 10 a day (`MW_WATCH_MAX_MINOR_PER_DAY`;
  the Send test message button counts here). Urgent alerts ignore that cap
  but stop after 12 an hour as a safety net (`MW_WATCH_MAX_URGENT_PER_HOUR`).
  The brief's own level-move messages stop after 6 a day
  (`MW_HOLDINGS_BRIEF_MAX_PER_DAY`).
- Every alert, sent or not, is listed on the page under **Live alerts** with
  what happened to it.

Each message gives the coin, the position's size and share, what happened,
the price, the distance to the stop and the first trim, a link to the
Portfolio page, and the "not proven to predict; no orders placed" note.

## Set up Telegram (free)

1. In Telegram, open a chat with **@BotFather**, send `/newbot`, and follow the
   prompts (a display name, then a username ending in `bot`). BotFather replies
   with a token like `123456789:AA…`. Treat it like a password.
2. Open your new bot (BotFather links it) and send it any message, for
   example `/start`. A bot can only message people who have messaged it first.
3. On the Mac, add the token to `~/moonwalking-server/deploy/homeserver/.env`
   without it appearing on screen or in shell history (zsh):

   ```sh
   cd ~/moonwalking-server
   read -rs "TOKEN?Bot token: " && printf 'MW_TELEGRAM_BOT_TOKEN=%s\n' "$TOKEN" >> deploy/homeserver/.env && unset TOKEN
   ```

4. Find your chat id. This reads only the token line of `.env`, asks Telegram
   who has messaged the bot, and prints your chat id (never the token):

   ```sh
   python3 backend/scripts/telegram_chat_id.py
   ```

   Then append the line it prints, for example:

   ```sh
   echo 'MW_TELEGRAM_CHAT_ID=123456789' >> deploy/homeserver/.env
   ```

   If it lists more than one chat, someone else found the bot; use the id that
   is yours. Messages only ever go to the one id in `.env`.

5. Restart the backend:
   `launchctl kickstart -k gui/$(id -u)/net.bhabit.moonwalking-backend`.
6. On the Portfolio page the chip reads **Telegram on · …1234**. Press **Send
   test message** to check delivery.

To pause holdings messages without removing the token, set
`MW_HOLDINGS_TELEGRAM_ENABLED=0`. To stop the watch entirely,
`MW_HOLDINGS_WATCH_ENABLED=0`; to stop the brief and the watch,
`MW_HOLDINGS_BRIEF_ENABLED=0`.

**Overlap with signal alerts.** The older signal-alert dispatcher
(`alert_delivery.py`) reads the same `MW_TELEGRAM_BOT_TOKEN` and
`MW_TELEGRAM_CHAT_ID`. It sends nothing unless `MW_ALERT_NOTIFY_ENABLED=1`,
which is off by default. If you ever turn it on, its signal alerts will arrive
in the same chat.

## Settings

| Name | Default | Meaning |
| --- | --- | --- |
| `MW_TELEGRAM_BOT_TOKEN` | — | Bot token from @BotFather |
| `MW_TELEGRAM_CHAT_ID` | — | Your chat id (from the helper script) |
| `MW_HOLDINGS_TELEGRAM_ENABLED` | `1` | `0` stops holdings messages |
| `MW_HOLDINGS_BRIEF_ENABLED` | `1` | `0` stops the brief and the watch |
| `MW_HOLDINGS_WATCH_ENABLED` | `1` | `0` stops the live watch only |
| `MW_HOLDINGS_WATCH_INTERVAL_SECONDS` | `8` | Seconds between live checks |
| `MW_HOLDINGS_BRIEF_INTERVAL_SECONDS` | `1800` | Seconds between briefs |
| `MW_WATCH_LARGE_USD` / `_SHARE_PCT` | `5000` / `10` | Large tier |
| `MW_WATCH_MEDIUM_USD` / `_SHARE_PCT` | `500` / `2` | Medium tier |
| `MW_WATCH_SENSITIVITY` | `1.0` | Scales every band and line |
| `MW_WATCH_COOLDOWN_SECONDS` | `1800` | Quiet time per coin and event |
| `MW_WATCH_MAX_MINOR_PER_DAY` | `10` | Daily cap for minor alerts |
| `MW_WATCH_MAX_URGENT_PER_HOUR` | `12` | Hourly ceiling for urgent alerts |
| `MW_HOLDINGS_BRIEF_NOTIFY_KINDS` | `stop_moved` | Brief changes that message you |
| `MW_HOLDINGS_BRIEF_MAX_PER_DAY` | `6` | Daily cap for brief messages |
| `MW_APP_BASE_URL` | `https://bhabit.net` | Base of the link in messages |
| `MW_HOLDINGS_BRIEF_DB` | `backend/data/holdings_brief.sqlite` | Where snapshots and alerts are kept |

## Freshness

The page shows when the brief was made, how long ago, and when the next one
runs. It marks the brief **Stale** and dims its values when a run was missed
(older than two intervals plus 5 minutes) or the live price feed is more than
2 minutes old. When a coin's levels can't be computed in a cycle (for example
a candle outage), the last published levels stay on the page marked "levels
from hh:mm" instead of disappearing.
