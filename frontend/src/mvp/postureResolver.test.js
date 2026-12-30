import { describe, expect, it } from "vitest";
import { knownCosts, levelPrice, marketTrend, orderAction, postureFacts, resolvePosture, sortByPosture, stopRollup } from "./postureResolver.js";
import { stopFor } from "./stopGuard.js";

// Stop 90, support 95-98, trim 120. Mid-range at 108.
const coin = (overrides = {}) => ({
  symbol: "SOL",
  quantity: 10,
  price_usd: 108,
  market_value_usd: 1080,
  cost_basis: { status: "complete", average_price: 80 },
  risk_levels: { stop: 90, support_low: 95, support_high: 98, trim: 120, hourly_atr: 1 },
  ...overrides,
});
const ok = { market: "ok" };
const read = (overrides, context = ok) => resolvePosture(coin(overrides), context);

describe("resolvePosture precedence", () => {
  it("folds only priced sub-dollar holdings into dust, before anything else", () => {
    expect(read({ market_value_usd: 0.99, price_usd: 80 }).posture).toBe("DUST");
    expect(read({ market_value_usd: 0.5, price_feed_stale: true }).posture).toBe("DUST");
    expect(read({ market_value_usd: 1 }).posture).not.toBe("DUST");
    expect(read({ market_value_usd: null, price_usd: null }).posture).toBe("CHECK_DATA");
  });

  it.each([
    ["no price", { price_usd: null }],
    ["zero price", { price_usd: 0 }],
    ["stale feed below the stop", { price_usd: 80, price_feed_stale: true }],
    ["stale feed at the trim", { price_usd: 125, price_feed_stale: true }],
    ["stale feed in support", { price_usd: 96, price_feed_stale: true }],
    ["STOP_HIT above the stop", { price_usd: 96, proximity_state: "STOP_HIT" }],
    ["reported STOP_HIT already corrected for display", { proximity_state: "ABOVE_SUPPORT", reported_proximity_state: "STOP_HIT" }],
    ["STOP_HIT with no stop to compare", { proximity_state: "STOP_HIT", risk_levels: { trim: 120 } }],
  ])("never turns bad data into a trade call: %s", (_name, overrides) => {
    const result = read(overrides);
    expect(result).toMatchObject({ posture: "CHECK_DATA", tempTone: "muted", tripwire: null, dollarAtRisk: null });
    expect(result.brief).not.toMatch(/stop hit/i);
  });

  it("measures a passed stop to a new one under the price, never the whole position", () => {
    // 3x the hourly ATR of 1 under the live price: 86 from 89, 87 from 90.
    // Counted at the 0.4% limit under the new stop, less the 0.6% fee.
    const at89 = read({ price_usd: 89, market_value_usd: 890 });
    expect(at89).toMatchObject({ posture: "SET_STOP", tempTone: "hot" });
    expect(at89.dollarAtRisk).toBeCloseTo(10 * (89 - 86 * 0.996 * 0.994), 6);
    expect(read({ price_usd: 90, market_value_usd: 900 }).dollarAtRisk).toBeCloseTo(10 * (90 - 87 * 0.996 * 0.994), 6);
  });

  it("counts nothing for a passed stop with nothing to work a new one out from", () => {
    const bare = { price_usd: 89, market_value_usd: 890, risk_levels: { stop: 90, trim: 120 } };
    expect(read(bare)).toMatchObject({ posture: "SET_STOP", dollarAtRisk: null });
  });

  it("totals a passed stop as the drop to the new one", () => {
    const passed = coin({ price_usd: 89, market_value_usd: 890, orders_known: true, open_orders: [] });
    expect(stopRollup([passed])).toMatchObject({ held: 1, unmeasured: 0 });
    expect(stopRollup([passed]).riskUsd).toBeCloseTo(10 * (89 - 86 * 0.996 * 0.994), 6);
  });

  it("never offers or measures a stop at or above the price", () => {
    for (const price of [60, 75, 86, 89, 90, 90.2, 94, 108]) {
      const holding = coin({ price_usd: price, market_value_usd: price * 10, orders_known: true, open_orders: [] });
      expect(stopFor(holding).shown).toBeLessThan(price);
      const { dollarAtRisk, coverage } = resolvePosture(holding, ok);
      expect(dollarAtRisk).toBeLessThan(price * 10);
      expect(coverage.distancePct).toBeGreaterThan(0);
    }
  });

  it("counts only the drop to what the stop would bring while price is above it", () => {
    const near = read({ price_usd: 90.4, market_value_usd: 904 });
    expect(near.posture).toBe("SET_STOP");
    expect(near.dollarAtRisk).toBeCloseTo(10 * (90.4 - 90 * 0.996 * 0.994), 6);
    const higher = read({ price_usd: 94, market_value_usd: 940 });
    expect(higher.posture).toBe("SET_STOP");
    expect(higher.dollarAtRisk).toBeCloseTo(10 * (94 - 90 * 0.996 * 0.994), 6);
  });

  it("trusts the live price over a saved state that lags it", () => {
    expect(read({ price_usd: 85, proximity_state: "ABOVE_SUPPORT" }).posture).toBe("SET_STOP");
    expect(read({ price_usd: 108, proximity_state: "TRIM_HIT" }).posture).toBe("HOLD");
    expect(read({ price_usd: 108, proximity_state: "BROKE_SUPPORT" }).posture).toBe("HOLD");
    expect(read({ price_usd: 94.95, proximity_state: "BROKE_SUPPORT" }).posture).toBe("SET_STOP");
  });

  it("trims at the target only when cost basis is verified", () => {
    expect(read({ price_usd: 120 })).toMatchObject({ posture: "TRIM", tempTone: "warm" });
    for (const status of ["manual", "blended"]) {
      expect(read({ price_usd: 121, cost_basis: { status, average_price: 80 } }).posture).toBe("TRIM");
    }
    for (const cost_basis of [{ status: "partial", average_price: 80 }, { status: "unavailable" }, undefined]) {
      const result = read({ price_usd: 121, cost_basis, unrealized_pnl_usd: 400 });
      expect(result.posture).toBe("REVIEW_RESISTANCE");
      expect(result.brief).toMatch(/basis is incomplete/);
      expect(result.brief).not.toMatch(/taking some profit/);
    }
  });

  it("does not claim a profit on a verified losing position", () => {
    expect(read({ price_usd: 121, cost_basis: { status: "complete", average_price: 200 } }).brief).toMatch(/below cost/);
  });

  it("needs fading momentum to trim below the target", () => {
    const top = { price_usd: 119.8 };
    expect(read(top).posture).toBe("HOLD");
    expect(read({ ...top, intel: { posture: "momentum_favorable" } }).posture).toBe("HOLD");
    expect(read({ ...top, intel: { posture: "momentum_fading" } }).posture).toBe("TRIM");
    expect(read({ ...top, risk_levels: { ...coin().risk_levels, momentum_1h_pct: -0.4 } }).posture).toBe("TRIM");
  });

  it("accumulates only inside a valid zone with clean reward, no reversal and fresh levels", () => {
    const inZone = { price_usd: 96 };
    expect(read(inZone)).toMatchObject({ posture: "ACCUMULATE", tempTone: "cool" });
    expect(read({ price_usd: 98.5 }).posture).toBe("HOLD");
    expect(read({ ...inZone, risk_levels: { ...coin().risk_levels, trim: 104 } }).brief).toMatch(/reward is thin/);
    expect(read({ ...inZone, intel: { posture: "momentum_fading" } }).posture).toBe("HOLD");
    expect(read({ ...inZone, intel: { posture: "pressure_adverse" } }).posture).toBe("HOLD");
    expect(read({ ...inZone, levels_stale_as_of: null }).posture).toBe("HOLD");
  });

  it("accepts exactly 1.5x reward for risk", () => {
    expect(read({ price_usd: 96, risk_levels: { ...coin().risk_levels, trim: 105 } }).posture).toBe("ACCUMULATE");
  });

  it("downgrades to HOLD when BTC/ETH is down or unknown", () => {
    expect(read({ price_usd: 96 }, { market: "down" })).toMatchObject({ posture: "HOLD", brief: "Near support, waiting on BTC/ETH trend." });
    expect(resolvePosture(coin({ price_usd: 96 })).posture).toBe("HOLD");
  });

  it("holds mid-range with a tripwire, and says so when there are no levels", () => {
    expect(read()).toMatchObject({ posture: "HOLD", tempTone: "neutral", tripwire: "Watch < $90.00 stop or > $120.00 trim" });
    expect(read({ risk_levels: {} })).toMatchObject({ posture: "HOLD", tripwire: null, brief: expect.stringMatching(/No price levels/) });
  });

  it("watches only levels price has not crossed", () => {
    expect(read({ price_usd: 85 })).toMatchObject({ posture: "SET_STOP", tripwire: null, brief: "This coin needs a new stop. Check your Coinbase orders." });
    expect(read({ price_usd: 85, orders_known: true, open_orders: [] }).brief).toBe("Unprotected: no Coinbase stop is open on this coin.");
    expect(read({ price_usd: 121 }).tripwire).toBe("Watch < $90.00 stop");
  });

  it("keeps every brief to 14 plain words with no internal jargon", () => {
    const zone = coin().risk_levels;
    const cases = [
      ...[0.5, null].map((market_value_usd) => ({ market_value_usd })), { price_usd: null }, { price_feed_stale: true },
      { proximity_state: "STOP_HIT" }, { price_usd: 85 }, { price_usd: 90.4 }, { price_usd: 94 },
      { price_usd: 94, proximity_state: "BROKE_SUPPORT", risk_levels: { support_low: 95, support_high: 98 } },
      { price_usd: 121 }, { price_usd: 121, cost_basis: { status: "partial" } },
      { price_usd: 121, cost_basis: { status: "complete", average_price: 200 } }, { price_usd: 121, cost_basis: { status: "complete" } },
      { price_usd: 119.8, intel: { posture: "momentum_fading" } },
      { price_usd: 119.8, intel: { posture: "momentum_fading" }, cost_basis: { status: "partial" } },
      { price_usd: 119.8 }, { price_usd: 96 }, { price_usd: 98.4 }, { price_usd: 96, risk_levels: { ...zone, trim: 99 } },
      { price_usd: 96, risk_levels: { ...zone, trim: null } }, { price_usd: 96, levels_stale_as_of: 1 }, {}, { risk_levels: {} },
    ];
    for (const overrides of cases) for (const market of ["ok", "down", null]) {
      const { brief, label } = read(overrides, { market });
      expect(brief.split(/\s+/).length, brief).toBeLessThanOrEqual(14);
      expect(`${label} ${brief}`).not.toMatch(/_|ATR|R:R|proximity|NaN|null|undefined/);
    }
  });
});

