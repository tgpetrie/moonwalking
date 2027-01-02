# Alerts Engine Spec (Runtime Source: `backend/alerts_engine.py`)

This document describes alert behavior and payload contracts used by the UI.
The executable source of truth is `backend/alerts_engine.py`, wired from `backend/app.py`.

## Runtime topology

- Frontend renders alerts:
  - `frontend/src/components/SentimentPopupAdvanced.jsx`
  - `frontend/src/components/AlertsTab.jsx`
- Backend computes alerts:
  - `backend/alerts_engine.py`
  - Called from `backend/app.py` via `compute_alerts(..., include_impulse=True)`

## Where alerts are emitted

- `/api/alerts`
  - Canonical contract endpoint.
  - Returns:
    - `active`: deduped/ranked active alerts within TTL window
    - `recent`: recent stream items
    - `pulse`: raw recent detector output for fast-scanner use
    - `signals`: symbol-grouped events with state evolution
    - `notify`: events with two independent sources and enough points (`docs/ALERT_EVENT_EVOLUTION.md`)
    - `meta`: stream/input freshness metadata
- `/api/alerts/recent`
  - Returns `{ count, limit, alerts, meta }`.
- `/data`
  - Includes `alerts` in the combined payload for dashboard consumers.

## Alert contract

### Engine-produced shape (from `backend/alerts_engine.py`)

Each alert emitted by `_make_alert(...)` includes:

- `id`
- `ts`, `ts_ms`
- `event_ts`, `event_ts_ms`
- `symbol` (product-style, e.g. `PEPE-USD`)
- `type` (e.g. `moonshot`, `whale_move`, `breakout`)
- `severity` (e.g. `critical`, `high`, `medium`, `low`, `info`)
- `title`
- `message`
- `direction`
- `rule_version`
- `evidence` (dict)
- `ttl_seconds`
- `expires_at`
- `trade_url`

### Stream-boundary normalization (in `backend/app.py`)

`_ensure_alert_contract(...)` canonicalizes stream alerts and guarantees at least:

- `symbol`
- `type_key` (lowercase; derived from `type` when missing)
- `severity` (lowercase; default `info`)
- `event_ts_ms` (int; synthesized if missing)
- `id` (synthesized if missing)
- `rule_version` (current executable rule-set identifier when missing)
- `evidence` (dict; default `{}`)

## Classification and thresholds

User-facing grouping and delivery are defined in `docs/ALERT_EVENT_EVOLUTION.md`. Detector output remains available and is not discarded when the event layer combines several detections.

Core families (Coinbase-only):

- `whale_move`
- `stealth_move`
- `moonshot`
- `crater`
- `breakout`
- `dump`
- `divergence`
- `fomo_alert`
- `fear_alert`

Thresholds and cooldown/dedupe parameters live in:

- `backend/alerts_engine.py` (`DEFAULT_THRESHOLDS`)

## Operator meaning

Alerts should be treated as scan/attention signals. The UI translates alert families into quick-read trading intent:

| Alert family | UI intent | Notes |
|---|---|---|
| `moonshot`, `breakout`, `coin_squeeze_break`, `coin_persistent_gainer`, `coin_fomo` | `RECONFIRM` | Strong move, but high chase risk. Needs fresh hold/retest/volume. |
| `coin_breadth_thrust`, `coin_trend_break_up` | `BUY WATCH` | Better setup quality because breadth or trend structure supports the move. |
| `whale_move`, `stealth_move`, `coin_liquidity_shock` | `WATCH` | Participation/volume smoke before clean direction. Not a standalone buy signal. |
| `coin_fakeout`, `divergence`, `coin_exhaustion_*` | `NO CHASE` / `TRAP RISK` / `PROTECT` | Risk-control families. Avoid buying extension until reclaim. |
| `crater`, `dump`, `coin_breadth_failure`, `coin_trend_break_down`, `coin_persistent_loser`, `coin_reversal_down` | `AVOID LONG` | Downside pressure or failed support. |

