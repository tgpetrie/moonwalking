# Slow long-only spot rules: results, 2026-12-17

**Closed. Don't tune these rules on this data. Any new or adjusted rule needs data after 2026-12-17.**

**No rule passes.** None of the three showed an edge that can be told apart from
luck, and all three lost money in the 12-month holdout. Nothing here supports
live trading, or replacing the current paper rule with one of these.

Protocol, committed first: [SLOW_SPOT_TREND_PROTOCOL_20261217.md](SLOW_SPOT_TREND_PROTOCOL_20261217.md).
**R3's account result was not independently recalculated.** Separately written code
reproduced every R1 and R2 trade. For R3 (the 4h pullback), only the entry signals
have an independent check; its trades, net R, profit and drawdown come from the main
script alone.

Full output: [HISTORICAL.json](results/slow_spot_trend_20261217/HISTORICAL.json),
[HOLDOUT.json](results/slow_spot_trend_20261217/HOLDOUT.json).

## Verdict

Taker costs (0.90% fee plus 0.10% slippage per side), account caps on.

| Test fixed in advance | R1 trend (200-day average) | R2 breakout (55/20-day) | R3 pullback (4h) |
| --- | --- | --- | --- |
| At least 30 historical trades | Yes, 73 | Yes, 53 | Yes, 130 |
| Historical interval above zero | **No** | **No** | **No** |
| Historical profit beats matched holding | **No** | **No** | **No** |
| Holdout mean net R above zero | **No** | **No** | **No** |
| Holdout beats matched holding | Yes | Yes | **No** |
| Result | Does not pass; inconclusive | Does not pass; inconclusive | Does not pass; losing rule |

"Matched holding" means simply keeping the rule's own average dollars in each
coin the whole time. "Inconclusive" is the protocol's word for a positive
historical average whose interval includes zero. It is not a near-pass.

## Net R per trade

One R is $10, the loss from entry to stop before costs.

| Period and costs | R1 trend | R2 breakout | R3 pullback |
| --- | ---: | ---: | ---: |
| **Historical, 2017-01-01 to 2025-12-17** | | | |
| Taker (primary) | +1.97 | +2.16 | -0.33 |
| 95% interval, month bootstrap | -0.25 to +5.02 | +0.44 to +4.56 | -0.57 to -0.06 |
| 95% interval, Student t | -0.37 to +4.31 | +0.08 to +4.23 | -0.55 to -0.12 |
| 98.33% interval, Student t (verdict) | -0.91 to +4.84 | -0.41 to +4.72 | -0.60 to -0.07 |
| Maker, optimistic | +2.04 | +2.24 | -0.26 |
| Zero cost | +2.16 | +2.37 | -0.08 |
| Taker, without the best 3 trades | +0.01 | +0.55 | -0.38 |
| Share of trades that won | 18% | 43% | 31% |
| **Holdout, 2025-12-17 to 2026-12-17** | | | |
| Trades | 2 | 6 | 6 |
| Taker (primary) | -0.33 | -0.57 | -0.40 |
| 95% interval, Student t | -5.74 to +5.08 | -1.35 to +0.22 | -1.74 to +0.94 |
| Maker, optimistic | -0.25 | -0.49 | -0.32 |
| Zero cost | -0.13 | -0.37 | -0.21 |

## Returns on the $1,000 account

| | R1 trend | R2 breakout | R3 pullback | Bought and held | Cash |
| --- | ---: | ---: | ---: | ---: | ---: |
| Historical net | +$1,435 | +$1,143 | -$435 | +22,113% (BTC and ETH) | $0 |
| Matched holding | +$1,893 | +$1,189 | +$353 | | |
| Largest drawdown from peak | 80% | 75% | 45% | 93% | 0% |
| Holdout net | -$7 | -$34 | -$24 | -55% (all three coins) | $0 |
| Matched holding | -$31 | -$36 | -$16 | | |
| Largest drawdown from peak | 5% | 4% | 5% | 60% | 0% |

- SOL bought on its own start date, 2022-01-03, was down 28% at the end of the
  historical period.
- In the holdout the rules lost far less than holding because they were mostly in
  cash. Cash did better than all three.
- The large historical drawdowns come from positions that grew for months and
  then gave much of it back. The rules do not trim winners.

## By market period

Account profit by BTC quarter type, taker costs. Labels use hindsight.

