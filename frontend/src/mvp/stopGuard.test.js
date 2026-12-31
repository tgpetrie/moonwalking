import { describe, expect, it } from "vitest";
import { buildCoinStrip } from "../components/CoinHeaderStrip.jsx";
import { riskLevelsForPosition } from "./positionLevels.js";
import { guardStop, ladderFor, noPairText, stopFor, stopLadder, tierStops } from "./stopGuard.js";

// The two live cases from 2026-12-24. Quantities are made up.
const AURORA = {
  level: 0.026309, price: 0.025757, live: true, floor: 0.023575, fastAtr: 0.0003, slowAtr: 0.00035,
  units: 1000, tier: "small", volumeUsd: 90000, step: "0.000001",
};
const QNT = {
  level: 118.65, price: 117.87, live: true, floor: 108.4, fastAtr: 1.1, slowAtr: 1.2,
  units: 10, tier: "medium", volumeUsd: 9e6, step: "0.01",
};

describe("guardStop", () => {
  it("never offers AURORA's passed swing stop, and gives a level under the price instead", () => {
    const guard = guardStop(AURORA);
    expect(guard).toMatchObject({ state: "passed", level: 0.026309 });
    expect(guard.pair).toEqual({ trigger: 0.024882, limit: 0.024508, basis: "2.5x hourly ATR under the live price" });
  });

  it("does the same for QNT, whose limit was above the price too", () => {
    expect(guardStop(QNT)).toMatchObject({ state: "passed", level: 118.65, pair: { trigger: 114.87, limit: 114.41 } });
  });

  it("honors the dollar cap on a holding above $1,000 in the medium alert tier", () => {
    const guard = guardStop({ level: 696.38, price: 690, live: true, floor: 575.0986,
      fastAtr: 12.20142857, slowAtr: 19.98625, units: 3.5, tier: "medium", step: "0.01" });
    expect(guard.pair).toMatchObject({ trigger: 655.71, basis: "$120 loss cap" });
  });

  // backend/tests/test_holding_defense.py holds next_stop to the same table.
  it.each([
    ["the ATR room under the price", {}, 114.87, 114.41, /2\.5x hourly ATR/],
    ["two hourly ATR when that is wider", { fastAtr: 2 }, 113.87, 113.41, /2x hourly ATR/],
    ["three hourly ATR without 48 clean hours", { slowAtr: null }, 114.57, 114.11, /3x hourly ATR/],
    ["the structure floor when it is closer", { floor: 116.2 }, 116.2, 115.73, /structure floor/i],
    ["the ATR room when an ordinary hour would hit the floor", { floor: 117 }, 114.87, 114.41, /2\.5x/],
    ["the ATR room when price is under the floor as well", { floor: 118 }, 114.87, 114.41, /2\.5x/],
    ["the 8% loss cap when the room is wider", { fastAtr: 6, slowAtr: 6 }, 108.44, 108, /8% loss cap/],
    ["the $120 loss cap of a large position", { units: 100, tier: "large" }, 116.67, 116.2, /\$120 loss cap/],
    ["the floor when ATR is unknown", { fastAtr: null, slowAtr: null, floor: 112 }, 112, 111.55, /structure floor/i],
    ["0.4% under the price at the closest", { fastAtr: 0.01, slowAtr: 0.01 }, 117.39, 116.92, /ATR/],
  ])("falls back to %s", (_, change, trigger, limit, basis) => {
    const { pair } = guardStop({ ...QNT, ...change });
    expect(pair).toMatchObject({ trigger, limit });
    expect(pair.basis).toMatch(basis);
  });

  it("offers nothing when there is no anchor to work a new level out from", () => {
    const guard = guardStop({ ...QNT, fastAtr: null, slowAtr: null, floor: 118 });
    expect(guard).toMatchObject({ state: "passed", pair: null });
    expect(noPairText(guard)).toBe("No stop can be worked out yet");
  });

  it("counts a price exactly at the stop as passed", () => {
    expect(guardStop({ ...QNT, price: 118.65 })).toMatchObject({ state: "passed", pair: { trigger: 115.65 } });
  });

  it("keeps a stop under the price as it is", () => {
    expect(guardStop({ ...QNT, price: 121 })).toMatchObject({ state: "clear", level: 118.65, pair: { trigger: 118.65, limit: 118.17 } });
  });

  it("does not let rounding to a coarse price step lift a stop to the price", () => {
    const coarse = { level: 0.000456, price: 0.00046, live: true, step: "0.00001" };
    expect(guardStop(coarse)).toMatchObject({ state: "clear", pair: { trigger: 0.00045 } });
    expect(guardStop({ ...coarse, level: 0.000009, price: 0.00001 })).toMatchObject({ state: "clear", pair: null });
  });

  it("holds back every pair while the price is not live", () => {
    expect(guardStop({ ...QNT, price: 121, live: false })).toMatchObject({ state: "unchecked", level: 118.65, pair: null });
    expect(guardStop({ ...QNT, price: null, live: false })).toMatchObject({ state: "unchecked", pair: null });
    const seen = guardStop({ ...QNT, live: false });
    expect(seen).toMatchObject({ state: "passed", level: 118.65, pair: null });
    expect(noPairText(seen)).toBe("Waiting for a live price");
    expect(guardStop({ ...QNT, level: null })).toMatchObject({ state: "none", pair: null });
  });

  it("never offers a trigger at or above the price, whatever the numbers", () => {
    let offered = 0;
    for (const price of [0.00001, 0.00046, 0.025757, 1.04, 117.87, 61234.5]) {
      for (const step of [undefined, "0.01", "0.000001", "0.0000001"]) {
        for (const at of [0.5, 0.92, 0.9999, 1, 1.0001, 1.02, 3]) {
          for (const atr of [null, 0, 0.0001, 0.01, 0.2, 2]) {
            for (const floor of [null, 0.4, 0.99995, 1, 1.5]) {
              for (const tier of ["small", "large"]) {
                const { pair } = guardStop({
                  level: price * at, price, live: true, step, tier, units: 5000, volumeUsd: 90000,
                  fastAtr: atr === null ? null : price * atr, slowAtr: atr, floor: floor === null ? null : price * floor,
                });
                if (!pair) continue;
                offered += 1;
                expect(pair.trigger).toBeLessThan(price);
                expect(pair.trigger).toBeGreaterThan(0);
                expect(pair.limit).toBeLessThan(pair.trigger);
                expect(pair.limit).toBeGreaterThan(0);
              }
            }
          }
        }
      }
    }
    expect(offered).toBeGreaterThan(5000);
  });
});

