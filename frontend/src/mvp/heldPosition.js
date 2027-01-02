// A held coin as the Portfolio page shows it. The coin sheet reads the same
// thing wherever it is opened, so its levels cannot differ from the page's.
import { useEffect, useState } from "react";
import { fetchHoldingsBrief, fetchPortfolio } from "./portfolioApi.js";
import { consistentProximityState } from "./portfolioRisk.js";
import { portfolioTotals, revalue, withAllocation } from "./portfolioTotals.js";

// How often the Portfolio page reads its levels, how long without one before the
// price counts as old, and how often it reads balances again.
export const BRIEF_REFRESH_MS = 8 * 1000;
export const BRIEF_OFFLINE_AFTER_MS = 60 * 1000;
const BALANCE_REREAD_MS = 10 * 60 * 1000;

function finiteOrNull(value) {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

/** The snapshot holding with the live price and the published levels on it. */
export function heldPosition(holding, { brief, market, plan, portfolio }) {
  const row = brief?.snapshot?.entries?.find(entry => entry.symbol === holding.symbol);
  const quote = market?.quotes?.[holding.symbol] ?? market?.latest_by_symbol?.[holding.symbol];
  const levels = holding.risk_levels ?? holding.levels ?? {};
  // The brief carries the live feed price its status was judged against;
  // show that one so the price and the status always agree.
  const feedState = brief?.offline && row?.feed_state ? "OFFLINE" : row?.feed_state;
  const livePrice = feedState === "LIVE" ? finiteOrNull(row.price) : null;
  // A coin with its own live price is fresh whatever the overall feed says.
  const priceStale = feedState ? feedState !== "LIVE"
    : Boolean(brief?.freshness?.price_feed_stale) || portfolio?.status === "stale";
  const merged = {
    ...revalue(holding, livePrice),
    volume_24h_usd: holding.volume_24h_usd ?? quote?.volume_24h_usd,
    volume_24h: holding.volume_24h ?? quote?.volume_24h,
    briefEntry: row, tier: row?.tier ?? holding.tier,
    ...(plan && { armed_plan: plan }),
    levels_stale_as_of: row?.available && row?.stale ? row.as_of ?? null : undefined,
    risk_levels: row?.available ? {
      ...levels,
      stop: row.active_stop ?? row.stop_trigger ?? levels.stop, trim: row.first_trim ?? levels.trim,
      support_low: row.support_low ?? levels.support_low, support_high: row.support_high ?? levels.support_high,
      hourly_atr: row.atr ?? levels.hourly_atr, support_touches: row.support_touches ?? levels.support_touches,
    } : levels,
  };
  merged.price_feed_stale = priceStale;
  merged.fee_rate = portfolio?.fee_rate ?? null;
  merged.reported_proximity_state = row?.proximity_state ?? holding.proximity_state;
  merged.proximity_state = consistentProximityState(merged.reported_proximity_state, merged);
  return merged;
}

/** Every coin in the brief as a holding, for a page that does not read balances. Null until there is a brief. */
export function heldFromBrief(brief) {
  const read = brief?.snapshot?.entries;
  if (!Array.isArray(read)) return null;
  // Too long without a read makes every price old, and a halt may be over by now.
  const entries = brief.offline ? read.map((entry) => ({ ...entry, feed_state: "OFFLINE" })) : read;
  return entries.map((entry) => heldPosition({
    symbol: entry.symbol, quantity: entry.quantity, price_usd: entry.price, market_value_usd: entry.value_usd,
    orders_known: entry.orders_known,
    open_orders: (entry.stop_orders ?? []).map((order) => ({ ...order, side: "SELL", protects_downside: true })),
  }, { brief: { ...brief, snapshot: { ...brief.snapshot, entries } } }));
}

function positionOf(symbol, owner, portfolio, brief) {
  const holdings = Array.isArray(portfolio?.holdings) ? portfolio.holdings : [];
  const cash = holdings.filter((holding) => holding.is_cash);
  const priced = holdings.filter((holding) => !holding.is_cash)
    .map((holding) => heldPosition(holding, { brief, portfolio }));
  const totals = portfolioTotals(priced, cash, portfolio?.summary);
  const match = withAllocation(priced, totals.total)
    .find((holding) => String(holding.symbol || "").toUpperCase() === symbol);
  return match ? { ...match, owner, portfolio_total_usd: totals.known ? totals.total : null, cash_usd: totals.cash } : null;
}

/**
 * The signed-in owner's holding of `symbol`, or null. Anyone else gets null.
 * Read again while the sheet is open, on the Portfolio page's own timing, so a
 * stop on screen is never judged against an old price.
 */
export function useHeldPosition(symbol, owner) {
  const [found, setFound] = useState(null);
  useEffect(() => {
    if (!symbol || !owner) return undefined;
    let current = true;
    let timer;
    let portfolio = null;
    let brief = null;
    let balancesAt = 0;
    let levelsAt = 0;
    const read = async () => {
      const due = !portfolio || Date.now() - balancesAt >= BALANCE_REREAD_MS;
      const [balances, levels] = await Promise.allSettled([due ? fetchPortfolio() : portfolio, fetchHoldingsBrief()]);
      if (!current) return;
      if (due && balances.status === "fulfilled") { portfolio = balances.value; balancesAt = Date.now(); }
      if (levels.status === "fulfilled") { brief = levels.value; levelsAt = Date.now(); }
      else if (brief && Date.now() - levelsAt > BRIEF_OFFLINE_AFTER_MS) brief = { ...brief, offline: true };
      if (!portfolio) {
        // Signed out or not their account: stop asking. Anything else: try again.
        if (![401, 403].includes(balances.reason?.status)) timer = setTimeout(read, BRIEF_REFRESH_MS);
        return;
      }
      // A coin the levels do not cover yet is priced from the balances, good for that same minute.
      const quoted = brief?.snapshot?.entries?.some((entry) => String(entry.symbol || "").toUpperCase() === symbol);
      const old = !quoted && Date.now() - balancesAt > BRIEF_OFFLINE_AFTER_MS;
      const position = positionOf(symbol, owner, old ? { ...portfolio, status: "stale" } : portfolio, brief);
      setFound({ symbol, owner, position });
      if (position) timer = setTimeout(read, BRIEF_REFRESH_MS);
    };
    read();
    return () => { current = false; clearTimeout(timer); };
  }, [symbol, owner]);
  return found && found.symbol === symbol && found.owner === owner ? found.position : null;
}
