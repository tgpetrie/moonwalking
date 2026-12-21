import { deriveProximityState, normalizeRiskLevels } from "./portfolioRisk.js";

export function deriveAddZone(holding) {
  const state = holding?.proximity_state || deriveProximityState(holding);
  const levels = normalizeRiskLevels(holding);
  const raw = holding?.risk_levels || holding?.levels || {};
  const supportZone = raw.support_zone;
  const low = Number(supportZone?.low ?? supportZone?.lower ?? raw.support_low ?? raw.support ?? raw.band_low);
  const high = Number(supportZone?.high ?? supportZone?.upper ?? raw.support_high ?? raw.band_high ?? low);
  const validZone = Number.isFinite(low) && Number.isFinite(high) && high >= low;
  const trend = String(holding?.trend_state ?? raw.trend_state ?? raw.trend ?? holding?.intel?.trend ?? "up").toLowerCase();
  const broken = ["BROKE_SUPPORT", "NEAR_STOP", "STOP_HIT"].includes(state);
  if (broken) return { status: "do_not_add", label: "Do Not Add — Floor Broken", state, low: validZone ? low : null, high: validZone ? high : null };
  if (!validZone || trend === "down" || trend === "bearish") return { status: "unavailable", label: "Add zone unavailable", state, low: null, high: null };
  if (["ABOVE_SUPPORT", "TESTING_SUPPORT"].includes(state)) return { status: "clean", label: `Clean Dip-Buy Zone: ${low}–${high}`, state, low, high };
  return { status: "watch", label: "Add zone: wait for support test", state, low, high };
}

export function fallbackAlerts(holdings) {
  return (holdings || []).map((holding) => {
    const state = holding.proximity_state || deriveProximityState(holding);
    return { id: `proximity-${holding.symbol}`, symbol: holding.symbol, title: `${holding.symbol} is ${state.replaceAll("_", " ")}`, message: "Derived from current portfolio proximity state.", created_at: new Date().toISOString(), fallback: true };
  });
}

export function normalizeCleanZonePayload(payload) {
  const rows = payload?.setups || payload?.rows || payload?.springs || (Array.isArray(payload) ? payload : []);
  return Array.isArray(rows) ? rows : [];
}