describe("a small holding far above its support", () => {
  // A crash hour can leave the level under support at less than half the price.
  const CRUMB = { level: 43, price: 100, live: true, tier: "small", units: 0.5, step: "0.01" };

  it("sits no further under the price than the loss limit", () => {
    expect(guardStop(CRUMB)).toMatchObject({
      state: "clear", level: 92, limited: true, pair: { trigger: 92, limit: 91.63, basis: "8% loss cap" },
    });
  });

  it("leaves a bigger holding, a closer stop and a price that is not live alone", () => {
    expect(guardStop({ ...CRUMB, tier: "medium" })).toMatchObject({ level: 43, pair: { trigger: 43 } });
    expect(guardStop({ ...CRUMB, level: 95 })).toMatchObject({ level: 95, pair: { trigger: 95, basis: null } });
    expect(guardStop({ ...CRUMB, live: false })).toMatchObject({ state: "unchecked", level: 43, pair: null });
  });
});

const ladder = (input) => {
  const tiers = tierStops(input);
  return tiers && [tiers.conservative, tiers.normal, tiers.aggressive, tiers.very_aggressive].map((stop) => stop.trigger);
};

describe("tierStops", () => {
  // backend/tests/test_holding_defense.py holds tier_stops to the same table.
  it.each([
    ["a new level once the saved stop is passed", 118.65, 117.87, {}, [113.07, 114.87, 115.77, 116.67]],
    ["the saved stop while it holds", 118.65, 121, {}, [116.2, 118.65, 119.22, 119.8]],
    ["three hourly ATR without 48 clean hours", 118.65, 117.87, { slowAtr: null }, [112.59, 114.57, 115.56, 116.55]],
    ["support right under the price", 118.65, 117.87, { floor: 116.2 }, [113.07, 116.2, 116.43, 116.67]],
    ["support closer than the closest tier", 118.65, 117.87, { fastAtr: 0.5, slowAtr: 2, floor: 117 }, [109.87, 117, 117, 117]],
    ["the dollar cap, widened for conservative", 118.65, 117.87, { units: 100, tier: "large" }, [115.95, 116.67, 116.67, 116.67]],
    ["the 8% cap, widened for conservative", 118.65, 117.87, { fastAtr: 6, slowAtr: 6 }, [102.78, 108.44, 110.15, 111.87]],
    ["a quiet coin, where every tier is the closest allowed", 118.65, 117.87, { fastAtr: 0.01, slowAtr: 0.01 }, [117.39, 117.39, 117.39, 117.39]],
    ["a small coin's structural stop past the loss limit", 100.004, 117.87, { tier: "small", floor: null }, [108.45, 108.45, 112.56, 116.67]],
    ["no volatility on file", 118.65, 117.87, { fastAtr: null, slowAtr: null, floor: 112 }, [112, 112, 112, 112]],
    ["nothing to work a level out from", 118.65, 117.87, { fastAtr: null, slowAtr: null, floor: 118 }, null],
    ["no level on file", null, 117.87, {}, null],
  ])("handles %s", (_, level, price, change, expected) => {
    expect(ladder({ ...QNT, aligned: change.floor !== null, ...change, level, price })).toEqual(expected);
  });

  it("gives each tier the same limit buffer", () => {
    expect(tierStops(AURORA)).toMatchObject({
      conservative: { trigger: 0.024357, limit: 0.023991 }, normal: { trigger: 0.024882, limit: 0.024508 },
      aggressive: { trigger: 0.025144, limit: 0.024766 }, very_aggressive: { trigger: 0.025407, limit: 0.025025 },
    });
  });

  it("says where each level comes from", () => {
    const words = (input) => Object.values(tierStops(input)).map((stop) => stop.basis);
    expect(words(QNT)).toEqual(["4x hourly ATR under the live price", "2.5x hourly ATR under the live price",
      "Halfway between Normal and Very aggressive", "1x hourly ATR under the live price"]);
    expect(tierStops({ ...QNT, units: 100, tier: "large" }).conservative.basis).toBe("$192 loss cap");
    expect(tierStops({ ...QNT, fastAtr: 6, slowAtr: 6 }).conservative.basis).toBe("12.8% loss cap");
    // A tier that could not move says what Normal says.
    expect(tierStops({ ...QNT, fastAtr: 0.5, slowAtr: 2, floor: 117 }).very_aggressive.basis).toBe("Deep structure floor");
  });

  it("offers nothing while the price is not live", () => {
    expect(tierStops({ ...QNT, live: false })).toBeNull();
    expect(tierStops({ ...QNT, price: null, live: false })).toBeNull();
  });

  it("never crosses tiers or reaches the price, whatever the numbers", () => {
    let offered = 0;
    for (const price of [0.00001, 0.00046, 0.025757, 1.04, 117.87, 61234.5]) {
      for (const step of [undefined, "0.01", "0.000001", "0.0000001"]) {
        for (const at of [0.5, 0.92, 0.9999, 1, 1.02, 3]) {
          for (const atr of [null, 0.0001, 0.01, 0.2, 2]) {
            for (const floor of [null, 0.4, 0.99995, 1.5]) {
              for (const tier of ["small", "large"]) {
                const levels = ladder({
                  level: price * at, price, live: true, step, tier, units: 5000, volumeUsd: 90000,
                  fastAtr: atr && price * atr, slowAtr: atr && price * atr * 1.1, floor: floor && price * floor,
                });
                if (!levels) continue;
                offered += 1;
                expect(levels).toEqual([...levels].sort((a, b) => a - b));
                expect(levels[0]).toBeGreaterThan(0);
                expect(levels[3]).toBeLessThan(price);
              }
            }
          }
        }
      }
    }
    expect(offered).toBeGreaterThan(3000);
  });
});

