# BHABIT Portfolio Mode

Portfolio Mode turns the authenticated member area into a private, view-only trading cockpit without granting BHABIT authority to trade or move funds.

## Stage 1 contract

- Route: `GET /api/portfolio`
- Authentication: existing BHABIT session cookie
- Ownership: `COINBASE_PORTFOLIO_OWNER_EMAIL` must match the signed-in account
- Coinbase permissions: View is required. Transfer is always refused. Trade is refused unless `ENABLE_LIVE_COINBASE_ORDERS=true`
- Data: balances, held funds, fills, open-order visibility, current valuation, allocation, and honestly bounded cost basis
- Cache: short live cache with bounded last-good stale fallback

The API never returns the Coinbase key name or private key. The frontend never calls a private Coinbase endpoint directly.

## Server secrets

Set these as encrypted Railway variables or in a local ignored `.env` file:

```dotenv
COINBASE_PORTFOLIO_OWNER_EMAIL=you@example.com
COINBASE_API_KEY_NAME=organizations/.../apiKeys/...
COINBASE_API_KEY_SECRET=<encrypted Railway secret>
```

For first enrollment, create and verify the owner account on a backend accessible only to you before setting the owner email. Public signup rejects the configured owner address. Provision a strong SECRET_KEY before exposing the backend.

Create a portfolio-specific Coinbase CDP API key with View only. Do not enable Trade, Transfer, or Withdrawal for Stage 1. Never paste the private key into chat, commit it, or expose it through a `VITE_` variable.

The backend uses Coinbase App JWT authentication and scopes all account data to the portfolio attached to that key.

## Cost-basis truth

Advanced Trade fills can reconstruct the weighted cost of quantities covered by those fills. If the current quantity exceeds the fill-covered quantity, BHABIT marks the difference as transferred-in or otherwise unverified. Summary P&L includes only holdings with complete cost basis and labels the coverage percentage.

## Live orders (owner only, off by default)

`backend/coinbase_orders.py` is the only module that can send an order. It
supports sells of held coins: `trim` (a limit above the market) and `protect`
(a stop-limit below it). To turn it on, set all of these on the backend:

```dotenv
ENABLE_LIVE_COINBASE_ORDERS=true
ACCOUNT_OWNER_EMAIL=you@example.com   # must equal COINBASE_PORTFOLIO_OWNER_EMAIL
```

and use a key with View and Trade, never Transfer. The paper exit collector
still requires a View-only key.

1. `POST /api/portfolio/orders/preview` with `symbol`, `intent`, `base_size`,
   `limit_price` and, for `protect`, `stop_price`. `product_id` is optional
   and picks the `-USD` or `-USDC` book. The answer has the fee, net proceeds
   at the limit price, `balance`, warnings, `preview_id` and `client_order_id`.
2. `POST /api/portfolio/orders/submit` with that `preview_id` and
   `client_order_id` within 30 seconds. All checks run again. Repeating the
   call returns the first result; it never places a second order.

Both steps refuse stale or halted prices and books that cannot take the order.

On the Portfolio page, `Preview on Coinbase` appears on a holding's row and in
its Position Playbook when the label is `Set stop`, `No CB stop`, `Partial stop`
or `Trim` (`orderAction` in `frontend/src/mvp/postureResolver.js`). It opens the
order screen (`frontend/src/mvp/OrderPreviewModal.jsx`) filled in from that
coin's own levels: a stop-limit for everything that is free to sell, or a trim
of 25% (less if less is free). Once price is past the trim target, the limit
rests 0.1% above the live price, because a limit at the target would sell at
once.

The screen asks one thing at a time: what to do, how much of the coin, and how
far it may fall before it sells (a slider, see "The stop slider"). Under that it
says what the order does: the least it leaves, the price to buy the same coins
back at, and one sentence in plain words. Fees, limit and past prices are folded
away. While live orders are off it shows BHABIT's own estimates, which follow
the live price, and cannot place anything.

- **Buy the same back at:** on every sale, the highest price of one coin at which
  the money from it buys the same coins again, with the fee paid both times:
  `limit x (1 - fee) / (1 + fee)`, rounded down. Selling at $790 with a fee of
  0.6% needs $780.57 or lower. It counts from the limit, because a stop can sell
  that low, and is worked out in the page (`buyBackPrice` in
  `frontend/src/mvp/portfolioPlan.js`).
