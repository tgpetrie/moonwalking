// A held coin as the Portfolio page shows it. The coin sheet reads the same
// thing wherever it is opened, so its levels cannot differ from the page's.
import { useEffect, useState } from "react";
import { fetchHoldingsBrief, fetchPortfolio } from "./portfolioApi.js";
import { consistentProximityState } from "./portfolioRisk.js";
import { portfolioTotals, revalue, withAllocation } from "./portfolioTotals.js";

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

/** The signed-in owner's holding of `symbol`, or null. Anyone else gets null. */
export function useHeldPosition(symbol, owner) {
  const [found, setFound] = useState(null);
  useEffect(() => {
    if (!symbol || !owner) return undefined;
    let current = true;
    Promise.all([fetchPortfolio(), fetchHoldingsBrief().catch(() => null)])
      .then(([portfolio, brief]) => {
        const holdings = Array.isArray(portfolio?.holdings) ? portfolio.holdings : [];
        const cash = holdings.filter((holding) => holding.is_cash);
        const priced = holdings.filter((holding) => !holding.is_cash)
          .map((holding) => heldPosition(holding, { brief, portfolio }));
        const totals = portfolioTotals(priced, cash, portfolio?.summary);
        const match = withAllocation(priced, totals.total)
          .find((holding) => String(holding.symbol || "").toUpperCase() === symbol);
        if (current) {
          setFound({ symbol, owner, position: match && {
            ...match, owner, portfolio_total_usd: totals.known ? totals.total : null, cash_usd: totals.cash,
          } });
        }
      })
      .catch(() => {});
    return () => { current = false; };
  }, [symbol, owner]);
  return found && found.symbol === symbol && found.owner === owner ? found.position ?? null : null;
}
