import Decimal from "decimal.js";

export function decimal(value) {
  if (value == null || String(value).trim() === "") return null;
  try {
    const result = new Decimal(value);
    return result.isFinite() ? result : null;
  } catch {
    return null;
  }
}

export function quantize(value, step, rounding) {
  const amount = decimal(value);
  const increment = decimal(step);
  if (!amount?.gt(0) || !increment?.gt(0)) return null;
  return amount.div(increment).toDecimalPlaces(0, rounding).times(increment);
}

export function roundToIncrement(value, increment) {
  return quantize(value, increment, Decimal.ROUND_HALF_UP)?.toNumber() ?? null;
}
export const PAPER_PLAN_STORAGE_PREFIX = "bhabit.paper_plan.";

export function savePaperPlan(symbol, plan, owner) {
  if (plan.errors?.length || plan.action === "buy") throw new Error("Only valid exit previews can be armed.");
  const payload = { ...plan, owner, symbol: String(symbol || "").toUpperCase(), status: "armed", saved_at: new Date().toISOString() };
  window.localStorage.setItem(`${PAPER_PLAN_STORAGE_PREFIX}${owner ? encodeURIComponent(owner) + "." : ""}${payload.symbol}`, JSON.stringify(payload));
  window.dispatchEvent(new CustomEvent("bhabit:paper-plan", { detail: payload }));
  return payload;
}