The UI may downgrade a bullish family from `BUY WATCH` to `RECONFIRM` when freshness, volume, or breadth is missing. It must not promote proxy social data to real coin sentiment.

## Default threshold summary

These defaults are the current `v0.3-honest-signals-2027-01-02` rules. They describe executable behavior but have not been validated as optimal through a recorded forward-outcome backtest. The proposed relative calibration layer is documented in `docs/SIGNAL_SYSTEM_V1_PROPOSAL.md`.

Every canonical alert exposes this identifier as `rule_version`. A future threshold or detector-definition change must publish a new identifier rather than silently changing the meaning of an existing version. Each graded result in `signal_outcomes` keeps the `rule_version` and `event_rule_version` that raised it; results stored before 2027-01-02 have neither and belong to the v0.2 rules.

These are current defaults from `DEFAULT_THRESHOLDS`:

| Key | Default |
|---|---:|
| `moonshot_1m_pct` | `1.00` |
| `moonshot_3m_pct` | `2.60` |
| `breakout_1m_pct` | `0.55` |
| `breakout_3m_pct` | `1.90` |
| `impulse_1m_pct` | `1.25` |
| `impulse_3m_pct` | `2.0` |
| `whale_z_score` | `3.0` |
| `whale_cluster_z` | `2.5` |
| `whale_candle_pct` | `0.3` |
| `whale_surge_1h_pct` | `150.0` |
| `whale_min_quote_1m_usd` / `whale_min_quote_cluster_usd` | `$25,000` / `$50,000` |
| `whale_min_quote_1h_usd` | `$250,000` |
| `stealth_vol_min_pct` | `110.0` |
| `stealth_price_max_abs_pct` | `1.2` |
| `divergence_1m_threshold` / `divergence_3m_threshold` | `0.65` |
| `coin_fomo_mpi_min` | `72` |
| `coin_fomo_pct3m_min` / `coin_fomo_pct1m_min` | `1.8` / `0.6` |
| `coin_thrust_breadth_min` | `0.65` |
| `coin_failure_breadth_max` | `0.35` |
| `persist_min_streak` | `3` |
| `liq_shock_z_min` | `2.6` |
| `liq_shock_min_latest_quote_usd` | `$10,000` |
| `squeeze_break_pct_1m_min` | `0.8` |
| `exhaustion_min_streak` | `4` |
| `alerts_max_total` / `alerts_max_per_symbol` | `24` / `2` |
| `move_line_k` / `strong_move_line_k` | `3` / `7` |
| `min_volume_24h_usd` | `$1,000,000`; `app.py` passes `MW_MOVER_MIN_VOLUME_USD` |

### Lines per coin

The 1-minute and 3-minute price-move percentages above, and the relative-strength ones, are floors. Each coin has its own line:

`max(floor, k x volatility_before_pct_hour x sqrt(window / 1 hour))`

`k` is `move_line_k`, or `strong_move_line_k` where a rule means "extreme": moonshot, crater, and the step from medium to high. `volatility_before_pct_hour` is how much the coin moved over the last hour without its last three minutes, from the server's own price tape. Those minutes hold the move being judged: with them in, a jump would raise the line that it, or the turn after it, is held to, and a fakeout or a reversal could never fire. The function is `move_threshold` in `backend/move_lines.py`, which the holdings alerts use too.

- A coin that moves 0.8% an hour (the median coin) keeps the percentages in the table. One that moves 3% an hour needs 1.16% in a minute for a breakout and 2.71% for a moonshot.
- The stricter line is 1.5 times the floor, or the coin's own line if that is higher. It applies when the volatility is missing, zero or older than two minutes, and when the coin trades under `min_volume_24h_usd` or its volume is unknown. So 1.05% in a minute on a thin coin is a breakout, not a moonshot.
- One alert per coin speaks for a move. The window (1m or 3m) that reaches the higher level decides, and if both reach the same one, the larger move.
- Not scaled: volatility expansion and the volume z-scores already compare a coin with itself. The trend-break gap, the "quiet price" limits (stealth, absorption, liquidity shock) and the impulse counts inside market pressure keep fixed percentages.

