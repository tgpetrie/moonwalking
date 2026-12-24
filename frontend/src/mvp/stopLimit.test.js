import { describe, expect, it } from "vitest";
import { limitUnder, stopLimitText } from "./stopLimit.js";

describe("stop-limit buffer", () => {
  it("leaves 0.4% on a liquid book and 1.5% on a thin one", () => {
    expect(limitUnder(706.24, { volumeUsd: 5e8, step: "0.01" })).toBe(703.41);
    expect(limitUnder(706.24, { step: "0.01" })).toBe(703.41);
    expect(limitUnder(0.01539, { volumeUsd: 249999, step: "0.00001" })).toBe(0.01515);
    expect(limitUnder(0.01539, { volumeUsd: 0, step: "0.00001" })).toBe(0.01515);
  });

  // backend/tests/test_holding_defense.py holds the published plan to the same table.
  it.each([[null, 99.6], [1000000, 99.6], [999999.99, 99], [250000, 99], [249999.99, 98.5], [0, 98.5]])(
    "at %s dollars of daily volume, rests the limit of a stop at 100 on %s", (volumeUsd, limit) => {
      expect(limitUnder(100, { volumeUsd, step: "0.01" })).toBe(limit);
    });

  it.each([[706.24, "0.01"], [0.0004297, "0.0000001"], [0.0002, "0.0001"], [0.0001, "0.0001"], [1.04, undefined], [61234.5, "0.01"]])(
    "keeps the limit under a stop of %s and shows two different prices", (stop, step) => {
      const limit = limitUnder(stop, { volumeUsd: 1e9, step });
      expect(limit).toBeGreaterThan(0);
      expect(limit).toBeLessThan(stop);
      const [, first, second] = stopLimitText(stop, limit).match(/^Stop (\S+) \/ Limit (\S+)$/);
      expect(first).not.toBe(second);
    });

  it("reads as a pair", () => expect(stopLimitText(706.24, 703.41)).toBe("Stop $706.24 / Limit $703.41"));
});
