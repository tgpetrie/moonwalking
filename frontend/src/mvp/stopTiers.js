// How far under the price a stop starts. One rule makes all four: tierStops in
// stopGuard.js, and tier_stops in backend/holding_defense.py.
//
// `hit` is how often a stop placed that far away and left alone was reached
// within 8 hours, in a year of hourly prices (docs/PORTFOLIO_MODE.md, "Stop
// tiers"). It describes the past. No tier earned more than another.
export const TIERS = [
  { key: "conservative", label: "Conservative", note: "Furthest from the price. Rides out big swings, and loses the most when it is hit.", hit: "1 in 16" },
  { key: "normal", label: "Normal", note: "BHABIT's usual distance, set by how much each coin swings.", hit: "1 in 5" },
  { key: "aggressive", label: "Aggressive", note: "Closer to the price. Loses less when it is hit, but ordinary dips hit it more often.", hit: "1 in 3" },
  { key: "very_aggressive", label: "Very aggressive", note: "As close as still makes sense. Loses the least, and ordinary dips hit it the most.", hit: "half" },
];
export const USUAL_TIER = "normal";
export const TIER_OPTIONS = TIERS.map(({ key, label }) => [key, label]);

export const tierInfo = (key) => TIERS.find((tier) => tier.key === key) ?? null;
export const tierLabel = (key) => tierInfo(key)?.label ?? String(key);

const storageKey = (owner) => `bhabit.stop-tier.v1.${encodeURIComponent(owner)}`;

/** The tier the owner picked last on this device. */
export function savedTier(owner) {
  if (!owner) return USUAL_TIER;
  try {
    return tierInfo(localStorage.getItem(storageKey(owner)))?.key ?? USUAL_TIER;
  } catch {
    return USUAL_TIER;
  }
}

export function saveTier(owner, tier) {
  if (!owner || !tierInfo(tier)) return;
  try { localStorage.setItem(storageKey(owner), tier); } catch { /* It holds until the window closes. */ }
}
