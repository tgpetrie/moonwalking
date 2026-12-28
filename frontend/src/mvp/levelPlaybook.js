import Decimal from "decimal.js";
import { buyBackPrice, quantize } from "./portfolioPlan.js";
import { postureFacts } from "./postureResolver.js";
import { positive, stopFor } from "./stopGuard.js";
import { limitBufferPct, limitUnder } from "./stopLimit.js";

// What selling, protecting or adding a slice would look like at the levels the
// Portfolio table already shows. Estimates only: nothing here places an order.

export const DEFAULT_ASSUMPTIONS = { feePct: 0.6, slippagePct: 0.1 };
/** The same, with what Coinbase charges this account once that is known (`fee_rate` in the portfolio). */
export const assumptionsFor = (holding) => (holding?.fee_rate == null ? DEFAULT_ASSUMPTIONS
  : { ...DEFAULT_ASSUMPTIONS, feePct: Number((holding.fee_rate * 100).toFixed(4)) });
// The tight stop for locking in a spike: 3.5% under price, or 1.2 hourly ATR
// when that is wider, so an ordinary hour does not trip it.
export const LOCK_PCT = 3.5;
export const LOCK_ATR = 1.2;

// Without Coinbase's increments the exact number still helps, just unrounded.
const round = (value, step, mode) => (positive(step) ? quantize(value, step, mode)?.toNumber() ?? 0 : value);
const rate = (pct) => {
  const parsed = Number(pct);
  return pct !== "" && Number.isFinite(parsed) && parsed >= 0 && parsed < 100 ? parsed / 100 : null;
};
const distance = (price, level) => (price === null ? null : ((level - price) / price) * 100);

export function buildPlaybook({ holding, slicePct = 25, addUsd = 100, rules = {}, assumptions = assumptionsFor(holding) }) {
  const facts = postureFacts(holding);
  const price = facts.priceTrusted ? facts.price : null;
  const { units, supportLow, supportHigh } = facts;
  const tick = rules.price_increment;
  const lot = rules.base_increment;
  const total = positive(holding?.portfolio_total_usd);
  const fee = rate(assumptions.feePct);
  const slip = rate(assumptions.slippagePct);
  const base = { price, rounded: Boolean(positive(tick) && positive(lot)) };
  if (fee === null || slip === null) {
    const unavailable = "Enter percentages from 0 to below 100.";
    return { ...base, trim: { unavailable }, protect: { unavailable }, lock: { unavailable }, add: { unavailable } };
  }
  const slice = units > 0 ? round(new Decimal(units).times(slicePct).div(100).toNumber(), lot, Decimal.ROUND_DOWN) : 0;
  // The price that buys the slice back. For a stop it counts from the limit, the least it can
  // sell at, as the order screen does.
  const again = (sold) => buyBackPrice(slice * sold * (1 - fee), slice, fee, sold, tick);
  const tooSmall = units > 0 ? "This slice is smaller than Coinbase can sell." : "No quantity on record for this coin.";
  // Weight with the traded cash moved in or out of the coin. It uses the price
  // behind the portfolio total, so the starting weight matches the table's.
  const bookPrice = facts.marketValue > 0 && units > 0 ? facts.marketValue / units : price;
  const weight = (quantity, otherCash) => (price === null || total === null ? null
    : ((quantity * bookPrice) / (total + otherCash)) * 100);

  const trim = (() => {
    if (facts.trim === null) return { unavailable: "No trim target yet." };
    const target = round(facts.trim, tick, Decimal.ROUND_HALF_UP);
    if (!(slice > 0)) return { target, distancePct: distance(price, facts.trim), unavailable: tooSmall };
    const reached = price !== null && price >= facts.trim;
    const gross = slice * (reached ? price : target);
    const net = gross * (1 - fee);
    return {
      target, reached, distancePct: distance(price, facts.trim), quantity: slice, gross, fee: gross * fee, net, buyBack: again(reached ? price : target),
      weightBefore: weight(units, 0), weightAfter: price === null ? null : weight(units - slice, net - slice * bookPrice),
    };
  })();

  const execution = { volumeUsd: holding?.volume_24h_usd, step: tick };
  const bufferPct = limitBufferPct(execution.volumeUsd);
  const protect = (() => {
    const guard = stopFor(holding, { step: tick });
    const { pair, level: trigger } = guard;
    if (guard.state === "none") return { unavailable: "No stop level yet: support or ATR is missing." };
    if (guard.state === "clear" && !pair) return { unavailable: "Coinbase's price step leaves no room for a stop under this price." };
    const level = facts.stop ?? facts.derivedStop;
    const entry = holding?.briefEntry;
    const floor = positive(entry?.deep_structure_floor);
    const breached = guard.state === "passed";
    const share = (units * slicePct) / 100;
    const kept = (at) => slice * at * (1 - slip) * (1 - fee);
    // `trigger` is the level on file. Once price has passed it, only `fallback` can be placed.
    const result = { guard, trigger, limit: breached ? null : pair?.limit ?? null, bufferPct, breached, estimated: guard.estimated, distancePct: distance(price, level),
      fallback: breached && pair ? { ...pair, distancePct: distance(price, pair.trigger), atRisk: share * (price - pair.trigger), net: kept(pair.trigger), buyBack: again(pair.limit) } : null,
      defended: floor !== null, capped: Boolean(entry?.risk_capped), structural: floor !== null && floor < level ? floor : null };
    if (!(slice > 0)) return { ...result, unavailable: tooSmall };
    return {
      ...result, breached, quantity: slice,
      // Same definition as the table's "Dollars at risk", so 100% matches it.
      atRisk: price === null ? null : share * (breached ? price : price - level),
      net: breached || !pair ? null : kept(trigger),
      buyBack: breached || !pair ? null : again(pair.limit),
    };
  })();

  const lock = (() => {
    if (price === null) return { unavailable: "Waiting for a live price." };
    if (protect.breached) return { unavailable: "Price is already under the swing stop. Review your exit." };
    const hourly = positive(facts.hourlyAtr) ?? positive(holding?.briefEntry?.atr);
    const wide = hourly !== null && hourly * LOCK_ATR > (price * LOCK_PCT) / 100;
    const level = price - (wide ? hourly * LOCK_ATR : (price * LOCK_PCT) / 100);
    const trigger = level > 0 ? round(level, tick, Decimal.ROUND_DOWN) : 0;
    if (!(trigger > 0)) return { unavailable: "This coin moves too much for a tight stop." };
    if (protect.trigger >= trigger) return { unavailable: "Your swing stop is already this tight." };
    const limit = limitUnder(trigger, execution);
    const result = {
      trigger, limit, bufferPct, distancePct: distance(price, trigger),
      basis: wide ? `${LOCK_ATR}x 1H ATR` : `${LOCK_PCT}% under price`,
    };
    if (!(slice > 0)) return { ...result, unavailable: tooSmall };
    return { ...result, quantity: slice, atRisk: (price - trigger) * slice, net: slice * trigger * (1 - slip) * (1 - fee), buyBack: again(limit) };
  })();

  const add = (() => {
    if (supportLow === null) return { unavailable: "No support zone yet." };
    const zone = { low: supportLow, high: supportHigh };
    if (price === null) return { ...zone, unavailable: "Waiting for a live price." };
    if (price < supportLow) return { ...zone, unavailable: "Price is below support, so this is not an add zone now." };
    const inside = price <= supportHigh;
    const buyAt = round(inside ? price : supportHigh, tick, Decimal.ROUND_HALF_UP);
    const unitCost = buyAt * (1 + slip) * (1 + fee);
    const quantity = round(addUsd / unitCost, lot, Decimal.ROUND_DOWN);
    if (!(quantity > 0)) return { ...zone, unavailable: "This amount is smaller than Coinbase can buy." };
    const cost = quantity * unitCost;
    const cash = holding?.cash_usd == null ? null : Number(holding.cash_usd);
    return {
      ...zone, inside, buyAt, quantity, cost, distancePct: distance(price, buyAt),
      weightAfter: units === null ? null : weight(units + quantity, quantity * bookPrice - cost),
      averageAfter: facts.basisVerified && facts.entry !== null && units > 0 ? (units * facts.entry + cost) / (units + quantity) : null,
      shortOfCash: cash !== null && Number.isFinite(cash) && cash < cost,
    };
  })();

  return { ...base, trim, protect, lock, add };
}

