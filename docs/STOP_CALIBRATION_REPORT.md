# Stop, limit buffer and profit ratchet: calibration, 2026-12-24

**Keep the live stop as it is. The only setting worth changing is the limit
buffer, for two book sizes. That makes a stop more likely to sell; it does not add
profit.**

No trail width and no profit ratchet beat the live rule in both tests. On coins under
$250K the ratchet came so close that a small modelling choice decides it, but there it
is worth $0.20 or less per position on average
([details](#trail-width-and-ratchet)). This is a study: nothing in the app was
changed.

## Recommended settings

| 24h volume | Trail | Profit ratchet | Loss cap | Limit buffer | Change from live |
| --- | --- | --- | --- | ---: | --- |
| Over $1M | 2.5 x 48h ATR | Off | $120 / 8% | 0.4% | None |
| $250K to $1M | 2.5 x 48h ATR | Off | $120 / 8% | **1.0%** | Buffer, was 0.4% |
| $100K to $250K | 2.5 x 48h ATR | Off | $120 / 8% | 1.5% | None |
| Under $100K | 2.5 x 48h ATR | Off | $120 / 8% | **3.0%** | Buffer, was 1.5% |

The loss cap keeps the stop within 8% of the current price. On a bag the app calls
Large it is $120 instead, when that is closer.

- **$250K to $1M has the stronger case.** The wider buffer costs $2 to $3 per
  $1,800 position on average. Stops still unsold after an hour fall from 2.8% to
  1.0%, and the worst 1 in 200 positions lose about $310 instead of $430.
- **Under $100K has the weaker case.** Going from 1.5% to 3.0% costs another $3 to
  $4 per position. Stops unsold after an hour fall from 2.8% to 0.5%, but the worst 1
  in 200 only improve from about $210 to $200.

## The five policies

1. **Deep floor:** the structural stop, kept 18% to 22% under the price.
2. **Tight:** 1.0 x the 14h ATR under the high.
3. **Current:** 2.5 x the 48h ATR under the high, with the structural stop and the
   loss cap as the live app applies them.
4. **Profit ratchet:** policy 3 until price has risen 6% and 4 x the 48h ATR within
   six hours, enough for the tighter stop to lock in a profit after fees. From then
   until the sale it trails 1.5 x the 14h ATR, or 1.2 x while the six-hour rise is
   twice that size.
5. **Tiered limit buffer:** policy 3, with the limit 0.4% under the stop, 1.5% under
   $250K of 24h volume and 2.0% under $100K.

A stop only ever moves up. Policies 1 to 4 all use a 0.4% buffer, so row 5 shows the
buffer alone. The app already uses 1.5% under $250K.

Each row below covers the same 18,614 test positions of $1,800 on 1-minute candles:
one a day per coin, opened at an hour fixed for that coin and not on a signal. Held
for the full week, the average position fell 3.6% before fees, so every row loses
money. Compare the rows with each other. The levels say nothing about chosen entries.

<!-- lab:policies -->
| Policy | First stop | Stopped out | Median hold | Net, 0.30% fee | Net, 0.60% fee | Capture, 0.30% | Capture, 0.60% | Whipsaw | Median rebound | Giveback, 1 in 20 | Worst giveback | Unsold after 1h |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1. Deep floor, 18-22% under | 18.0% | 36% | 168h | -$72 | -$82 | 1% | -2% | 5% | 6.2% | $573 | $4,093 | 3.9% |
| 2. Tight, 1.0 x 14h ATR | 1.3% | 100% | 2h | -$19 | -$29 | -3% | -6% | 73% | 2.6% | $78 | $899 | 8.5% |
| 3. Current, 2.5 x 48h ATR + cap | 3.3% | 100% | 11h | -$24 | -$35 | -1% | -4% | 40% | 2.8% | $139 | $1,836 | 7.1% |
| 4. Profit ratchet on 3 | 3.3% | 100% | 11h | -$24 | -$34 | -1% | -4% | 44% | 2.8% | $133 | $1,809 | 7.3% |
| 5. Tiered limit buffer on 3 | 3.3% | 100% | 11h | -$30 | -$41 | -3% | -6% | 40% | 2.8% | $156 | $1,836 | 1.5% |
| 4 and 5 together | 3.3% | 100% | 10h | -$29 | -$40 | -3% | -5% | 44% | 2.8% | $149 | $1,809 | 1.6% |
| No stop, sold after 7 days | - | 0% | 168h | -$74 | -$85 | -0% | -3% | - | - | $763 | $43,354 | - |
<!-- /lab:policies -->

- **First stop:** how far under the entry the stop starts, at the median.
- **Net:** dollars per position after slippage and the fee on both sides.
- **Capture:** net gain as a share of the best gain on offer in the 7 days, over
  positions where that was at least 5%.
- **Whipsaw:** stops after which price got back to its earlier high within 24 hours.
  **Rebound** is how far above the stop it traded in those 24 hours.
- **Giveback:** dollars from the high while held to the sale. One position in 20
  gave back more than the first of the two columns.
- **Unsold after 1h:** fired stops whose limit order was still waiting an hour later.

What it shows:

1. **The deep floor** is rarely shaken out, but it gives back the most of the five and
   lost $47 more per position than the live rule.
2. **The tight stop** is whipsawed 73% of the time. It lost $5 less than the live
   rule only because it leaves a falling market sooner; its exits are not better
   timed (see [below](#skill-or-just-being-out-of-a-falling-market)).
3. **The live rule** sits between them. Half its positions were sold within about 11
   hours. Fees are about $21 of its $35 loss at 0.60% a side, so each stop-out
   followed by a re-entry costs that much before price moves at all.
4. **The profit ratchet** added $0.41 per position, which is noise.
5. **Tiered buffers** cut stops left unsold after an hour from 7.1% to 1.5%, and
   cost $5.83 per position on average.

**No policy kept a run.** Where price rose at least 5% at some point, none kept more
than 1% of the best gain on offer.

## By liquidity

Capture, at 0.30% / 0.60% fees a side:

<!-- lab:tier_capture -->
| Policy | All coins | Liquid, over $1M a day | Mid, $250K to $1M | Thin, under $250K |
| --- | ---: | ---: | ---: | ---: |
| 1. Deep floor, 18-22% under | 1% / -2% | 0% / -3% | -2% / -5% | 2% / -1% |
| 2. Tight, 1.0 x 14h ATR | -3% / -6% | -3% / -6% | -3% / -6% | -3% / -6% |
| 3. Current, 2.5 x 48h ATR + cap | -1% / -4% | -1% / -4% | -1% / -4% | -1% / -4% |
| 4. Profit ratchet on 3 | -1% / -4% | -1% / -4% | -1% / -4% | -1% / -4% |
| 5. Tiered limit buffer on 3 | -3% / -6% | -1% / -4% | -1% / -4% | -4% / -6% |
| 4 and 5 together | -3% / -5% | -1% / -4% | -1% / -4% | -4% / -6% |
| No stop, sold after 7 days | -0% / -3% | -2% / -5% | -0% / -3% | 0% / -2% |
<!-- /lab:tier_capture -->

Whipsaw rate / median rebound within 24 hours:

<!-- lab:tier_whipsaw -->
| Policy | All coins | Liquid, over $1M a day | Mid, $250K to $1M | Thin, under $250K |
| --- | ---: | ---: | ---: | ---: |
| 1. Deep floor, 18-22% under | 5% / 6.2% | 4% / 6.3% | 4% / 6.1% | 6% / 6.1% |
| 2. Tight, 1.0 x 14h ATR | 73% / 2.6% | 70% / 2.9% | 73% / 3.2% | 74% / 2.4% |
| 3. Current, 2.5 x 48h ATR + cap | 40% / 2.8% | 42% / 2.9% | 44% / 3.2% | 39% / 2.6% |
| 4. Profit ratchet on 3 | 44% / 2.8% | 45% / 2.9% | 47% / 3.3% | 42% / 2.6% |
| 5. Tiered limit buffer on 3 | 40% / 2.8% | 42% / 2.9% | 44% / 3.2% | 39% / 2.6% |
| 4 and 5 together | 44% / 2.8% | 45% / 2.9% | 47% / 3.3% | 42% / 2.6% |
| No stop, sold after 7 days | - / - | - / - | - / - | - / - |
<!-- /lab:tier_whipsaw -->

Giveback on $1,800, 1 in 20 / worst:

<!-- lab:tier_giveback -->
| Policy | All coins | Liquid, over $1M a day | Mid, $250K to $1M | Thin, under $250K |
| --- | ---: | ---: | ---: | ---: |
| 1. Deep floor, 18-22% under | $573 / $4,093 | $516 / $4,093 | $568 / $1,887 | $592 / $1,836 |
| 2. Tight, 1.0 x 14h ATR | $78 / $899 | $122 / $469 | $93 / $650 | $59 / $899 |
| 3. Current, 2.5 x 48h ATR + cap | $139 / $1,836 | $136 / $1,099 | $141 / $1,120 | $140 / $1,836 |
| 4. Profit ratchet on 3 | $133 / $1,809 | $135 / $1,099 | $136 / $1,235 | $131 / $1,809 |
| 5. Tiered limit buffer on 3 | $156 / $1,836 | $136 / $1,099 | $141 / $1,120 | $160 / $1,836 |
| 4 and 5 together | $149 / $1,809 | $135 / $1,099 | $136 / $1,235 | $154 / $1,809 |
| No stop, sold after 7 days | $763 / $43,354 | $715 / $27,432 | $775 / $36,323 | $767 / $43,354 |
<!-- /lab:tier_giveback -->

Dollars per position against the live rule at 0.60% fees, with 95% intervals:

<!-- lab:against_current -->
| Policy | All coins | Liquid, over $1M a day | Mid, $250K to $1M | Thin, under $250K |
| --- | ---: | ---: | ---: | ---: |
| 1. Deep floor, 18-22% under | -$47.23 (-$75.34 to -$8.59) | -$50.02 (-$77.08 to -$11.10) | -$55.59 (-$87.53 to -$16.39) | -$43.39 (-$72.74 to -$3.15) |
| 2. Tight, 1.0 x 14h ATR | +$5.36 (+$0.72 to +$9.54) | +$5.77 (-$1.47 to +$12.01) | +$4.54 (-$1.60 to +$9.53) | +$5.53 (+$1.59 to +$9.42) |
| 4. Profit ratchet on 3 | +$0.41 (-$0.28 to +$0.94) | +$0.71 (+$0.23 to +$1.22) | +$1.03 (-$0.19 to +$2.06) | +$0.09 (-$0.87 to +$1.01) |
| 5. Tiered limit buffer on 3 | -$5.83 (-$6.44 to -$5.12) | +$0.00 (+$0.00 to +$0.00) | +$0.00 (+$0.00 to +$0.00) | -$9.75 (-$10.83 to -$8.51) |
| 4 and 5 together | -$5.20 (-$5.86 to -$4.60) | +$0.71 (+$0.23 to +$1.22) | +$1.03 (-$0.19 to +$2.06) | -$9.29 (-$10.37 to -$8.04) |
| No stop, sold after 7 days | -$50.09 (-$81.75 to -$8.53) | -$56.57 (-$89.29 to -$13.08) | -$52.07 (-$89.13 to -$3.66) | -$47.34 (-$77.52 to -$5.73) |
<!-- /lab:against_current -->

The worst givebacks are not a trail problem. **The 20 largest under policy 3 were
all stops that fired and never sold.** Price fell straight past the limit and did not
trade above it again that week.

## The limit buffer

The rule fixed in advance: use the smallest buffer that sells at least 95% of fired
stops within five minutes. The last column repeats it with a stricter fill model,
added after the first full run. There, an order waiting at its limit needs $1,800
of trades above it, not just one.

<!-- lab:buffer_choice -->
| 24h volume | Live today | Picked by the fixed rule | If the first trade is at the stop | If it is at the minute's low | If a resting order waits for $1,800 of trades |
| --- | ---: | ---: | ---: | ---: | ---: |
| over $1M | 0.40% | 0.40% | 0.20% | 0.40% | 0.75% |
| $250K-$1M | 0.40% | 1.00% | 0.75% | 1.00% | 1.50% |
| $100K-$250K | 1.50% | 1.50% | 1.00% | 1.50% | 2.00% |
| under $100K | 1.50% | 3.00% | 2.00% | 3.00% | 3.00% |
<!-- /lab:buffer_choice -->

The stricter model picks one step wider for the three larger book sizes. Rounding up
to it costs less than $1 more per position.

In the next tables, each cell is the main model / the stricter one.

Stops still unsold after an hour:

<!-- lab:buffer_stranded -->
| Buffer | over $1M | $250K-$1M | $100K-$250K | under $100K |
| --- | ---: | ---: | ---: | ---: |
| 0.20% | 2.1% / 3.8% | 4.9% / 17.2% | 9.3% / 36.9% | 18.3% / 64.3% |
| 0.40% | 0.8% / 1.4% | 2.8% / 10.4% | 5.8% / 28.6% | 12.9% / 58.9% |
| 0.75% | 0.5% / 0.8% | 1.3% / 4.5% | 2.6% / 13.7% | 7.8% / 43.8% |
| 1.00% | 0.4% / 0.5% | 1.0% / 3.0% | 1.7% / 7.8% | 5.5% / 31.6% |
| 1.50% | 0.2% / 0.3% | 0.3% / 1.3% | 0.9% / 3.3% | 2.8% / 16.4% |
| 2.00% | 0.1% / 0.1% | 0.2% / 0.6% | 0.3% / 1.6% | 1.5% / 9.0% |
| 3.00% | 0.0% / 0.0% | 0.1% / 0.2% | 0.1% / 0.7% | 0.5% / 3.0% |
| 5.00% | 0.0% / 0.0% | 0.0% / 0.0% | 0.0% / 0.3% | 0.1% / 0.7% |
<!-- /lab:buffer_stranded -->

Average cost per position, against a 0.40% buffer:

<!-- lab:buffer_cost -->
| Buffer | over $1M | $250K-$1M | $100K-$250K | under $100K |
| --- | ---: | ---: | ---: | ---: |
| 0.20% | +$0.76 / +$0.74 | +$2.03 / +$1.44 | +$2.56 / +$1.78 | +$1.66 / +$1.14 |
| 0.40% | +$0.00 / +$0.00 | +$0.00 / +$0.00 | +$0.00 / +$0.00 | +$0.00 / +$0.00 |
| 0.75% | -$0.75 / -$0.63 | -$1.91 / -$1.31 | -$2.53 / -$1.94 | -$4.44 / -$3.03 |
| 1.00% | -$1.07 / -$0.90 | -$2.70 / -$2.04 | -$3.47 / -$2.69 | -$6.60 / -$4.81 |
| 1.50% | -$1.05 / -$0.88 | -$3.00 / -$2.30 | -$5.09 / -$3.92 | -$9.92 / -$7.47 |
| 2.00% | -$1.23 / -$1.06 | -$3.54 / -$2.76 | -$5.87 / -$4.60 | -$11.94 / -$9.29 |
| 3.00% | -$1.14 / -$1.21 | -$3.98 / -$3.13 | -$6.61 / -$5.30 | -$13.49 / -$10.62 |
| 5.00% | -$1.23 / -$1.06 | -$3.98 / -$3.12 | -$7.09 / -$5.78 | -$14.51 / -$11.51 |
<!-- /lab:buffer_cost -->

Average result of the worst 1 in 200 positions, at 0.60% fees:

<!-- lab:buffer_worst -->
| Buffer | over $1M | $250K-$1M | $100K-$250K | under $100K |
| --- | ---: | ---: | ---: | ---: |
| 0.20% | -$271 / -$302 | -$502 / -$518 | -$435 / -$501 | -$423 / -$436 |
| 0.40% | -$230 / -$257 | -$430 / -$464 | -$402 / -$457 | -$375 / -$401 |
| 0.75% | -$213 / -$221 | -$340 / -$355 | -$246 / -$328 | -$311 / -$353 |
| 1.00% | -$216 / -$216 | -$311 / -$326 | -$167 / -$213 | -$251 / -$310 |
| 1.50% | -$186 / -$186 | -$215 / -$226 | -$170 / -$177 | -$212 / -$252 |
| 2.00% | -$191 / -$191 | -$220 / -$220 | -$173 / -$173 | -$208 / -$236 |
| 3.00% | -$175 / -$194 | -$229 / -$229 | -$182 / -$182 | -$200 / -$208 |
| 5.00% | -$178 / -$178 | -$192 / -$192 | -$196 / -$196 | -$214 / -$214 |
<!-- /lab:buffer_worst -->

**Wider is worse on average in both models.** After a stop fires, price usually
bounces, so an order left waiting tends to get a better price than one that sells at
once. The buffer is insurance against the few that never bounce. Past about 1.5% it
adds cost and speed, but little protection.

## Trail width and ratchet

A setting replaces the live one only if it wins twice: out of sample in the
walk-forward year, with the whole 95% interval above zero, and again in the later
minute candles. Gains are timing value, explained in
[the next section](#skill-or-just-being-out-of-a-falling-market).

<!-- lab:decisions -->
| Tier | Setting | Picked in each fold | Picked on the whole year | Gain out of sample (95% interval) | Gain in the later check | Verdict |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Liquid, over $1M a day | Trail width | 5.0x, 1.0x, 1.0x, 5.0x | 5.0x | +0.06% (-0.24% to +0.43%) | -0.14% (-0.40% to +0.13%) | Keep live setting |
| Liquid, over $1M a day | Ratchet | 1.5x to 1.2x in all 4 | 1.5x to 1.2x | +0.00% (-0.02% to +0.02%) | +0.03% (+0.00% to +0.06%) | Keep live setting |
| Mid, $250K to $1M | Trail width | 1.0x in all 4 | 1.0x | +0.05% (-0.02% to +0.12%) | -0.01% (-0.23% to +0.15%) | Keep live setting |
| Mid, $250K to $1M | Ratchet | 1.5x to 1.2x in all 4 | 1.5x to 1.2x | +0.01% (-0.01% to +0.03%) | +0.05% (-0.02% to +0.10%) | Keep live setting |
| Thin, under $250K | Trail width | 2.5x, 1.5x, 2.5x, 5.0x | 5.0x | -0.01% (-0.16% to +0.15%) | -0.10% (-0.19% to -0.02%) | Keep live setting |
| Thin, under $250K | Ratchet | 1.5x to 1.2x in all 4 | 1.5x to 1.2x | +0.06% (+0.01% to +0.11%) | -0.00% (-0.05% to +0.04%) | Keep live setting |
<!-- /lab:decisions -->

Timing value of each width:

<!-- lab:widths -->
| Trail, x 48h ATR | liquid, tuning year | liquid, check | mid, tuning year | mid, check | thin, tuning year | thin, check |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1.0x | +0.00% | -0.07% | +0.04% | +0.07% | +0.05% | -0.13% |
| 1.5x | -0.00% | -0.05% | +0.01% | +0.09% | +0.10% | -0.14% |
| 2.0x | -0.00% | -0.09% | -0.00% | +0.07% | +0.13% | -0.15% |
| 2.5x | -0.01% | -0.04% | -0.01% | +0.08% | +0.13% | -0.13% |
| 3.0x | -0.01% | -0.06% | -0.03% | +0.10% | +0.14% | -0.14% |
| 4.0x | +0.09% | -0.05% | +0.01% | +0.09% | +0.15% | -0.14% |
| 5.0x | +0.13% | -0.18% | +0.04% | -0.02% | +0.16% | -0.23% |
<!-- /lab:widths -->

- **Width hardly matters between 1x and 4x.** In the check those widths stay within
  0.05 points of each other in every tier, under $1 on $1,800. 5x won the tuning year
  on liquid and thin coins and was then the worst of all in the check.
- **The ratchet on thin coins is a toss-up.** It passed the first test and missed the
  second by 0.002 points, or $0.04 per position. One modelling choice decides it. The
  lab uses closed hours only, while the app's half-hourly brief also counts the hour in
  progress in its support level and 14h ATR. Run that way as a one-off, the ratchet
  passes by 0.011 points, or $0.19. No other pick or verdict changed.
- **On liquid and mid coins** the ratchet failed the first test and passed the second.
  With six settings tested, one lucky pass is no surprise. Looser and later versions
  were tried too; the one above won every fold.

Where the ratchet armed (each cell is net at 0.60% / whipsaw / worst giveback):

<!-- lab:armed -->
| Coins | Positions where it armed | 3. Current, 2.5 x 48h ATR + cap | 4. Profit ratchet on 3 | Difference per position (95% interval) |
| --- | ---: | ---: | ---: | ---: |
| All coins | 2,555 (13.7%) | $87 / 42% / $1,836 | $90 / 67% / $1,809 | +$2.97 (-$1.95 to +$7.22) |
| Liquid, over $1M a day | 408 (11.6%) | $92 / 42% / $1,099 | $98 / 62% / $1,099 | +$6.15 (+$1.75 to +$11.47) |
| Mid, $250K to $1M | 564 (14.3%) | $83 / 45% / $690 | $90 / 66% / $1,235 | +$7.22 (-$1.30 to +$15.10) |
| Thin, under $250K | 1,583 (14.2%) | $87 / 41% / $1,836 | $87 / 68% / $1,809 | +$0.64 (-$5.96 to +$7.41) |
<!-- /lab:armed -->

It kept about $6 more on liquid coins, at the price of many more whipsaws. It does no
harm, but it is not worth building on this evidence.

Two more changes, as the gap to the live rule:

<!-- lab:secondary -->
| Change | tuning year | check |
| --- | ---: | ---: |
| liquid: No $120 / 8% cap | -0.09% (-0.15% to -0.03%) | -0.08% (-0.24% to +0.07%) |
| liquid: 48h ATR that allows empty hours | -0.01% (-0.03% to +0.01%) | +0.01% (-0.00% to +0.01%) |
| mid: No $120 / 8% cap | -0.08% (-0.12% to -0.04%) | -0.05% (-0.18% to +0.06%) |
| mid: 48h ATR that allows empty hours | -0.00% (-0.02% to +0.02%) | -0.00% (-0.02% to +0.02%) |
| thin: No $120 / 8% cap | -0.30% (-0.39% to -0.24%) | -0.12% (-0.24% to +0.02%) |
| thin: 48h ATR that allows empty hours | -0.07% (-0.19% to +0.05%) | +0.02% (-0.06% to +0.12%) |
<!-- /lab:secondary -->

Removing the loss cap was worse in the tuning year in every tier and no better later,
so it stays. The second change is about [thin books](#thin-books).

## Skill, or just being out of a falling market?

Timing value compares each rule with closing the same positions at a random moment,
drawn from that rule's own holding times. A rule that gains only by being out of a
falling market scores zero. "Gap" is the difference from the live rule, with its 95%
interval.

<!-- lab:timing -->
| Stop rule | tuning year | check |
| --- | ---: | ---: |
| 1. Deep floor, 18-22% under | -0.12%, gap -0.22% (-0.56% to +0.07%) | -0.36%, gap -0.30% (-0.84% to +0.19%) |
| 2. Tight, 1.0 x 14h ATR | +0.00%, gap -0.09% (-0.18% to +0.00%) | -0.05%, gap +0.01% (-0.09% to +0.10%) |
| 3. Current, 2.5 x 48h ATR + cap | +0.10% | -0.06% |
| 4. Profit ratchet on 3 | +0.15%, gap +0.05% (+0.03% to +0.08%) | -0.04%, gap +0.01% (-0.02% to +0.04%) |
<!-- /lab:timing -->

The live rule's timing was worth +0.10% in the tuning year and -0.06% in the check.
Stops limit what one trade can lose. Here they did not reliably add return.

## Thin books

The 48h ATR needs 49 hours in a row with at least one trade. Under $100K a day it is
missing for most positions, and then the live trail does not run. The first stop and
the loss cap do the work, so the multiplier matters even less there.

<!-- lab:trails -->
| 24h volume | Test positions | 48h ATR available at the start |
| --- | ---: | ---: |
| over $1M | 3,527 | 98% |
| $250K-$1M | 3,948 | 93% |
| $100K-$250K | 3,561 | 80% |
| under $100K | 7,578 | 40% |
<!-- /lab:trails -->

A 48h ATR that tolerates empty hours made no clear difference either (last table under
[Trail width and ratchet](#trail-width-and-ratchet)).

## Example coins and synthetic tapes

Five coins picked as examples of each market type. Each has 15 to 51 overlapping
positions, so read them as anecdotes. Each cell is net at 0.60% / whipsaw / worst
giveback.

<!-- lab:coins -->
| Coin | 1. Deep floor, 18-22% under | 2. Tight, 1.0 x 14h ATR | 3. Current, 2.5 x 48h ATR + cap | 4. Profit ratchet on 3 | 5. Tiered limit buffer on 3 |
| --- | ---: | ---: | ---: | ---: | ---: |
| ZEC ($112.1M a day) | -$66 / 0% / $381 | -$23 / 67% / $61 | -$33 / 39% / $108 | -$32 / 45% / $108 | -$33 / 39% / $108 |
| META ($19K a day) | -$186 / 0% / $427 | -$40 / 73% / $96 | -$58 / 53% / $179 | -$57 / 53% / $179 | -$85 / 53% / $206 |
| QNT ($9.7M a day) | $80 / 0% / $1,941 | -$15 / 82% / $247 | -$17 / 47% / $153 | -$22 / 49% / $140 | -$17 / 47% / $153 |
| LMTS ($28K a day) | -$86 / 3% / $964 | -$29 / 71% / $416 | -$52 / 29% / $720 | -$72 / 33% / $720 | -$26 / 29% / $313 |
| COTI ($440K a day) | -$117 / 0% / $684 | -$30 / 67% / $115 | -$40 / 53% / $135 | -$42 / 53% / $135 | -$41 / 53% / $135 |
<!-- /lab:coins -->

LMTS and META show both sides of a wider buffer. It cut the worst LMTS giveback from
$720 to $313, and it cost META another $27 per position.

Seeded synthetic tapes, 20 of each. They check that each rule does what it is meant
to do. They were built for that, so they are not evidence that a rule pays.

<!-- lab:fixtures -->
| Synthetic tape | 1. Deep floor, 18-22% under | 2. Tight, 1.0 x 14h ATR | 3. Current, 2.5 x 48h ATR + cap | 4. Profit ratchet on 3 | 5. Tiered limit buffer on 3 |
| --- | ---: | ---: | ---: | ---: | ---: |
| pump and revert | $147 / 0% / $580 | $311 / 45% / $66 | $483 / 10% / $125 | $521 / 10% / $79 | $483 / 10% / $125 |
| choppy bleed | -$146 / 0% / $360 | -$7 / 70% / $37 | -$34 / 75% / $78 | -$29 / 75% / $78 | -$34 / 75% / $78 |
| thin wicks | -$223 / 0% / $368 | -$65 / 30% / $405 | -$69 / 25% / $159 | -$69 / 25% / $159 | -$88 / 25% / $101 |
| steady climb | $304 / - / $167 | -$22 / 85% / $23 | $11 / 70% / $54 | $11 / 70% / $54 | $11 / 70% / $54 |
<!-- /lab:fixtures -->

## Method

<!-- lab:data -->
|  | Tuning, hourly candles | Check, 1-minute candles |
| --- | ---: | ---: |
| Coins | 400 | 407 |
| Test positions | 101,793 | 18,614 |
| Liquid / mid / thin | 21,149 / 23,607 / 57,037 | 3,527 / 3,948 / 11,139 |
| Opened | 2025-10-11 to 2026-08-29 | 2026-09-06 to 2026-11-05 |
<!-- /lab:data -->

- **Fixed first.** The rules, costs and decision rule were committed in `896e580e`
  before any result on real prices was computed. Added later: the stricter fill
  model and some table columns. No setting was changed.
- **Three corrections after review.** None changed a recommendation, a whole-year pick
  or a verdict. The first two moved the gains in the decision table by less than 0.005
  points.
  - Timing value first compared each sale with the market at the end of that hour,
    half an hour too late on average. In a falling market that flattered every stop a
    little. It now uses the moment of the sale. Timing values fell by about 0.01
    points, 0.022 at most. The earlier figures are in commit `84f03188`.
  - The ratchet first let go once its spike was more than six hours old, and trailed
    2.5 x the 48h ATR again. It now stays on until the sale. That added $0.05 per
    position on average. The earlier figures are in commit `3f076acf`.
  - The structural stop sits under support, the lowest low of the last 49 hourly
    candles. The lab first took the last 49 hours on the clock. An hour without a trade
    has no candle, so on thin coins the app looks further back, and now the lab does
    too. That moved the gains in the decision table by 0.04 points at most and changed
    one of the four width picks for thin coins. In every book size, the average result
    of each policy and buffer moved by $0.35 per position or less. The earlier figures
    are in commit `e7ebc8fc`.
- **Two stages.** A year of hourly candles tunes the settings walk-forward: four
  test folds, each tuned only on earlier data, with a two-week gap. The minute
  candles all come later and are used for the check, the policy table and the
  buffers.
- **Left out:** pegged coins, and days when $1,800 was over a fifth of the coin's 24h
  volume.
- **No lookahead.** The stop in force during a candle uses only earlier candles and
  hours that had closed.
- **Execution.** The first trade at or under the stop starts the sale. It costs at
  least 0.10%, more in thin books, and a larger share of the minute's volume sells
  nearer that minute's low. If the price is under the limit, the order waits there.
  If it never sells, it is closed at the last price after 7 days.
- **Intervals** resample whole weeks or fortnights, since coins move together.

Net at 0.60% / unsold after an hour, under other execution assumptions. The order of
the policies does not change:

<!-- lab:edges -->
| Execution assumption | 1. Deep floor, 18-22% under | 2. Tight, 1.0 x 14h ATR | 3. Current, 2.5 x 48h ATR + cap | 4. Profit ratchet on 3 |
| --- | ---: | ---: | ---: | ---: |
| As modelled | -$82 / 3.9% | -$29 / 8.5% | -$35 / 7.1% | -$34 / 7.3% |
| First trade is at the stop | -$82 / 3.2% | -$29 / 7.9% | -$34 / 6.5% | -$34 / 6.7% |
| First trade is at the minute's low | -$82 / 3.9% | -$29 / 8.5% | -$35 / 7.2% | -$34 / 7.4% |
| Order size costs nothing extra | -$76 / 3.5% | -$27 / 5.9% | -$33 / 5.5% | -$32 / 5.8% |
| A resting order waits for $1,800 of trades | -$82 / 16.0% | -$31 / 38.9% | -$36 / 31.9% | -$36 / 31.9% |
<!-- /lab:edges -->

Checks:

- The tests compare the lab's stop with the live code step by step. As a one-off, 185
  trades on 14 coins were also replayed minute by minute through the live functions
  on real candles, 98 of them with empty hours behind them. No return differed by more
  than 0.0001 points. The run that counts the hour in progress passed the same check.
- Also as a one-off, the timing values of policies 1 to 4 in the check were scored
  minute by minute, without the lab's hourly steps. They agreed to 0.001 points.
- Hours rebuilt from minute candles match the archive's hourly candles exactly only
  49% of the time. Coinbase's hourly candle sometimes includes the next hour's first
  trade. The effect on the 48h ATR is 0.3% at the median and 2.2% at the 95th
  percentile.

## Limits

- **One size.** $1,800 is a test size, treated here as a Large bag. The app does that
  only in a portfolio of $18,000 or less; otherwise its cap would be 8% ($144), not
  $120. On bigger bags the $120 cap sits much closer to the price. That was not
  tested.
- **Only 68 days of minute candles,** so the intervals are rough. A 15-hour stretch
  was never fetched (2026-09-23 14:00 to 09-24 05:00 UTC); positions that cross it
  are left out.
- **No order book.** Fills are inferred from candles.
- **The stop moves at once.** A real order has to be edited first.
- **Closed hours only.** The app's half-hourly brief also counts the hour in progress.
  Counting it moved the average result of each policy and buffer by $0.20 per position
  or less. It matters only for the [ratchet on thin coins](#trail-width-and-ratchet).
- **Not modelled:** price-step rounding and slippage on the entry.
- **Missing coins.** Anything delisted before the archive was built is not here.
- **One market.** Both stages were mostly falling. A long rally could favour wider
  stops.

Don't tune these settings on this data again. A new test needs candles after
2026-11-13.

## Reproduce

Full output: [RESULTS.json](research/results/stop_calibration_20261224/RESULTS.json).

```bash
python backend/stop_calibration_lab.py \
    --candles HOURS_AND_MINUTES.sqlite LATER_MINUTES.sqlite \
    --results docs/research/results/stop_calibration_20261224/RESULTS.json \
    --report docs/STOP_CALIBRATION_REPORT.md
python -m pytest backend/tests/test_stop_calibration_lab.py
```

Leave out `--candles` to rebuild the tables from the saved results. The candle
archives are opened read-only and are not in the repository.
