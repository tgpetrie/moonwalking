import { describe, expect, it } from "vitest";
import { buildCoinStrip } from "../components/CoinHeaderStrip.jsx";
import { riskLevelsForPosition } from "./positionLevels.js";
import { guardStop, passedNote, stopFor } from "./stopGuard.js";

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
    expect(passedNote(guard)).toMatch(/^Stop already breached \(\$0\.026309 passed\)\./);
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
    expect(passedNote(guard)).toMatch(/No level under the live price can be worked out/);
  });

  it("counts a price exactly at the stop as passed", () => {
    expect(guardStop({ ...QNT, price: 118.65 })).toMatchObject({ state: "passed", pair: { trigger: 115.65 } });
  });

  it("keeps a stop under the price as it is", () => {
    const guard = guardStop({ ...QNT, price: 121 });
    expect(guard).toMatchObject({ state: "clear", level: 118.65, pair: { trigger: 118.65, limit: 118.17 } });
    expect(passedNote(guard)).toBeNull();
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
    expect(passedNote(seen)).toMatch(/Stop already breached \(\$118\.65 passed\) at the last price seen\. A new level needs a live price/);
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

  it("guards the estimate that stands in for a missing stop", () => {
    const estimate = { ...holding, briefEntry: null, price_usd: 0.0235, risk_levels: { support_low: 0.0242, support_high: 0.0246, atr: 0.0003 } };
    expect(stopFor(estimate)).toMatchObject({ state: "passed", estimated: true, level: 0.0239, pair: { trigger: 0.0226 } });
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
      .toMatchObject({ label: "Stop already breached ($118.65 passed)", value: "— / —" });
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

  it("carries the playbook's own fallback, never QNT's stop above the price", () => {
    const { stop, current_price } = riskLevelsForPosition(own, qnt).plan;
    expect(stop).toMatchObject({ trigger_price: 114.87, limit_price: 114.41, passed_price: 118.65 });
    expect(stop.trigger_price).toBe(stopFor(qnt).pair.trigger);
    expect(stop.trigger_price).toBeLessThan(current_price);
    expect(stopCell(qnt)).toMatchObject({ label: "Stop already breached ($118.65 passed)", value: "$114.87 / $114.41" });
  });

  it("shows no pair on a stale price, and the usual one above the stop", () => {
    expect(stopCell({ ...qnt, price_feed_stale: true })).toMatchObject({ label: "Stop already breached ($118.65 passed)", value: "— / —" });
    expect(stopCell({ ...qnt, price_usd: 121, price_feed_stale: true })).toMatchObject({ label: "Stop level (price not live)", value: "$118.65" });
    expect(stopCell({ ...qnt, price_usd: 121 })).toMatchObject({ label: "Stop / limit (uncal.)", value: "$118.65 / $118.17" });
  });
});