- **The fee** is what Coinbase charges this account when an order fills at once
  (`fee_rate` in the portfolio, `taker_fee_rate` at Coinbase). When it cannot be
  read, 0.6% is used and called an estimate. Once Coinbase has previewed an
  order, its own fee counts for the sale. Buying back always counts the higher
  of the two.
- **Rounding:** size rounds down. A trim's limit rounds up. A stop rounds up,
  unless that would reach the bid, then down. The stop's limit rounds down and
  stays at least 2 ticks under the stop. `adjustments` says when it was moved.
- **Stops the price has reached:** both steps refuse a stop at or above the live
  bid or the app's own live price (`invalid_stop_price`). When the coin's saved
  stop is already passed, the screen goes by the new level under the price and
  leaves the old one out. It locks Confirm if the price reaches the previewed
  stop.
- **Book:** without `product_id`, the order uses the book the coin's open
  sells already rest on, then `-USD`, then `-USDC`.
- **Quiet coins:** a Coinbase quote carries the time its book last changed. One
  older than a minute is used, up to 30 minutes, only when BTC-USD in the same
  answer changed within the last minute.
- **Locked coins:** `balance` splits the holding into free and locked, with
  each open sell order. Asking for more than the free part is `balance_locked`.
- **Lost answers:** if Coinbase does not answer a submit, the backend looks for
  the order by `client_order_id`. If it still cannot tell, the answer is
  `order_outcome_unknown`. Submit the same preview again to check or finish it.
  New previews of that coin are refused (`order_unresolved`) until it settles.
- **One at a time:** sending an order voids the other open previews of that
  coin (`preview_superseded`).

Previews live in process memory, so the backend must stay at one worker. A
restart also forgets an order whose outcome is unknown: check open orders on
Coinbase before placing another.

### Stop tiers

The owner picks how far from the price a stop starts, on a slider. These four are
places on it, and in between it goes by the name of the nearest. Where it is left
for many coins is remembered on that device, and single orders start there too.
One rule makes all four, from the coin's *room*: 2x its 14-hour ATR or 2.5x its
48-hour ATR, whichever is wider (`tier_stops` in `backend/holding_defense.py`,
`tierStops` in `frontend/src/mvp/stopGuard.js`).

- **Conservative:** 1.6x the room, with loss caps 1.6x as wide. Never closer
  than Normal.
- **Normal:** the coin's published stop, or a new one under the price once that
  has been passed.
- **Aggressive:** halfway between Normal and Very aggressive.
- **Very aggressive:** 0.4x the room, and at least 0.4% under the price. Never
  further than Normal.

How often stops like these were hit when they were placed once and left alone:

| Tier | Typical distance | Hit within 8 hours | 24 hours | 3 days | 7 days | Price back up within a day of the hit | Price lower a day after the hit |
|---|---|---|---|---|---|---|---|
| Conservative | 5.7% | 6% | 21% | 46% | 65% | 26% | 49% |
| Normal | 3.2% | 21% | 45% | 68% | 81% | 48% | 51% |
| Aggressive | 2.3% | 32% | 58% | 76% | 86% | 59% | 51% |
| Very aggressive | 1.4% | 52% | 72% | 85% | 92% | 72% | 52% |

This is about a year of hourly candles: 116,525 test positions of $1,800 in 403 coins
(`scripts/calibration/resting_tiers.py`). "Back up" means at the price the stop
was placed at. No tier picks better moments to sell: a day after the hit, price
was lower about half the time with each of them. A tight stop is sold out by
ordinary dips more often. A wide one loses more when the drop goes on. A coin
whose saved stop is already near the price is hit more often than this. Its row
in the sweep says so.

### Stops on many coins at once

`Set stops` on the Portfolio page lists every held coin with the stop it would
get, what that leaves and the price to buy back at, or why it gets none. Each
coin has a `Confirm` button, and `Confirm all` places the rest in one go
(`frontend/src/mvp/StopSweepModal.jsx`, `backend/stop_sweep.py`). `Adjust` gives a
coin a stop of its own, or leaves it out of `Confirm all`. A stop so close that it
could sell right away is left out as well, and can still be confirmed on its own.

1. `POST /api/portfolio/stops/plan` reads the account and works out every stop
   each coin can get, from Conservative to as close as a stop may start
   (`rungs`). It sends nothing, works while live orders are off, and is good for
   3 minutes.
2. `POST /api/portfolio/stops/start` with `plan_id` and
   `coins: [{symbol, rung}]` places exactly the prices and sizes of that plan,
   the biggest coin first. `moving: true` lets a stop follow the price up once
   it is placed. More coins of the same plan join its run, also after that has
   finished. Each coin of a plan is tried once, so asking twice places one order.