describe("stopLadder", () => {
  const stopsOf = (input) => stopLadder(input, tierStops(input));

  // backend/tests/test_holding_defense.py holds stop_ladder to the same table.
  // Without a price step a limit keeps eight digits here, and all of them there.
  it.each([
    ["QNT, its saved stop passed", QNT, 43, [[113.07, 112.61], [113.17, 112.71], [113.28, 112.82]], [115.23, 114.76], [[117.29, 116.82], [117.39, 116.92]], 4955.94],
    ["QNT, its saved stop holding", { ...QNT, price: 121 }, 43, [[116.2, 115.73], [116.3, 115.83], [116.41, 115.94]], [118.46, 117.98], [[120.4, 119.91], [120.51, 120.02]], 5090.93],
    ["no price step", { ...QNT, step: undefined }, 44, [[113.07, 112.61772], [113.178, 112.72528], [113.286, 112.83285]], [115.342, 114.88063], [[117.29, 116.82084], [117.398, 116.9284]], 5071.895],
    ["a coarse price step", { ...QNT, step: "0.5" }, 9, [[113, 112.5], [113.5, 113], [114, 113.5]], [115, 114.5], [[116.5, 116], [117, 116.5]], 1035],
    ["AURORA", AURORA, 44, [[0.024357, 0.023991], [0.024389, 0.024023], [0.024421, 0.024054]], [0.025037, 0.024661], [[0.025621, 0.025236], [0.025653, 0.025268]], 1.100638],
  ])("matches the server for %s", (_, input, count, first, middle, last, total) => {
    const stops = stopsOf(input).map(({ trigger, limit }) => [trigger, limit]);
    expect(stops).toHaveLength(count);
    expect(stops.slice(0, 3)).toEqual(first);
    expect(stops[Math.floor(count / 2)]).toEqual(middle);
    expect(stops.slice(-2)).toEqual(last);
    expect(stops.reduce((sum, [stop]) => sum + stop, 0)).toBeCloseTo(total, 6);
  });

  it("is one stop where there is nowhere to go", () => {
    expect(stopsOf({ ...QNT, step: "5" })).toEqual([{ trigger: 110, limit: 105 }]);
    expect(stopsOf({ ...QNT, level: 117.8, aligned: true, fastAtr: null, slowAtr: null })).toEqual([{ trigger: 117.8, limit: 117.32 }]);
  });
});

