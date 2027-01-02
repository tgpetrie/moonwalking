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

### The protective stop

Medium and large holdings share one saved stop (`active_stop`,
[holding_defense.py](../backend/holding_defense.py)). The Protect card, the
portfolio triage, the brief and the live Telegram watch all read it.

- It trails the highest price seen while held by 2.5 × the average of the last
  48 completed hourly true ranges, and never by less than 2 × the usual hourly ATR.
- It is never more than 8% below spot when set or raised. Holdings worth
  $1,000 or more and holdings in the Large alert tier also stay within about
  $120 of loss. This cap wins over the 2 ATR minimum, and the
  card and the alert say so when it does.
- It only moves up. Selling the whole position clears it.
- The support-based stop stays on the page as **Deep structure floor**.
- If 48 clean hours are missing, an existing stop is held (the cap can still
  raise it); a new one starts from 3 × hourly ATR.

The numbers are a risk rule, not a tested edge. Small holdings keep the
support-based stop.

The suggested sell limit always rests below the stop trigger, so a fast candle
can still fill it. The gap depends on what the coin trades in a day on its own
book: 0.4% from $1M up, 1.0% from $250K to $1M, and 1.5% under $250K. Unknown
volume counts as liquid. `holding_defense.stop_limit` and
`frontend/src/mvp/stopLimit.js` apply the same rule.

Stablecoins get no stop, trim or support levels and no alerts about them. Their
sharp moves and halted pairs still alert.

## Two loops

| Loop | How often | What it does |
| --- | --- | --- |
| Brief | every 30 min, on :00 and :30 | Recomputes the level map for every held coin (needs candle history), records it, and shows it on the page. Sends Telegram only when a stop **moved** on a medium or large position. |
| Watch | every backend price cycle (about 8 s) | Checks each held coin's live price against the latest level map and its own recent moves. Alerts immediately. |

The brief checks for a fresh coin quote before Telegram delivery and shows
spot and the stop's dollar and percentage distance per coin. When a stop
is more than 12% below spot, or moved less than 2%, the change stays on the
page. Tier rules and the daily cap still apply. Stop alerts also show the
dollars at risk and whether a Coinbase stop order is armed, missing or unknown.

The watch pauses price checks for quotes older than 60 seconds. After a
restart it starts within about 2 minutes, on the saved levels and beside the
first brief. If the last brief is more than 65 minutes old it waits for that
first brief, 5 minutes at most. With no brief at all there is nothing to watch
yet. Every coin in the latest brief is always in the backend's live
price set, so no held coin is left without a live price; before this, the
rotating sample of 220 coins could leave some holdings unwatched. Each brief
refreshes the candles of every held coin; page requests refresh at most 30
per request, oldest first.

**What cannot hold up a stop alert.** Briefs (balances, open orders, candles),
market movers and the clean-zone scan run on their own threads. A slow, hung or
failing Coinbase reply costs only its own detail: without open orders the alert
says "stop order status unknown". With a locked or full database the watch goes
on from the last levels it read and saves again once it can. Each failure is
counted in `watch.failures` on the owner endpoint.

## Position tiers

Each coin is placed in a tier by its live USD value **or** its share of the
portfolio, whichever qualifies first:

| Tier | Rule (defaults) | Alerts |
| --- | --- | --- |
| Large | ≥ $5,000 or ≥ 10% of the portfolio | Everything below, widest bands, lowest move and volume lines. Stop hit, near stop, trim hit and sharp drops are **urgent**. A sharp drop is always sent. |
| Medium | ≥ $500 or ≥ 2% of the portfolio | Narrower bands, higher lines. Only a stop hit is urgent. |
| Small | anything smaller | Page only: no message, unless the coin cannot be traded. `MW_WATCH_SMALL_TELEGRAM=1` sends them again. |

Why these defaults: a 10% position moving 10% is a 1% hit to the whole
account, which is worth stopping for; under 2% (and under $500) a coin can
halve without changing the account much. Override with `MW_WATCH_LARGE_USD`,
`MW_WATCH_LARGE_SHARE_PCT`, `MW_WATCH_MEDIUM_USD` and
`MW_WATCH_MEDIUM_SHARE_PCT`.

## Stop and trim alerts: structural states

