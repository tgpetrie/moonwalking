import { unitPrice } from "./portfolioFormat.js";

// What the resting Coinbase sell orders do for a holding. Read-only: nothing
// here places or changes an order.

// Lot rounding leaves crumbs, so just under 100% still counts as covered.
export const FULL_COVER_PCT = 95;
// A stop far under the level being pressed is not protection at that level.
export const MAX_STOP_GAP_PCT = 10;

const sum = (orders) => Math.min(100, orders.reduce((total, order) => total + (Number(order.covered_pct_of_holding) || 0), 0));
/** Covered share to the nearest percent, never rounded up into "full" or 100%. */
export const coverShare = (pct) => {
  if (pct > 0 && pct < 1) return "under 1%";
  const cap = pct < FULL_COVER_PCT ? FULL_COVER_PCT - 1 : pct < 99.95 ? 99 : 100;
  return `${Math.min(Math.round(pct), cap)}%`;
};
const covers = (pct) => `covers ${coverShare(pct)}`;

/**
 * `known` is null when the server sent no order data, false when Coinbase's
 * orders could not be fully read. Neither may be shown as "unprotected".
 */
export function orderProtection(holding, { price = null, level = null } = {}) {
  const orders = Array.isArray(holding?.open_orders) ? holding.open_orders : [];
  const known = typeof holding?.orders_known === "boolean" ? holding.orders_known : null;
  const under = (order) => price !== null && price <= order.stop_price;
  const stops = orders.filter((order) => order.protects_downside && order.stop_price > 0 && !under(order));
  // Triggered, or price is already through it: a limit that has not filled protects nothing.
  const passed = orders.filter((order) => order.side === "SELL" && order.stop_price > 0
    && (order.stop_triggered || (order.protects_downside && under(order))));
  const reference = level ?? price;
  const near = reference === null ? stops
    : stops.filter((order) => order.stop_price >= reference * (1 - MAX_STOP_GAP_PCT / 100));
  const lowest = (list) => (list.length ? Math.min(...list.map((order) => order.stop_price)) : null);
  return {
    known, stops, passed,
    coveredPct: sum(stops), stopPrice: lowest(stops),
    nearCoveredPct: sum(near), nearStopPrice: lowest(near),
  };
}

export const DEFAULT_ASSUMPTIONS = { feePct: 0.6, slippagePct: 0.1 };
/** The same, with what Coinbase charges this account once that is known (`fee_rate` in the portfolio). */
export const assumptionsFor = (holding) => (holding?.fee_rate == null ? DEFAULT_ASSUMPTIONS
  : { ...DEFAULT_ASSUMPTIONS, feePct: Number((holding.fee_rate * 100).toFixed(4)) });

/**
 * How far short of today's price a sale of one coin at `sale` leaves you, after
 * Coinbase's `fee` share. `Set stops` totals the same way: at each order's limit.
 */
export const shortfall = (price, sale, fee) => Math.max(0, price - sale * (1 - fee));

// The least a resting stop sells at: its limit. A bracket's `limit_price` is its
// take-profit, so its trigger stands in.
const floorOf = ({ order_type: type, limit_price: limit, stop_price: stop }) => (
  type !== "bracket" && limit > 0 ? Math.min(limit, stop) : stop);

/**
 * How much of a position Coinbase's resting stops cover, wherever they sit:
 * "full", "partial", "none", "passed" (a stop was reached and may not have
 * filled) or "unknown". Risk and distance use the Coinbase stop for the part it
 * covers and the page's own `stop` level for the rest. Risk is what selling at
 * each limit (`limit` under the page's stop) would leave short of today, after
 * the fee. Null means unmeasured.
 */
export function stopCoverage(holding, { price, units, stop, limit, fee }) {
  const { known, stops, passed, coveredPct } = orderProtection(holding, { price });
  const full = coveredPct >= FULL_COVER_PCT;
  const kind = passed.length ? "passed" : full ? "full" : coveredPct > 0 ? "partial" : known === true ? "none" : "unknown";
  const prices = stops.map((order) => order.stop_price).sort((a, b) => b - a);
  const openPct = full ? 0 : 100 - coveredPct;
  const measured = units !== null && price > 0 && (openPct === 0 || stop !== null);
  const riskUsd = !measured ? null
    : stops.reduce((total, order) => total + (shortfall(price, floorOf(order), fee) * units * (Number(order.covered_pct_of_holding) || 0)) / 100, 0)
      + (openPct ? (shortfall(price, limit, fee) * units * openPct) / 100 : 0);
  // The first level price would reach on the way down.
  const next = Math.max(...prices, ...(openPct && stop !== null ? [stop] : []));
  return {
    kind, known, prices, riskUsd,
    reached: passed.length ? passed[0].stop_price : null,
    pct: coveredPct, coveredUnits: units === null ? null : (units * coveredPct) / 100,
    distancePct: price > 0 && Number.isFinite(next) ? ((price - next) / price) * 100 : null,
  };
}

/** Plain lines for the row details and the playbook cards. */
export function orderLines(holding) {
  const stops = [];
  const trims = [];
  for (const order of Array.isArray(holding?.open_orders) ? holding.open_orders : []) {
    const share = covers(Number(order.covered_pct_of_holding) || 0);
    const bracket = order.order_type === "bracket";
    if (order.stop_price > 0) {
      const limit = !bracket && order.limit_price !== null ? `, limit ${unitPrice(order.limit_price)}` : "";
      const cushion = limit && order.protects_downside && order.limit_price >= order.stop_price ? " · no fill cushion" : "";
      const note = order.pending_cancel ? " · being cancelled" : order.stop_triggered ? " · triggered, not filled"
        : order.protects_downside ? "" : " · triggers when price rises";
      (order.protects_downside || order.stop_triggered || order.pending_cancel ? stops : trims)
        .push(`Stop ${unitPrice(order.stop_price)}${limit} · ${share}${cushion}${note}`);
    }
    if (bracket || !(order.stop_price > 0)) {
      trims.push(`Sell at ${unitPrice(order.limit_price)} · ${share}${order.pending_cancel ? " · being cancelled" : ""}`);
    }
  }
  const known = holding?.orders_known;
  const empty = typeof known !== "boolean" ? null : known ? "None open" : "Could not be checked";
  // Some orders were read but not all of them.
  const partial = known === false && stops.length + trims.length > 0;
  return { stops, trims, empty, partial };
}
