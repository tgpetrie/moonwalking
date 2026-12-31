import { expect, test } from "vitest";
import { coinResult, groupByHeat, heatOf } from "./watchlistHeat.js";

test("the 24-hour change alone picks the group", () => {
  expect([3, 2.99, -2.99, -3, 0, null, undefined, NaN].map(heatOf))
    .toEqual(["hot", "between", "between", "cold", "between", "unknown", "unknown", "unknown"]);
});

test("a held coin's result moves with the price shown", () => {
  const holding = { quantity: 2, market_value_usd: 20, unrealized_pnl_usd: 4 };
  expect(coinResult(holding, 12)).toEqual({ held: true, tiny: false, pnl: 8, pct: 50 });
  expect(coinResult(holding, 0.2).tiny).toBe(true);
});

test("a coin not held shows the move since it was added, only if a price was saved", () => {
  expect(coinResult(null, 11, 10)).toMatchObject({ held: false, pnl: null });
  expect(coinResult(null, 11, 10).pct).toBeCloseTo(10);
  expect(coinResult(null, 11, null).pct).toBeNull();
});

test("tiny holdings are set aside but still counted in the group's total", () => {
  const rows = [
    { heat: "cold", result: { pnl: -5 } },
    { heat: "cold", result: { pnl: -0.5, tiny: true } },
    { heat: "hot", result: { pnl: null } },
  ];
  const [hot, cold] = groupByHeat(rows);
  expect(hot).toMatchObject({ key: "hot", count: 1, pnl: null });
  expect(cold).toMatchObject({ key: "cold", count: 2, pnl: -5.5 });
  expect(cold.main).toHaveLength(1);
  expect(cold.tiny).toHaveLength(1);
});
