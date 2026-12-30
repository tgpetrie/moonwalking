import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import LevelPlaybook from "./LevelPlaybook.jsx";
import { orderLines } from "./orderProtection.js";
import { resolvePosture, sortByPosture, sortRows, stopRollup } from "./postureResolver.js";

vi.mock("./levelPlaybook.js", async (original) => ({ ...(await original()), loadProductRules: async () => ({}) }));

const stop = (overrides = {}) => ({
  side: "SELL", order_type: "stop_limit", stop_price: 89.5, limit_price: 89, covered_pct_of_holding: 100,
  protects_downside: true, stop_triggered: false, pending_cancel: false, ...overrides,
});
// Level stop 90, support 95-98, trim 120; price 90.4 is pressing the stop.
const coin = (open_orders = [], overrides = {}) => ({
  symbol: "SOL", quantity: 10, price_usd: 90.4, market_value_usd: 904, allocation_pct: 10,
  cost_basis: { status: "complete", average_price: 80 },
  risk_levels: { stop: 90, support_low: 95, support_high: 98, trim: 120, hourly_atr: 1 },
  orders_known: true, open_orders, ...overrides,
});
const read = (...args) => resolvePosture(coin(...args), { market: "ok" });

describe("posture with Coinbase orders", () => {
  it("is calm once a resting stop covers the position", () => {
    expect(read([stop()])).toMatchObject({ posture: "STOP_ARMED", tempTone: "armed", brief: "Coinbase stop at $89.50 covers 100%." });
    expect(read([stop({ covered_pct_of_holding: 60 }), stop({ stop_price: 88, covered_pct_of_holding: 40 })]))
      .toMatchObject({ posture: "STOP_ARMED", brief: "Coinbase stop at $88.00 covers 100%." });
  });

  it.each([
    ["no order", [], /^Unprotected: 0\.4% above the stop level/],
    ["a trim order only", [stop({ order_type: "limit", stop_price: null, limit_price: 120, protects_downside: false })], /^Unprotected/],
    ["half covered", [stop({ covered_pct_of_holding: 50.1 })], /covers only 50% of this/],
    ["a stop far under the level", [stop({ stop_price: 40 })], /\$40\.00 is far below this level/],
    ["a stop price has already passed", [stop({ stop_price: 90.5 })], /was reached. Check whether it filled/],
    ["a triggered, unfilled stop", [stop({ stop_triggered: true, protects_downside: false })], /was reached/],
    ["a stop being cancelled", [stop({ pending_cancel: true, protects_downside: false })], /^Unprotected/],
  ])("stays urgent with %s", (_name, orders, brief) => {
    const result = read(orders);
    expect(result).toMatchObject({ posture: "SET_STOP", tempTone: "hot" });
    expect(result.brief).toMatch(brief);
    expect(result.brief.split(/\s+/).length).toBeLessThanOrEqual(14);
  });

  it("never says unprotected when the orders could not be read", () => {
    for (const orders_known of [false, undefined]) {
      const result = read([], { orders_known });
      expect(result.posture).toBe("SET_STOP");
      expect(result.brief).toMatch(/Check your stop order/);
      expect(result.brief).not.toMatch(/unprotected/i);
    }
  });

  it("does not trust an armed stop on a stale price", () => {
    expect(read([stop()], { price_feed_stale: true }).posture).toBe("CHECK_DATA");
  });

  it("keeps every unprotected brief short", () => {
    for (const extra of [{ price_usd: 85 }, { price_usd: 94, proximity_state: "BROKE_SUPPORT" }]) {
      const { posture, brief } = read([], extra);
      expect(posture).toBe("SET_STOP");
      expect(brief).toMatch(/^Unprotected/);
      expect(brief.split(/\s+/).length).toBeLessThanOrEqual(14);
    }
  });

  it("sorts an armed position below an unprotected one and above a calm one", () => {
    const rows = [coin([], { symbol: "CALM", price_usd: 108 }), coin([stop()], { symbol: "ARMED" }), coin([], { symbol: "BARE" })]
      .map((holding) => ({ holding, read: resolvePosture(holding) }));
    expect(sortByPosture(rows).map((row) => row.holding.symbol)).toEqual(["BARE", "ARMED", "CALM"]);
  });

  describe("between levels", () => {
    const calm = (orders, extra) => read(orders, { price_usd: 108, market_value_usd: 1080, ...extra });

    it.each(["USD", "USDC"])("says a full %s stop is armed, with distance and risk", (quote) => {
      expect(calm([stop({ product_id: `SOL-${quote}`, covered_pct_of_holding: 97 })])).toMatchObject({
        posture: "STOP_ARMED", tempTone: "armed", label: "Stop armed", context: "Between levels.",
        // 9.7 coins sold at the $89 limit, less the 0.6% fee.
        brief: "Coinbase stop armed at $89.50 (-17.1% · ~$189 risk)",
      });
    });

    it.each(["USD", "USDC"])("counts what a partial %s stop leaves open", (quote) => {
      const result = read([stop({ product_id: `QNT-${quote}`, stop_price: 116.83, limit_price: 116.36, covered_pct_of_holding: 65.828 })], {
        symbol: "QNT", quantity: 15.191, price_usd: 125, market_value_usd: 1898.88,
        risk_levels: { stop: 111, support_low: 113, support_high: 115, trim: 140, hourly_atr: 1 },
      });
      expect(result).toMatchObject({
        posture: "HOLD", tempTone: "warm", label: "Partial stop (66%)", brief: "10 / 15.19 covered @ $116.83 · 5.19 unarmed",
      });
      // The open part sells at $110.556, the limit under the page's $111 stop.
      expect(result.coverage.riskUsd).toBeCloseTo(10 * (125 - 116.36 * 0.994) + 5.191 * (125 - 110.556 * 0.994), 1);
    });

    it("never rounds a partial stop up to full", () => {
      expect(calm([stop({ covered_pct_of_holding: 94.9 })]).label).toBe("Partial stop (94%)");
    });

    it("warns on a material bag with no stop without raising an emergency", () => {
      expect(calm([])).toMatchObject({
        posture: "HOLD", tempTone: "neutral", label: "Hold", guard: { label: "No CB stop", tone: "warm" },
        brief: "Unprotected · Rec stop $90.00 (-16.7% · ~$189 risk)",
      });
    });

    it("stays quiet on small bags and never guesses at unread orders", () => {
      for (const extra of [{ market_value_usd: 249, quantity: 2.3 }, { orders_known: false }, { orders_known: undefined }]) {
        expect(calm([], extra)).toMatchObject({ posture: "HOLD", brief: "Between levels.", guard: null });
      }
    });

    it("says to check a stop that was reached", () => {
      expect(calm([stop({ stop_triggered: true, protects_downside: false })]).brief).toMatch(/reached. Check whether it filled/);
    });

    it("gives a stablecoin no levels at all", () => {
      const usdt = read([], { symbol: "USDT", price_usd: 1, market_value_usd: 5000, quantity: 5000, risk_levels: { stop: 0.996, trim: 0.9999 } });
      expect(usdt).toMatchObject({ posture: "HOLD", brief: "Stablecoin. No stop or trim levels.", tripwire: null });
      expect(usdt.coverage).toBeUndefined();
    });
  });

  it("counts a sale as Set stops does: at the limit, after the account's own fee", () => {
    const risk = (orders, extra) => read(orders, { price_usd: 108, market_value_usd: 1080, ...extra }).coverage.riskUsd;
    expect(risk([stop()], { fee_rate: 0.0042 })).toBeCloseTo(10 * (108 - 89 * 0.9958), 6);
    // A bracket's limit is its take-profit, so its stop counts at the trigger.
    expect(risk([stop({ order_type: "bracket", limit_price: 130 })])).toBeCloseTo(10 * (108 - 89.5 * 0.994), 6);
  });

  it("rolls up and sorts by stop distance and dollars at risk", () => {
    const at = (symbol, orders, extra) => coin(orders, { symbol, price_usd: 108, market_value_usd: 1080, ...extra });
    const holdings = [
      at("FULL", [stop()]), at("HALF", [stop({ stop_price: 100, limit_price: 99.6, covered_pct_of_holding: 50 })]),
      at("BARE", [], { quantity: 20, market_value_usd: 2160 }), at("BLIND", [], { orders_known: false, risk_levels: {} }),
      at("USDT", []), at("CRUMB", [], { market_value_usd: 0.4 }),
    ];
    expect(stopRollup(holdings)).toMatchObject({ held: 4, armed: 1, unprotected: 1, unchecked: 1, unmeasured: 1 });
    // Each sale at its limit, less the 0.6% fee: $89 and $99.60 on Coinbase, $89.64 under the page's $90.
    expect(stopRollup(holdings).riskUsd).toBeCloseTo(195.34 + (44.988 + 94.4892) + 377.9568, 6);
    const rows = sortByPosture(holdings.slice(0, 4).map((holding) => ({ holding, read: resolvePosture(holding) })));
    const order = (by) => sortRows(rows, by).map((row) => row.holding.symbol);
    expect(order("closest")).toEqual(["HALF", "BARE", "FULL", "BLIND"]);
    expect(order("risk")).toEqual(["BARE", "FULL", "HALF", "BLIND"]);
    expect(order("value")[0]).toBe("BARE");
  });
});