Since 2026-12-21 (`MW_WATCH_PROXIMITY_MODE=state`, the default) stop and trim
alerts come from a per-coin **state**, not a flat % band, and a message goes
out only when the state changes ([holding_proximity.py](../backend/holding_proximity.py)).

```
Stop hit < Near stop < Broke support < Testing support < Above support < Near trim < Trim hit
```

Every line is measured in the coin's hourly ATR (no ATR yet: 1% is assumed).
When the support zone sits above the stop, the lines are also capped by the
room between them (`gap = support_low − stop`), so the states never overlap:

| State | Price is… |
| --- | --- |
| Stop hit | at or below the stop trigger |
| Near stop | at or below stop + min(0.5 ATR, 0.45 gap). No zone above the stop: stop + 1.5 ATR (large) or 1.2 ATR (others) |
| Broke support | at or below support_low − min(0.15 ATR, 0.25 gap) |
| Testing support | at or below support_high + 0.5 ATR |
| Near trim | at or above trim − 0.5 ATR |
| Trim hit | at or above the first trim |

Example (AMP, 2026-12-21 01:48): stop 0.00044658, support from 0.00044885,
ATR 0.6%. Broke support starts at 0.00044845 and near stop at 0.00044760, so
0.0004483 is **Broke support**, one message, instead of another "0.4% above
its stop".

**When a message is sent**

| Move | Large | Medium | Small |
| --- | --- | --- | --- |
| into Broke support | urgent | yes | — |
| into Near stop | urgent | yes, on the protective stop | — |
| into Stop hit | urgent | urgent | urgent |
| back above support after a break ("support held") | yes | — | — |
| into Near trim | yes | yes | — |
| into Trim hit | urgent | yes | yes |

Testing support shows on the page only. Staying in a state never sends again,
and re-entering the same state within the cooldown (30 min) stays quiet, so
chop on a line cannot ping twice. A stop hit has its own rule.

**When a stop hit sends again** ([holding_breach.py](../backend/holding_breach.py))

The first breach is always sent. After that the coin stays quiet until one of
these:

| Reason | Rule |
| --- | --- |
| Deeper | Price is another 2.5% or one hourly ATR below the last alert's price, whichever is less. Marked "worse than the last alert", and the next one is measured from there. One price step alone never counts unless it is worth 2.5% |
| Recovered | Price got back to 1.5% above the stop, then breached again |
| Fresh crossing | A new crossing after 45 minutes (`MW_WATCH_STOP_COOLDOWN_SECONDS`, 30 to 60 minutes). A muted crossing is never sent later on a timer |

A coin that only sits below its stop gets no reminders. An alert that did not
reach you starts no quiet time. The record is saved (`holding_breach_state`
table), so a restart does not resend.

Example (LMTS, 2026-12-24): stop $0.0126, and one price step of $0.0001 is
0.8%. $0.0124, back to $0.0127, then $0.0125 two minutes later is now one
message, not two. $0.0122 would send a second.

- Stop hit and trim hit confirm on the first tick. So does Near stop on the
  protective stop, which also skips the cooldown. Neither of that stop's alerts
  waits for the dip digest or an alert cap, except that "deeper" follow-ups
  respect the hourly ceiling.
- Every other change must be seen on at least two consecutive watch ticks
  spanning 12 s (`MW_WATCH_STATE_HOLD_SECONDS`); with the 8 s watch that is
  the third sample, about 16 s.
- Moving back toward the middle (for example Near stop up to Broke support,
  or reclaiming support) needs price to clear the line by 0.25 ATR.
- The confirmed state is saved (`holding_proximity_state` table), so a
  restart does not resend. A coin seen for the first time, including every
  coin on the first run after deploy, adopts its current state quietly; only
  a stop already hit is sent.
- The owner page shows the confirmed state as `proximity_state` and colours
  "near stop" from the same lines the watch uses.
- `MW_WATCH_PROXIMITY_MODE=legacy` restores the flat bands below. The v1/v2
  shadow comparison keeps recording with the flat bands so its numbers stay
  comparable.

Sharp moves and volume spikes are unchanged and described below.

## What an alert message says

