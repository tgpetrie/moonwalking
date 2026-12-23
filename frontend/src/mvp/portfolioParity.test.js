import { describe, expect, it } from "vitest";
import { classifyAlerts } from "./alertStatus.js";
import { positionWithPlan, riskLevelsForPosition } from "./positionLevels.js";
import { portfolioTotals, revalue } from "./portfolioTotals.js";
import { postureFacts } from "./postureResolver.js";

const row = (extra = {}) => ({
  symbol: "ZEC", quantity: 2, price_usd: 100, market_value_usd: 200,
  risk_levels: { stop: 90, support_low: 95, support_high: 97, trim: 120, atr: 2, hourly_atr: 1 }, ...extra,
});

describe("portfolio totals", () => {
  it("moves value and profit with the live price and keeps cost fixed", () => {
    const moved = revalue({ quantity: 2, market_value_usd: 200, unrealized_pnl_usd: 40 }, 110);
    expect(moved.market_value_usd).toBe(220);
    expect(moved.unrealized_pnl_usd).toBe(60);
    expect(moved.unrealized_pnl_pct).toBeCloseTo(37.5);
    expect(revalue(row(), null)).toEqual(row());
  });

  it("never states a total when nothing could be valued", () => {
    expect(portfolioTotals([{ market_value_usd: null }]).known).toBe(false);
    expect(portfolioTotals([{ market_value_usd: null }], [], { cash_value_usd: 5 })).toMatchObject({ known: true, total: 5, unpriced: 1 });
  });
});

describe("alert status", () => {
  const now = 1_000_000;
  const status = (alert, holding) => classifyAlerts([{ ts: now - 60, symbol: "ZEC", ...alert }], holding ? [holding] : [], now)[0].status;
  it("checks each alert against the holding as it stands", () => {
    expect(status({ kind: "trim_hit" }, row({ price_usd: 121 }))).toBe("live");
    expect(status({ kind: "trim_hit" }, row())).toBe("moved");
    expect(status({ kind: "stop_hit" }, row({ price_usd: 89 }))).toBe("live");
    expect(status({ kind: "stop_hit" }, row())).toBe("moved");
    expect(status({ kind: "stop_hit" }, null)).toBe("unheld");
    expect(status({ kind: "stop_hit" }, row({ market_value_usd: 0.5 }))).toBe("dust");
    // PR #81: a stale price can never confirm a stop or a trim.
    expect(status({ kind: "stop_hit" }, row({ price_usd: 89, price_feed_stale: true }))).toBe("unpriced");
    expect(status({ kind: "trim_hit" }, row({ price_usd: 121, price_feed_stale: true }))).toBe("unpriced");
    expect(status({ kind: "sharp_drop" }, row())).toBe("live");
    expect(status({ kind: "sharp_drop", ts: now - 7200 }, row())).toBe("expired");
  });

  it("counts one alert per coin and kind, newest first", () => {
    const alerts = [{ ts: now - 900, symbol: "ZEC", kind: "trim_hit" }, { ts: now - 60, symbol: "ZEC", kind: "trim_hit" }];
    expect(classifyAlerts(alerts, [row({ price_usd: 121 })], now).map((a) => [a.age, a.status])).toEqual([[60, "live"], [900, "repeat"]]);
  });
});

describe("row and sheet level parity", () => {
  const fetched = { plan: { available: true, current_price: 101, stop: { trigger_price: 80, why: ["old"] }, profit: { first_trim_price: 150 },
    support_zone: { low: 84, high: 86 }, market_structure: { atr: 3 }, chart: { candles: [] } } };

  it("puts the row's stop, support, trim and ATR on the sheet, over a differing or missing plan", () => {
    for (const data of [fetched, { plan: { available: false, reason: "warming" } }, null]) {
      const { plan } = riskLevelsForPosition(data, row());
      const facts = postureFacts(row());
      expect(plan.available).toBe(true);
      expect([plan.current_price, plan.stop.trigger_price, plan.support_zone.low, plan.support_zone.high, plan.profit.first_trim_price, plan.market_structure.atr])
        .toEqual([facts.price, facts.stop, facts.supportLow, facts.supportHigh, facts.trim, facts.atr]);
      expect(plan.stop.distance_pct).toBeCloseTo(-10);
    }
  });

  it("leaves coins that are not held alone, and lends the coin's plan only to a row with no levels", () => {
    expect(riskLevelsForPosition(fetched, null)).toBe(fetched);
    expect(positionWithPlan(row(), fetched.plan)).toEqual(row());
    const bare = row({ risk_levels: undefined });
    expect(riskLevelsForPosition(fetched, bare)).toBe(fetched);
    expect(postureFacts(positionWithPlan(bare, fetched.plan))).toMatchObject({ stop: 80, supportLow: 84, trim: 150, atr: 3 });
  });
});
