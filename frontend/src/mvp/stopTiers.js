// How far under the price a stop starts. One rule makes all four: tierStops in
// stopGuard.js, and tier_stops in backend/holding_defense.py.
//
// `hit` is how often a stop placed that far away and left alone was reached
// within 8 hours, in a year of hourly prices (docs/PORTFOLIO_MODE.md, "Stop
// tiers"). It describes the past. No tier earned more than another.
//
// `place` is where the tier is on the slider.
export const TIERS = [
  { key: "conservative", place: 0, label: "Conservative", note: "Furthest from the price. Rides out big swings, and loses the most when it is hit.", hit: "1 in 16" },
  { key: "normal", place: 10, label: "Normal", note: "BHABIT's usual distance, set by how much each coin swings.", hit: "1 in 5" },
  { key: "aggressive", place: 20, label: "Aggressive", note: "Closer to the price. Loses less when it is hit, but ordinary dips hit it more often.", hit: "1 in 3" },
  { key: "very_aggressive", place: 30, label: "Very aggressive", note: "As close as still makes sense. Loses the least, and ordinary dips hit it the most.", hit: "half" },
];
/** The end of the slider: as close to the price as a stop may start. */
export const CLOSEST = 40;
export const USUAL_TIER = "normal";
export const TIER_OPTIONS = TIERS.map(({ key, label }) => [key, label]);

export const tierInfo = (key) => TIERS.find((tier) => tier.key === key) ?? null;
export const tierLabel = (key) => tierInfo(key)?.label ?? String(key);

const storageKey = (owner) => `bhabit.stop-tier.v1.${encodeURIComponent(owner)}`;

/** Where the owner last left the slider on this device. */
export function savedPlace(owner) {
  const usual = tierInfo(USUAL_TIER).place;
  if (!owner) return usual;
  try {
    const saved = localStorage.getItem(storageKey(owner));
    // Before there was a slider, this held the name of a tier.
    const place = tierInfo(saved)?.place ?? Number.parseInt(saved, 10);
    return place >= 0 && place <= CLOSEST ? place : usual;
  } catch {
    return usual;
  }
}

export function savePlace(owner, place) {
  if (!owner) return;
  try { localStorage.setItem(storageKey(owner), String(place)); } catch { /* It holds until the window closes. */ }
}

/** The tier nearest to it. The order screen starts there. */
export function savedTier(owner) {
  const place = savedPlace(owner);
  const off = (tier) => Math.abs(tier.place - place);
  return TIERS.reduce((best, tier) => (off(tier) < off(best) ? tier : best)).key;
}