it("does not call a coin calm before its stop level is known", () => {
  const result = resolvePosture({ symbol: "SOL", quantity: 1, price_usd: 108, market_value_usd: 108, levels: { support: 95, resistance: 120 } }, { market: "ok" });
  expect(result).toMatchObject({ posture: "HOLD", brief: "No stop level yet, so downside is not checked." });
});

describe("sortByPosture", () => {
  const order = (...holdings) => sortByPosture(holdings.map((holding) => ({ holding, read: resolvePosture(holding, ok) })))
    .map((row) => row.holding.symbol);

  it("sorts coins with no market below real positions, but not a priced-out coin that has levels", () => {
    const gone = { price_usd: null, market_value_usd: null };
    expect(order(
      coin({ symbol: "DELISTED", ...gone, levels: {}, risk_levels: {}, briefEntry: null }),
      coin({ symbol: "CALM" }),
      coin({ symbol: "BLIP", ...gone }),
    )).toEqual(["BLIP", "CALM", "DELISTED"]);
  });

  it("ranks a $1,000 position near its stop above a breached $5 balance and a calm $3,000 hold", () => {
    expect(order(
      coin({ symbol: "CALM", quantity: 27.8, market_value_usd: 3000 }),
      coin({ symbol: "TINY", quantity: 0.06, price_usd: 85, market_value_usd: 5 }),
      coin({ symbol: "PROTECT", quantity: 11.1, price_usd: 90.2, market_value_usd: 1000 }),
    )).toEqual(["PROTECT", "TINY", "CALM"]);
  });

  it("orders one bucket by dollars at risk, counting an unknown stop as the whole position", () => {
    expect(order(
      coin({ symbol: "SMALL", quantity: 1, market_value_usd: 108 }),
      coin({ symbol: "BIG", quantity: 20, market_value_usd: 2160 }),
      coin({ symbol: "NOSTOP", market_value_usd: 1080, risk_levels: {} }),
    )).toEqual(["NOSTOP", "BIG", "SMALL"]);
  });

  it("puts dust last", () => {
    expect(order(coin({ symbol: "DUST", market_value_usd: 0.2 }), coin(), coin({ symbol: "BAD", price_usd: null })))
      .toEqual(["BAD", "SOL", "DUST"]);
  });
});