Each holdings alert is two or three lines: what happened (the headline opens
the coin's row), then the price, the level and what is held, then, for a stop
level, whether a real Coinbase stop stands behind it. With made-up numbers:

    SOL is at or below its stop
    $94.00 now · stop $95.00 · you hold $1,000
    No Coinbase stop on this coin.

Messages arrive **without sound**, except a large holding at its stop, a coin
that cannot be traded, a disk that is filling up and a resting stop that could
not be moved.

Buttons under each alert:

- **Open SYMBOL** goes to `https://bhabit.net/app/portfolio?focus=SYMBOL`, as
  the headline does.
- **Snooze 1h / Snooze 4h** mutes that coin's alerts. Snoozed alerts are still
  recorded (`SNOOZED`) and shown on the page. A snooze never mutes a stop hit
  or a halted pair, and stop-hit messages have no Snooze button. Open snoozes
  show as `watch.snoozes` on the owner payload.
- Only presses from `MW_TELEGRAM_CHAT_ID` count, and only from the owner: in a
  private chat that is the chat itself; in a group set
  `MW_TELEGRAM_OWNER_USER_ID`. Anyone else gets "Not allowed". The server asks
  Telegram for button presses only (`getUpdates` with `callback_query`), never
  for ordinary messages.
- Only one server may poll a bot token. Set `MW_TELEGRAM_BUTTONS=0` on any other
  backend that shares the token (a dev backend on the PC), or Telegram answers
  409 and the buttons stop working.

## Correlated dips: one digest

When three or more holdings enter a downside warning (`support_broken`,
`near_stop`, `sharp_drop` or `stop_hit`) inside 15 minutes, the watch sends one
**PORTFOLIO DIP** message instead of one per coin (`backend/holding_digest.py`):

- It lists every coin in the window with its state, 15-minute move and distance
  to the stop, plus BTC and ETH over 15 minutes and 1 hour and a one-line read:
  "Market-wide: BTC is falling with your coins" or "BTC is flat: this is your
  coins, not the market".
- Further dips in the window edit that same message (an edit does not ping the
  phone) and each coin's own message is held back (`DIGEST_BUNDLED`, linked by
  `bundled_into_alert_id`; the coin's cooldown still starts).
- A mid-sized holding's sharp drop neither opens nor joins a digest once the
  owner's limit on sharp drops is used up. Every new digest message that brings
  one to the phone takes one of that limit, also when Telegram refused an edit.
  An edit takes none.
- A large holding's sharp drop sends the digest again instead, so it reaches the
  phone: once for each coin, then at most once per 30 minutes for all of them.
  That takes none of the limit.
- A stop hit always goes out on its own as well, immediately. If every coin in
  the window was a stop hit, no digest is added on top until another warning is
  held back.
- The first two coins are sent on their own: nothing can know a third is coming
  without delaying them. The digest names them ("Already sent on its own").
- The digest closes after 15 quiet minutes. It lives in memory, so a restart in
  the middle of a sell-off starts a new count. The open digest shows as
  `watch.dip_digest` on the owner `/api/holdings-brief` payload.

## Legacy flat bands and the other triggers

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

Volume uses the backend's candle volume cache. The watch refreshes it for up to 20
medium and large positions by default every 5 minutes; a coin without volume data
is simply not checked for volume.

`MW_WATCH_SENSITIVITY` (default 1.0) scales every band and line at once: 2.0
alerts on half the move, 0.5 needs twice the move.

## Not spammy

- **Cooldown**: after an alert, the same coin and event stay quiet for 30
  minutes (`MW_WATCH_COOLDOWN_SECONDS`). Stop hits follow the rule above
  instead.
- **Escalation**: inside the cooldown a second message goes out only if things
  got materially worse, meaning the event's severity rose by 50% (deeper below
  the stop, a bigger move, more volume, or about a third closer to the stop).
  It is marked "worse than the last alert".
- **Caps**: minor alerts stop after 10 a day (`MW_WATCH_MAX_MINOR_PER_DAY`;
  the Send test message button counts here). Sharp rises and sharp drops each
  have a limit of their own, set by the owner (next section), and do not count
  toward the 10: sharing that limit, they nearly always came after it was used
  up. Urgent alerts ignore all of these but stop after 12 an hour as a safety
  net (`MW_WATCH_MAX_URGENT_PER_HOUR`).
  The brief's own level-move messages stop after 6 a day
  (`MW_HOLDINGS_BRIEF_MAX_PER_DAY`).
