import Decimal from "decimal.js";

function decimal(value) {
  if (value == null || String(value).trim() === "") return null;
  try {
    const result = new Decimal(value);
    return result.isFinite() ? result : null;
  } catch {
    return null;
  }
}

function quantize(value, step, rounding) {
  const amount = decimal(value);
  const increment = decimal(step);
  if (!amount?.gt(0) || !increment?.gt(0)) return null;
  return amount.div(increment).toDecimalPlaces(0, rounding).times(increment);
}

export function roundToIncrement(value, increment) {
  return quantize(value, increment, Decimal.ROUND_HALF_UP)?.toNumber() ?? null;
}
const floorLot = (value, step) => quantize(value, step, Decimal.ROUND_DOWN);

export function buildPaperPlan({
  holding,
  levels,
  stopMode = "suggested",
  customStop = "",
  slicePct = 25,
  orderType = "stop_market",
  slippageCapPct = 0.35,
  trimMode = "single",
  trimRungs = [25, 25, 50],
  moveStopToBreakeven = false,
  feePct = 0.6,
  feeRole = "taker",
  takerFeePct = feePct,
  rungPrices = [],
  spreadPct = 0.1,
  action = "exit",
  buySpendUsd = 100,
  portfolioTotalUsd = null,
  tickSize = holding?.price_increment ?? holding?.quote_increment,
  lotSize = holding?.base_increment,
}) {
  const current = decimal(levels?.current ?? holding?.price_usd);
  const entry = decimal(levels?.entry ?? holding?.average_entry_price ?? holding?.cost_basis?.average_price);
  const quantity = decimal(holding?.quantity);
  const atr = decimal(levels?.atr);
  const fee = decimal(feePct);
  const spread = decimal(spreadPct);
  const total = decimal(portfolioTotalUsd);
  const errors = [];
  if (!current?.gt(0) || !quantity?.gte(0)) errors.push("Current price and holding quantity are required.");
  if (![fee, spread].every(value => value?.gte(0) && value.lt(100))) errors.push("Enter fee and execution cost percentages from 0 to below 100.");
  if (![tickSize, lotSize].every(value => decimal(value)?.gt(0))) errors.push("Enter positive price and base increments.");

  const plan = {
    paper: true, action, status: "preview", errors, fee_role: feeRole,
    fee_pct: fee?.toNumber(), spread_pct: spread?.toNumber(),
    tick_size: tickSize, lot_size: lotSize, updated_portfolio_weight: null,
    stop_trigger_price: null, stop_limit_price: null, net_cash_unlocked: null,
    realized_pnl: null, remaining_quantity: null, buy_tokens: null, new_average_entry: null,
    trim_ladder: [], move_stop_to_breakeven: Boolean(moveStopToBreakeven),
  };
  if (action === "exit" && !(decimal(takerFeePct)?.gte(0) && decimal(takerFeePct).lt(100))) errors.push("Enter a valid taker fee for the stop.");
  if (errors.length) return plan;
  const feeRate = fee.div(100);
  const friction = spread.div(100);
  if (action === "buy") {
    const budget = decimal(buySpendUsd);
    const fill = quantize(current.times(friction.plus(1)), tickSize, Decimal.ROUND_UP);
    const unitCost = fill.times(feeRate.plus(1));
    const tokens = budget?.gt(0) && floorLot(budget.div(unitCost), lotSize);
    if (!tokens || !tokens.gt(0)) {
      errors.push("Budget must cover at least one base increment including fees.");
      return plan;
    }
    const spent = tokens.times(unitCost);
    const after = quantity.plus(tokens);
    const equity = total?.minus(spent).plus(tokens.times(current));
    return Object.assign(plan, {
      buy_price: fill.toNumber(), buy_tokens: tokens.toNumber(), buy_spend_usd: spent.toNumber(),
      fee_usd: tokens.times(fill).times(feeRate).toNumber(),
      new_average_entry: entry?.gt(0) ? quantity.times(entry).plus(spent).div(after).toNumber() : null,
      updated_portfolio_weight: total?.gt(0) && equity.gt(0) ? after.times(current).div(equity).toNumber() : null,
    });
  }

  const suggested = decimal(levels?.stop);
  let stop = suggested;
  if (stopMode === "custom") stop = decimal(customStop);
  if (stopMode === "tight" || stopMode === "swing") stop = atr?.gt(0) ? current.minus(atr.times(stopMode === "tight" ? 0.5 : 2)) : null;
  const trigger = decimal(roundToIncrement(stop, tickSize));
  const cap = decimal(slippageCapPct);
  const limit = trigger && cap?.gte(0) && cap.lt(100)
    ? quantize(trigger.times(new Decimal(1).minus(cap.div(100))), tickSize, Decimal.ROUND_UP) : null;
  if (!trigger?.gt(0) || trigger.gte(current)) errors.push("Stop must be positive and below live price.");
  if (orderType === "stop_limit" && !limit?.gt(0)) errors.push("Enter a valid stop-limit cap.");
  const fraction = decimal(slicePct);
  const stopQty = fraction?.gt(0) && fraction.lte(100) ? floorLot(quantity.times(fraction).div(100), lotSize) : null;
  if (!stopQty?.gt(0) || stopQty.gt(quantity)) errors.push("Protection slice must fit the holding and its base increment.");
  Object.assign(plan, {
    stop_mode: stopMode, stop_trigger_price: trigger?.toNumber() ?? null,
    stop_limit_price: orderType === "stop_limit" ? limit?.toNumber() ?? null : null,
    order_type: orderType, slice_pct: Number(slicePct), stop_quantity: stopQty?.toNumber(),
    slippage_cap_pct: cap?.toNumber(), trim_mode: trimMode,
  });
  const fractions = (trimMode === "ladder" ? trimRungs : [slicePct]).map(decimal);
  if (!fractions.length || fractions.some(pct => !pct?.gt(0)) || Decimal.sum(...fractions).gt(100) ||
      (trimMode === "ladder" && ![2, 3].includes(fractions.length))) {
    errors.push("Use two or three positive ladder slices totaling at most 100%.");
    return plan;
  }
  let sold = new Decimal(0);
  let gross = new Decimal(0);
  let previous = current;
  const target = decimal(levels?.trim);
  for (const [index, pct] of fractions.entries()) {
    const defaultPrice = target && target.plus(target.minus(current).times(index));
    const price = decimal(roundToIncrement(trimMode === "ladder" ? rungPrices[index] ?? defaultPrice : target, tickSize));
    const size = floorLot(quantity.times(pct).div(100), lotSize);
    if (!price?.gt(previous) || !size?.gt(0)) {
      errors.push("Each trim needs a higher price and at least one base increment.");
      return plan;
    }
    previous = price;
    sold = sold.plus(size);
    gross = gross.plus(size.times(price));
    plan.trim_ladder.push({ pct: pct.toNumber(), quantity: size.toNumber(), price: price.toNumber() });
  }
  const proceeds = gross.times(new Decimal(1).minus(friction));
  const net = proceeds.times(new Decimal(1).minus(feeRate));
  const remaining = quantity.minus(sold);
  const equity = total?.minus(sold.times(current)).plus(net);
  return Object.assign(plan, {
    net_cash_unlocked: net.toNumber(), fee_usd: proceeds.minus(net).toNumber(),
    realized_pnl: entry?.gt(0) ? net.minus(sold.times(entry)).toNumber() : null,
    remaining_quantity: remaining.toNumber(),
    updated_portfolio_weight: total?.gt(0) && equity.gt(0) ? remaining.times(current).div(equity).toNumber() : null,
    stop_net_cash: trigger && stopQty ? stopQty.times(limit && orderType === "stop_limit" ? limit : trigger.times(new Decimal(1).minus(friction))).times(new Decimal(1).minus(decimal(takerFeePct)?.div(100) ?? feeRate)).toNumber() : null,
  });
}

export const PAPER_PLAN_STORAGE_PREFIX = "bhabit.paper_plan.";

export function savePaperPlan(symbol, plan, owner) {
  if (plan.errors?.length || plan.action === "buy") throw new Error("Only valid exit previews can be armed.");
  const payload = { ...plan, owner, symbol: String(symbol || "").toUpperCase(), status: "armed", saved_at: new Date().toISOString() };
  window.localStorage.setItem(`${PAPER_PLAN_STORAGE_PREFIX}${owner ? encodeURIComponent(owner) + "." : ""}${payload.symbol}`, JSON.stringify(payload));
  window.dispatchEvent(new CustomEvent("bhabit:paper-plan", { detail: payload }));
  return payload;
}
