import { describe, expect, it } from "vitest";
import {
  consistentProximityState,
  deriveProximityState,
  dollarValueAtRisk,
  portfolioRiskSummary,
  sortHoldingsByUrgency,
  selectionTotal,
} from "./portfolioRisk.js";

const holding = (overrides = {}) => ({
  symbol: "AMP",
  price_usd: 0.00044658,
  quantity: 1000000,
  risk_levels: {
    stop: 0.0004,
    support_zone: { low: 0.00043, high: 0.00044 },
    trim: 0.0005,
    hourly_atr: 0.00001,
  },
  ...overrides,
});

describe("portfolio risk view helpers", () => {
  it("derives canonical states without rounding micro-prices", () => {
    expect(deriveProximityState(holding({ price_usd: 0.00039 }))).toBe("STOP_HIT");
    expect(deriveProximityState(holding({ price_usd: 0.000405 }))).toBe("NEAR_STOP");
    expect(deriveProximityState(holding({ price_usd: 0.00042 }))).toBe("BROKE_SUPPORT");
    expect(deriveProximityState(holding())).toBe("ABOVE_SUPPORT");
  });

  it("sorts most urgent first and calculates dollar distance to stop", () => {
    const rows = [holding({ symbol: "SAFE", price_usd: 0.00048 }), holding({ symbol: "HIT", price_usd: 0.00039 })];
    expect(sortHoldingsByUrgency(rows).map((row) => row.symbol)).toEqual(["HIT", "SAFE"]);
    expect(dollarValueAtRisk(holding())).toBeCloseTo(46.58, 6);
  });

  it("summarizes state counts and ignores unavailable stop levels", () => {
    const result = portfolioRiskSummary([holding(), holding({ symbol: "NONE", risk_levels: {} })]);
    expect(result.byState.ABOVE_SUPPORT).toBe(1);
    expect(result.risk).toBeCloseTo(46.58, 6);
  });
});

it("keeps a narrow AMP support break reachable before near stop", () => {
  expect(deriveProximityState({ price_usd: 0.0004456, risk_levels: { stop: 0.000445, support_low: 0.000446, hourly_atr: 0.0000044 } })).toBe("BROKE_SUPPORT");
});

describe("consistentProximityState", () => {
  const levels = { risk_levels: { stop: 90, trim: 120, support_low: 95, support_high: 98, hourly_atr: 1 } };

  it("drops a saved STOP_HIT when the shown price is still above the stop", () => {
    const state = consistentProximityState("stop_hit", { ...levels, price_usd: 104 });
    expect(state).not.toBe("STOP_HIT");
    expect(state).toBe("ABOVE_SUPPORT");
  });

  it("keeps STOP_HIT when the shown price is at or below the stop", () => {
    expect(consistentProximityState("STOP_HIT", { ...levels, price_usd: 89 })).toBe("STOP_HIT");
  });

  it("does not claim a hit with no price to show", () => {
    expect(consistentProximityState("STOP_HIT", { ...levels })).toBe("UNAVAILABLE");
    expect(consistentProximityState("TRIM_HIT", { ...levels, price_usd: 110 })).toBe("ABOVE_SUPPORT");
  });

  it("passes other saved states through upper-cased", () => {
    expect(consistentProximityState("near_stop", { ...levels, price_usd: 104 })).toBe("NEAR_STOP");
    expect(consistentProximityState(null, { ...levels, price_usd: 104 })).toBeUndefined();
  });
});

describe("selectionTotal", () => {
  const rows = [
    { symbol: "ZEC", market_value_usd: 100 },
    { symbol: "ETH", market_value_usd: null },
    { symbol: "SOL", market_value_usd: "25.5" },
    { symbol: "XYZ", market_value_usd: "" },
  ];

  it("totals priced rows and counts unpriced ones instead of adding $0", () => {
    expect(selectionTotal(rows, () => true)).toEqual({ count: 4, priced: 2, unpriced: 2, total: 125.5 });
  });

  it("gives no total when every selected row is unpriced", () => {
    expect(selectionTotal(rows, (row) => row.symbol === "ETH")).toEqual({ count: 1, priced: 0, unpriced: 1, total: null });
  });

  it("is empty with nothing selected", () => {
    expect(selectionTotal(rows, () => false)).toEqual({ count: 0, priced: 0, unpriced: 0, total: null });
  });
});
