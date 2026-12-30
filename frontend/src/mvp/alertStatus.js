import { deriveProximityState } from "./portfolioRisk.js";
import { postureFacts, resolvePosture } from "./postureResolver.js";

// The alert log has no expiry, so an alert is only "live" while the holding it
// names still looks the way it says. Everything else keeps its place in the
// history with the reason it no longer counts.

// A move or a volume burst is news for an hour; a level holds until price leaves it.
const MOVE_SECONDS = 60 * 60;
const HALT_SECONDS = 24 * 60 * 60;

export const ALERT_STATUS = {
  live: "Active now", moved: "Price has moved on", expired: "Expired", unheld: "Not held",
  dust: "Dust position", unpriced: "No fresh price", repeat: "Earlier alert", resumed: "Trading again",
  mover: "Market mover",
};

// Which way an alert points for a coin you hold. The market scan only reports coins going up.
const TONES = {
  trim_hit: "up", near_trim: "up", support_held: "up", sharp_rise: "up", market_mover: "up",
  stop_hit: "down", near_stop: "down", support_broken: "down", sharp_drop: "down",
  pair_halted: "danger",
};
/** "up", "down", "danger" when the coin cannot be traded, or "flat" when it says neither. */
export const alertTone = ({ kind }) => TONES[kind] ?? "flat";

function stillTrue(kind, holding, facts, age) {
  const { price, stop, trim, supportLow } = facts;
  // The saved state can lag a recovery. The watch's near flags are judged
  // against the current price; without them, measure it here.
  const derived = deriveProximityState(holding);
  const nearStop = holding.briefEntry?.near_stop ?? derived === "NEAR_STOP";
  const nearTrim = holding.briefEntry?.near_trim ?? derived === "NEAR_TRIM";
  // Back at or above support is not "near the stop", as in the row's posture.
  const aboveSupport = supportLow !== null && (stop === null || supportLow > stop) && price >= supportLow;
  const breached = stop !== null && price <= stop;
  const atTrim = trim !== null && price >= trim;
  switch (kind) {
    case "stop_hit": return breached;
    case "near_stop": return !breached && !aboveSupport && Boolean(nearStop);
    case "support_broken": return !breached && supportLow !== null && price < supportLow;
    case "support_held": return supportLow !== null && price >= supportLow && age <= HALT_SECONDS;
    case "trim_hit": return atTrim;
    case "near_trim": return !atTrim && Boolean(nearTrim);
    default: return age <= MOVE_SECONDS;
  }
}

/** Alerts newest first, each with `status` and `age` in seconds. */
export function classifyAlerts(alerts, holdings, now = Date.now() / 1000) {
  const held = new Map((holdings || []).map((row) => [String(row.symbol || "").toUpperCase(), row]));
  const seen = new Set();
  return [...(alerts || [])].sort((a, b) => b.ts - a.ts).map((alert) => {
    const symbol = String(alert.symbol || "").toUpperCase();
    const age = Math.max(0, now - alert.ts);
    const holding = held.get(symbol);
    const key = `${symbol}|${alert.kind}`;
    const repeat = seen.has(key);
    seen.add(key);
    const status = () => {
      // Market-wide news about any coin, not a call on a holding: never "live".
      if (alert.kind === "market_mover") return "mover";
      if (!holding || Number(holding.quantity) === 0) return "unheld";
      const { posture } = resolvePosture(holding);
      if (posture === "DUST") return "dust";
      if (repeat) return "repeat";
      // A halted pair has no price by definition; a live one is trading again.
      if (alert.kind === "pair_halted" && holding.briefEntry?.feed_state === "LIVE" && !holding.price_feed_stale) return "resumed";
      if (alert.kind === "pair_halted") return age <= HALT_SECONDS ? "live" : "expired";
      if (posture === "CHECK_DATA") return "unpriced";
      if (stillTrue(alert.kind, holding, postureFacts(holding), age)) return "live";
      return ["sharp_drop", "sharp_rise", "volume_spike"].includes(alert.kind) ? "expired" : "moved";
    };
    return { ...alert, age, status: status() };
  });
}
