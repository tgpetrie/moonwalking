// Priced to a currency, so a stop or a trim target means nothing for these.
// Matches STABLECOINS in backend/macro_industry_scanner.py.
const STABLECOINS = new Set([
  "USDC", "USDT", "DAI", "PYUSD", "GUSD", "USDP", "PAX", "BUSD", "TUSD", "USDS", "USDE", "USD1", "FDUSD",
  "EURC", "EUROC", "GYEN", "UST", "LUSD", "FRAX", "MUSD", "RLUSD",
]);
export const isStablecoin = (symbol) => STABLECOINS.has(String(symbol || "").trim().toUpperCase());

export const PROXIMITY_ORDER = [
  "STOP_HIT",
  "NEAR_STOP",
  "BROKE_SUPPORT",
  "TESTING_SUPPORT",
  "ABOVE_SUPPORT",
  "NEAR_TRIM",
  "TRIM_HIT",
];

const numberOrNull = (value) => {
  const parsed = Number(value);
  return value === null || value === undefined || value === "" || !Number.isFinite(parsed)
    ? null
    : parsed;
};

export function normalizeRiskLevels(holding) {
  const levels = holding?.risk_levels || holding?.levels || holding || {};
  const price = numberOrNull(holding?.price_usd ?? holding?.current_price ?? levels.price);
  if (isStablecoin(holding?.symbol)) {
    return { price, stop: null, trim: null, entry: null, supportLow: null, supportHigh: null, hourlyAtr: null, armed: false };
  }
  const supportZone = levels.support_zone;
  const supportLow = numberOrNull(
    supportZone?.low ?? supportZone?.lower ?? levels.support_low ?? levels.support
  );
  const supportHigh = numberOrNull(
    supportZone?.high ?? supportZone?.upper ?? levels.support_high
  );
  return {
    price,
    stop: numberOrNull(holding?.briefEntry?.active_stop ?? levels.stop ?? levels.stop_price),
    trim: numberOrNull(levels.trim ?? levels.trim_price ?? levels.resistance),
    entry: numberOrNull(holding?.average_entry_price ?? holding?.cost_basis?.average_price),
    supportLow: supportLow === null ? null : Math.min(supportLow, supportHigh ?? supportLow),
    supportHigh: supportLow === null ? null : Math.max(supportLow, supportHigh ?? supportLow),
    hourlyAtr: numberOrNull(levels.hourly_atr ?? levels.atr_1h),
    armed: Boolean(levels.armed ?? holding?.armed_plan),
  };
}

export function deriveProximityState(holding) {
  const levels = normalizeRiskLevels(holding);
  const { price, stop, trim, supportLow, supportHigh, hourlyAtr } = levels;
  if (price === null) return "UNAVAILABLE";
  const atr = hourlyAtr > 0 ? hourlyAtr : price * 0.01;
  const hasZone = supportLow !== null && (stop === null || supportLow > stop);
  const gap = hasZone && stop !== null ? supportLow - stop : null;
  const nearStop = gap === null ? (holding?.tier === "large" ? 1.5 : 1.2) * atr : Math.min(0.5 * atr, 0.45 * gap);
  const breakBuffer = gap === null ? 0.15 * atr : Math.min(0.15 * atr, 0.25 * gap);
  if (stop !== null && price <= stop) return "STOP_HIT";
  if (trim !== null && price >= trim) return "TRIM_HIT";
  if (stop !== null && price <= stop + nearStop) return "NEAR_STOP";
  if (hasZone && price <= supportLow - breakBuffer) return "BROKE_SUPPORT";
  if (trim !== null && price >= trim - 0.5 * atr) return "NEAR_TRIM";
  if (hasZone && price <= supportHigh + 0.5 * atr) return "TESTING_SUPPORT";
  return hasZone || stop !== null || trim !== null ? "ABOVE_SUPPORT" : "UNAVAILABLE";
}

// A saved state can lag the price it is shown next to (the watch confirms
// states over several readings; the portfolio price can be minutes old).
// Never claim a level was hit when the displayed price says it was not.
export function consistentProximityState(state, holding) {
  if (!state) return undefined;
  const upper = String(state).toUpperCase();
  const { price, stop, trim } = normalizeRiskLevels(holding);
  if (upper === "STOP_HIT" && (price === null || stop === null || price > stop)) {
    return deriveProximityState(holding);
  }
  if (upper === "TRIM_HIT" && (price === null || trim === null || price < trim)) {
    return deriveProximityState(holding);
  }
  return upper;
}

export function urgencyFor(holding) {
  const state = holding?.proximity_state || deriveProximityState(holding);
  const index = PROXIMITY_ORDER.indexOf(state);
  return index === -1 ? PROXIMITY_ORDER.length : index;
}

export function sortHoldingsByUrgency(holdings) {
  return [...(holdings || [])].sort((a, b) => {
    const urgency = urgencyFor(a) - urgencyFor(b);
    if (urgency) return urgency;
    return (Number(b?.market_value_usd) || 0) - (Number(a?.market_value_usd) || 0);
  });
}

export function dollarValueAtRisk(holding) {
  const price = numberOrNull(holding?.price_usd ?? holding?.current_price);
  const stop = normalizeRiskLevels(holding).stop;
  const quantity = numberOrNull(holding?.quantity);
  if (price === null || stop === null || quantity === null || price <= stop) return 0;
  return (price - stop) * quantity;
}

export function portfolioRiskSummary(holdings) {
  return (holdings || []).reduce(
    (summary, holding) => {
      const state = holding?.proximity_state || deriveProximityState(holding);
      summary.byState[state] = (summary.byState[state] || 0) + 1;
      summary.risk += dollarValueAtRisk(holding);
      return summary;
    },
    { risk: 0, byState: {} }
  );
}

// Total of the rows `isSelected` keeps, counting only rows with a real market
// value. An unpriced holding is not worth $0: it is left out and counted, and
// a group of unpriced holdings only has no total at all.
export function selectionTotal(rows, isSelected) {
  let count = 0;
  let priced = 0;
  let total = 0;
  for (const row of rows || []) {
    if (!isSelected(row)) continue;
    count += 1;
    const value = Number(row?.market_value_usd);
    if (row?.market_value_usd != null && row.market_value_usd !== "" && Number.isFinite(value)) {
      priced += 1;
      total += value;
    }
  }
  return { count, priced, unpriced: count - priced, total: priced ? total : null };
}
