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
once. While live orders are off, the screen shows BHABIT's own estimates and
cannot place anything.

- **Rounding:** size rounds down. A trim's limit rounds up. A stop rounds up,
  unless that would reach the bid, then down. The stop's limit rounds down and
  stays at least 2 ticks under the stop. `adjustments` says when it was moved.
- **Stops the price has reached:** both steps refuse a stop at or above the live
  bid or the app's own live price (`invalid_stop_price`). When the coin's saved
  stop is already passed, the screen fills in the new level under the price and
  says so. It locks Confirm if the price reaches the previewed stop.
- **Book:** without `product_id`, the order uses the book the coin's open
  sells already rest on, then `-USD`, then `-USDC`.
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

## Deliberate omissions

There is no order cancelling or replacing, buying,
automated trading, transfer, withdrawal, or direct action links from notifications.
Protection levels, targets, and historical probabilities stay in `NOT ENOUGH
PROOF` until the comparable-event store has an adequate asset-specific sample.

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