describe("order lines", () => {
  it("shows a bracket as both a stop and a target", () => {
    expect(orderLines(coin([stop({ order_type: "bracket", limit_price: 130 })])))
      .toMatchObject({ stops: ["Stop $89.50 · covers 100%"], trims: ["Sell at $130.00 · covers 100%"] });
  });

  it("flags a resting stop whose limit leaves no room to fill", () => {
    expect(orderLines(coin([stop({ limit_price: 89.5 })])).stops).toEqual(["Stop $89.50, limit $89.50 · covers 100% · no fill cushion"]);
  });

  it("puts resting orders on the matching playbook card", async () => {
    render(<LevelPlaybook holding={coin([stop({ covered_pct_of_holding: 50.1 })])} owner="alpha" />);
    expect(await screen.findByRole("region", { name: "Protect / stop at" })).toHaveTextContent("Open on CoinbaseStop $89.50, limit $89.00 · covers 50%");
    expect(screen.getByRole("region", { name: "Trim at" })).toHaveTextContent("Open on CoinbaseNone open");
  });

  it("says so when orders could not be checked, and nothing when none were sent", () => {
    expect(orderLines(coin([], { orders_known: false })).empty).toBe("Could not be checked");
    expect(orderLines({ symbol: "SOL" }).empty).toBeNull();
  });
});
