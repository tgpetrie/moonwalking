import Decimal from "decimal.js";
import { quantize } from "./portfolioPlan.js";
import { postureFacts } from "./postureResolver.js";
import { LIMIT_BUFFER_PCT, limitUnder } from "./stopLimit.js";

// A sell stop only works under the market: Coinbase refuses a trigger at or
// above the live price. The swing stop never moves down, so once price falls
// through it the saved level is history, not an order. Every card, panel and
// strip takes its stop from here, so none of them can offer one.

// The loss caps in backend/holding_defense.py: a share of price, and dollars for a large position.
const MAX_DISTANCE = 0.08;
const MAX_LARGE_RISK_USD = 120;
const LARGE_DEFENSE_VALUE_USD = 1000;
// The outer stop tiers, as shares of the room Normal starts with.
const WIDE_SHARE = 1.6;
const CLOSE_SHARE = 0.4;
// Into how many steps the slider divides the way from the furthest stop to the closest.
const LADDER_STEPS = 40;

export const positive = (value) => {
  const parsed = Number(value);
  return value !== null && value !== undefined && value !== "" && Number.isFinite(parsed) && parsed > 0 ? parsed : null;
};

/** How far under its peak a new swing stop starts, in hourly ATRs. Null without an ATR. */
function swingRoom({ fastAtr, slowAtr }) {
  const fast = positive(fastAtr);
  const slow = positive(slowAtr);
  if (fast === null) return null;
  if (slow === null) return { times: 3, atr: new Decimal(fast) };
  const trail = new Decimal(slow).times(2.5);
  return trail.gte(new Decimal(fast).times(2)) ? { times: 2.5, atr: new Decimal(slow) } : { times: 2, atr: new Decimal(fast) };
}
const atrText = (times) => `${Number(times.toFixed(1))}x hourly ATR under the live price`;

/** The loss cap per coin, widened by `share` for the conservative tier. */
function lossRoom(spot, { units, tier }, share = 1) {
  const percent = MAX_DISTANCE * share;
  const cap = spot.times(MAX_DISTANCE).times(share);
  const dollarCap = units > 0 && (tier === "large" || spot.times(units).gte(LARGE_DEFENSE_VALUE_USD));
  const dollars = dollarCap ? new Decimal(MAX_LARGE_RISK_USD).div(units).times(share) : null;
  return dollars?.lt(cap) ? { room: dollars, name: `$${Math.round(MAX_LARGE_RISK_USD * share)} loss cap` }
    : { room: cap, name: `${Number((percent * 100).toFixed(1))}% loss cap` };
}

/** No stop starts closer to the price than this. */
const closestGap = (spot, step) => Decimal.max(positive(step) ?? 0, spot.times(LIMIT_BUFFER_PCT).div(100));
const stepDown = (level, step) => quantize(level, step, Decimal.ROUND_FLOOR) ?? level.toSignificantDigits(6, Decimal.ROUND_FLOOR);

/**
 * The stop a position opened at this price would get: the app's swing rule,
 * started again. Null when there is nothing to work one out from.
 */
function nextStop({ price, floor, volumeUsd, step, ...rule }) {
  const spot = new Decimal(price);
  const swing = swingRoom(rule);
  const anchors = [];
  if (swing) anchors.push([spot.minus(swing.atr.times(swing.times)), atrText(swing.times)]);
  // An ordinary hour would hit a floor closer than one hourly ATR.
  if (positive(floor) !== null && spot.minus(positive(rule.fastAtr) ?? 0).gte(floor) && spot.gt(floor)) anchors.push([new Decimal(floor), "Deep structure floor"]);
  if (!anchors.length) return null;
  const cap = lossRoom(spot, rule);
  anchors.push([spot.minus(cap.room), cap.name]);
  const [level, basis] = anchors.reduce((best, next) => (next[0].gt(best[0]) ? next : best));
  const trigger = stepDown(Decimal.min(level, spot.minus(closestGap(spot, step))), step).toNumber();
  return trigger > 0 ? { trigger, limit: limitUnder(trigger, { volumeUsd, step }), basis } : null;
}

/**
 * Where a small holding's stop goes when its level is further under price than
 * the loss limit, else null. A small one takes the level under support, which
 * after a crash can be less than half the price. By `loss_limit_stop` in
 * backend/holding_defense.py.
 */
function lossLimitStop(level, price, { tier, step }) {
  if (tier !== "small") return null;
  const spot = new Decimal(price);
  const limit = spot.times(new Decimal(1).minus(MAX_DISTANCE));
  const near = quantize(limit, step, Decimal.ROUND_CEIL) ?? limit;
  return near.gt(level) && near.lt(spot) ? near.toNumber() : null;
}

/**
 * A stop level judged against a price. `state` is one of:
 *   none      - no level on file
 *   clear     - under the live price: `pair` is the level and its limit
 *               (a small holding's is never further under than the loss limit)
 *   passed    - price is at or under it: `pair` is a new level under the price,
 *               or null without a live price or anything to work one out from
 *   unchecked - above it when last seen, but that price is not live: no pair
 * `level` is the one on file unless the loss limit moved it, with `limited` set.
 * `pair.trigger` is always under the price.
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
  if (!live || price === null) return { state: "unchecked", level: near.toNumber() || level, live: false, pair: null };
  const limited = lossLimitStop(level, price, rule);
  const trigger = limited ?? near.toNumber();
  const basis = limited === null ? null : lossRoom(new Decimal(price), {}).name;
  return {
    state: "clear", level: trigger || level, live, ...(limited === null ? {} : { limited: true }),
    pair: trigger > 0 ? { trigger, limit: limitUnder(trigger, { volumeUsd, step }), basis } : null,
  };
}

/**
 * The stop-limit of every tier under a live price, by `tier_stops` in
 * backend/holding_defense.py: { conservative, normal, aggressive, very_aggressive },
 * each { trigger, limit, basis }. Normal is the pair guardStop gives. Conservative is
 * never closer than Normal and the aggressive two are never further, so a tier
 * with nowhere to go equals Normal. Null when there is no pair to start from.
 */
