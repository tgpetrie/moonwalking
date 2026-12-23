import { FULL_COVER_PCT, orderProtection } from "./orderProtection.js";
import { consistentProximityState, deriveProximityState, normalizeRiskLevels } from "./portfolioRisk.js";

// One plain-English posture per holding. Rules run strictly top-down, so bad
// data is caught before any rule that could read as a trade call. The levels
// describe recent price structure and are not outcome-validated: every brief
// says where price is and what to check, never what it will do.

export const DUST_USD = 1;
// A stop on a few dollars is still worth showing, but it must not outrank a
// real position just because the whole few dollars are already below the stop.
export const SMALL_POSITION_USD = 25;
// Share of the portfolio at which having no stop at all is worth a line.
export const LARGE_POSITION_PCT = 5;
export const MIN_REWARD_RISK = 1.5;
const RANGE_TOP_PCT = 90;
const MARKET_DOWN_24H_PCT = -3;
const MARKET_DOWN_1H_PCT = -1;

const SORT = { SET_STOP: 10, SET_STOP_SMALL: 15, TRIM: 20, CHECK_DATA: 30, STOP_ARMED: 35, ACCUMULATE: 40, HOLD: 50, NO_MARKET: 60, DUST: 90 };
const VERIFIED_BASIS = new Set(["complete", "manual", "blended"]);

const num = (value) => {
  if (value === null || value === undefined || value === "" || typeof value === "boolean") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
};

/** Level price short enough for one line, with real digits below a dollar. */
export function levelPrice(value) {
  const parsed = num(value);
  if (parsed === null) return "—";
  return `$${parsed.toLocaleString("en-US", Math.abs(parsed) >= 1
    ? { minimumFractionDigits: 2, maximumFractionDigits: 2 }
    : { maximumSignificantDigits: 5 })}`;
}

const gapPct = (from, to) => `${Math.abs(((to - from) / from) * 100).toFixed(1)}%`;

/**
 * BTC/ETH backdrop: "down", "ok", or null when nothing is known about it.
 * /data carries no 24h change for these two, so the owner's own BTC/ETH rows
 * supply it when held; the 1h move is the last resort.
 */
export function marketTrend(marketContext, holdings = []) {
  const data = marketContext?.data ?? marketContext ?? {};
  const regime = data.market_regime ?? data.regime;
  const labels = [typeof regime === "object" ? regime?.label : regime];
  let known = false;
  for (const symbol of ["BTC", "ETH"]) {
    const quote = data.quotes?.[symbol] ?? data.quotes?.[`${symbol}-USD`]
      ?? data.latest_by_symbol?.[symbol] ?? data.latest_by_symbol?.[`${symbol}-USD`];
    const held = holdings.find((row) => String(row?.symbol || "").toUpperCase() === symbol);
    labels.push(quote?.regime?.label ?? quote?.regime);
    const day = num(quote?.pct_24h ?? quote?.change_24h_pct ?? held?.price_change_24h_pct);
    const hour = num(quote?.pct_1h);
    if (day !== null || hour !== null) known = true;
    if ((day !== null && day <= MARKET_DOWN_24H_PCT) || (hour !== null && hour <= MARKET_DOWN_1H_PCT)) return "down";
  }
  const named = labels.filter((label) => typeof label === "string" && label.trim());
  if (named.some((label) => /risk[\s_-]*off|down|bear/i.test(label))) return "down";
  return known || named.length ? "ok" : null;
}

/** The measured numbers behind a posture, shared with the row's details. */
export function postureFacts(holding) {
  const levels = normalizeRiskLevels(holding);
  const raw = holding?.risk_levels || holding?.levels || {};
  const { price, stop, trim } = levels;
  const quantity = num(holding?.quantity);
  const marketValue = num(holding?.market_value_usd);
  const value = marketValue ?? (price !== null && quantity !== null ? price * quantity : null);
  const units = quantity ?? (value !== null && price > 0 ? value / price : null);
  const rewardRisk = price !== null && stop !== null && trim !== null && price > stop && trim > price
    ? (trim - price) / (price - stop) : null;
  const support = num(raw.support);
  const resistance = num(raw.resistance) ?? trim;
  const rangePct = price !== null && support !== null && resistance > support
    ? ((price - support) / (resistance - support)) * 100 : num(raw.range_position_pct);
  const atrPct = num(holding?.briefEntry?.atr_pct ?? raw.volatility_pct);
  const atr = num(raw.atr) ?? (atrPct !== null && price !== null ? (price * atrPct) / 100 : null);
  // No stop on file: one ATR under support is a stand-in, always labelled as an estimate.
  const derivedStop = stop === null && levels.supportLow !== null && atr > 0 && levels.supportLow > atr
    ? levels.supportLow - atr : null;
  const reported = String(holding?.reported_proximity_state ?? "").toUpperCase();
  const priceTrusted = price > 0 && !holding?.price_feed_stale
    && !(reported === "STOP_HIT" && (stop === null || price > stop));
  const basisStatus = String(holding?.cost_basis?.status || "unavailable");
  return {
    ...levels, marketValue, value, units, rewardRisk, resistance, rangePct, atr, atrPct, basisStatus, derivedStop, priceTrusted,
    basisVerified: VERIFIED_BASIS.has(basisStatus),
  };
}