| Period | R1 trend | R2 breakout | R3 pullback | Bought and held |
| --- | ---: | ---: | ---: | ---: |
| Historical, bull | +$2,071 | +$1,155 | +$89 | +323,559% |
| Historical, bear | -$452 | -$131 | -$251 | -95% |
| Historical, sideways | -$184 | +$119 | -$273 | +36% |
| Holdout, bull | +$38 | +$29 | +$26 | +57% |
| Holdout, bear | -$44 | -$47 | -$49 | -65% |
| Holdout, sideways | $0 | -$16 | $0 | -17% |

Historical trades opened in sideways quarters lost on average under every rule: -0.45R for R1,
-0.65R for R2 and -0.69R for R3.

## What this says

1. **Wider stops fixed the cost problem, not the edge problem.** Costs fell to about
   0.2R per trade from 1.2R for the 1-hour wave rule. What is left is whether
   the signals are any good.
2. **The trend rules' profits are a few huge trades.** Three trades made all of R1's
   historical profit and 76% of R2's. They came from the 2020-21 and 2023-24
   rallies. Entries from 2022 onward, without their best three trades, averaged
   -0.12R for R1 and -0.23R for R2 (looked at after scoring).
3. **They did not beat just holding the same average dollars.** The historical
   gains are what owning these coins paid, not evidence of good timing.
4. **The pullback rule is worth dropping.** It lost after costs in both periods, and
   its average was slightly negative even with no costs.
5. **R2 is the least bad, and still not evidence enough.** It trades about six times a
   year, so a few months of paper trading could not settle it.

## Limits

- The holdout has 2, 6 and 6 trades. It can fail a rule but cannot say much more.
- The coins were picked knowing they survived and grew, which flatters every
  long-only result here.
- The holdout year was not fully blind, as the protocol says.
- The 2R daily cap means at most two positions at once. It blocked 10, 38 and 59
  historical signals. Removing the cross-coin caps does not change any verdict.
- Matched holding assumes free daily rebalancing, which favours it slightly. R1's and
  R3's historical shortfalls are large; R2's, $47, is small.
- Slippage is a flat 0.10%. Real stop exits in a crash can be worse.
- Cash earns 0% here. Any interest would make the rules look worse.

## Checks

- **Lookahead:** 2,583 times were tested in the historical run and 2,624 in the
  holdout run. All later candles were replaced with a false rally and then a false
  crash, and no signal changed. Before any real data was used, a leaky test rule
  showed that the first version of this check was too weak. It was then fixed, and
  it now catches both leaky test rules.
- **Data:** no daily or hourly candles are missing. Every daily close matches the preserved
  panel exactly on 1,752 shared days per coin. The late-2026 fall was confirmed
  against current Kraken prices.
- **Second calculation:** separately written code reproduced every R1 and R2 trade
  (73, 53, 2 and 6) with the same dates and net R. **R3's account result was not
  independently recalculated**; only its entry signals have a separate test.
- 30 synthetic tests pass.
- **Review fixes, 2026-12-19:** a code review found three gaps. The lookahead check
  skipped exit-signal times. The first day of matched holding counted the move from
  the previous close rather than that day's open. The regime split of bought-and-held
  left out the final sale's costs. All three are fixed, with a test for each that fails
  on the scored code. `recheck` reran everything without overwriting the saved results:
  [RECHECK_20261219.json](results/slow_spot_trend_20261217/RECHECK_20261219.json).
  Every saved trade is unchanged. With exits included, the lookahead check passed 6,248
  historical and 7,193 holdout times. No comparison figure moved by more than one cent.
  The holdout bear-period holding return moved from -65.0% to -65.4%. No verdict changed.
- **Formatting after scoring:** both periods were scored with the script at commit
  `39c0cda5`, whose hash is in both result files. Black 24.8.0 then added one pair of
  parentheses. The parsed code is identical, so nothing was rescored, but the current
  file's hash no longer matches the recorded one.

## Reproduce

```powershell
python scripts/scoring_experiment/slow_spot_trend_20261217.py fetch --data DIR
python scripts/scoring_experiment/slow_spot_trend_20261217.py score --data DIR --period historical
python scripts/scoring_experiment/slow_spot_trend_20261217.py score --data DIR --period holdout
python -m pytest -q tests/test_slow_spot_trend_20261217.py
```

Scoring refuses to overwrite a saved result, so a rerun needs the two JSON files moved
aside. The candles used are in
`%USERPROFILE%\.moonwalking\data\slow_spot_history_20261217`, with hashes in both
result files.
