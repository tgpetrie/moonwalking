import { revalue } from "./portfolioTotals.js";
import { DUST_USD } from "./postureResolver.js";

// The watch list's three groups. One number decides, the 24-hour change, so the
// rule can be said on screen.
export const HEAT_PCT = 3;

export const HEAT_GROUPS = [
  { key: "hot", name: "Hot", rule: `Up ${HEAT_PCT}% or more in 24 hours`, open: true },
  { key: "between", name: "In between", rule: `Moved less than ${HEAT_PCT}% in 24 hours`, open: false },
  { key: "cold", name: "Cold", rule: `Down ${HEAT_PCT}% or more in 24 hours`, open: true },
  { key: "unknown", name: "No 24-hour price", rule: "Coinbase gives no figure", open: false },
];

const positive = (value) => (Number(value) > 0 ? Number(value) : null);

export function heatOf(pct) {
  if (typeof pct !== "number" || !Number.isFinite(pct)) return "unknown";
  if (pct >= HEAT_PCT) return "hot";
  return pct <= -HEAT_PCT ? "cold" : "between";
}

/**
 * Profit and loss for one coin: the Coinbase holding at the price shown (the
 * Portfolio's own arithmetic), else the move since it was added, if a price was
 * saved then.
 */
export function coinResult(holding, price, addedPrice) {
  if (holding) {
    const row = revalue(holding, price);
    const value = row.market_value_usd ?? null;
    return {
      held: true,
      tiny: value !== null && Number(value) < DUST_USD,
      pnl: row.unrealized_pnl_usd ?? null,
      pct: row.unrealized_pnl_pct ?? null,
    };
  }
  const now = positive(price);
  const then = positive(addedPrice);
  return { held: false, tiny: false, pnl: null, pct: now && then ? ((now - then) / then) * 100 : null };
}

/** Rows ({heat, result}) into the groups that have any, in the order given. */
export function groupByHeat(rows) {
  return HEAT_GROUPS.map((group) => {
    const members = rows.filter((row) => row.heat === group.key);
    const known = members.map((row) => row.result?.pnl).filter((pnl) => pnl !== null && pnl !== undefined);
    return {
      ...group,
      count: members.length,
      main: members.filter((row) => !row.result?.tiny),
      tiny: members.filter((row) => row.result?.tiny),
      pnl: known.length ? known.reduce((sum, pnl) => sum + Number(pnl), 0) : null,
    };
  }).filter((group) => group.count);
}
