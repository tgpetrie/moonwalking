import Decimal from "decimal.js";
import { quantize } from "./portfolioPlan.js";
import { postureFacts } from "./postureResolver.js";

// What selling, protecting or adding a slice would look like at the levels the
// Portfolio table already shows. Estimates only: nothing here places an order.

export const DEFAULT_ASSUMPTIONS = { feePct: 0.6, slippagePct: 0.1 };
export const STOP_LIMIT_GAP_PCT = 0.35;
const MAX_PROTECT_DISTANCE = 0.12;

const positive = (value) => {
  const parsed = Number(value);
  return value !== null && value !== undefined && value !== "" && Number.isFinite(parsed) && parsed > 0 ? parsed : null;
};
// Without Coinbase's increments the exact number still helps, just unrounded.
const round = (value, step, mode) => (positive(step) ? quantize(value, step, mode)?.toNumber() ?? 0 : value);
const rate = (pct) => {
  const parsed = Number(pct);
  return pct !== "" && Number.isFinite(parsed) && parsed >= 0 && parsed < 100 ? parsed / 100 : null;
};
const distance = (price, level) => (price === null ? null : ((level - price) / price) * 100);

export function buildPlaybook({ holding, slicePct = 25, addUsd = 100, rules = {}, assumptions = DEFAULT_ASSUMPTIONS }) {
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
    return { ...base, trim: { unavailable }, protect: { unavailable }, add: { unavailable } };
  }
  const slice = units > 0 ? round(new Decimal(units).times(slicePct).div(100).toNumber(), lot, Decimal.ROUND_DOWN) : 0;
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
      target, reached, distancePct: distance(price, facts.trim), quantity: slice, gross, fee: gross * fee, net,
      weightBefore: weight(units, 0), weightAfter: price === null ? null : weight(units - slice, net - slice * bookPrice),
    };
  })();

  const protect = (() => {
    const structural = facts.stop ?? facts.derivedStop;
    if (structural === null) return { unavailable: "No stop level yet: support or ATR is missing." };
    const entry = holding?.briefEntry;
    const material = ["large", "medium"].includes(holding?.tier ?? entry?.tier);
    const reference = positive(entry?.volatility_reference_price);
    const planSpot = positive(entry?.plan_spot);
    const wide = (spot) => spot !== null && structural < spot * (1 - MAX_PROTECT_DISTANCE);
    // Keep the published reference fixed between briefs, including when price
    // crosses it. A stop already reached still needs the breach message.
    const useReference = material && (price === null || structural < price)
      && (wide(price) || (wide(planSpot) && entry?.active_mode !== "v2"));
    const validReference = reference > structural && reference < planSpot
      && !entry?.stale && !holding.briefStale
      && reference >= Math.max(planSpot, price ?? 0) * (1 - MAX_PROTECT_DISTANCE);
    if (useReference && !validReference) {
      return { structural, unavailable: "Waiting for a closer protection level." };
    }
    const level = useReference ? reference : structural;
    const trigger = round(level, tick, Decimal.ROUND_HALF_UP);
    const onFile = useReference || facts.stop === null ? null : positive(entry?.stop_limit);
    const limitFromFeed = onFile !== null && onFile < level;
    const limit = round(limitFromFeed ? onFile : level * (1 - STOP_LIMIT_GAP_PCT / 100), tick, Decimal.ROUND_DOWN);
    const result = { trigger, limit, limitFromFeed, estimated: facts.stop === null, distancePct: distance(price, level),
      structural: useReference ? structural : null };
    if (!(slice > 0)) return { ...result, unavailable: tooSmall };
    const breached = price !== null && price <= level;
    const share = (units * slicePct) / 100;
    return {
      ...result, breached, quantity: slice,
      // Same definition as the table's "Dollars at risk", so 100% matches it.
      atRisk: price === null ? null : share * (breached ? price : price - level),
      net: breached ? null : slice * trigger * (1 - slip) * (1 - fee),
    };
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

  return { ...base, trim, protect, add };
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
