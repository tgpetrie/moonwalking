import { breachedLabel, postureFacts } from "./postureResolver.js";
import { noPairText, passedNote, stopFor } from "./stopGuard.js";

// A held coin's sheet shows the levels its table row shows. Both read
// postureFacts(), so stop, support, trim and ATR cannot disagree.

const pct = (from, to) => (from > 0 && to !== null ? ((to - from) / from) * 100 : null);

export function hasOwnLevels(position) {
  if (!position) return false;
  const facts = postureFacts(position);
  return facts.stop !== null || facts.trim !== null || facts.supportLow !== null;
}

/** The position, filled from the coin's own plan only when its row has no levels at all. */
export function positionWithPlan(position, plan) {
  if (!position || hasOwnLevels(position) || !plan?.available) return position;
  return {
    ...position,
    risk_levels: {
      ...(position.risk_levels || position.levels),
      stop: plan.stop?.trigger_price, trim: plan.profit?.first_trim_price,
      support_low: plan.support_zone?.low, support_high: plan.support_zone?.high, atr: plan.market_structure?.atr,
    },
  };
}

/** The coin's own plan is worked out once per load, so a newer price can already be through its stop. */
function planUnderPrice(data, price) {
  const { plan } = data || {};
  const trigger = plan?.stop?.trigger_price;
  if (!(price > 0) || !(trigger > 0) || price > trigger) return data;
  return {
    ...data,
    plan: {
      ...plan, current_price: price,
      stop: { ...plan.stop, trigger_price: null, limit_price: null, distance_pct: null, passed_price: trigger,
        note: `${breachedLabel(trigger)}. New levels need a refresh.` },
    },
  };
}

/** The risk-levels payload redrawn at the row's levels. A coin with none keeps its own plan, checked against `livePrice`. */
export function riskLevelsForPosition(data, position, livePrice = null) {
  const facts = position ? postureFacts(position) : null;
  if (!hasOwnLevels(position)) return planUnderPrice(data, facts?.priceTrusted ? facts.price : livePrice);
  const plan = data?.plan || {};
  // The playbook's own guard, so no tab can show a stop at or above the price.
  const guard = stopFor(position);
  const { pair } = guard;
  const price = facts.price ?? plan.current_price ?? null;
  const reward = facts.trim !== null && price !== null && facts.trim > price ? facts.trim - price : null;
  return {
    ...data,
    plan: {
      ...plan,
      available: true,
      product_id: plan.product_id || `${position.symbol}-USD`,
      current_price: price,
      from_position: true,
      stop: {
        ...plan.stop,
        trigger_price: pair?.trigger ?? null, limit_price: pair?.limit ?? null,
        level_on_file: guard.level, passed_price: guard.state === "passed" ? guard.level : null,
        note: passedNote(guard) ?? (guard.state === "none" || pair ? null : `${noPairText(guard)}.`),
        distance_pct: pct(price, pair?.trigger ?? null), invalidation_price: facts.supportLow,
        why: [
          facts.supportLow === null ? null : `Your portfolio row puts support at ${facts.supportLow}.`,
          guard.state === "none" ? "No stop level is on file for this holding."
            : guard.state === "passed" ? [passedNote(guard), pair && `It comes from: ${pair.basis}.`].filter(Boolean).join(" ")
            : facts.stop === null ? "No stop is on file, so this is an estimate: support minus one ATR."
              : "This is the same stop your portfolio row and Position Playbook use.",
        ].filter(Boolean),
      },
      profit: {
        ...plan.profit,
        first_trim_price: facts.trim, reward_pct: reward === null ? null : (reward / price) * 100,
        reward_risk_ratio: facts.rewardRisk,
      },
      support_zone: { ...plan.support_zone, low: facts.supportLow, high: facts.supportHigh },
      market_structure: { ...plan.market_structure, resistance: facts.resistance, atr: facts.atr, atr_pct: facts.atrPct ?? plan.market_structure?.atr_pct },
    },
  };
}