describe("stopFor", () => {
  const holding = {
    symbol: "AURORA", quantity: 1000, price_usd: 0.025757, market_value_usd: 25.76, tier: "small",
    price_increment: "0.000001", volume_24h_usd: 90000, risk_levels: { stop: 0.026309, support_low: 0.0242, support_high: 0.0246, trim: 0.029 },
    briefEntry: { active_stop: 0.026309, deep_structure_floor: 0.023575, hourly_atr: 0.0003, atr_48h: 0.00035 },
  };

  it("reads a holding's own stop, price and volatility", () => {
    expect(stopFor(holding)).toMatchObject({ state: "passed", estimated: false, pair: { trigger: 0.024882, limit: 0.024508 } });
    expect(stopFor({ ...holding, price_feed_stale: true })).toMatchObject({ state: "passed", pair: null });
    expect(stopFor({ ...holding, price_usd: 0.028 })).toMatchObject({ state: "clear", pair: { trigger: 0.026309, limit: 0.025914 } });
  });

  it("gives every screen the same stop to show: the saved one, or a new one once that is passed", () => {
    expect(stopFor({ ...holding, price_usd: 0.028 }).shown).toBe(0.026309);
    expect(stopFor(holding).shown).toBe(0.024882);
    // Against an old price the saved one still stands, but a passed one is not replaced.
    expect(stopFor({ ...holding, price_usd: 0.028, price_feed_stale: true }).shown).toBe(0.026309);
    expect(stopFor({ ...holding, price_feed_stale: true }).shown).toBeNull();
    expect(stopFor({ symbol: "AURORA", quantity: 1, price_usd: 0.028 }).shown).toBeNull();
  });

  it("reads the whole slider from the same holding", () => {
    const { tiers, stops, hour } = ladderFor(holding);
    expect(Object.values(tiers).map((stop) => stop.trigger)).toEqual([0.024357, 0.024882, 0.025144, 0.025407]);
    expect([stops[0].trigger, stops.at(-1).trigger, hour]).toEqual([0.024357, 0.025653, 0.0003]);
    expect(ladderFor({ ...holding, price_feed_stale: true })).toBeNull();
    // Normal is what every card already shows.
    expect(ladderFor({ ...holding, price_usd: 0.028 }).tiers.normal).toEqual(stopFor({ ...holding, price_usd: 0.028 }).pair);
  });

  it("guards the estimate that stands in for a missing stop", () => {
    const estimate = { ...holding, briefEntry: null, price_usd: 0.025, risk_levels: { support_low: 0.0242, support_high: 0.0246, atr: 0.0003 } };
    expect(stopFor(estimate)).toMatchObject({ state: "clear", estimated: true, shown: 0.0239 });
    // The one that replaces it is worked out from the price, so it is no estimate.
    expect(stopFor({ ...estimate, price_usd: 0.0235 })).toMatchObject({ state: "passed", estimated: false, shown: 0.0226 });
  });
});