describe("marketTrend", () => {
  it("reads labels, 24h moves, the owner's own BTC row and 1h moves", () => {
    expect(marketTrend({ market_regime: "Risk-off" })).toBe("down");
    expect(marketTrend({ data: { quotes: { ETH: { pct_24h: -4 } } } })).toBe("down");
    expect(marketTrend({}, [{ symbol: "BTC", price_change_24h_pct: -3.5 }])).toBe("down");
    expect(marketTrend({ latest_by_symbol: { BTC: { pct_1h: -1.2 } } })).toBe("down");
    expect(marketTrend({ latest_by_symbol: { BTC: { pct_1h: 0.2 } } })).toBe("ok");
  });

  it("is unknown, not fine, when nothing is reported", () => {
    expect(marketTrend(null)).toBeNull();
    expect(marketTrend({ latest_by_symbol: { BTC: { price: 90000 } } })).toBeNull();
  });
});

describe("facts and formatting", () => {
  it("measures reward for risk only between the stop and the trim", () => {
    expect(postureFacts(coin({ price_usd: 100 })).rewardRisk).toBeCloseTo(2);
    expect(postureFacts(coin({ price_usd: 121 })).rewardRisk).toBeNull();
    expect(postureFacts(coin({ price_usd: 85 })).rewardRisk).toBeNull();
  });

  it("keeps real digits for sub-cent levels", () => {
    expect(levelPrice(0.00044658)).toBe("$0.00044658");
    expect(levelPrice(4281.5)).toBe("$4,281.50");
    expect(levelPrice(null)).toBe("—");
  });
});

