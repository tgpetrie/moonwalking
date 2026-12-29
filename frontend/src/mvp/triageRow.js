import { coverShare } from "./orderProtection.js";
import { orderAction, postureFacts } from "./postureResolver.js";
import { stopFor } from "./stopGuard.js";

// What one row of the holdings list says about a coin's stop and what to do,
// each thing once. The full reading stays in the row's details.

const under = (price, level) => (price > 0 && level !== null ? `${(((price - level) / price) * 100).toFixed(1)}% under` : null);

/**
 * The Stop column: { price, note, state }. A stop that rests on Coinbase and one
 * that is only suggested must never look alike, so `state` says which it is:
 * "set", "part", "reached", "suggested" or "none".
 */
export function rowStop(holding, { coverage }) {
  const { price } = postureFacts(holding);
  if (!coverage) return { price: null, note: null, state: "none" };
  const { kind, prices, pct, reached } = coverage;
  if (kind === "passed") return { price: reached, note: "reached", state: "reached" };
  if (kind === "full") return { price: prices[0], note: `${under(price, prices[0])} · set`, state: "set" };
  if (kind === "partial") return { price: prices[0], note: `covers ${coverShare(pct)}`, state: "part" };
  const { shown } = stopFor(holding);
  if (shown === null) return { price: null, note: "no level yet", state: "none" };
  return { price: shown, note: `${under(price, shown)} · ${kind === "none" ? "not set" : "not checked"}`, state: "suggested" };
}

/**
 * The "Do this" column: the `order` to open where the coin asks for one, the
 * `status` where that says more than the order, and `why` where the Stop column
 * has not said it already.
 */
export function rowAction(holding, read) {
  const { posture, label, tempTone, coverage, guard, brief, broke, calm } = read;
  const kind = coverage?.kind;
  const action = orderAction(read);
  const order = action && (action.intent === "trim"
    ? { intent: "trim", text: Number(holding.unrealized_pnl_usd) > 0 ? "Take profit" : "Trim", tone: "warm" }
    : { intent: "protect", text: kind === "partial" ? "Cover the rest" : "Set stop", tone: "hot" });
  const status = order && ["SET_STOP", "HOLD", "TRIM"].includes(posture) ? null : { text: label, tone: tempTone };
  const said = calm || posture === "STOP_ARMED"
    || (posture === "SET_STOP" && (kind === "none" || kind === "partial"))
    || (posture === "HOLD" && guard && kind !== "passed");
  return { order, status, why: said ? (broke ? "Support has broken." : null) : brief };
}

/** Whether the row counts as one that needs a stop, whatever else is said about it. */
export const needsStop = (read) => read.posture === "SET_STOP" || (read.posture === "HOLD" && orderAction(read)?.intent === "protect");