3. `GET /api/portfolio/stops/status` follows the run.
   `POST /api/portfolio/stops/halt` stops it after the order on its way.

- **It runs on the server**, one coin after the other, each through the preview
  and submit checks above. Closing the page or locking the phone changes nothing.
- **A run never touches an order that already rests there.** A coin with stops
  on 95% of it is left out. One that is partly covered gets a stop for the part
  that is free.
- **A coin whose price reached its new stop** in the meantime is reported and
  not placed. The others go on. Three refusals in a row, a lost permission or
  15 minutes end the run.
- **Lost answers** are looked up at the end by `client_order_id` and never sent
  again.
- **A restart** ends the run. The next plan starts from the stops that really
  rest on Coinbase, so no coin gets a second one.

### The stop slider

One slider sets every stop of the sweep, and each coin can get one of its own. A
single order has the same one (`frontend/src/mvp/StopPicker.jsx`,
`StopScale.jsx`, `stopScale.js`). Its name and numbers change as it moves.

- **Where it can stop:** at the four tiers and at even steps between them, up to
  as close as a stop may start (`stop_ladder` in `backend/holding_defense.py`). A
  sweep uses the stops the server sent. A single order works them out in the page
  by the same rule (`stopLadder` in `frontend/src/mvp/stopGuard.js`), and the
  server checks the one it gets.
- **What it asks for:** nothing in a sweep. A single order asks Coinbase for a new
  preview once the slider has been still for 0.4 seconds, and not at all while
  live orders are off.

- **You keep at least:** size times the limit price, less the fee Coinbase
  charges this account when a stop sells. A filled stop never sells under its
  limit. If price falls right past the limit, it may not sell at all.
- **Normal hour:** how far the coin moves in one (its hourly ATR). An ordinary
  dip can hit a closer stop.
- **Buy the same back at:** see above. In the list it is a column of its own.
- **Fees:** the fee twice plus the spread, so what selling and buying the same
  coins back costs. When a closer stop is hit and price returns, that costs more
  than the dip.
- **You paid:** from where on a sale brings back what the coin cost, after the
  fee. Only where the cost of the whole holding is known.
- **Hit within 8 hours, back up within a day:** from the coin's own last 25 days
  of hourly candles (`backend/stop_history.py`,
  `POST /api/portfolio/stops/history`, 6 coins at a time). For every hour: had a
  stop been put this far under the price, would it have been hit within 8 hours,
  and was price back within a day of that? Coins with less than about 8 days of
  prices show none. It says what happened, not what will.

With many coins the lines mark where most of the stops are closer than their
coin's own number.

### Stops that move up

A stop on Coinbase stays where it was put. The owner can let one follow its coin
up, when placing it or later under `Stops you already have on Coinbase`
(`backend/moving_stops.py`, `frontend/src/mvp/RestingStops.jsx`).

- **When it moves:** only after an hour has closed high enough, never on a tick.
  It keeps the distance it started with, under the highest hourly close since
  then. It moves once it can go up by a fifth of that distance: a stop 5% under
  its high moves for every 1%. It never moves down.
- **When price has fallen back** to where the stop would go before it could
  move, the distance counts from the current price instead.
- **How it moves:** with Coinbase's edit order call, on the order that rests
  there. Nothing is cancelled or placed, and the size stays the same. The limit
  goes up with the stop, by at least one price step. If Coinbase refuses, the old
  stop stays. After a lost answer the server reads the order before it does
  anything else.
- **Practice:** while live orders are off, a switch sends nothing and shows where
  the stop would be. Practice never turns into a live stop, nor back.
- **When it stops moving:** at once when Coinbase does not let that order be
  changed (any more), when it was changed on Coinbase, when live orders are
  switched off, or when the key has no Trade. Otherwise after three refusals in a
  row, or when it could not be checked or moved for a day, whatever the reason.
  The stop stays, and the owner gets one Telegram message (topic `STOPS`). It is
  sent again until it gets through.
- **Which stops can:** plain good-till-cancelled stop-limits. Switching one on
  first asks Coinbase's edit preview, which changes nothing.

`GET /api/portfolio/stops/moving` lists them. `POST .../moving/on` takes
`order_id` and `live`, `POST .../moving/off` takes `order_id` or `all: true`.
They are kept in the holdings database, so a restart goes on where it was.
`MW_MOVING_STOPS_ENABLED=0` switches the whole thing off.