describe("orderAction", () => {
  const stop = (covered_pct_of_holding) => ({ side: "SELL", order_type: "stop_limit", stop_price: 89.5, limit_price: 89, covered_pct_of_holding, protects_downside: true });
  const row = (overrides) => read({ orders_known: true, open_orders: [], ...overrides });
  const unverified = { cost_basis: { status: "partial", average_price: 80 } };

  it.each([
    ["Set stop", "Set stop", "protect", { price_usd: 90.4, market_value_usd: 904 }, /^Unprotected: 0\.4% above the stop level/],
    ["Hold", "No CB stop", "protect", {}, /^Unprotected · Rec stop \$90\.00/],
    ["Partial stop (60%)", "Partial stop (60%)", "protect", { open_orders: [stop(60)] }, /^6 \/ 10 covered/],
    ["Trim", "Trim", "trim", { price_usd: 120, market_value_usd: 1200 }, /^At the trim target/],
    // These lead with something else, but still carry the missing-stop warning.
    ["Review", "No CB stop", "protect", { price_usd: 120, market_value_usd: 1200, ...unverified }, /^Unprotected · Rec stop/],
    ["Accumulate", "No CB stop", "protect", { price_usd: 96, market_value_usd: 960 }, /^Unprotected · Rec stop/],
  ])("answers a %s row's %s with a %s order", (posture, label, intent, overrides, reason) => {
    const result = row(overrides);
    expect(result.label).toBe(posture);
    expect(orderAction(result)).toEqual({ intent, label, reason: expect.stringMatching(reason) });
  });

  it.each([
    ["Stop armed", { open_orders: [stop(100)] }],
    ["Check stop", { open_orders: [{ ...stop(100), stop_triggered: true, protects_downside: false }] }],
    ["Review", { price_usd: 120, open_orders: [stop(100)], ...unverified }],
    ["Hold", { quantity: 2, market_value_usd: 216 }], // too small to nag about
    ["Hold", { orders_known: false }], // unread orders are not a missing stop
    ["Hold", { symbol: "USDT", price_usd: 1 }],
    ["Check data", { price_feed_stale: true }],
    ["Dust", { market_value_usd: 0.5 }],
  ])("offers no order for %s", (label, overrides) => {
    const result = row(overrides);
    expect(result.label).toBe(label);
    expect(orderAction(result)).toBeNull();
  });
});

describe("knownCosts", () => {
  const held = (symbol, status, average_price) => ({ symbol, cost_basis: status && { status, average_price } });

  it("has a price only where the whole holding's cost is known", () => {
    expect(knownCosts([
      held("SOL", "complete", 80), held("ETH", "manual", 3000), held("QNT", "blended", 114),
      held("ADA", "partial", 0.7), held("AIR", "complete", 0), held("NEW", null),
    ])).toEqual({ SOL: 80, ETH: 3000, QNT: 114, ADA: null, AIR: null, NEW: null });
  });

  it("does not pass one account's average off as the average of both", () => {
    expect(knownCosts([held("SOL", "complete", 80), held("SOL", "complete", 95), held("SOL", "complete", 70)])).toEqual({ SOL: null });
  });
});
