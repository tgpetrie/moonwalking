import { DEFAULT_ASSUMPTIONS } from "./levelPlaybook.js";
import { buyBackPrice } from "./portfolioPlan.js";
import { CLOSEST, TIERS } from "./stopTiers.js";

// The numbers behind the stop slider. Every stop is one the server offered
// (`rungs` in backend/stop_sweep.py). This picks one for each place of the
// slider, and works out what a sale there leaves and how often past prices came
// down that far. Distances are in percent under the price.

// This close it may sell within moments, as in backend/stop_sweep.py.
const TOO_CLOSE_PCT = 0.4;

/** The line through `points`, [[x, y], …] with x going up, read at x. Flat beyond its ends. */
function along(points, x) {
  const next = points.findIndex(([at]) => at >= x);
  if (next === -1) return points.at(-1)[1];
  const [x1, y1] = points[next];
  if (next === 0 || x1 === x) return y1;
  const [x0, y0] = points[next - 1];
  return y0 + ((x - x0) / (x1 - x0)) * (y1 - y0);
}

const toStep = (coin, stop, limit) => ({ stop, limit, under: (1 - Number(stop) / Number(coin.price)) * 100 });
/** The stop a coin of a run was sent with, wherever the slider is by now. */
export const sentStep = (coin, { stop_price: stop, limit_price: limit }) => toStep(coin, stop, limit);

/** A coin of the plan with its stops as numbers, the furthest first. */
export function withSteps(coin) {
  const steps = coin.rungs.map((rung) => toStep(coin, ...rung.split(" ")));
  const named = TIERS.filter(({ key }) => coin.tiers[key]).map(({ key, place }) => [place, steps[coin.tiers[key].rung].under]);
  // Coinbase can refuse the far end of a small holding. A tier there gets the furthest stop it takes.
  const refused = TIERS.filter(({ place }) => place < (named[0]?.[0] ?? CLOSEST)).map(({ place }) => [place, steps[0].under]);
  return { ...coin, steps, places: [...refused, ...named, [CLOSEST, steps.at(-1).under]] };
}

const tierAt = (coin, place) => TIERS.find((tier) => tier.place === place && coin.tiers[tier.key])?.key;

/** Which of the coin's stops a place on the slider stands for, and its tier when it is one. */
export function stepAt(coin, place) {
  const tier = tierAt(coin, place);
  if (tier) return { ...coin.steps[coin.tiers[tier].rung], rung: coin.tiers[tier].rung, tier };
  const under = along(coin.places, place);
  const off = (step) => Math.abs(step.under - under);
  const rung = coin.steps.reduce((best, step, i) => (off(step) < off(coin.steps[best]) ? i : best), 0);
  return { ...coin.steps[rung], rung };
}

/** From which place on the coin's stops are closer than `under`: -Infinity for all of them, Infinity for none. */
export function placeOf(coin, under) {
  if (under > coin.places[0][1]) return -Infinity;
  if (under <= coin.places.at(-1)[1]) return Infinity;
  return along(coin.places.map(([place, at]) => [-at, place]), -under);
}

export const tooClose = (step) => step.under < TOO_CLOSE_PCT - 1e-9;

// --- money ------------------------------------------------------------------

/** What Coinbase takes of a sale, as a share, and whether that is this account's own rate. */
export const feeOf = (plan) => ({ rate: plan.fee_rate ?? DEFAULT_ASSUMPTIONS.feePct / 100, known: plan.fee_rate != null });
export const worth = (coin) => Number(coin.base_size) * Number(coin.price);
/** The least a sale brings, after the fee: a filled stop never sells under its limit. */
export const kept = (coin, step, fee) => Number(coin.base_size) * Number(step.limit) * (1 - fee.rate);
/** The highest price at which that money buys the same coins back. */
export const buyBack = (coin, step, fee) => buyBackPrice(kept(coin, step, fee), coin.base_size, fee.rate, coin.price, step.stop, step.limit);
/** What selling and buying back costs, in percent of the price. */
export const roundTrip = (coin, fee) => fee.rate * 200 + (coin.spread_pct ?? 0);
/** From which place on a sale brings back `paid` for each coin: -Infinity for all of them, Infinity for none. */
export function evenFrom(coin, paid, fee) {
  const brings = coin.steps.map(({ limit, under }) => [Number(limit) * (1 - fee.rate), under]);
  if (paid <= brings[0][0]) return -Infinity;
  return paid > brings.at(-1)[0] ? Infinity : placeOf(coin, along(brings, paid));
}

// --- the past ---------------------------------------------------------------

/** How many percent of stops at this distance were hit within 8 hours, or null when unknown. */
export function hitShare(history, under) {
  if (!history?.available) return null;
  const steps = under / history.step_pct;
  const at = (n) => (n === 0 ? 100 : history.hit_pct[n - 1] ?? 0);
  const low = Math.floor(steps);
  return at(low) + (steps - low) * (at(low + 1) - at(low));
}

/** After how many percent of those hits price was back up within a day, or null when there were too few. */
export function backShare(history, under) {
  if (!history?.available) return null;
  return history.back_pct[Math.max(1, Math.round(under / history.step_pct)) - 1] ?? null;
}

// --- many coins on one slider -----------------------------------------------
// An entry is { coin, own, history }. `own` is the place of a coin that does not
// follow the slider, else undefined.

const mean = (numbers) => numbers.reduce((sum, n) => sum + n, 0) / numbers.length;

/** The average `hitShare` of the coins at every place, or null while none is known. */
export function riskLine(entries) {
  const known = entries.filter(({ history }) => history?.available);
  if (!known.length) return null;
  return Array.from({ length: CLOSEST + 1 }, (_, place) => (
    mean(known.map(({ coin, own, history }) => hitShare(history, stepAt(coin, own ?? place).under)))
  ));
}

/** From which place on most of the stops are closer than `pctOf(coin)`, or null when that is nowhere. */
export function mostFrom(entries, pctOf) {
  const from = entries.filter(({ coin }) => pctOf(coin) !== null).map(({ coin, own }) => {
    const pct = pctOf(coin);
    if (own === undefined) return placeOf(coin, pct);
    return stepAt(coin, own).under < pct ? -Infinity : Infinity;
  }).sort((a, b) => (a === b ? 0 : a - b));
  const place = from[Math.floor(from.length / 2)] ?? Infinity;
  return place === Infinity ? null : Math.max(0, place);
}
