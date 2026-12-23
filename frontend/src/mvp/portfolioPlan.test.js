import { expect, it } from "vitest";
import { roundToIncrement, savePaperPlan } from "./portfolioPlan.js";

it("rounds prices to Coinbase-compatible increments", () => {
  expect(roundToIncrement(0.000446586, 0.00000001)).toBe(0.00044659);
  expect(roundToIncrement(1.234, 0.01)).toBe(1.23);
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
