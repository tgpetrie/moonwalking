import Decimal from "decimal.js";
import { quantize } from "./portfolioPlan.js";
import { unitPrice } from "./portfolioFormat.js";

// Where the sell limit rests under a stop trigger. A limit at the trigger can
// be skipped unfilled by one fast candle, so there is always a gap.
// backend/holding_defense.py applies the same rule to the published plan.
export const LIMIT_BUFFER_PCT = 0.4;
export const THIN_LIMIT_BUFFER_PCT = 1.5;
export const THIN_VOLUME_USD = 250000;

/** Unknown volume counts as liquid. */
export function limitBufferPct(volumeUsd) {
  const known = volumeUsd !== null && volumeUsd !== undefined && volumeUsd !== "";
  return known && Number(volumeUsd) < THIN_VOLUME_USD ? THIN_LIMIT_BUFFER_PCT : LIMIT_BUFFER_PCT;
}

/** Sell limit for a stop trigger, always below it. */
export function limitUnder(trigger, { volumeUsd, step } = {}) {
  const limit = new Decimal(trigger).times(1 - limitBufferPct(volumeUsd) / 100);
  const snapped = quantize(limit, step, Decimal.ROUND_FLOOR);
  return (snapped?.gt(0) ? snapped : limit.toSignificantDigits(8, Decimal.ROUND_FLOOR)).toNumber();
}

/** "Stop $706.24 / Limit $703.41", with enough digits that the two never read the same. */
export function stopLimitText(stop, limit) {
  let texts = [unitPrice(stop), unitPrice(limit)];
  for (let digits = 3; texts[0] === texts[1] && stop !== limit && digits <= 8; digits += 1) {
    texts = [stop, limit].map((value) => `$${value.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`);
  }
  return `Stop ${texts[0]} / Limit ${texts[1]}`;
}
