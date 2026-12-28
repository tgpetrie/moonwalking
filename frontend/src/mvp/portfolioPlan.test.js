import Decimal from "decimal.js";
import { describe, expect, it } from "vitest";
import { buyBackPrice, roundToIncrement, savePaperPlan } from "./portfolioPlan.js";

it("rounds prices to Coinbase-compatible increments", () => {
  expect(roundToIncrement(0.000446586, 0.00000001)).toBe(0.00044659);
  expect(roundToIncrement(1.234, 0.01)).toBe(1.23);
});

describe("the price to buy the same coins back at", () => {
  it("leaves room for the fee of the sale and of the purchase", () => {
    // 14 coins sold at $790 leave $10,993.64. Buying 14 at $780.57 costs $10,993.55 with the fee, at $780.58 $10,993.69.
    expect(buyBackPrice(14 * 790 * 0.994, 14, 0.006, "790")).toBe("780.57");
    expect(buyBackPrice(0.25 * 790 * 0.994, 0.25, 0.006, "790")).toBe("780.57");
  });

  it("is the sale's own price when nothing is charged", () => {
    expect(buyBackPrice(3 * 117.87, 3, 0, "117.87")).toBe("117.87");
    expect(buyBackPrice(0.1 * 3, 0.3, 0, "1")).toBe("1");
  });

  it("has as many decimals as the coin's other prices", () => {
    expect(buyBackPrice(250000 * 0.0004283 * 0.994, 250000, 0.006, 0.00045, "0.0004301", "0.0004283")).toBe("0.0004231");
    expect(buyBackPrice(2 * 48614 * 0.994, 2, 0.006, "48614")).toBe("48034.11");
  });

  it("never asks for more than the sale left, and is less than a step under it", () => {
    for (const sold of ["0.00001234", "0.4321", "9.99", "117.87", "790", "48614.04"]) {
      for (const size of ["0.00123", "0.3", "14", "1125000"]) {
        for (const fee of [0, 0.0025, 0.004, 0.006, 0.012]) {
          const left = new Decimal(size).times(sold).times(1 - fee);
          const step = new Decimal(10).pow(-Math.max(2, new Decimal(sold).decimalPlaces()));
          const cost = (price) => new Decimal(size).times(price).times(1 + fee);
          const price = new Decimal(buyBackPrice(left.toNumber(), size, fee, sold));
          const noise = left.times(1e-11);
          expect(cost(price).lte(left.plus(noise)), `${size} at ${sold}, fee ${fee}`).toBe(true);
          expect(cost(price.plus(step)).gt(left.minus(noise)), `${size} at ${sold}, fee ${fee}`).toBe(true);
        }
      }
    }
  });

  it("is not made up where something is missing", () => {
    expect([buyBackPrice(null, 1, 0.006), buyBackPrice(100, null, 0.006), buyBackPrice(100, 0, 0.006), buyBackPrice(0, 1, 0.006), buyBackPrice(100, 1, NaN)]).toEqual([null, null, null, null, null]);
  });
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
