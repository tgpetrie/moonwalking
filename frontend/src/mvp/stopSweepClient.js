import { OrderApiError, ask } from "./coinbaseOrdersClient.js";

// Talks to backend/stop_sweep.py. The server owns the plan and the run: this
// only sends which coins and tiers were chosen, never a price or a size.

const PLAN_TIMEOUT_MS = 60_000; // reads every coin, and candles for new ones
const TIMEOUT_MS = 15_000;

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

/** Every coin with its stop at each tier, or why it gets none. Sends no order. */
export async function planStops({ signal } = {}) {
  const plan = await call("plan", "planned", { signal, timeoutMs: PLAN_TIMEOUT_MS });
  if (Array.isArray(plan.coins) && plan.plan_id && plan.expires_in_seconds > 0) return plan;
  throw new OrderApiError("The server's answer could not be read.", { code: "unreadable" });
}

/** Starts placing a plan's stops. Asking again for the same plan starts nothing new. */
export const startStops = (plan_id, coins) => call("start", "started", { body: { plan_id, coins } });
/** The current or last run, or null. */
export const stopsStatus = ({ signal } = {}) => call("status", "ok", { method: "GET", signal });
/** Sends no more orders. The one on its way still finishes. */
export const haltStops = () => call("halt", "ok");
