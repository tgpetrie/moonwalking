import { describe, expect, it } from "vitest";
import { PAGE_STATUS, judgeAlerts } from "./alertStatus.js";
import { heldFromBrief } from "./heldPosition.js";

// Made-up coins. Support at 95 to 97, suggested stop at 90, take profit at 120.
const NOW = 1_000_000;
const HOUR = 3600;
const entry = (extra = {}) => ({
  symbol: "COIN", quantity: 20, price: 110, value_usd: 2000, tier: "medium",
  available: true, stop_trigger: 90, active_stop: 90, first_trim: 120, support_low: 95, support_high: 97, atr: 2,
  near_stop: false, near_trim: false, feed_state: "LIVE", product_status: "online", proximity_state: "ABOVE_SUPPORT",
  orders_known: true, stop_orders: [], ...extra,
});
const held = (...entries) => heldFromBrief({ snapshot: { entries } });
const alert = (kind, extra = {}) => ({ symbol: "COIN", kind, ts: NOW - 60, words: "said then", small: false, ...extra });
const say = (kind, coin, extra) => judgeAlerts([alert(kind, extra)], coin && held(entry(coin)), NOW)[0];
const status = (kind, coin, extra) => say(kind, coin, extra).status;

describe("what the Alerts page says about an alert", () => {
  it("calls for action at or below a suggested stop, whatever the size", () => {
    for (const tier of ["large", "medium", "small"]) {
      expect(status("stop_hit", { price: 90, tier })).toBe("act");
      expect(status("stop_hit", { price: 80, tier })).toBe("act");
    }
  });

  it("calls for action near a stop only on a large holding", () => {
    const near = { price: 90.5, near_stop: true };
    expect(status("near_stop", { ...near, tier: "large" })).toBe("act");
    expect(status("near_stop", { ...near, tier: "medium" })).toBe("watch");
  });

  it("only watches a coin whose Coinbase stop already covers it", () => {
    const stop = { stop_price: 76, limit_price: 75, order_type: "stop_limit", covered_pct_of_holding: 100, stop_triggered: false };
    expect(say("stop_hit", { price: 80, stop_orders: [stop] })).toMatchObject({ status: "watch", note: "Your Coinbase stop covers it" });
    expect(status("stop_hit", { price: 80, stop_orders: [{ ...stop, covered_pct_of_holding: 40 }] })).toBe("act");
    expect(status("stop_hit", { price: 80, stop_orders: [{ ...stop, stop_triggered: true }] })).toBe("act");
  });

  it("watches what is still true with nothing to do yet", () => {
    expect(status("trim_hit", { price: 121 })).toBe("watch");
    expect(status("near_trim", { price: 119.5, near_trim: true })).toBe("watch");
    expect(status("support_broken", { price: 94 })).toBe("watch");
    expect(status("support_held", { price: 98 })).toBe("watch");
    expect(status("sharp_drop", {})).toBe("watch");
    expect(status("sharp_rise", {})).toBe("watch");
  });

  it("says plainly that a coin cannot be sold, for as long as that lasts", () => {
    for (const ts of [NOW - 60, NOW - 50 * HOUR]) {
      expect(say("pair_halted", { price: null, feed_state: "PAIR_HALTED" }, { ts }))
        .toMatchObject({ status: "watch", words: "can't be sold on Coinbase right now" });
    }
    expect(say("pair_halted", {})).toMatchObject({ status: "resolved", note: "Trading again" });
  });

  it("is resolved once the price has moved back or the coin is gone", () => {
    for (const kind of ["stop_hit", "near_stop", "support_broken", "trim_hit", "near_trim"]) {
      expect(say(kind, {})).toMatchObject({ status: "resolved", note: "Price moved back" });
    }
    expect(status("support_held", { price: 94 })).toBe("resolved");
    // Above its support, but at a stop that sits higher: no good news.
    expect(status("support_held", { price: 98, stop_trigger: 100, active_stop: 100 })).toBe("resolved");
    expect(judgeAlerts([alert("stop_hit")], [], NOW)[0]).toMatchObject({ status: "resolved", note: "Not held now" });
    expect(status("stop_hit", { price: 80, quantity: 0 })).toBe("resolved");
  });

  it("asks for nothing on news and on positions under a dollar", () => {
    expect(status("volume_spike", {})).toBe("none");
    expect(status("volume_spike", { price: null, feed_state: "STALE_FEED" })).toBe("none");
    expect(status("sharp_drop", {}, { ts: NOW - 2 * HOUR })).toBe("none");
    expect(status("support_held", { price: 98 }, { ts: NOW - 25 * HOUR })).toBe("none");
    expect(say("stop_hit", { price: 80, quantity: 0.001, value_usd: 0.08 })).toMatchObject({ status: "none", note: "You hold under $1" });
    expect(status("something_new", {})).toBe("none");
  });

  it("never guesses without a fresh price, a holding list or a level", () => {
    for (const coin of [{ price: null }, { price: 80, feed_state: "STALE_FEED" }, { price: null, feed_state: "NO_MARKET", available: false }]) {
      expect(say("stop_hit", coin)).toMatchObject({ status: "unknown", note: "No fresh price", price_now: null });
    }
    // Nothing read yet is not the same as holding nothing.
    expect(judgeAlerts([alert("stop_hit")], null, NOW)[0].status).toBe("unknown");
    expect(judgeAlerts([alert("sharp_drop")], null, NOW)[0].status).toBe("unknown");
    const bare = { available: false, stop_trigger: null, active_stop: null, first_trim: null, support_low: null, support_high: null };
    for (const kind of ["stop_hit", "near_stop", "support_broken", "support_held", "trim_hit", "near_trim"]) {
      expect(status(kind, bare)).toBe("unknown");
    }
  });

  it("waits while the saved stop signal and the live price disagree", () => {
    const lagging = { price: 110, proximity_state: "STOP_HIT" };
    expect(say("stop_hit", lagging)).toMatchObject({ status: "unknown", note: "Price and stop signal disagree" });
    // Just above the stop both agree the coin is near it.
    expect(say("stop_hit", { ...lagging, price: 90.2, near_stop: true })).toMatchObject({ status: "watch", words: "near its suggested stop" });
  });

  it("treats every price as old once the brief has gone quiet, a halt included", () => {
    const quiet = (coin) => heldFromBrief({ offline: true, snapshot: { entries: [entry(coin)] } });
    expect(judgeAlerts([alert("stop_hit")], quiet({ price: 80 }), NOW)[0].status).toBe("unknown");
    expect(judgeAlerts([alert("pair_halted")], quiet({ feed_state: "PAIR_HALTED" }), NOW)[0].status).toBe("unknown");
  });

  it("keeps one alert open per story, the newest, in today's words", () => {
    const told = judgeAlerts([
      alert("stop_hit", { ts: NOW - 30 * HOUR }),
      alert("near_stop", { ts: NOW - HOUR, words: "0.6% above its suggested stop" }),
      alert("stop_hit", { ts: NOW - 5 * HOUR }),
      alert("trim_hit", { ts: NOW - 60 * HOUR }),
    ], held(entry({ price: 80 })), NOW);
    expect(told.map((line) => [line.kind, line.status, line.words])).toEqual([
      ["near_stop", "act", "at or below its suggested stop"],
      ["stop_hit", "earlier", "said then"],
      ["stop_hit", "earlier", "said then"],
      ["trim_hit", "resolved", "said then"],
    ]);
  });

  it("goes by the latest time an alert that repeats has fired", () => {
    const told = judgeAlerts([
      alert("near_stop", { ts: NOW - 3 * HOUR }),
      alert("stop_hit", { ts: NOW - 6 * HOUR, last_ts: NOW - HOUR }),
    ], held(entry({ price: 80 })), NOW);
    expect(told.map((line) => [line.kind, line.status, line.ts])).toEqual([
      ["stop_hit", "act", NOW - 6 * HOUR],
      ["near_stop", "earlier", NOW - 3 * HOUR],
    ]);
    expect(status("sharp_rise", {}, { ts: NOW - 1.5 * HOUR })).toBe("none");
    expect(status("sharp_rise", {}, { ts: NOW - 1.5 * HOUR, last_ts: NOW - 0.8 * HOUR })).toBe("watch");
  });

  it("goes by the size a position has now, and by its old size once it is sold", () => {
    expect(say("stop_hit", { tier: "large" }, { small: true }).small).toBe(false);
    expect(say("stop_hit", { tier: "small" }, { small: false }).small).toBe(true);
    expect(judgeAlerts([alert("stop_hit", { small: true })], [], NOW)[0].small).toBe(true);
  });

  it("has words for every status it can give", () => {
    expect(Object.values(PAGE_STATUS)).toEqual(["Act now", "Watch", "Resolved", "No action", "Can't tell right now", "Earlier alert"]);
  });
});

describe("heldFromBrief", () => {
  it("is null until there is a brief", () => {
    expect(heldFromBrief(null)).toBeNull();
    expect(heldFromBrief({ status: "pending", snapshot: null })).toBeNull();
    expect(heldFromBrief({ snapshot: { entries: [] } })).toEqual([]);
  });

  it("carries the live price, the levels and the size", () => {
    expect(held(entry({ price: 100 }))[0]).toMatchObject({
      symbol: "COIN", price_usd: 100, market_value_usd: 2000, tier: "medium", price_feed_stale: false, risk_levels: { stop: 90, trim: 120 },
    });
  });
});
