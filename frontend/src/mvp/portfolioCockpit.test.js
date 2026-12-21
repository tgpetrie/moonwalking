import { describe, expect, it } from "vitest";
import { deriveAddZone, fallbackAlerts, normalizeCleanZonePayload } from "./portfolioCockpit.js";

const base = { symbol: "AMP", trend_state: "up", price_usd: 0.00044658, risk_levels: { support_zone: { touches: 3, low: 0.00042, high: 0.00044 } } };

describe("portfolio cockpit extensions", () => {
  it("shows a clean dip-buy zone for an intact support test", () => {
    expect(deriveAddZone({ ...base, proximity_state: "TESTING_SUPPORT" }).label).toContain("Clean Dip-Buy Zone");
  });

  it("blocks adds when the floor is broken", () => {
    expect(deriveAddZone({ ...base, proximity_state: "BROKE_SUPPORT" }).label).toBe("Do Not Add — Floor Broken");
  });

  it("normalizes missing clean-zone and alert data without inventing rows", () => {
    expect(normalizeCleanZonePayload({ unavailable: true })).toEqual([]);
    expect(fallbackAlerts([base])[0].fallback).toBe(true);
  });
});

it("requires evidence of trend and repeated support for a buy zone", () => {
  expect(deriveAddZone({ ...base, trend_state: null }).status).toBe("unavailable");
  expect(deriveAddZone({ ...base, proximity_state: "near_stop" }).status).toBe("do_not_add");
});
