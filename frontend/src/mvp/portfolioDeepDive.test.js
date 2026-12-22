import { describe, expect, it } from "vitest";
import { averageTrueRange, computeDeepDiveLevels, relativeStrengthContext, supportTouchCount } from "./portfolioDeepDive.js";

const chart = {
  candles: [
    [1, 90, 102, 95, 100, 1],
    [2, 94, 104, 100, 102, 1],
    [3, 96, 106, 102, 104, 1],
    [4, 98, 108, 104, 106, 1],
  ],
  lower_area: { zone: [94, 96] },
  upper_area: { zone: [104, 106] },
  multi_year_context: { major_historical_zones: [{ kind: "support", low: 93, high: 97, touches: 7 }] },
};

describe("portfolio deep dive helpers", () => {
  it("keeps ATR math usable for sub-cent symbols", () => {
    expect(averageTrueRange(chart.candles)).toBeCloseTo(10.5, 6);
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

  it("computes benchmark-relative movement without inventing missing context", () => {
    const context = relativeStrengthContext(chart, chart, {});
    expect(context.BTC.correlation).toBeCloseTo(1, 6);
    expect(context.ETH.move).toBeNull();
  });
});

it("includes the gap from the prior close for API-shaped candles", () => {
  const bars = [{ timestamp: 1, low: 90, high: 100, open: 95, close: 98, volume: 1 },
    { timestamp: 2, low: 110, high: 120, open: 112, close: 115, volume: 1 }];
  expect(averageTrueRange(bars, 1)).toBe(22);
});
