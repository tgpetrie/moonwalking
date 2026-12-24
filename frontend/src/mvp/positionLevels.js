import { postureFacts } from "./postureResolver.js";
import { limitUnder } from "./stopLimit.js";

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

/** The risk-levels payload redrawn at the row's levels. Untouched for coins not held. */
export function riskLevelsForPosition(data, position) {
  if (!hasOwnLevels(position)) return data;
  const facts = postureFacts(position);
  const plan = data?.plan || {};
  const stop = facts.stop ?? facts.derivedStop;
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
        trigger_price: stop, limit_price: stop === null ? null
          : limitUnder(stop, { volumeUsd: position.volume_24h_usd, step: position.price_increment }),
        distance_pct: pct(price, stop), invalidation_price: facts.supportLow,
        why: [
          facts.supportLow === null ? null : `Your portfolio row puts support at ${facts.supportLow}.`,
          stop === null ? "No stop level is on file for this holding."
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