**Not proven yet:** no real stop-limit has been moved this way. Coinbase's
reference lets an edit set the stop price of a stop order, while the help text in
its Python library still says that only limit orders can be edited. Its edit
preview needs no more than View, so it can be asked about one resting stop before
a key with Trade exists. Otherwise the first small order shows it.

Coinbase also limits how often one order can be changed and does not say how
often. In the prices below at most 10% of the stops moved more than five times
before they sold, and 1% more than ten times.

The same 116,525 test positions as above, each held for up to 7 days
(`scripts/calibration/moving_tiers.py`). Each cell has the stop left alone, then
the one that moved. The second column counts the stops that were hit, the first
and third all positions. The last is the average number of moves until the stop
sold or the week was over:

| Tier | Hit within 7 days | Price back above its high within a day of the hit | Sold for more than it cost, after fees | Moves |
|---|---|---|---|---|
| Conservative | 65%, 94% | 12%, 18% | 0%, 22% | 2.3 |
| Normal | 81%, 100% | 25%, 37% | 0%, 20% | 2.0 |
| Aggressive | 86%, 100% | 33%, 48% | 0%, 18% | 1.8 |
| Very aggressive | 92%, 100% | 46%, 62% | 0%, 15% | 1.4 |

What moving added, with the range that covers 95% of the chance in it:

| Tier | Per $1,800 position | Timing | Timing, over $1M a day | Timing, second half-year |
|---|---|---|---|---|
| Conservative | +$9.57 (-1.33 to +20.02) | +0.41% (+0.19 to +0.64) | +0.22% (-0.09 to +0.53) | +0.29% (+0.01 to +0.57) |
| Normal | +$8.09 (-2.04 to +17.29) | +0.33% (+0.12 to +0.57) | +0.26% (-0.02 to +0.54) | +0.20% (-0.06 to +0.47) |
| Aggressive | +$7.20 (-1.15 to +14.85) | +0.28% (+0.09 to +0.50) | +0.22% (-0.04 to +0.50) | +0.20% (-0.05 to +0.46) |
| Very aggressive | +$6.04 (-0.50 to +12.07) | +0.26% (+0.09 to +0.43) | +0.23% (+0.01 to +0.46) | +0.18% (-0.04 to +0.41) |

"Timing" compares each sale with selling the same position at a random moment, so
merely being out of a falling market earns nothing. Moving did as well as leaving
stops alone, or slightly better, and the dollar difference is not clear of
chance. It is smaller in the biggest coins and in the second half-year. A moved
stop nearly always sells within a week, and more often just before price comes
back. This is one year of past prices, not a forecast.

## Deliberate omissions

There is no order cancelling, buying, transfer, withdrawal, or direct action
links from notifications. The only order that changes without a click is a stop
the owner let move up. Protection levels, targets, and historical probabilities
stay in `NOT ENOUGH PROOF` until the comparable-event store has an adequate
asset-specific sample.

The separate owner-only paper execution controls store local modes and paper
tickets in SQLite (`MW_PAPER_EXECUTION_DB` can override the default location).
Their Coinbase-shaped payloads are generated locally and never sent to Coinbase.
Guardian only auto-approves defenses whose size is covered by a fresh owner
portfolio snapshot; browser-provided holding flags are not verification.
Autonomous paper tickets use owner-scoped paper positions, approved-but-unfilled
buy reservations, UTC-day realized R, and fresh catalyst plus 15m/1h/4h structure.
Missing required feeds or structure block approval. Paper buy fills and full
closes are explicitly recorded by the owner at specified prices; approved
orders are not fills. Realized R is (exit price - fill price) divided by
(fill price - original stop-limit price), with no fees or slippage simulated.
Recording a fill or close does not contact Coinbase. Fill prices must be at or
below the buy limit and above the stop. Partial fills and exits are not modeled.

The Cycle chart reads up to three years of closed daily public Coinbase candles
and complete Monday–Sunday UTC weekly aggregates. History is cached locally
through the current UTC day (`MW_CYCLE_HISTORY_DB` overrides its location).
Range levels use the latest closed daily price. Fib levels are retracements
down from the observed high, and historical shelves group daily highs and lows
into 2% price bands with at least three touches, ranked by touches and volume.
Coverage and missing-day counts describe the actual observed window; short
listing histories are not labeled multi-year.

## Later stages

1. Extend paper simulations with fees, partial fills and portfolio-aware risk inputs.
2. Grade paper outcomes and expose calibrated ranges only when samples are adequate.
3. Consider capped auto-trading only in a separate funded portfolio with a kill switch and complete audit trail.