export function tierStops(input) {
  const { pair: normal } = guardStop(input);
  if (!normal) return null;
  const tiers = { conservative: normal, normal, aggressive: normal, very_aggressive: normal };
  const swing = swingRoom(input);
  if (!swing) return tiers;
  const { step, volumeUsd } = input;
  const spot = new Decimal(input.price);
  const room = swing.atr.times(swing.times);
  const at = (level, basis) => {
    const trigger = stepDown(level, step).toNumber();
    return { trigger, limit: limitUnder(trigger, { volumeUsd, step }), basis };
  };
  const cap = lossRoom(spot, input, WIDE_SHARE);
  const wide = room.times(WIDE_SHARE);
  const furthest = cap.room.lt(wide) ? at(spot.minus(cap.room), cap.name) : at(spot.minus(wide), atrText(swing.times * WIDE_SHARE));
  if (furthest.trigger > 0 && furthest.trigger < normal.trigger) tiers.conservative = furthest;
  const gap = closestGap(spot, step);
  const close = room.times(CLOSE_SHARE);
  const near = Decimal.max(normal.trigger, spot.minus(Decimal.max(close, gap)));
  const closest = at(near, gap.gt(close) ? "As close to the price as a stop may start" : atrText(swing.times * CLOSE_SHARE));
  if (closest.trigger > normal.trigger) tiers.very_aggressive = closest;
  const middle = at(near.plus(normal.trigger).div(2), "Halfway between Normal and Very aggressive");
  if (middle.trigger > normal.trigger) tiers.aggressive = middle;
  return tiers;
}

/**
 * Every stop the slider can set, the furthest first: { trigger, limit }. It goes
 * in even steps from the furthest tier to as close to the price as a stop may
 * start, with the tiers themselves in between. By `stop_ladder` in
 * backend/holding_defense.py.
 */
export function stopLadder({ price, step, volumeUsd }, tiers) {
  const spot = new Decimal(price);
  const levels = new Set(Object.values(tiers).map(({ trigger }) => trigger));
  const first = new Decimal(Math.min(...levels));
  const way = spot.minus(closestGap(spot, step)).minus(first);
  for (let number = 1; number <= LADDER_STEPS; number += 1) {
    const level = stepDown(first.plus(way.times(number).div(LADDER_STEPS)), step);
    if (level.gt(first)) levels.add(level.toNumber());
  }
  return [...levels].sort((a, b) => a - b).map((trigger) => ({ trigger, limit: limitUnder(trigger, { volumeUsd, step }) }));
}

/** What the rules above need to know about a holding. */
function holdingRule(holding, step) {
  const facts = postureFacts(holding);
  const entry = holding?.briefEntry ?? {};
  return {
    level: facts.stop ?? facts.derivedStop, price: facts.price, live: Boolean(facts.priceTrusted),
    // The published defense already sits on a price step.
    aligned: positive(entry.deep_structure_floor) !== null,
    floor: entry.deep_structure_floor, slowAtr: entry.atr_48h,
    fastAtr: positive(entry.hourly_atr) ?? positive(facts.hourlyAtr) ?? positive(entry.atr) ?? positive(facts.atr),
    units: facts.units, tier: holding?.tier ?? entry.tier,
    // The brief knows each coin's price step; without it the page and Set stops round differently.
    volumeUsd: holding?.volume_24h_usd ?? entry.volume_24h_usd,
    step: step ?? holding?.price_increment ?? entry.price_increment,
    estimated: facts.stop === null && facts.derivedStop !== null,
  };
}

/**
 * The same judgement for a holding's stop, or for the estimate that stands in for
 * a missing one. `shown` is the stop every screen shows: the level on file or,
 * once price has passed that, the one that would be set now. Null without one.
 */
export function stopFor(holding, { step } = {}) {
  const { estimated, ...rule } = holdingRule(holding, step);
  const guard = guardStop(rule);
  const passed = guard.state === "passed";
  return { ...guard, shown: passed ? guard.pair?.trigger ?? null : guard.level, estimated: estimated && !passed };
}

/** The limit under the stop `stopFor` shows: the least that stop sells at. Null without a stop. */
export const limitFor = (holding, { shown, pair }) => (shown === null ? null
  : pair?.limit ?? limitUnder(shown, holdingRule(holding)));

/**
 * What the slider can do with a holding: its `tiers`, every one of its `stops`,
 * and how far the coin moves in a normal `hour`. Null while there is no level or
 * no live price.
 */
export function ladderFor(holding, { step } = {}) {
  const rule = holdingRule(holding, step);
  const tiers = tierStops(rule);
  return tiers && { tiers, stops: stopLadder(rule, tiers), hour: rule.fastAtr };
}

/** The same judgement for a row of the holdings brief, whose stop the backend has already put on a price step. */
export const stopForRow = (row, feedLive = true) => guardStop({
  level: row.stop_trigger, price: row.price, aligned: true,
  live: feedLive && (!row.feed_state || row.feed_state === "LIVE"),
  floor: row.deep_structure_floor, fastAtr: positive(row.hourly_atr) ?? row.atr, slowAtr: row.atr_48h,
  units: row.quantity, tier: row.tier, volumeUsd: row.volume_24h_usd, step: row.price_increment,
});

/** Why there is no stop-limit pair to show. */
export const noPairText = ({ state, live }) => (!live ? "Waiting for a live price"
  : state === "passed" ? "No stop can be worked out yet" : "No room for a stop under this price");