// Only levels still ahead of price are something to watch for.
function tripwireFor({ price, stop, trim }) {
  if (stop !== null && price <= stop) return `Stop level ${levelPrice(stop)}`;
  const parts = [];
  if (stop !== null) parts.push(`< ${levelPrice(stop)} stop`);
  if (trim !== null && price < trim) parts.push(`> ${levelPrice(trim)} trim`);
  return parts.length ? `Watch ${parts.join(" or ")}` : null;
}

/** What Coinbase's own open orders change about a position pressing its stop. */
function orderBrief({ known, stopPrice, passed, nearCoveredPct, nearStopPrice }, { breached, broke, gap }) {
  if (passed.length) return `Your Coinbase stop at ${levelPrice(passed[0].stop_price)} was reached. Check whether it filled.`;
  if (nearCoveredPct > 0) return `Your Coinbase stop at ${levelPrice(nearStopPrice)} covers only ${Math.floor(nearCoveredPct + 0.05)}% of this.`;
  if (stopPrice !== null) return `Your Coinbase stop at ${levelPrice(stopPrice)} is far below this level.`;
  if (known !== true) return null;
  if (breached) return "Unprotected: price is under the stop level with no Coinbase stop open.";
  if (broke) return "Unprotected: support has broken with no Coinbase stop open.";
  return gap ? `Unprotected: ${gap} above the stop level with no Coinbase stop open.`
    : "Unprotected: pressing the stop level with no Coinbase stop open.";
}

/** One short order note for rows whose posture does not already say it. */
export function orderNote(holding, read) {
  if (["DUST", "CHECK_DATA", "SET_STOP", "STOP_ARMED"].includes(read.posture)) return null;
  const { price } = postureFacts(holding);
  const { known, stops, stopPrice, coveredPct, passed } = orderProtection(holding, { price });
  if (passed.length) return "Coinbase stop reached, check whether it filled";
  if (stops.length) return `Coinbase stop ${levelPrice(stopPrice)} covers ${Math.floor(coveredPct + 0.05)}%`;
  return known === true && num(holding.allocation_pct) >= LARGE_POSITION_PCT ? "No Coinbase stop open" : null;
}

