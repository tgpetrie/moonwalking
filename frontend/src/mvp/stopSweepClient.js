import { OrderApiError, ask } from "./coinbaseOrdersClient.js";

// Talks to backend/stop_sweep.py and backend/moving_stops.py. The server owns the
// plan and the run: this only sends which of its stops were chosen, never a price
// or a size.

const PLAN_TIMEOUT_MS = 60_000; // reads every coin, and candles for new ones
const TIMEOUT_MS = 15_000;
/** As many coins as one request for past prices may name. */
export const HISTORY_COINS = 6;

async function call(name, status, { method = "POST", body = {}, signal, timeoutMs = TIMEOUT_MS } = {}) {
  let answer;
  try {
    answer = await ask(`/api/portfolio/stops/${name}`, { method, body, signal, timeoutMs });
  } catch {
    throw new OrderApiError("The server did not answer.");
  }
  if (answer.payload.status === status) return answer.payload;
  throw new OrderApiError(answer.payload.error || "The server's answer could not be read.", {
    status: answer.status, payload: answer.payload, code: answer.payload.code || "unreadable",
  });
}

/** Every coin with the stops it can get, or why it gets none. Sends no order. */
export async function planStops({ signal } = {}) {
  const plan = await call("plan", "planned", { signal, timeoutMs: PLAN_TIMEOUT_MS });
  if (Array.isArray(plan.coins) && plan.plan_id && plan.expires_in_seconds > 0) return plan;
  throw new OrderApiError("The server's answer could not be read.", { code: "unreadable" });
}

/** How often past prices reached a stop at each distance, and the last week of them. */
export const stopHistories = (symbols, { signal } = {}) => call("history", "ok", { body: { symbols }, signal, timeoutMs: PLAN_TIMEOUT_MS });

/** Places these coins of a plan, next to the ones that were asked for before. Asking for a coin again changes nothing. */
export const startStops = (plan_id, coins) => call("start", "started", { body: { plan_id, coins } });
/** The current or last run, or null. */
export const stopsStatus = ({ signal } = {}) => call("status", "ok", { method: "GET", signal });
/** Sends no more orders. The one on its way still finishes. */
export const haltStops = () => call("halt", "ok");

/** The stops that move up by themselves, and what happened to them lately. */
export const movingStops = ({ signal } = {}) => call("moving", "ok", { method: "GET", signal });
/** Has a resting stop move up from now on. Without `live` it only shows where it would be. */
export const startMoving = (order_id, live) => call("moving/on", "ok", { body: { order_id, live }, timeoutMs: PLAN_TIMEOUT_MS });
/** Leaves a stop where it is from now on, or every one of them. */
export const stopMoving = (order_id) => call("moving/off", "ok", { body: order_id ? { order_id } : { all: true } });