Every alert says what its coin was like when it fired: `volatility_before_pct_hour`, `volume_24h_usd` and `volume_floor_met` (true, false, or null when unknown) in `evidence`. The 24-hour volumes come from Coinbase's product list, one request for every coin, shared with the mover alerts and read again when it is more than five minutes old.

### Whale volume

A minute's dollar volume is scored against the coin's usual minute:

`z = (ln(volume) - median) / max(1.4826 x MAD, 0.25)`

The median, and the MAD (the median distance from it), are those of the log volumes of the 60 candles before the ones on trial: before a single candle, before all three of a cluster, and before the last six for the earlier pulses of an absorption. Coinbase sends no candle for a minute without trades, so for a quiet coin these reach back further than an hour, and a cluster is three traded minutes, not always three in a row.

- Minutes without trades are left out. With fewer than ten traded minutes there is no score and no alert.
- The 0.25 is for a coin whose minutes are all alike (MAD 0). There, a minute needs about twice the usual volume to score 3.
- The cutoffs are 3.0 (single), 2.5 (cluster), 2.5 (absorption), 2.0 (its earlier pulses) and 5.0 (critical).
- An alert quotes the minutes that earned it. When only the three candles together did, its `window` is `3m` and the message gives their average against the usual minute; `z_vol` and `vol_ratio` stay those of the newest minute.

## Market pressure

`compute_market_pressure` gives one number from 0 (everything falling) to 100 (everything rising). 50 means no side is leading.

`score = 0.5 + 0.5 x direction x strength`

- **Direction** (-1 to +1) is the average vote of all coins. A 3-minute move of `pressure_full_vote_pct` (0.25%) or more is one full vote; a smaller move counts in proportion. 1-minute moves are used only when no 3-minute move is known.
- **Strength** (0.5 to 1) is `0.50 + 0.25 x volume_anomaly + 0.15 x impulse_density + 0.10 x vol_regime`. It changes how far the number moves from 50, never which side it is on.
- A dead-quiet market, a balanced one and missing data all read 50.
- The number is a running average (`pressure_ema_alpha` 0.12 per scan). With a scan about every 8 seconds, a full turn leaves the old side after about half a minute and shows on the new side after about a minute.

| Index | Label | `bias` |
|---|---|---|
| 0 to 20 | Fear | down |
| 21 to 40 | Cautious | down |
| 41 to 60 | Neutral | neutral |
| 61 to 80 | Risk-On | up |
| 81 to 100 | Euphoria | up |

Rules that read the number: `coin_fomo` (at least 72, and up 6 within 60 seconds), and the market-wide sirens (`MW_MARKET_SIRENS`, off by default: 75 and above, or 25 and below with `bias` down). Breadth thrust and breadth failure read the `breadth` and `persistence` parts, not the number.

## Cooldown / dedupe

Engine-level dedupe:

- In-process state via `AlertEngineState.last_fired`
- Per-key cooldowns + dedupe delta + direction flip allowance

Stream-level dedupe:

- Final boundary dedupe in `backend/app.py` (`_append_alerts_deduped`, `_alert_stream_key`)

## UI contract guidance

- UI should classify/render from structured fields (`type`, `type_key`, `severity`, `symbol`, `event_ts_ms`, `evidence`), not by parsing message text.
- `message` is presentation text and may change without contract changes.
- Numeric evidence should remain numeric when present (no string parsing requirement in UI).

## Validation endpoint

- `/api/alerts/proof`
  - Validates engine-family evidence presence.
  - Tri-state:
    - `state = warming` when no engine-family alerts yet (`ok = null`)
    - `state = pass` when engine-family alerts have required evidence
    - `state = fail` when evidence is missing

## Testing expectations

