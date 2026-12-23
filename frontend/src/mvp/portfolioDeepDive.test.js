import { describe, expect, it } from "vitest";
import { relativeStrengthContext } from "./portfolioDeepDive.js";

const chart = {
  candles: [
    [1, 90, 102, 95, 100, 1],
    [2, 94, 104, 100, 102, 1],
    [3, 96, 106, 102, 104, 1],
    [4, 98, 108, 104, 106, 1],
  ],
};

describe("portfolio deep dive helpers", () => {
  it("computes benchmark-relative movement without inventing missing context", () => {
    const context = relativeStrengthContext(chart, chart, {});
    expect(context.BTC.correlation).toBeCloseTo(1, 6);
    expect(context.ETH.move).toBeNull();
  });
});
