import { describe, expect, it } from "vitest";
import { buildPaperPlan, roundToIncrement, savePaperPlan } from "./portfolioPlan.js";

describe("paper portfolio plan builder", () => {
  it("rounds prices and lots to Coinbase-compatible increments", () => {
    expect(roundToIncrement(0.000446586, 0.00000001)).toBe(0.00044659);
    expect(roundToIncrement(1.234, 0.01)).toBe(1.23);
  });

  it("calculates net cash and realized P&L without submitting an order", () => {
    const plan = buildPaperPlan({ holding: { quote_increment: "0.00000001", base_increment: "0.00000001", quantity: 100, cost_basis: { average_price: 0.4 } }, levels: { current: 0.5, stop: 0.45, trim: 0.6, atr: 0.02 }, slicePct: 25, feePct: 0.6, spreadPct: 0.1 });
    expect(plan.paper).toBe(true);
    expect(plan.stop_trigger_price).toBe(0.45);
    expect(plan.net_cash_unlocked).toBeCloseTo(14.89509, 6);
    expect(plan.realized_pnl).toBeCloseTo(4.89509, 6);
  });

  it("builds a ladder and keeps the breakeven choice in the preview", () => {
    const plan = buildPaperPlan({ holding: { quote_increment: "0.00000001", base_increment: "0.00000001", quantity: 100 }, levels: { current: 1, trim: 2, stop: 0.8 }, trimMode: "ladder", trimRungs: [25, 25, 50], moveStopToBreakeven: true });
    expect(plan.trim_ladder.map((rung) => rung.quantity)).toEqual([25, 25, 50]);
    expect(plan.move_stop_to_breakeven).toBe(true);
  });

  it("previews an add with tokens and a new average entry", () => {
    const plan = buildPaperPlan({ action: "buy", feePct: 0, spreadPct: 0, buySpendUsd: 100, holding: { quote_increment: "0.00000001", base_increment: "0.00000001", quantity: 100, market_value_usd: 50, cost_basis: { average_price: 0.4 } }, levels: { current: 0.5, stop: 0.4, trim: 0.6 }, portfolioTotalUsd: 500 });
    expect(plan.buy_tokens).toBe(200);
    expect(plan.new_average_entry).toBeCloseTo(0.4666667, 6);
    expect(plan.updated_portfolio_weight).toBeCloseTo(0.3, 6);
  });
});

it("charges buy friction inside the budget and rounds quantity down", () => {
  const plan = buildPaperPlan({ action: "buy", buySpendUsd: 105, holding: { quote_increment: "0.00000001", quantity: 1, base_increment: "0.1" }, levels: { current: 10, entry: 9 }, feePct: 1, spreadPct: 2 });
  expect(plan.buy_tokens).toBe(10.1);
  expect(plan.buy_spend_usd).toBeCloseTo(104.0502, 8);
  expect(plan.new_average_entry).toBeCloseTo((9 + 104.0502) / 11.1, 8);
});

it("rejects oversubscribed ladders and aggregates distinct rounded fills", () => {
  const inputs = { holding: { quote_increment: "0.00000001", quantity: 9, base_increment: 1 }, levels: { current: 10, stop: 8, trim: 12 }, trimMode: "ladder", feePct: 0, spreadPct: 0 };
  expect(buildPaperPlan({ ...inputs, trimRungs: [51,50] }).errors.length).toBeGreaterThan(0);
  const plan = buildPaperPlan({ ...inputs, trimRungs: [50,50] });
  expect(plan.errors).toEqual([]);
  expect(plan.net_cash_unlocked).toBe(104);
  expect(plan.remaining_quantity).toBe(1);
  expect(plan.realized_pnl).toBeNull();
});

it("requires known product rules before arming a preview", () => {
  expect(buildPaperPlan({ holding: { quantity: 1 }, levels: { current: 1 } }).errors).toContain("Enter positive price and base increments.");
});

it("keeps armed previews separate between owners of the same symbol", () => {
  const keys = ["alpha", "beta"].map(id => "bhabit.paper_plan." + id + ".AMP");
  try {
    savePaperPlan("AMP", { paper: true, action: "exit", slice_pct: 25 }, "alpha");
    savePaperPlan("AMP", { paper: true, action: "exit", slice_pct: 50 }, "beta");
    expect(keys.map(key => JSON.parse(localStorage.getItem(key)).slice_pct)).toEqual([25, 50]);
  } finally {
    keys.forEach(key => localStorage.removeItem(key));
  }
});
