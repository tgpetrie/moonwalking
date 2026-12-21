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
  const supportZone = levels.support_zone;
  const supportLow = numberOrNull(
    supportZone?.low ?? supportZone?.lower ?? levels.support_low ?? levels.support ?? levels.band_low
  );
  const supportHigh = numberOrNull(
    supportZone?.high ?? supportZone?.upper ?? levels.support_high ?? levels.resistance ?? levels.band_high
  );
  return {
    price,
    stop: numberOrNull(levels.stop ?? levels.stop_price),
    trim: numberOrNull(levels.trim ?? levels.trim_price ?? levels.resistance),
    supportLow,
    supportHigh: supportHigh ?? supportLow,
    hourlyAtr: numberOrNull(levels.hourly_atr ?? levels.atr_1h),
    armed: Boolean(levels.armed ?? holding?.armed_plan),
  };
}

export function deriveProximityState(holding) {
  const levels = normalizeRiskLevels(holding);
  const { price, stop, trim, supportLow, supportHigh, hourlyAtr } = levels;
  if (price === null) return "ABOVE_SUPPORT";
  const buffer = Math.max(hourlyAtr || 0, Math.abs(price) * 0.01);
  if (stop !== null && price <= stop) return "STOP_HIT";
  if (stop !== null && price <= stop + buffer) return "NEAR_STOP";
  if (supportLow !== null && price < supportLow) return "BROKE_SUPPORT";
  if (supportLow !== null && price <= (supportHigh ?? supportLow) + buffer) return "TESTING_SUPPORT";
  if (trim !== null && price >= trim) return "TRIM_HIT";
  if (trim !== null && price >= trim - buffer) return "NEAR_TRIM";
  return "ABOVE_SUPPORT";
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
