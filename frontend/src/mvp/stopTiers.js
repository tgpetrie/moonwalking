// How far under the price a stop starts. One rule makes all four: tierStops in
// stopGuard.js, and tier_stops in backend/holding_defense.py. How often stops
// like these were hit is in docs/PORTFOLIO_MODE.md, "Stop tiers".
//
// `place` is where the tier is on the slider. Around it, the slider goes by its name.
export const TIERS = [
  { key: "conservative", place: 0, label: "Conservative", note: "Far away. It sells less often, but you lose more when it does." },
  { key: "normal", place: 10, label: "Normal", note: "The usual distance, set by how much a coin swings." },
  { key: "aggressive", place: 20, label: "Aggressive", note: "Closer. You lose less, but ordinary dips sell it more often." },
  { key: "very_aggressive", place: 30, label: "Very aggressive", note: "Very close. You lose the least, but ordinary dips often sell it." },
];
/** The end of the slider: as close to the price as a stop may start. */
export const CLOSEST = 40;
/** Where the slider starts for someone who never moved it. */
export const USUAL_PLACE = 10;

const tierInfo = (key) => TIERS.find((tier) => tier.key === key) ?? null;
export const tierLabel = (key) => tierInfo(key)?.label ?? String(key);
/** The tier whose name a place on the slider goes by: the nearest one. */
export const tierNear = (place) => TIERS.reduce((best, tier) => (Math.abs(tier.place - place) < Math.abs(best.place - place) ? tier : best));

const storageKey = (owner) => `bhabit.stop-tier.v1.${encodeURIComponent(owner)}`;

/** Where the owner last left the slider on this device. */
export function savedPlace(owner) {
  if (!owner) return USUAL_PLACE;
  try {
    const saved = localStorage.getItem(storageKey(owner));
    // Before there was a slider, this held the name of a tier.
    const place = tierInfo(saved)?.place ?? Number.parseInt(saved, 10);
    return place >= 0 && place <= CLOSEST ? place : USUAL_PLACE;
  } catch {
    return USUAL_PLACE;
  }
}

export function savePlace(owner, place) {
  if (!owner) return;
  try { localStorage.setItem(storageKey(owner), String(place)); } catch { /* It holds until the window closes. */ }
}
