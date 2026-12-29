import { describe, expect, it } from "vitest";
import { alertTone, classifyAlerts } from "./alertStatus.js";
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

  it("adds up profit from the repriced rows, not the older snapshot", () => {
    const rows = [revalue({ quantity: 2, market_value_usd: 200, unrealized_pnl_usd: 40 }, 110), { market_value_usd: 50, unrealized_pnl_usd: -5 }, { market_value_usd: 9 }];
    expect(portfolioTotals(rows, [], { known_unrealized_pnl_usd: 35 }).pnl).toBe(55);
    expect(portfolioTotals([{ market_value_usd: 9 }]).pnl).toBeNull();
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

  it("drops a near-level alert once the price has left it, even if the saved state lags", () => {
    const lagging = (state, extra) => row({ reported_proximity_state: state, ...extra });
    // Recovered to 110, well over support at 95-97.
    expect(status({ kind: "near_stop" }, lagging("NEAR_STOP", { price_usd: 110 }))).toBe("moved");
    expect(status({ kind: "near_trim" }, lagging("NEAR_TRIM", { price_usd: 110 }))).toBe("moved");
    expect(status({ kind: "near_stop" }, lagging("NEAR_STOP", { price_usd: 90.3 }))).toBe("live");
    expect(status({ kind: "near_trim" }, lagging("NEAR_TRIM", { price_usd: 119.8 }))).toBe("live");
    // The watch's own fresh flag decides when it is there.
    expect(status({ kind: "near_stop" }, row({ price_usd: 92, briefEntry: { near_stop: true } }))).toBe("live");
    expect(status({ kind: "near_trim" }, lagging("NEAR_TRIM", { price_usd: 119.8, briefEntry: { near_trim: false } }))).toBe("moved");
    expect(status({ kind: "near_stop" }, row({ price_usd: 96, briefEntry: { near_stop: true } }))).toBe("moved");
  });

  it("ends a halt alert when the pair trades again, and only then", () => {
    const feed = (feed_state, extra) => row({ briefEntry: { feed_state }, ...extra });
    expect(status({ kind: "pair_halted" }, feed("LIVE"))).toBe("resumed");
    expect(status({ kind: "pair_halted" }, feed("PAIR_HALTED", { price_feed_stale: true }))).toBe("live");
    // An offline page still holds the last LIVE reading; that proves nothing.
    expect(status({ kind: "pair_halted" }, feed("LIVE", { price_feed_stale: true }))).toBe("live");
    expect(status({ kind: "pair_halted", ts: now - 90000 }, feed("PAIR_HALTED"))).toBe("expired");
  });

  it("points every kind of alert up, down or neither, and halted apart", () => {
    const tones = Object.groupBy(["stop_hit", "near_stop", "support_broken", "sharp_drop", "trim_hit", "near_trim", "support_held", "sharp_rise",
      "market_mover", "pair_halted", "volume_spike", "something_new"], (kind) => alertTone({ kind }));
    expect(tones).toEqual({
      down: ["stop_hit", "near_stop", "support_broken", "sharp_drop"],
      up: ["trim_hit", "near_trim", "support_held", "sharp_rise", "market_mover"],
      danger: ["pair_halted"], flat: ["volume_spike", "something_new"],
    });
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
