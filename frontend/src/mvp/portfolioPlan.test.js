import { describe, expect, it } from "vitest";
import { buildPaperPlan, roundToIncrement } from "./portfolioPlan.js";

describe("paper portfolio plan builder", () => {
  it("rounds prices and lots to Coinbase-compatible increments", () => {
    expect(roundToIncrement(0.000446586, 0.00000001)).toBe(0.00044659);
    expect(roundToIncrement(1.234, 0.01)).toBe(1.23);
  });

  it("calculates net cash and realized P&L without submitting an order", () => {
    const plan = buildPaperPlan({ holding: { quantity: 100, cost_basis: { average_price: 0.4 } }, levels: { current: 0.5, stop: 0.45, trim: 0.6, atr: 0.02 }, slicePct: 25, feePct: 0.6, spreadPct: 0.1 });
    expect(plan.paper).toBe(true);
    expect(plan.stop_trigger_price).toBe(0.45);
    expect(plan.net_cash_unlocked).toBeCloseTo(14.895, 6);
    expect(plan.realized_pnl).toBeCloseTo(4.895, 6);
  });

  it("builds a ladder and keeps the breakeven choice in the preview", () => {
    const plan = buildPaperPlan({ holding: { quantity: 100 }, levels: { current: 1, trim: 2, stop: 0.8 }, trimMode: "ladder", trimRungs: [25, 25, 50], moveStopToBreakeven: true });
    expect(plan.trim_ladder.map((rung) => rung.quantity)).toEqual([25, 25, 50]);
    expect(plan.move_stop_to_breakeven).toBe(true);
  });

  it("previews an add with tokens and a new average entry", () => {
    const plan = buildPaperPlan({ action: "buy", buySpendUsd: 100, holding: { quantity: 100, market_value_usd: 50, cost_basis: { average_price: 0.4 } }, levels: { current: 0.5, stop: 0.4, trim: 0.6 }, portfolioTotalUsd: 500 });
    expect(plan.buy_tokens).toBe(200);
    expect(plan.new_average_entry).toBeCloseTo(0.4666667, 6);
    expect(plan.updated_portfolio_weight).toBeCloseTo(0.3, 6);
  });
});