- **Never held back**: a large holding's sharp drop ignores every limit here,
  the hourly one included, and is never tucked into an older news message. The
  cooldown and the dip digest above still keep repeats down. Only snoozing the
  coin silences it.
- Every alert, sent or not, is listed on the page under **Live alerts** with
  what happened to it.

Each message gives the coin, the position's size and share, what happened,
the price, the distance to the stop and the first trim, a link to the
Portfolio page, and the "not proven to predict; no orders placed" note.

## The owner's two limits

**My limits** on the Alerts page sets the most sharp rises and the most sharp
drops sent in any 24 hours (`backend/holding_limits.py`). 0 means none. They
decide what is sent, never what the page lists.

- Saved in the alerts' own database, in `holding_phone_limits`, so they survive
  a restart and a release. They are read for every message: a change works from
  the next alert.
- Until a number is saved, the server setting counts
  (`MW_WATCH_MAX_RISE_PER_DAY`, `MW_WATCH_MAX_DROP_PER_DAY`), or else 3 rises
  and 8 drops.
- While the database can't be read, the last numbers read stay in use and the
  page says so. If none was read since the start, these messages are held back.
  Stop hits, coins that cannot be sold and a large holding's sharp drop still go
  out.
- `GET /api/holdings-brief/alert-limits` shows them and `PATCH` saves one or
  both (`{"sharp_rise": 3, "sharp_drop": 8}`), for the owner only. Anything but a
  whole number from 0 to 200 is refused and changes nothing.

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
| `MW_MOVING_STOPS_ENABLED` | `1` | `0` stops moving stops and their message (see `PORTFOLIO_MODE.md`) |
| `MW_HOLDINGS_WATCH_ENABLED` | `1` | `0` stops the live watch only |
| `MW_HOLDINGS_WATCH_INTERVAL_SECONDS` | `8` | Seconds between live checks |
| `MW_HOLDINGS_BRIEF_INTERVAL_SECONDS` | `1800` | Seconds between briefs |
| `MW_WATCH_LARGE_USD` / `_SHARE_PCT` | `5000` / `10` | Large tier |
| `MW_WATCH_MEDIUM_USD` / `_SHARE_PCT` | `500` / `2` | Medium tier |
| `MW_WATCH_SENSITIVITY` | `1.0` | Scales every band and line |
| `MW_WATCH_PROXIMITY_MODE` | `state` | `legacy` restores flat % stop/trim bands and timer repeats |
| `MW_WATCH_STATE_HOLD_SECONDS` | `12` | How long a new state must hold (two ticks minimum) |
| `MW_WATCH_DIGEST_ENABLED` | `1` | `0` sends every coin on its own again |
| `MW_TELEGRAM_BUTTONS` | `1` | `0` drops Open/Snooze buttons and stops polling the bot for presses |
| `MW_TELEGRAM_OWNER_USER_ID` | unset | Group chats only: the Telegram user id allowed to press Snooze |
| `MW_WATCH_DIGEST_MIN_COINS` | `3` | Coins in the window that open a dip digest |
| `MW_WATCH_DIGEST_WINDOW_SECONDS` | `900` | Rolling window for counting dips; the digest closes after this much quiet |
| `MW_WATCH_COOLDOWN_SECONDS` | `1800` | Quiet time per coin and event, except stop hits |
| `MW_WATCH_STOP_COOLDOWN_SECONDS` | `2700` | Quiet time after a stop hit, between `1800` and `3600` |
| `MW_WATCH_MAX_MINOR_PER_DAY` | `10` | Daily cap for minor alerts other than sharp moves |
| `MW_WATCH_MAX_RISE_PER_DAY` | `3` | Daily limit for sharp-rise messages until the owner saves one on the Alerts page |
| `MW_WATCH_MAX_DROP_PER_DAY` | `8` | The same for sharp drops, except on large holdings |
| `MW_WATCH_MAX_URGENT_PER_HOUR` | `12` | Hourly ceiling for urgent alerts, except a large holding's sharp drop |
| `MW_HOLDINGS_BRIEF_NOTIFY_KINDS` | `stop_moved` | Brief changes that message you |
| `MW_HOLDINGS_BRIEF_MAX_PER_DAY` | `6` | Daily cap for brief messages |
| `MW_ALERT_CAP_RESET_TS` | unset | Epoch seconds. Every Telegram cap (brief per day, minor per day, urgent per hour, news) counts only sends after this moment. Restarts spent caps without deleting rows; harmless once 24 h have passed. |
| `MW_HOLDINGS_BRIEF_CARRY_MAX_SECONDS` | `7200` | How long a coin keeps its last levels when a cycle can't compute them |
| `MW_PRICE_HELD_COINS` | `1` | `0` stops adding held coins to the live price set |
| `MW_HELD_PRICE_REFRESH_ENABLED` | `1` | `0` stops the held coins' own price refresh (see Freshness) |
| `MW_APP_BASE_URL` | `https://bhabit.net` | Base of the link in messages |
| `MW_HOLDINGS_BRIEF_DB` | `backend/data/holdings_brief.sqlite` | Where snapshots and alerts are kept |

