import Decimal from "decimal.js";
import { getBackendBase } from "../config/api.js";
import { assumptionsFor, buildPlaybook, loadProductRules } from "./levelPlaybook.js";
import { decimal, quantize } from "./portfolioPlan.js";
import { passedNote, tiersFor } from "./stopGuard.js";
import { tierLabel } from "./stopTiers.js";

// Talks to backend/coinbase_orders.py and builds the ticket it is asked to
// preview. The server rechecks and re-rounds everything: numbers worked out
// here are requests and estimates, never what is finally sent.

const PREVIEW_TIMEOUT_MS = 30_000;
// Longer than a preview: a submit may also look for its own order on Coinbase.
const SUBMIT_TIMEOUT_MS = 60_000;
const RULES_TIMEOUT_MS = 4_000;
// Same rule as MIN_STOP_LIMIT_TICKS in backend/coinbase_orders.py.
export const MIN_STOP_LIMIT_TICKS = 2;
// How far above the live price a trim rests once price has reached its target.
export const REACHED_TRIM_PCT = 0.1;
// These are answered before the server looks at the order, so after a lost
// answer they say nothing about whether it was placed.
const SAYS_NOTHING = new Set([400, 401, 403, 404]);

export class OrderApiError extends Error {
  constructor(message, { status = 0, code = "unreachable", payload = {} } = {}) {
    super(message);
    this.name = "OrderApiError";
    this.status = status;
    this.code = code;
    this.payload = payload;
  }
}

/** The server's answer, { status, payload }. Throws when there is none in time. */
export async function ask(path, { method = "POST", body, signal, timeoutMs }) {
  const controller = new AbortController();
  const stop = () => controller.abort();
  const timer = setTimeout(stop, timeoutMs);
  if (signal?.aborted) stop();
  signal?.addEventListener("abort", stop, { once: true });
  try {
    const response = await fetch(`${getBackendBase()}${path}`, {
      method,
      credentials: "include",
      ...(method === "GET" ? { headers: { Accept: "application/json" } } : {
        headers: { Accept: "application/json", "Content-Type": "application/json" }, body: JSON.stringify(body),
      }),
      signal: controller.signal,
    });
    // An HTML error page from a proxy reads as an empty answer.
    const payload = await response.json().catch(() => null);
    return { status: response.status, payload: payload && typeof payload === "object" ? payload : {} };
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", stop);
  }
}

/** Coinbase's own preview of a ticket body. Sends no order. Throws OrderApiError. */
export async function previewOrder(body, { signal } = {}) {
  let answer;
  try {
    answer = await ask("/api/portfolio/orders/preview", { body, signal, timeoutMs: PREVIEW_TIMEOUT_MS });
  } catch {
    throw new OrderApiError("The server did not answer. No order was sent.");
  }
  const { status, payload } = answer;
  if (status === 200 && payload.status === "previewed" && payload.preview_id && payload.client_order_id && payload.expires_in_seconds > 0) return payload;
  throw new OrderApiError(payload.status && payload.error ? payload.error : "The order could not be previewed. No order was sent.", {
    status, payload, code: payload.code || "unreadable",
  });
}

/**
 * Places a previewed order. Never throws, because "no answer" is an outcome:
 *   placed  - Coinbase has the order
 *   refused - nothing was placed
 *   unknown - it may exist. Send the same preview again with `retry: true`;
 *             the server places one preview at most once.
 */
export async function submitOrder({ preview_id, client_order_id }, { retry = false } = {}) {
  let answer;
  try {
    answer = await ask("/api/portfolio/orders/submit", { body: { preview_id, client_order_id }, timeoutMs: SUBMIT_TIMEOUT_MS });
  } catch {
    return { outcome: "unknown", code: "unreachable", message: "The server did not answer.", payload: {} };
  }
  const { status, payload } = answer;
  const result = { code: payload.code || "unreadable", message: payload.error || "The server's answer could not be read.", payload };
  if (status === 200 && payload.status === "submitted" && payload.order_id) return { ...result, outcome: "placed" };
  const said = payload.status === "rejected" || payload.status === "unavailable";
  if (!said || payload.code === "submit_in_progress" || (retry && SAYS_NOTHING.has(status))) return { ...result, outcome: "unknown" };
  return { ...result, outcome: "refused" };
}

/** Coinbase's price and size steps for a holding, or null when they can't be read in time. */
export async function loadOrderRules(holding) {
  const price_increment = holding.price_increment ?? holding.quote_increment;
  if (price_increment && holding.base_increment) return { price_increment, base_increment: holding.base_increment };
  let timer;
  const late = new Promise((resolve) => { timer = setTimeout(() => resolve(null), RULES_TIMEOUT_MS); });
  try {
    return await Promise.race([loadProductRules(holding.symbol), late]);
  } finally {
    clearTimeout(timer);
  }
}

/** What the page last knew is free to sell, in the shape the server uses. */
export function rowBalance(holding) {
  const total = decimal(holding.quantity);
  const free = decimal(holding.available_quantity);
  if (total === null || free === null) return null;
  const locked = decimal(holding.held_quantity) ?? Decimal.max(0, total.minus(free));
  return {
    total: total.toFixed(), free: free.toFixed(), locked: locked.toFixed(), orders_known: holding.orders_known === true,
    open_sells: (holding.open_orders || []).filter((order) => order.side === "SELL").map((order) => ({
      order_id: order.order_id, product_id: order.product_id, order_type: order.order_type,
      size: order.remaining_size, stop_price: order.stop_price, limit_price: order.limit_price,
      stranded: Boolean(order.stop_triggered),
    })),
  };
}

