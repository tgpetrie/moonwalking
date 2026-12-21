const finite = (value, fallback = null) => {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
};

export function roundToIncrement(value, increment) {
  const amount = finite(value);
  const step = finite(increment);
  if (amount === null || !step || step <= 0) return null;
  return Math.round((amount + Number.EPSILON) / step) * step;
}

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
  spreadPct = 0.1,
  action = "exit",
  buySpendUsd = 100,
  portfolioTotalUsd = null,
  tickSize = 0.00000001,
  lotSize = 0.00000001,
}) {
  const current = finite(levels?.current ?? holding?.price_usd);
  const entry = finite(levels?.entry ?? holding?.cost_basis?.average_price);
  const atr = finite(levels?.atr);
  const suggested = finite(levels?.stop);
  const stop = stopMode === "custom" ? finite(customStop) : stopMode === "tight" ? (current !== null && atr !== null ? current - atr * 0.5 : suggested) : stopMode === "swing" ? (current !== null && atr !== null ? current - atr * 2 : suggested) : suggested;
  const stopTrigger = roundToIncrement(stop, tickSize);
  const stopLimit = orderType === "stop_limit" && stopTrigger !== null ? roundToIncrement(stopTrigger * (1 - Number(slippageCapPct || 0) / 100), tickSize) : null;
  const quantity = finite(holding?.quantity, 0);
  const trimPrice = roundToIncrement(levels?.trim, tickSize);
  const sliceQuantity = roundToIncrement(quantity * Number(slicePct || 0) / 100, lotSize);
  const cost = trimPrice !== null && sliceQuantity !== null ? trimPrice * sliceQuantity * (Number(feePct || 0) + Number(spreadPct || 0)) / 100 : null;
  const grossPnl = trimPrice !== null && entry !== null && sliceQuantity !== null ? (trimPrice - entry) * sliceQuantity : null;
  const netCash = trimPrice !== null && sliceQuantity !== null ? trimPrice * sliceQuantity - (cost || 0) : null;
  const ladder = trimMode === "ladder" ? trimRungs.map((pct) => ({ pct: Number(pct) || 0, quantity: roundToIncrement(quantity * (Number(pct) || 0) / 100, lotSize), price: trimPrice })) : [{ pct: Number(slicePct) || 0, quantity: sliceQuantity, price: trimPrice }];
  const buyPrice = roundToIncrement(current, tickSize);
  const buyTokens = action === "buy" && buyPrice ? roundToIncrement(Number(buySpendUsd || 0) / buyPrice, lotSize) : null;
  const newAverageEntry = action === "buy" && buyTokens !== null && entry !== null && quantity > 0 ? ((entry * quantity) + (buyPrice * buyTokens)) / (quantity + buyTokens) : null;
  const updatedWeight = action === "buy" && portfolioTotalUsd && buyPrice && buyTokens !== null ? ((Number(holding?.market_value_usd) || 0) + buyPrice * buyTokens) / portfolioTotalUsd : null;
  return {
    paper: true,
    action,
    status: "preview",
    stop_mode: stopMode,
    stop_trigger_price: stopTrigger,
    stop_limit_price: stopLimit,
    order_type: orderType,
    slice_pct: Number(slicePct),
    trim_mode: trimMode,
    trim_ladder: ladder,
    move_stop_to_breakeven: Boolean(moveStopToBreakeven),
    fee_pct: Number(feePct),
    spread_pct: Number(spreadPct),
    slippage_cap_pct: Number(slippageCapPct),
    net_cash_unlocked: netCash,
    realized_pnl: grossPnl === null ? null : grossPnl - (cost || 0),
    remaining_quantity: quantity - (sliceQuantity || 0),
    buy_price: buyPrice,
    buy_spend_usd: action === "buy" ? Number(buySpendUsd || 0) : null,
    buy_tokens: buyTokens,
    new_average_entry: newAverageEntry,
    updated_portfolio_weight: updatedWeight,
  };
}

export const PAPER_PLAN_STORAGE_PREFIX = "bhabit.paper_plan.";

export function savePaperPlan(symbol, plan) {
  const payload = { ...plan, symbol: String(symbol || "").toUpperCase(), status: "armed", saved_at: new Date().toISOString() };
  window.localStorage.setItem(`${PAPER_PLAN_STORAGE_PREFIX}${payload.symbol}`, JSON.stringify(payload));
  window.dispatchEvent(new CustomEvent("bhabit:paper-plan", { detail: payload }));
  return payload;
}