export function resolvePosture(holding, { market = null } = {}) {
  const facts = postureFacts(holding);
  const { price, stop, trim, supportLow, supportHigh, value, units, rewardRisk, rangePct } = facts;
  const result = (posture, tempTone, label, brief, sortRank, extra = {}) => ({
    posture, tempTone, label, brief, tripwire: null, dollarAtRisk: null, sortRank, ...extra,
  });

  if (facts.marketValue !== null && facts.marketValue < DUST_USD) {
    return result("DUST", "muted", "Dust", "Under $1. Too small to manage.", SORT.DUST);
  }

  // Bad data: say so and stop. No tripwire either, since it cannot be judged.
  const check = (brief) => result("CHECK_DATA", "muted", "Check data", brief, SORT.CHECK_DATA);
  const reported = String(holding?.reported_proximity_state ?? holding?.proximity_state ?? "").toUpperCase();
  if (price === null || price <= 0) {
    // No price and no levels means nothing trades here, usually a delisted coin.
    // It cannot be acted on, so it must not push real positions down the page.
    const noMarket = stop === null && trim === null && supportLow === null;
    return { ...check("No live price. Check this coin on Coinbase."), ...(noMarket && { sortRank: SORT.NO_MARKET }) };
  }
  if (holding?.price_feed_stale) return check("Price feed is stale. Wait for a fresh price before acting.");
  if (reported === "STOP_HIT" && (stop === null || price > stop)) {
    return check("Stop signal and live price disagree. Check before acting.");
  }

  let state = consistentProximityState(reported, holding) || deriveProximityState(holding);
  // A saved break can lag a price that is already back at or above support.
  if (["NEAR_STOP", "BROKE_SUPPORT"].includes(state) && supportLow !== null
    && (stop === null || supportLow > stop) && price >= supportLow) state = deriveProximityState(holding);
  const breached = stop !== null && price <= stop;
  const toStop = stop !== null && units !== null ? Math.max(0, price - stop) * units : null;
  const tripwire = tripwireFor(facts);

  if (breached || state === "NEAR_STOP" || state === "BROKE_SUPPORT") {
    const small = value !== null && value < SMALL_POSITION_USD;
    const protection = orderProtection(holding, { price, level: stop ?? supportLow });
    if (!protection.passed.length && protection.nearCoveredPct >= FULL_COVER_PCT) {
      return result("STOP_ARMED", "armed", "Stop armed",
        `Coinbase stop at ${levelPrice(protection.nearStopPrice)} covers ${Math.floor(protection.nearCoveredPct + 0.05)}%.`,
        SORT.STOP_ARMED, { tripwire, dollarAtRisk: breached || stop === null ? value : toStop });
    }
    const brief = orderBrief(protection, {
      breached, broke: state === "BROKE_SUPPORT", gap: stop === null ? null : gapPct(price, stop),
    }) ?? (breached
      ? "Stop hit: price is under the stop level. Review your exit."
      : state === "BROKE_SUPPORT"
        ? stop === null ? "Support has broken and no stop level is set."
          : `Support has broken. The stop level is ${gapPct(price, stop)} below.`
        : stop === null ? "Price is pressing the stop level. Check your stop order."
          : `Only ${gapPct(price, stop)} above the stop level. Check your stop order.`);
    return result("SET_STOP", "hot", "Set stop", brief, small ? SORT.SET_STOP_SMALL : SORT.SET_STOP, {
      tripwire, dollarAtRisk: breached || stop === null ? value : toStop,
    });
  }

  const intelPosture = holding?.intel?.posture;
  const momentum = num((holding?.risk_levels || holding?.levels || {}).momentum_1h_pct);
  const reversal = intelPosture === "momentum_fading" || intelPosture === "pressure_adverse";
  const atTrim = trim !== null && price >= trim;
  const nearTop = state === "NEAR_TRIM" || (rangePct !== null && rangePct >= RANGE_TOP_PCT);
  if (atTrim || (nearTop && (reversal || momentum < 0))) {
    const where = atTrim ? "At the trim target" : "Near the top and fading";
    const extra = { tripwire, dollarAtRisk: toStop };
    if (!facts.basisVerified) {
      return result("REVIEW_RESISTANCE", "warm", "Review", `${where}. Cost basis is incomplete, so profit is unknown.`, SORT.TRIM, extra);
    }
    const pnl = num(holding?.unrealized_pnl_usd) ?? (facts.entry !== null ? price - facts.entry : null);
    const action = pnl === null ? "Review how much to keep."
      : pnl > 0 ? "Consider taking some profit." : "You are below cost, so review first.";
    return result("TRIM", "warm", "Trim", `${where}. ${action}`, SORT.TRIM, extra);
  }

  const hold = (brief) => result("HOLD", "neutral", "Hold", brief, SORT.HOLD, { tripwire, dollarAtRisk: toStop });
  const inSupport = supportLow > 0 && stop !== null && stop < supportLow && price >= supportLow && price <= supportHigh;
  if (inSupport) {
    if (reversal) return hold("Near support, but selling pressure is showing.");
    if (rewardRisk === null) return hold("Near support, but there is no upside level to measure.");
    if (rewardRisk < MIN_REWARD_RISK) return hold("Near support, but the reward is thin for the risk.");
    if (holding?.levels_stale_as_of !== undefined) return hold("Near support, but these levels need a refresh.");
    if (market === "down") return hold("Near support, waiting on BTC/ETH trend.");
    if (market !== "ok") return hold("Near support, but the BTC/ETH trend is unavailable.");
    return result("ACCUMULATE", "cool", "Accumulate",
      `In the support zone with ${rewardRisk.toFixed(1)}x reward for the risk.`, SORT.ACCUMULATE, { tripwire, dollarAtRisk: toStop });
  }

  if (stop === null && trim === null && supportLow === null) return hold("No price levels yet, so nothing to act on.");
  // Levels load after the holdings do, so never call a coin calm without its stop.
  if (stop === null) return hold("No stop level yet, so downside is not checked.");
  if (nearTop) return hold("Close to the trim level. No trigger yet.");
  if (state === "TESTING_SUPPORT") return hold("Just above support. No trigger yet.");
  return hold("Between levels. Nothing to do right now.");
}

/** Most urgent first; then dollars at risk; then position size. */
export function sortByPosture(rows) {
  // With no measurable stop distance, the whole position counts as exposed.
  const exposure = ({ read, holding }) => read.dollarAtRisk ?? num(holding.market_value_usd) ?? 0;
  return [...rows].sort((a, b) => a.read.sortRank - b.read.sortRank
    || exposure(b) - exposure(a)
    || (num(b.holding.market_value_usd) ?? 0) - (num(a.holding.market_value_usd) ?? 0));
}
