import { DUST_USD } from "./postureResolver.js";

// One valuation for the whole Portfolio page. Every total (header, pills,
// weights, playbook) is added up from the same rows at the same prices, so the
// numbers on screen always sum.

const num = (value) => {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
};
const cents = (value) => Math.round(value * 100) / 100;

/** The row at its live price: value and profit move with the price shown. */
export function revalue(holding, livePrice) {
  const price = num(livePrice);
  const quantity = num(holding.quantity);
  if (!(price > 0)) return holding;
  if (quantity === null) return { ...holding, price_usd: price };
  const value = quantity * price;
  const before = num(holding.market_value_usd);
  const pnl = num(holding.unrealized_pnl_usd);
  const cost = before !== null && pnl !== null ? before - pnl : null;
  return {
    ...holding, price_usd: price, market_value_usd: value,
    ...(cost !== null && {
      unrealized_pnl_usd: value - cost,
      unrealized_pnl_pct: cost > 0 ? ((value - cost) / cost) * 100 : holding.unrealized_pnl_pct,
    }),
  };
}

/**
 * Coins + dust + cash = total. Coins with no price are counted, never valued
 * at $0; coins at an older price stay in the total and are reported.
 */
export function portfolioTotals(coins, cashRows = [], summary = {}) {
  let material = 0, dust = 0, unpriced = 0, stale = 0, staleCount = 0;
  for (const coin of coins) {
    const value = num(coin.market_value_usd);
    if (value === null) { unpriced += 1; continue; }
    if (value < DUST_USD) dust += value;
    else {
      material += value;
      if (coin.price_feed_stale) { stale += value; staleCount += 1; }
    }
  }
  const cashValues = cashRows.map((row) => num(row.market_value_usd)).filter((value) => value !== null);
  const cash = cents(cashValues.length ? cashValues.reduce((sum, value) => sum + value, 0) : num(summary.cash_value_usd) ?? 0);
  const held = cents(cents(material) + cents(dust));
  // Same rule as the server: every row whose cost, and so profit, is known.
  const profits = [...coins, ...cashRows].map((row) => num(row.unrealized_pnl_usd)).filter((value) => value !== null);
  return {
    pnl: profits.length ? cents(profits.reduce((sum, value) => sum + value, 0)) : num(summary.known_unrealized_pnl_usd),
    total: cents(held + cash), coins: held, cash, unpriced, stale: cents(stale), staleCount,
    // Nothing could be valued at all: a $0 total would be a false statement.
    known: cashValues.length > 0 || num(summary.cash_value_usd) !== null || unpriced < coins.length,
  };
}

export function withAllocation(coins, total) {
  return coins.map((coin) => {
    const value = num(coin.market_value_usd);
    return value === null || !(total > 0) ? coin : { ...coin, allocation_pct: (value / total) * 100 };
  });
}
