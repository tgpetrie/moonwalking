import Decimal from "decimal.js";
import { quantize } from "./portfolioPlan.js";
import { breachedLabel, postureFacts } from "./postureResolver.js";
import { LIMIT_BUFFER_PCT, limitUnder } from "./stopLimit.js";

// A sell stop only works under the market: Coinbase refuses a trigger at or
// above the live price. The swing stop never moves down, so once price falls
// through it the saved level is history, not an order. Every card, panel and
// strip takes its stop from here, so none of them can offer one.

// The loss caps in backend/holding_defense.py: a share of price, and dollars for a large position.
const MAX_DISTANCE = 0.08;
const MAX_LARGE_RISK_USD = 120;
const LARGE_DEFENSE_VALUE_USD = 1000;

export const positive = (value) => {
  const parsed = Number(value);
  return value !== null && value !== undefined && value !== "" && Number.isFinite(parsed) && parsed > 0 ? parsed : null;
};

/**
 * The stop a position opened at this price would get: the app's swing rule,
 * started again. Null when there is nothing to work one out from.
 */
function nextStop({ price, floor, fastAtr, slowAtr, units, tier, volumeUsd, step }) {
  const spot = new Decimal(price);
  const fast = positive(fastAtr);
  const slow = positive(slowAtr);
  const anchors = [];
  if (fast !== null) {
    const twice = new Decimal(fast).times(2);
    const trail = slow === null ? null : new Decimal(slow).times(2.5);
    const [room, name] = trail === null ? [new Decimal(fast).times(3), "3x"] : trail.gte(twice) ? [trail, "2.5x"] : [twice, "2x"];
    anchors.push([spot.minus(room), `${name} hourly ATR under the live price`]);
  }
  // An ordinary hour would hit a floor closer than one hourly ATR.
  if (positive(floor) !== null && spot.minus(fast ?? 0).gte(floor) && spot.gt(floor)) anchors.push([new Decimal(floor), "Deep structure floor"]);
  if (!anchors.length) return null;
  const share = spot.times(MAX_DISTANCE);
  const dollarCap = units > 0 && (tier === "large" || spot.times(units).gte(LARGE_DEFENSE_VALUE_USD));
  const dollars = dollarCap ? new Decimal(MAX_LARGE_RISK_USD).div(units) : null;
  anchors.push(dollars?.lt(share) ? [spot.minus(dollars), `$${MAX_LARGE_RISK_USD} loss cap`] : [spot.minus(share), "8% loss cap"]);
  const [level, basis] = anchors.reduce((best, next) => (next[0].gt(best[0]) ? next : best));
  const gap = Decimal.max(positive(step) ?? 0, spot.times(LIMIT_BUFFER_PCT).div(100));
  const at = Decimal.min(level, spot.minus(gap));
  const trigger = (quantize(at, step, Decimal.ROUND_FLOOR) ?? at.toSignificantDigits(6, Decimal.ROUND_FLOOR)).toNumber();
  return trigger > 0 ? { trigger, limit: limitUnder(trigger, { volumeUsd, step }), basis } : null;
}

/**
 * A stop level judged against a price. `state` is one of:
 *   none      - no level on file
 *   clear     - under the live price: `pair` is the level and its limit
 *   passed    - price is at or under it: `pair` is a new level under the price,
 *               or null without a live price or anything to work one out from
 *   unchecked - above it when last seen, but that price is not live: no pair
 * `level` is always the one on file. `pair.trigger` is always under the price.
 */
export function guardStop({ level: saved, price: seen, live = false, aligned = false, ...rule }) {
  const level = positive(saved);
  const price = positive(seen);
  if (level === null) return { state: "none", level, live, pair: null };
  const { step, volumeUsd } = rule;
  let near = (aligned ? null : quantize(level, step, Decimal.ROUND_HALF_UP)) ?? new Decimal(level);
  if (price !== null && price <= level) {
    return { state: "passed", level: near.gt(0) ? near.toNumber() : level, live, pair: live ? nextStop({ ...rule, price }) : null };
  }
  // Rounding to a coarse price step must not lift a stop to the price either.
  if (price !== null && near.gte(price)) near = quantize(level, step, Decimal.ROUND_FLOOR) ?? new Decimal(level);
  const trigger = near.toNumber();
  if (!live || price === null) return { state: "unchecked", level: trigger || level, live: false, pair: null };
  return {
    state: "clear", level: trigger || level, live,
    pair: trigger > 0 ? { trigger, limit: limitUnder(trigger, { volumeUsd, step }), basis: null } : null,
  };
}

/** The same judgement for a holding's stop, or for the estimate that stands in for a missing one. */
export function stopFor(holding, { step } = {}) {
  const facts = postureFacts(holding);
  const entry = holding?.briefEntry ?? {};
  return {
    estimated: facts.stop === null && facts.derivedStop !== null,
    ...guardStop({
      level: facts.stop ?? facts.derivedStop, price: facts.price, live: Boolean(facts.priceTrusted),
      // The published defense already sits on a price step.
      aligned: positive(entry.deep_structure_floor) !== null,
      floor: entry.deep_structure_floor, slowAtr: entry.atr_48h,
      fastAtr: positive(entry.hourly_atr) ?? positive(facts.hourlyAtr) ?? positive(entry.atr) ?? positive(facts.atr),
      units: facts.units, tier: holding?.tier ?? entry.tier,
      volumeUsd: holding?.volume_24h_usd, step: step ?? holding?.price_increment,
    }),
  };
}

/** The same judgement for a row of the holdings brief, whose stop the backend has already put on a price step. */
export const stopForRow = (row, feedLive = true) => guardStop({
  level: row.stop_trigger, price: row.price, aligned: true,
  live: feedLive && (!row.feed_state || row.feed_state === "LIVE"),
  floor: row.deep_structure_floor, fastAtr: positive(row.hourly_atr) ?? row.atr, slowAtr: row.atr_48h,
  units: row.quantity, tier: row.tier, volumeUsd: row.volume_24h_usd, step: row.price_increment,
});

/** What to say about a stop price has fallen through. Null in any other state. */
export function passedNote({ state, level, live, pair }) {
  if (state !== "passed") return null;
  if (!live) return `${breachedLabel(level)} at the last price seen. A new level needs a live price.`;
  return `${breachedLabel(level)}. ${pair ? "The stop shown is a new level under the live price." : "No level under the live price can be worked out yet."}`;
}

/** Why there is no stop-limit pair to show. */
export const noPairText = ({ state, live }) => (!live ? "Waiting for a live price"
  : state === "passed" ? "No level under the live price yet" : "No room for a stop under this price");
