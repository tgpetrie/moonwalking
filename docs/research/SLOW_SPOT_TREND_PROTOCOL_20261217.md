# Slow long-only spot rules: protocol, 2026-12-17

Committed before any of these rules was run on any candle. Results go to
`SLOW_SPOT_TREND_RESULTS_20261217.md`. Research only: nothing here places,
previews or stages an order, and nothing touches the running collector.

## Question

Does a simple, slow, long-only spot rule on BTC-USD, ETH-USD and SOL-USD have
a positive edge after the costs a small Coinbase Advanced US account pays?

The 1-hour wave-C rule it would replace lost 1.40R per trade over one year,
mostly because its stops (0.6% to 3.0%) were smaller than its costs.

## Three fixed rules

Parameters are textbook values, chosen without looking at results. There is no
parameter search, and no rule may be added, dropped or adjusted after scoring.

| | R1 trend | R2 breakout | R3 pullback |
| --- | --- | --- | --- |
| Bars | Daily | Daily | 4h, with a daily filter |
| Entry signal | Close crosses from at or below to above its 200-day simple average | Close above the highest high of the prior 55 days | Latest closed daily close is above its 200-day average, and 4h RSI(14) crosses from below 30 to 30 or higher |
| Exit signal | Close below the 200-day average | Close below the lowest low of the prior 20 days | Target at +20%, or 30 days held |
| Stop below entry | The larger of 10% and 2 x ATR(20) | Same as R1 | 10% |

- RSI uses Wilder smoothing. ATR(20) is the simple mean of 20 daily true ranges.
- At a 10% stop the 2.0% round trip costs about 0.20R; a wider stop costs less.
- One position per coin per rule. Signals while that coin is held are ignored.
- Each rule is scored as its own separate account.

## Fills

- A signal is read at a bar's close and filled at the next bar's open.
- The stop is live from the entry bar. A bar that opens below the stop exits at
  that open; otherwise a low at or below the stop exits at the stop price.
- If one bar touches both the stop and the target, the stop is taken.
- A gap above the target is filled at the target, not the better open.
- A position open at the end of a scored period is closed at the last close, with
  costs, and counted.

## Costs

| Scenario | Fee per side | Slippage per side | Use |
| --- | ---: | ---: | --- |
| Taker | 0.90% | 0.10% | **Primary; decides the verdict** |
| Maker | 0.50% | 0.10% | Optimistic bound: a stop exit cannot be a maker order |
| Zero | 0 | 0 | Shows whether any signal exists before costs |

## Account, applied in time order

- $1,000 fixed equity, $10 (1R) risked per trade from fill to stop, no
  compounding, at most $250 per order. With stops of at least 10%, orders are
  at most $100, so the $250 cap should never bind.
- At most 4 open positions.
- 2R daily worst case, as in `backend/paper_decision_loop.py`: today's (UTC)
  realized net result, minus the stop risk of every open position, minus the
  candidate's stop risk, must not fall below -2R. Stop risk excludes costs,
  as it does there. In practice **at most two positions can be open at once**.
- Exits at a bar's open are processed before entries at that open. Stop and
  target exits inside a bar are booked at the end of that bar. Same-time entries
  go in the order BTC, ETH, SOL. A blocked signal is dropped, not queued.

Net R is net profit after all costs divided by $10. The same rules without the
two cross-coin caps are reported as a secondary view.

## Data and periods

- Coinbase Exchange public candles, daily and 1-hour. 4h bars are built from 1h
  bars on 00/04/08/12/16/20 UTC boundaries. Missing bars are never filled. The
  fetch ends at 2026-12-17 00:00 UTC, so every candle used is closed.
- Daily bars are cross-checked against the preserved, read-only
  `daily_panel_2022_2026`. The script stops if any overlapping close differs by
  more than 0.1%.
- **Historical test:** signals from 2017-01-01 to 2025-12-17. SOL joins once it has
  200 closed days (listed June 2021).
- **Holdout:** 2025-12-17 to 2026-12-17, scored once, starting flat, with earlier
  bars used only to warm up indicators. The script refuses to score it
  until the historical result exists, and refuses to score it twice.

The holdout is not perfectly blind. The wave replay used the same year, and
price levels from parts of it were known to the author. These coins are also
survivors picked with hindsight, which flatters every long-only result.

## Lookahead check

For every signal, and for 200 random other times per coin, all candles that had
not closed by that time are replaced with corrupted values and the signals
are recomputed. Everything up to that time must be identical. A deliberately leaky
rule must fail the same check, to prove the check works. If a real rule fails, no
result is reported.

## What is reported

- Trades, mean and total net R, win rate, 95% intervals, maximum drawdown of the
  account marked at each daily close, and time-average dollars invested.
- Intervals: a bootstrap that resamples whole entry months (10,000 draws, fixed
  seed), because the coins move together, and a Student t interval beside it.
- Comparisons over the same days:
  - cash at 0%;
  - $1,000 bought and held, split equally among coins eligible at the start, after
    one round trip of costs, with SOL also shown from its own start;
  - **matched holding**: a constant dollar amount in each coin equal to the rule's
    own average dollars in that coin, with one round trip of costs. Beating this
    is what shows timing skill rather than just owning a rising asset.
- Split by regime. Each calendar quarter is labelled by BTC's return in it: above
  +15% bull, below -15% bear, otherwise sideways. Labels use hindsight, so they
  describe results and cannot be traded. Trades go to the quarter of entry;
  account profit goes to the day it occurred.
- Results by coin, by year, and without the best three trades (a trend rule can
  depend on a few).

## Verdict, fixed now

A rule **passes** only if all of these hold under taker costs with the caps on:

1. At least 30 historical trades.
2. Historical mean net R is above zero with both interval types' lower bounds above
   zero, at 98.33% confidence (95% shared across three rules).
3. Historical profit beats matched holding.
4. Holdout mean net R is above zero.
5. Holdout profit beats matched holding.

Otherwise it **does not pass**. If its historical mean is positive but the interval
includes zero, the result is called inconclusive, not a near-pass. Twelve months
gives few trades at this speed, so the holdout can expose a failure but cannot
confirm an edge by itself. A pass would justify paper trading, not live money.