## Freshness

The page shows when the brief was made, how long ago, and when the next one
runs. It marks the brief **Stale** and dims its values when a run was missed
(older than two intervals plus 5 minutes) or no held coin has a price from the
last 60 seconds. When a coin's levels can't be computed in a cycle (for example
a candle outage), the last published levels stay on the page marked "levels
from hh:mm" instead of disappearing. They take the current price, and they
are dropped after two hours (`MW_HOLDINGS_BRIEF_CARRY_MAX_SECONDS`), so the
watch never alerts on old stops.

**Held coins have their own price refresh.** The shared price round prices every
coin and then builds the board on the same thread, so it can run late. Every 10
seconds a separate thread looks for held coins whose newest price is over 25
seconds old and asks Coinbase's public market list for just those, USD pair
first, then USDC. It needs no page view, balance sync or trading key. It is off
when `COINBASE_BATCH_PRICES=0`, which turns that list off everywhere. The page,
the watch, the brief and the order preview all use each coin's newest price,
whichever request got it.

| Row | Meaning |
| --- | --- |
| `LIVE` | This coin's own newest price is at most 60 seconds old |
| `STALE_FEED` | It is older. Distances are hidden until it recovers |
| `NO_MARKET` | Coinbase has no open USD or USDC pair for it (often delisted dust). Asked about once a minute; it never makes other coins or the feed stale |
| `PAIR_HALTED` | Coinbase's status feed says its USD pair is halted, and there is no live price from its USDC pair. An order on a halted pair is always refused |

The page header has a clock for each: **Prices** (the held coins' newest live
price), **Balances** (the last Coinbase sync; the page re-reads it every 10
minutes while the tab is visible) and, only when late, **Levels**.

## A stop the price has already passed

A held stop only moves up, so once the price falls through it the saved level is
at or above spot, where Coinbase refuses a sell stop. No screen or message offers
it as an order then. Both show a new stop and limit under the live price: the stop
a new position would get now, and at least 0.4% or one price step under it,
whichever is more. The screens show only that. Messages also name the old level:
**Stop already breached ($X passed)**. Without a live price there is only the
saved level, with no stop/limit pair. The saved level itself does not change, and
alerts still use it. The rule lives in
[stopGuard.js](../frontend/src/mvp/stopGuard.js) and in `next_stop` in
[holding_defense.py](../backend/holding_defense.py), held to one table of cases.

## Shared watch and experimental comparisons

Audit baseline 44e18ce4. A new available brief replaces the previous v1
threshold. Only unavailable plans carry forward. With support 97, no band_low
and resistance 109, build_sell_plan returns 95 at price 100 and ATR 2, then
90.20 at price 95.20 and ATR 2.50. The fallback uses price minus ATR as
support before applying the buffer. The synthetic v2 case holds 95. No Mac
snapshots were available to estimate frequency or outcomes.

The owner panel polls every eight seconds. A quote aged exactly 60 seconds
is valid. Each row distinguishes a stale feed from an explicit non-online
product status. Stale prices are historical. New brief transitions use the
watch bands multiplied by sensitivity. Historical change rows remain as
recorded. Both views use the brief quantity and portfolio denominator.