/** The saved form of a trim and stop plan, or null while either is missing or no trusted price can confirm the stop. */
export function paperPlanFrom({ price, trim, protect }, { slicePct, assumptions }) {
  if (price === null || trim.unavailable || protect.unavailable || protect.breached) return null;
  return {
    paper: true, action: "exit", status: "preview", errors: [], slice_pct: slicePct,
    fee_pct: Number(assumptions.feePct), spread_pct: Number(assumptions.slippagePct),
    order_type: "stop_limit", stop_mode: protect.estimated ? "estimated" : "suggested",
    stop_trigger_price: protect.trigger, stop_limit_price: protect.limit, stop_quantity: protect.quantity,
    trim_ladder: [{ pct: slicePct, quantity: trim.quantity, price: trim.target }], net_cash_unlocked: trim.net,
  };
}

const ruleCache = new Map();

/** Coinbase's public price and size steps for a USD pair, or null. */
export function loadProductRules(symbol) {
  const product = `${String(symbol || "").toUpperCase().replace(/-USDC?$/, "")}-USD`;
  if (!ruleCache.has(product)) {
    ruleCache.set(product, (async () => {
      try {
        const response = await fetch(`https://api.exchange.coinbase.com/products/${encodeURIComponent(product)}`, { credentials: "omit" });
        const body = response.ok ? await response.json() : null;
        if (positive(body?.quote_increment) && positive(body?.base_increment)) {
          return { price_increment: body.quote_increment, base_increment: body.base_increment };
        }
      } catch { /* The playbook shows unrounded estimates instead. */ }
      ruleCache.delete(product);
      return null;
    })());
  }
  return ruleCache.get(product);
}
