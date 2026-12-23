import { unitPrice } from "./portfolioFormat.js";

// What the resting Coinbase sell orders do for a holding. Read-only: nothing
// here places or changes an order.

// Lot rounding leaves crumbs, so just under 100% still counts as covered.
export const FULL_COVER_PCT = 95;
// A stop far under the level being pressed is not protection at that level.
export const MAX_STOP_GAP_PCT = 10;

const sum = (orders) => Math.min(100, orders.reduce((total, order) => total + (Number(order.covered_pct_of_holding) || 0), 0));
const covers = (pct) => `covers ${pct > 0 && pct < 1 ? "under 1" : Math.floor(pct + 0.05)}%`;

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

/** Plain lines for the row details and the playbook cards. */
export function orderLines(holding) {
  const stops = [];
  const trims = [];
  for (const order of Array.isArray(holding?.open_orders) ? holding.open_orders : []) {
    const share = covers(Number(order.covered_pct_of_holding) || 0);
    const bracket = order.order_type === "bracket";
    if (order.stop_price > 0) {
      const limit = !bracket && order.limit_price !== null ? `, limit ${unitPrice(order.limit_price)}` : "";
      const note = order.pending_cancel ? " · being cancelled" : order.stop_triggered ? " · triggered, not filled"
        : order.protects_downside ? "" : " · triggers when price rises";
      (order.protects_downside || order.stop_triggered || order.pending_cancel ? stops : trims)
        .push(`Stop ${unitPrice(order.stop_price)}${limit} · ${share}${note}`);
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