- SELL_LEVELS_MODE defaults to shadow. v1 disables v2 evaluation. shadow
  records both with v1 active. v2 selects the ratchet once seeded and falls
  back to the brief before then. Keep shadow until results are reviewed.
  The trailing distance is 2.5 hourly ATR or 2 in breakout. The first
  projected breakout target remains fixed during a breakout so it can be
  reached. A 25% unit increase resets the floor. To request a local reset
  from the backend Python environment, call
  holding_levels.reset_floor(holdings_brief.get_store(), "SOL") after importing
  both modules. This deletes the tracking row and the next seeded tick
  starts over. V2 batches upward changes of at least 1% per tick and uses
  one STOP_HIT per breach episode. Both v2 modes freeze the breached floor.
  One continuation is allowed on the first subsequent limit crossing or a
  further half ATR decline from the hit. A live one follows the stop hit rule
  above. Reclaiming the stop by a quarter
  ATR rearms it. After two consecutive hourly closes below the stop since
  breach, a still-underwater holding starts a new episode with the live
  high-water mark and the lower of support and price minus one ATR.
  The panel distinguishes shadow and active breaches. Finalized shadow
  alerts and their outcome records expire after 14 days.
- COINBASE_WS_ENABLED defaults off. The REST backfill for shadow and v2
  runs in the background. It requires 50 contiguous closed hourly bars.
  The REST seed covers 36 completed five-minute intervals and the current
  bucket. Missing trades within the successfully seeded window count as
  zero. Two sets of 12 closed buckets are compared. Missing
  history leaves the previous volume path available. V2 uses the larger
  of previous volume and the 24-hour median when both are available.
  VOLUME_FEED_MODE=v2 explicitly opts into this volume rule without
  changing the active stop. Otherwise v1 and shadow retain the existing
  live ratios and 20-position refresh limit. The last status persists
  until a new delta or disconnect. The owner endpoint exposes watch.failures
  counters. Warning logs are limited to one per category per five minutes.
- The five new tables are additive. Outcomes use the first valid price
  within 30 seconds after each horizon. Missed observations stay null.
  Only the owner endpoint reads the recent comparison list. Chat IDs
  are excluded from it. Monitor SQLite size during observation.
- TELEGRAM_TOPIC_STOPS_ID, TELEGRAM_TOPIC_TRIMS_ID, TELEGRAM_TOPIC_MACRO_ID
  and TELEGRAM_TOPIC_DIGEST_ID are optional positive topic numbers for
  a configured supergroup. General (1) is omitted. Topic errors fall back
  to General once. Telegram 429 responses schedule a background retry.
  Queued messages reserve capacity but are not confirmed deliveries.
  The watch keeps a process-local cooldown and cap ledger and retries
  failed SQLite transactions without resending. Pending writes and retries
  cannot survive a restart.
  Leave the separate legacy signal dispatcher off.
- MARKET_ALERTS_MODE and SOCIAL_ALERTS_MODE default to shadow. Explicit
  active allows eligible deliveries. Only delivered high-impact external
  alerts can absorb correlated moves and volume during their first 90
  seconds. Stop and halt messages bypass grouping. A failed edit falls
  back to ordinary delivery. Noncritical external delivery budget is eight
  per rolling day. The urgent budget includes sent holdings alerts.
- Optional adapters use SEC_USER_AGENT (include contact), TREE_NEWS_WS_KEY,
  BWENEWS_WS_ENABLED=true, ALPACA_API_KEY with ALPACA_API_SECRET, and
  KRAKEN_WS_ENABLED=true with Coinbase WS. Exchange monitoring needs actual
  USD pairs on both venues. Headlines are conservatively filtered and never
  automatically corroborated by matching price movement. News relay items
  remain unverified. This is not automatic cross-wire story matching.
- NEYNAR_API_KEY enables 15-minute cooldown searches. NEYNAR_VETTED_FIDS
  is a comma-separated author allowlist. Single posts remain page only.
  Empty results require recent wire and SEC coverage before editing a
  Telegram message. TwitterAPI.io announced permanent closure on December
  19, 2026 and is disabled. Social scoring requires 28 observed same-hour
  samples. The experimental score is a sample standard deviation score
  from triggered searches with a floor of one author. It is subject to
  selection bias and lacks continuous coverage and sentiment validation.
  Do not use it to infer causation.
- Run python -m unittest discover -s backend/tests -p test_alert_pipeline.py
  from the repository root. These are offline fixtures. Verify live adapter
  payloads, rate limits, UI behavior and queue latency on a staging server
  before enabling delivery. No live keys or real sends are needed for tests.