- Fixed snapshots -> deterministic outputs.
- Boundary tests around thresholds (below / at / above).
- Contract tests ensure required fields survive normalization.

## Remaining limitations

- The multiples 3 and 7 in the lines per coin were chosen by how many alerts they let through, not by what happened afterwards.
- The whale cutoffs were set when volume was compared with a mean and a standard deviation. They have not been chosen again for the median.
- USD notional gates are bootstrap values pending historical calibration by liquidity cohort.
- The engine now samples return-history and EMA detectors once per wall-clock minute, but full recorded replay remains required to validate their thresholds.
- Full-universe 1m/3m returns now feed breadth before board selection; stablecoin/wrapped-asset cohort exclusions remain to be formalized.
- Alert expiry is canonical when supplied; legacy alerts without expiry still use the endpoint fallback TTL.
- Browser notifications require explicit user opt-in and are available only while a compatible browser profile permits them; they are not a native mobile push service.
- Email, Telegram, and Discord delivery require channel credentials and remain disabled by default.
- Raw detector telemetry remains intentionally frequent and is exposed as `pulse`; only grouped event transitions with two independent sources enter `notify`.

## Changelog notes

When updating thresholds or schema fields, add a short note here with:

- Date
- What changed
- Why
- Expected impact on alert mix/noise

### 2027-01-02, `v0.3-honest-signals-2027-01-02`

- **Market pressure: direction first.** Before, volume and the size of the imbalance raised the number whichever way coins moved: a market falling on heavy volume read Neutral, or even Risk-On, and a dead-quiet one read Fear. Every coin votes, also in the first minutes after a restart, when most have no 3-minute return yet. Replayed on one-minute candles from 2026-09-06 to 2026-10-12, the share of broad-fall minutes (average 3-minute move of all coins under -0.35%) that read above Neutral went from 47% to none, and quiet minutes now read Neutral. `coin_fomo` fires less often: 8 times before, none after, in that replay.
- **One family cannot notify** (`event-evolution-v2-2027-01-02`). Price, momentum, flow, structure and unplaced types all come from the Coinbase tape and count as one source; an event needs two before it can be critical or notify. Of 1,205,229 stored signals from 2026-09-06 to 2027-01-02, 748,495 had the points to notify before. Stored signals do not record their families, but every type the engine raises reads the same trades, so none would notify now.
- **Lines per coin, and a volume floor for notifying.** Fixed percentages asked the same of every coin, so the jumpiest fifth raised 45 critical alerts per coin a day and the calmest 6. Replayed on four days of one-minute candles spread over 2026-09-06 to 2026-10-12, with a floor of $200,000: all alerts went from 17,154 to 11,029 a day, critical ones from 3,302 to 540, and the jumpiest fifth to 5 critical per coin a day. A move gets the higher of the levels its two windows reach; before, the larger percentage decided, so an extreme minute could hide behind an ordinary three. Turns (fakeout, reversal, divergence, exhaustion) went from 197 to 8 a day: both the run and the turn must now be unusual for the coin. An event about a coin under the floor, or with an unknown volume, still shows but cannot notify. About two thirds of coin-days in that data are under $200,000.
- **Whale volume against the median.** A minute was compared with the mean and the standard deviation of the hour, so one huge minute hid the ones after it, and two of a cluster's three candles sat in their own baseline. The cutoffs are unchanged, so they now ask for more. On every one-minute candle from 2026-09-06 to 2026-10-12, for the 217 coins the server scans: 320 whale alerts a day before and 165 after, critical ones 115 before and 10 after. The live server reads minute volumes for at most 60 coins at a time, so its numbers are lower.
- **Social is shown, never counted.** A social alert used to add points to an event, count as a family, set its state and direction, and join two events into one. Now an event only says "with social attention". No detector here raises social alerts, so nothing changes today. The market-wide sirens, off unless `MW_MARKET_SIRENS` is set, still use Fear & Greed; they name no coin and make no event.