describe("the Dossier payload for a coin that is not held", () => {
  const plan = { available: true, current_price: 120, stop: { trigger_price: 118.65, limit_price: 118.17 } };

  it("drops its stop and limit once a newer price is through them", () => {
    expect(riskLevelsForPosition({ plan }, null, 119).plan).toBe(plan);
    expect(riskLevelsForPosition({ plan }, null).plan).toBe(plan);
    const passed = riskLevelsForPosition({ plan }, null, 117.87).plan;
    expect(passed).toMatchObject({ current_price: 117.87, stop: { trigger_price: null, limit_price: null, passed_price: 118.65 } });
    expect(buildCoinStrip({ plan: passed }).levels.find((level) => level.key === "stop"))
      .toMatchObject({ label: "Stop / limit (uncal.)", value: "— / —", title: "No stop can be worked out yet." });
  });
});

describe("the Dossier payload for a held coin", () => {
  const qnt = {
    symbol: "QNT", quantity: 10, price_usd: 117.87, market_value_usd: 1178.7, tier: "medium", price_increment: "0.01", volume_24h_usd: 9e6,
    risk_levels: { stop: 118.65, support_low: 113.78, support_high: 116.04, trim: 125.9 },
    briefEntry: { active_stop: 118.65, deep_structure_floor: 108.4, hourly_atr: 1.1, atr_48h: 1.2 },
  };
  const own = { plan: { available: true, product_id: "QNT-USD", current_price: 117.9, stop: { trigger_price: 111 } } };
  const stopCell = (position) => buildCoinStrip({ plan: riskLevelsForPosition(own, position).plan }).levels.find((level) => level.key === "stop");

  it("carries the playbook's own stop, never QNT's above the price", () => {
    const { stop, current_price } = riskLevelsForPosition(own, qnt).plan;
    expect(stop).toMatchObject({ trigger_price: 114.87, limit_price: 114.41, passed_price: 118.65 });
    expect(stop.trigger_price).toBe(stopFor(qnt).pair.trigger);
    expect(stop.trigger_price).toBeLessThan(current_price);
    expect(stop.note).toBeNull();
    expect(stop.why).toEqual(["Your portfolio row puts support at 113.78.", "The stop comes from: 2.5x hourly ATR under the live price."]);
    expect(stopCell(qnt)).toMatchObject({ label: "Stop / limit (uncal.)", value: "$114.87 / $114.41" });
  });

  it("shows no pair on a stale price, and the usual one above the stop", () => {
    expect(stopCell({ ...qnt, price_feed_stale: true })).toMatchObject({ label: "Stop / limit (uncal.)", value: "— / —", title: "Waiting for a live price." });
    expect(stopCell({ ...qnt, price_usd: 121, price_feed_stale: true })).toMatchObject({ label: "Stop level (price not live)", value: "$118.65" });
    expect(stopCell({ ...qnt, price_usd: 121 })).toMatchObject({ label: "Stop / limit (uncal.)", value: "$118.65 / $118.17" });
  });
});