/** Rounds a size down to one Coinbase accepts. Null when nothing is left. */
export function snapSize(size, baseIncrement) {
  const amount = decimal(size);
  const snapped = decimal(baseIncrement)?.gt(0) ? quantize(amount, baseIncrement, Decimal.ROUND_DOWN) : amount;
  return snapped?.gt(0) ? snapped : null;
}

function normalBasis({ level, stop }) {
  if (level.breached) return `New level: ${stop.basis}`;
  if (level.estimated) return "Estimate: support minus 1 ATR";
  if (level.capped) return "Swing stop, tightened by your loss cap";
  return level.defended ? "Swing stop: 48h, 2.5x hourly ATR" : "Your swing stop level";
}
/** Where the stop comes from. A tier with nowhere of its own to go rests at Normal. */
const stopBasis = ({ level, stop, normal, tier }) => (stop === normal
  ? `${tier === "normal" ? "" : "Same as Normal for this coin. "}${normalBasis({ level, stop })}`
  : `${tierLabel(tier)}: ${stop.basis}`);

/** What is free, when an open order already holds coins this share would need. Otherwise null. */
export function freeSize(holding, slicePct) {
  const balance = rowBalance(holding);
  const free = decimal(balance?.free);
  return free?.gt(0) && decimal(balance.total).times(slicePct).div(100).gt(free) ? free.toFixed() : null;
}

/**
 * Where a trim's limit rests. The server refuses one that would sell at once,
 * so past the target it sits just above the live price. `bid` is the live bid
 * from the server's last answer, which can be newer than the page's price.
 */
function trimLimit(target, { price, bid, tick }) {
  const live = Decimal.max(price, decimal(bid) ?? 0);
  if (live.lt(target)) return { limit: decimal(target), basis: "Your trim target" };
  const above = live.times(1 + REACHED_TRIM_PCT / 100);
  return {
    limit: quantize(above, tick, Decimal.ROUND_UP) ?? above.toSignificantDigits(8, Decimal.ROUND_UP),
    basis: "Trim target reached, so this rests just above the live price",
  };
}

/** The playbook's level, and for a stop the pair to place at this tier. */
const levelFor = (holding, { rules, intent, tier }) => {
  const { price, trim, protect } = buildPlaybook({ holding, slicePct: 100, rules: rules || {} });
  if (intent === "trim") return { price, level: trim };
  const tiers = tiersFor(holding, { step: rules?.price_increment });
  return { price, level: protect, stop: tiers?.[tier] ?? null, normal: tiers?.normal ?? null };
};

/**
 * The sell order for a choice made in the modal, from the playbook's levels.
 * `size` replaces the share when the owner picks an exact amount. Returns
 * `{ unavailable }` when there is no order to preview. A stop always starts
 * under the live price: once the saved one is passed the ticket takes the new
 * level under it, and `warning` says so.
 */
export function buildOrderTicket({ holding, rules, intent, tier, slicePct, size = null, bid = null }) {
  let { price, level, stop: placed, normal } = levelFor(holding, { rules, intent, tier });
  // The live bid in the server's last answer can already be under a stop worked out at the page's price.
  if (price !== null && decimal(bid)?.lte(placed?.trigger ?? 0)) {
    ({ price, level, stop: placed, normal } = levelFor({ ...holding, price_usd: Number(bid) }, { rules, intent, tier }));
  }
  if (price === null) return { unavailable: "There is no live price for this coin right now. Refresh to try again." };
  if (level.unavailable) return { unavailable: level.unavailable };
  if (intent !== "trim" && !placed) return { unavailable: passedNote(level.guard) };

  const quantity = decimal(holding.quantity);
  const amount = snapSize(size ?? quantity?.times(slicePct).div(100), rules?.base_increment);
  if (!amount) return { unavailable: quantity ? "This slice is smaller than Coinbase can sell." : "No quantity on record for this coin." };

  const tick = decimal(rules?.price_increment);
  const trim = intent === "trim" ? trimLimit(level.target, { price, bid, tick }) : null;
  const stop = trim ? null : decimal(placed.trigger);
  let limit = trim?.limit ?? decimal(placed.limit);
  if (stop && tick) limit = Decimal.min(limit, stop.minus(tick.times(MIN_STOP_LIMIT_TICKS)));
  if (!limit?.gt(0)) return { unavailable: "Coinbase's price step for this coin leaves no room for a limit under this stop." };

  const gross = amount.times(limit);
  const { feePct } = assumptionsFor(holding);
  const fee = gross.times(feePct).div(100);
  const gap = stop?.minus(limit);
  return {
    body: {
      symbol: holding.symbol, intent, base_size: amount.toFixed(), limit_price: limit.toFixed(),
      ...(stop ? { stop_price: stop.toFixed() } : {}),
    },
    basis: trim?.basis ?? stopBasis({ level, stop: placed, normal, tier }),
    bufferPct: level.bufferPct ?? null,
    warning: level.breached ? passedNote(level.guard) : null,
    // The server's field names, so the modal reads an estimate and a preview alike.
    estimate: {
      base_size: amount.toFixed(), limit_price: limit.toFixed(), stop_price: stop?.toFixed() ?? null,
      gross_proceeds: gross.toFixed(), estimated_fee: fee.toFixed(), net_proceeds: gross.minus(fee).toFixed(),
      commission_rate_pct: feePct,
      limit_buffer: gap ? { pct: gap.div(stop).times(100).toNumber(), value: gap.times(amount).toFixed() } : null,
    },
  };
}
