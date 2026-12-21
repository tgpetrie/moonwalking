import { describe, expect, it } from "vitest";
import { averageTrueRange, computeDeepDiveLevels, supportTouchCount } from "./portfolioDeepDive.js";

const chart = {
  candles: [
    [1, 90, 102, 95, 100, 1],
    [2, 94, 104, 100, 102, 1],
    [3, 96, 106, 102, 104, 1],
  ],
  lower_area: { zone: [94, 96] },
  upper_area: { zone: [104, 106] },
  multi_year_context: { major_historical_zones: [{ kind: "support", low: 93, high: 97, touches: 7 }] },
};

describe("portfolio deep dive helpers", () => {
  it("keeps ATR math usable for sub-cent symbols", () => {
    expect(averageTrueRange(chart.candles)).toBeCloseTo(10.6666667, 6);
  });

  it("derives intraday levels and reward to risk from chart structure", () => {
    const levels = computeDeepDiveLevels({ holding: { price_usd: 100, cost_basis: { average_price: 80 }, risk_levels: { stop: 90, trim: 110 } }, chart });
    expect(levels.entry).toBe(80);
    expect(levels.rewardRisk).toBe(1);
    expect(levels.support.low).toBe(94);
  });

  it("reads support touches and gracefully returns null when absent", () => {
    expect(supportTouchCount(chart)).toBe(7);
    expect(supportTouchCount({})).toBeNull();
  });
});
