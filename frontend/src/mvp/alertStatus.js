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

/** Where the price is now against the holding's own levels. */
function against(holding, { price, stop, trim, supportLow }) {
  // The saved state can lag a recovery. The watch's near flags are judged
  // against the current price; without them, measure it here.
  const derived = deriveProximityState(holding);
  const nearStop = holding.briefEntry?.near_stop ?? derived === "NEAR_STOP";
  const nearTrim = holding.briefEntry?.near_trim ?? derived === "NEAR_TRIM";
  // Back at or above support is not "near the stop", as in the row's posture.
  const aboveSupport = supportLow !== null && (stop === null || supportLow > stop) && price >= supportLow;
  const breached = stop !== null && price <= stop;
  const atTrim = trim !== null && price >= trim;
  return {
    breached, atTrim,
    nearStop: !breached && !aboveSupport && Boolean(nearStop),
    nearTrim: !atTrim && Boolean(nearTrim),
    underSupport: supportLow !== null && price < supportLow,
  };
}

function stillTrue(kind, holding, facts, age) {
  const at = against(holding, facts);
  switch (kind) {
    case "stop_hit": return at.breached;
    case "near_stop": return at.nearStop;
    case "support_broken": return !at.breached && at.underSupport;
    case "support_held": return facts.supportLow !== null && !at.underSupport && age <= HALT_SECONDS;
    case "trim_hit": return at.atTrim;
    case "near_trim": return at.nearTrim;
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

// The Alerts page asks a plainer question of the same facts: is there anything to do?
export const PAGE_STATUS = {
  act: "Act now", watch: "Watch", resolved: "Resolved", none: "No action",
  unknown: "Can't tell right now", earlier: "Earlier alert",
};

// A coin at its stop was near it first, and under its support before that. Alerts
// on one side of the price are one story, so only the newest of them is open.
const STOP_SIDE = ["support_broken", "near_stop", "stop_hit"];
const PROFIT_SIDE = ["near_trim", "trim_hit"];
// What an open alert says: where the price is now, not where it was when it fired.
const OPEN_WORDS = {
  stop_hit: "at or below its suggested stop", near_stop: "near its suggested stop",
  support_broken: "below its support zone", trim_hit: "at its take-profit level",
  near_trim: "close to its take-profit level", pair_halted: "can't be sold on Coinbase right now",
};

function judge({ kind }, holding, age) {
  const facts = postureFacts(holding);
  const { posture } = resolvePosture(holding);
  const unknown = (note) => ({ status: "unknown", note });
  const moved = { status: "resolved", note: "Price moved back" };
  if (posture === "DUST") return { status: "none", note: "You hold under $1" };
  if (kind === "pair_halted") {
    const feed = holding.briefEntry?.feed_state;
    if (feed === "LIVE") return { status: "resolved", note: "Trading again" };
    return feed === "PAIR_HALTED" || feed === "NO_MARKET" ? { status: "watch", words: OPEN_WORDS.pair_halted } : unknown("No fresh price");
  }
  if (!(facts.price > 0) || holding.price_feed_stale) return unknown("No fresh price");
  if (kind === "sharp_rise" || kind === "sharp_drop") return { status: "watch" };

  const at = against(holding, facts);
  if (kind === "support_held") {
    if (facts.supportLow === null) return unknown("No support level to check");
    // Good news only while the coin stays clear of its stop.
    if (at.underSupport || at.breached || at.nearStop) return moved;
    return { status: age <= HALT_SECONDS ? "watch" : "none" };
  }
  if (PROFIT_SIDE.includes(kind)) {
    const level = at.atTrim ? "trim_hit" : at.nearTrim ? "near_trim" : null;
    if (level) return { status: "watch", words: OPEN_WORDS[level] };
    return facts.trim === null ? unknown("No take-profit level to check") : moved;
  }
  if (STOP_SIDE.includes(kind)) {
    const stopLevel = at.breached ? "stop_hit" : at.nearStop ? "near_stop" : null;
    if (stopLevel) {
      // Coinbase sells this one by itself, so there is nothing left to do by hand.
      if (posture === "STOP_ARMED") return { status: "watch", words: OPEN_WORDS[stopLevel], note: "Your Coinbase stop covers it" };
      const act = stopLevel === "stop_hit" || holding.tier === "large";
      return { status: act ? "act" : "watch", words: OPEN_WORDS[stopLevel] };
    }
    if (kind === "support_broken" && at.underSupport) return { status: "watch", words: OPEN_WORDS.support_broken };
    // The server still counts the stop as hit: wait until it agrees with the price.
    if (posture === "CHECK_DATA") return unknown("Price and stop signal disagree");
    const level = kind === "support_broken" ? facts.supportLow : facts.stop;
    return level === null ? unknown("No level to check") : moved;
  }
  return { status: "none" };
}

/**
 * Coins that need action now, alert or no alert. A coin that stays under its
 * stop does not alert again, so its one alert can be older than the page shows.
 */
export const needAction = (holdings) => (holdings || []).filter((row) => judge({ kind: "stop_hit" }, row, 0).status === "act");

/** When an alert last fired: one line can stand for repeats, timed by the first. */
export const lastFired = (alert) => alert.last_ts ?? alert.ts;

/**
 * Alerts newest first, each with what the Alerts page says about it now: a
 * `status` from PAGE_STATUS, its `words`, a short `note`, the live `price_now`
 * and the size of the position (`tier`, `small`). `holdings` null means nothing
 * is known about them yet, which is not the same as holding nothing.
 */
export function judgeAlerts(alerts, holdings, now = Date.now() / 1000) {
  const held = holdings && new Map(holdings.map((row) => [String(row.symbol || "").toUpperCase(), row]));
  const told = new Set();
  return [...(alerts || [])].sort((a, b) => lastFired(b) - lastFired(a)).map((alert) => {
    const { kind } = alert;
    const symbol = String(alert.symbol || "").toUpperCase();
    const age = Math.max(0, now - lastFired(alert));
    const holding = held?.get(symbol);
    const answer = () => {
      if (kind === "volume_spike" || kind === "market_mover") return { status: "none" };
      if (held && (!holding || (holding.quantity !== null && Number(holding.quantity) === 0))) return { status: "resolved", note: "Not held now" };
      if ((kind === "sharp_rise" || kind === "sharp_drop") && age > MOVE_SECONDS) return { status: "none" };
      const found = holding ? judge(alert, holding, age) : { status: "unknown", note: "No fresh price" };
      if (!["act", "watch", "unknown"].includes(found.status)) return found;
      const story = `${symbol} ${STOP_SIDE.includes(kind) ? "stop" : PROFIT_SIDE.includes(kind) ? "profit" : kind}`;
      if (told.has(story)) return { status: "earlier" };
      told.add(story);
      return found;
    };
    const live = holding && !holding.price_feed_stale && holding.price_usd > 0;
    return {
      note: null, ...alert, ...answer(),
      tier: holding?.tier ?? null,
      // By its size now. A coin no longer held keeps the size it had.
      small: holding?.tier ? holding.tier === "small" : Boolean(alert.small),
      price_now: live ? Number(holding.price_usd) : null,
    };
  });
}
