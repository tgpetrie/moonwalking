import { describe, expect, it } from "vitest";
import { trackPostureTransition } from "./postureTransitions.js";

const observe = (state, symbol, posture, at) => trackPostureTransition(state, { symbol, posture }, at);

describe("trackPostureTransition", () => {
  it("timestamps the baseline and each actionable posture change for the same symbol", () => {
    const postures = ["HOLD", "SET_STOP", "STOP_ARMED", "REVIEW_RESISTANCE", "TRIM", "ACCUMULATE", "HOLD"];
    let state = Object.freeze({});
    postures.forEach((posture, i) => {
      state = Object.freeze(observe(state, " sol ", posture, i));
      expect(state.SOL).toEqual({ previousPosture: postures[i - 1] ?? null, posture, changedAt: i });
      expect(observe(state, "SOL", posture, i + 0.5)).toBe(state);
    });
  });

  it("keeps each symbol independent across missing data and dust observations", () => {
    const btc = observe({}, "BTC", "TRIM", 10);
    const both = observe(btc, "ETH", "HOLD", 11);
    for (const posture of ["CHECK_DATA", "DUST"]) {
      expect(observe(both, "BTC", posture, 12)).toBe(both);
      expect(observe(both, "NEW", posture, 12)).toBe(both);
    }
    expect(observe(both, "BTC", "TRIM", 13)).toBe(both);
    const next = observe(both, "BTC", "HOLD", 14);
    expect(next.BTC).toEqual({ previousPosture: "TRIM", posture: "HOLD", changedAt: 14 });
    expect(next.ETH).toBe(both.ETH);
    expect(btc.BTC.posture).toBe("TRIM");
  });

  it("ignores incomplete observations and timestamps before the current transition", () => {
    const state = observe({}, "ETH", "ACCUMULATE", 15);
    expect(observe(state, "", "HOLD", 20)).toBe(state);
    expect(observe(state, "ETH", "HOLD", NaN)).toBe(state);
    expect(observe(state, "ETH", "HOLD", 14)).toBe(state);
  });
});
