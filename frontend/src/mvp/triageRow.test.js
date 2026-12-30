import { describe, expect, it } from "vitest";
import { resolvePosture } from "./postureResolver.js";
import { needsStop, rowAction, rowStop } from "./triageRow.js";

// Made-up sizes. Stop 90, support 95-98, trim 120; in the middle of its range at 108.
const coin = (price, overrides = {}) => ({
  symbol: "SOL", quantity: 10, price_usd: price, market_value_usd: price * 10, unrealized_pnl_usd: (price - 80) * 10,
  cost_basis: { status: "complete", average_price: 80 }, orders_known: true, open_orders: [],
  risk_levels: { stop: 90, support_low: 95, support_high: 98, trim: 120, hourly_atr: 1 }, ...overrides,
});
const resting = (covered, stop = 89.5) => ({ open_orders: [{
  side: "SELL", product_id: "SOL-USD", order_type: "stop_limit", stop_price: stop, limit_price: stop - 0.5,
  protects_downside: true, covered_pct_of_holding: covered,
}] });
const row = (holding) => {
  const read = resolvePosture(holding, { market: "ok" });
  return { stop: rowStop(holding, read), ...rowAction(holding, read), protect: needsStop(read) };
};

describe("a row's stop", () => {
  it("never lets a suggested stop look like one that rests on Coinbase", () => {
    expect(row(coin(108)).stop).toEqual({ price: 90, note: "16.7% under · not set", state: "suggested" });
    expect(row(coin(108, resting(100))).stop).toEqual({ price: 89.5, note: "17.1% under · set", state: "set" });
    expect(row(coin(108, resting(50))).stop).toEqual({ price: 89.5, note: "covers 50%", state: "part" });
    expect(row(coin(108, { orders_known: false })).stop).toEqual({ price: 90, note: "16.7% under · not checked", state: "suggested" });
  });

  it("says when the stop on Coinbase was reached", () => {
    const { stop, why } = row(coin(89, resting(100)));
    expect(stop).toEqual({ price: 89.5, note: "reached", state: "reached" });
    expect(why).toBe("Your Coinbase stop at $89.50 was reached. Check whether it filled.");
  });

  it("shows a stop under the price once the level on file has been passed", () => {
    expect(row(coin(89)).stop).toEqual({ price: 86, note: "3.4% under · not set", state: "suggested" });
  });

  it("shows no stop it cannot stand behind", () => {
    expect(row(coin(108, { risk_levels: {} })).stop).toEqual({ price: null, note: "no level yet", state: "none" });
    expect(row(coin(108, { price_feed_stale: true })).stop).toEqual({ price: null, note: null, state: "none" });
  });
});

describe("what a row says to do", () => {
  it.each([
    ["a coin with no stop", coin(108), { order: { intent: "protect", text: "Set stop", tone: "hot" }, status: null, why: null, protect: true }],
    ["a coin at its stop level", coin(90.4), { order: { intent: "protect", text: "Set stop", tone: "hot" }, status: null, why: null, protect: true }],
    ["half of it covered", coin(108, resting(50)), { order: { intent: "protect", text: "Cover the rest", tone: "hot" }, status: null, why: null, protect: true }],
    ["all of it covered", coin(108, resting(100)), { order: null, status: { text: "Stop armed", tone: "armed" }, why: null, protect: false }],
    ["a small coin between its levels", coin(108, { quantity: 1, market_value_usd: 108 }), { order: null, status: { text: "Hold", tone: "neutral" }, why: null, protect: false }],
  ])("keeps to one thing, and does not repeat the Stop column: %s", (_name, holding, expected) => {
    const { stop: _stop, ...said } = row(holding);
    expect(said).toEqual(expected);
  });

  it("adds a reason only where the numbers do not give it", () => {
    expect(row(coin(94)).why).toBe("Support has broken.");
    expect(row(coin(90.4, resting(100, 60)))).toMatchObject({ order: { text: "Set stop" }, why: "Your Coinbase stop at $60.00 is far below this level." });
    expect(row(coin(121))).toMatchObject({ order: { intent: "trim", text: "Take profit", tone: "warm" }, status: null, why: "At the trim target. Consider taking some profit." });
    expect(row(coin(121, { unrealized_pnl_usd: -10 }))).toMatchObject({ order: { text: "Trim" }, why: "At the trim target. You are below cost, so review first." });
    expect(row(coin(108, { price_feed_stale: true }))).toMatchObject({ order: null, status: { text: "Check data" }, why: "Price feed is stale. Wait for a fresh price before acting." });
  });

  it("offers a stop beside a coin worth adding to, without hiding either", () => {
    expect(row(coin(96))).toMatchObject({ order: { text: "Set stop" }, status: { text: "Accumulate", tone: "cool" }, protect: false });
  });
});
