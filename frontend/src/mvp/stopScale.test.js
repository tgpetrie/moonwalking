import { describe, expect, it } from "vitest";

import { backShare, buyBack, evenFrom, feeOf, hitShare, kept, mostFrom, placeOf, riskLine, roundTrip, stepAt, tooClose, withSteps, worth } from "./stopScale.js";
import { CLOSEST } from "./stopTiers.js";

// Price 100. Conservative 8% under, Normal 4, Aggressive 3, Very aggressive 2,
// and the closest stop 0.4%, with a step for every half percent in between.
const unders = [8, 7.5, 7, 6.5, 6, 5.5, 5, 4.5, 4, 3.5, 3, 2.5, 2, 1.5, 1, 0.5, 0.4];
const rung = (under) => `${(100 - under).toFixed(2)} ${((100 - under) * 0.996).toFixed(2)}`;
const plan = (list = unders, tiers = { conservative: 8, normal: 4, aggressive: 3, very_aggressive: 2 }, extra = {}) => withSteps({
  symbol: "QNT", price: "100", base_size: "10", hour_swing_pct: 1.5, spread_pct: 0.1, rungs: list.map(rung),
  tiers: Object.fromEntries(Object.entries(tiers).map(([key, under]) => [key, { rung: list.indexOf(under) }])), ...extra,
});
const coin = plan();
const under = (c, place) => Number(stepAt(c, place).under.toFixed(2));
const FEE = { rate: 0.006, known: true };
// Hit in 60% of cases at 1% under, 20% at 2%, never from 4% on.
const history = { available: true, days: 25, step_pct: 1, hit_pct: [60, 20, 10], back_pct: [80, 50, null] };

describe("a place on the slider", () => {
  it("is exactly the tier where one has its name", () => {
    expect([0, 10, 20, 30].map((place) => stepAt(coin, place)).map(({ tier, rung: at }) => [tier, at])).toEqual([
      ["conservative", 0], ["normal", 8], ["aggressive", 10], ["very_aggressive", 12],
    ]);
  });

  it("lies between them elsewhere, and only ever gets closer", () => {
    expect([5, 15, 25, 35, CLOSEST].map((place) => under(coin, place))).toEqual([6, 3.5, 2.5, 1, 0.4]);
    const all = Array.from({ length: CLOSEST + 1 }, (_, place) => under(coin, place));
    expect(all).toEqual([...all].sort((a, b) => b - a));
    expect(stepAt(coin, 5).tier).toBeUndefined();
  });

  it("is always a stop the server offered", () => {
    for (let place = 0; place <= CLOSEST; place += 1) {
      const step = stepAt(coin, place);
      expect(`${step.stop} ${step.limit}`).toBe(coin.rungs[step.rung]);
    }
  });

  it("does not move while the tiers of a coin are the same stop", () => {
    const flat = plan([8, 4, 1, 0.4], { conservative: 8, normal: 1, aggressive: 1, very_aggressive: 1 });
    expect([10, 15, 20, 30].map((place) => under(flat, place))).toEqual([1, 1, 1, 1]);
  });

  it("starts at the furthest stop Coinbase takes when a tier is missing", () => {
    const small = plan([6, 5, 4, 3, 2, 0.4], { normal: 4, aggressive: 3, very_aggressive: 2 });
    expect([0, 5, 10].map((place) => under(small, place))).toEqual([6, 5, 4]);
    const smaller = plan([3, 2.5, 2, 1, 0.4], { very_aggressive: 2 });
    expect([0, 10, 20, 25, 30, CLOSEST].map((place) => under(smaller, place))).toEqual([3, 3, 3, 2.5, 2, 0.4]);
    const smallest = plan([1.5, 1, 0.5, 0.4], {});
    expect([0, 10, 20, 30, CLOSEST].map((place) => under(smallest, place))).toEqual([1.5, 1.5, 1.5, 1.5, 0.4]);
    expect(stepAt(smallest, 10).tier).toBeUndefined();
    const one = plan([6], { conservative: 6 });
    expect([0, 10, 25, CLOSEST].map((place) => under(one, place))).toEqual([6, 6, 6, 6]);
  });

  it("knows a stop that could sell right away", () => {
    expect(tooClose(stepAt(coin, CLOSEST))).toBe(false);
    expect(tooClose({ under: 0.39 })).toBe(true);
  });
});

describe("where a distance is on the slider", () => {
  it("is where the stops get closer than that", () => {
    expect(placeOf(coin, 6)).toBeCloseTo(5);
    expect(placeOf(coin, 3)).toBeCloseTo(20);
    expect(placeOf(coin, 1.2)).toBeCloseTo(35);
    expect(placeOf(coin, 9)).toBe(-Infinity); // all are
    expect(placeOf(coin, 0.3)).toBe(Infinity); // none is
  });

  it("goes by most of the coins when there are several", () => {
    const calm = plan(undefined, undefined, { hour_swing_pct: 0.2 });
    const wild = plan(undefined, undefined, { hour_swing_pct: 9 });
    const swing = (c) => c.hour_swing_pct;
    const at = (...coins) => mostFrom(coins.map((c) => ({ coin: c })), swing);
    expect(at(coin)).toBeCloseTo(33.125);
    expect(at(coin, calm, wild)).toBeCloseTo(33.125);
    expect(at(calm, calm, wild)).toBeNull();
    expect(at(calm, wild, wild)).toBe(0);
    // Half is not most.
    expect(at(calm, wild)).toBeNull();
    expect(at()).toBeNull();
    expect(at({ ...coin, hour_swing_pct: null })).toBeNull();
  });

  it("counts a coin with its own setting where that is", () => {
    const swing = (c) => c.hour_swing_pct;
    expect(mostFrom([{ coin, own: CLOSEST }], swing)).toBe(0);
    expect(mostFrom([{ coin, own: 0 }], swing)).toBeNull();
  });
});

describe("money", () => {
  it("counts what the limit is sure to bring, after the fee", () => {
    expect(worth(coin)).toBe(1000);
    // 10 coins at the 95.62 limit, less 0.6%.
    expect(kept(coin, stepAt(coin, 10), FEE)).toBeCloseTo(950.46, 2);
  });

  it("says how low the price must be to buy the same coins back", () => {
    // 95.62 less 0.6% for selling and 0.6% for buying.
    expect(buyBack(coin, stepAt(coin, 10), FEE)).toBe("94.47");
    expect(buyBack({ ...coin, base_size: "0.5" }, stepAt(coin, 10), FEE)).toBe("94.47");
    expect(buyBack(coin, stepAt(coin, 10), { rate: 0 })).toBe("95.62");
  });

  it("uses the account's own fee, or an estimate that says so", () => {
    expect(feeOf({ fee_rate: 0.012 })).toEqual({ rate: 0.012, known: true });
    expect(feeOf({ fee_rate: 0 })).toEqual({ rate: 0, known: true });
    expect(feeOf({ fee_rate: null })).toEqual({ rate: 0.006, known: false });
  });

  it("adds both fees and the spread for a way out and back in", () => {
    expect(roundTrip(coin, FEE)).toBeCloseTo(1.3);
    expect(roundTrip({ ...coin, spread_pct: null }, FEE)).toBeCloseTo(1.2);
  });

  it("finds from where on a sale brings back what was paid", () => {
    expect(evenFrom(coin, 95.0463, FEE)).toBeCloseTo(10, 2); // what one coin brings at the Normal stop
    expect(evenFrom(coin, 50, FEE)).toBe(-Infinity);
    expect(evenFrom(coin, 120, FEE)).toBe(Infinity);
    const one = plan([6], { conservative: 6 });
    expect([50, 120].map((paid) => evenFrom(one, paid, FEE))).toEqual([-Infinity, Infinity]);
  });
});

describe("the past", () => {
  it("reads between the steps, from always at the price to never", () => {
    expect([0, 0.5, 1, 1.5, 3, 3.5, 4, 9].map((at) => hitShare(history, at))).toEqual([100, 80, 60, 40, 10, 5, 0, 0]);
    expect(hitShare({ available: false }, 1)).toBeNull();
    expect(hitShare(undefined, 1)).toBeNull();
  });

  it("says how often price came back, where there is enough to go by", () => {
    expect([0.2, 1, 1.4, 1.6, 3, 7].map((at) => backShare(history, at))).toEqual([80, 80, 80, 50, null, null]);
    expect(backShare(undefined, 1)).toBeNull();
  });

  it("averages the coins it knows at every place of the slider", () => {
    const calm = { ...history, hit_pct: [] };
    expect(riskLine([{ coin }])).toBeNull();
    const one = riskLine([{ coin, history }, { coin, history: { available: false } }]);
    expect(one).toHaveLength(CLOSEST + 1);
    expect([0, 20, 30, 35].map((place) => Math.round(one[place]))).toEqual([0, 10, 20, 60]);
    const both = riskLine([{ coin, history }, { coin, history: calm }]);
    expect(Math.round(both[35])).toBe(30);
    const fixed = riskLine([{ coin, own: 35, history }]);
    expect(Math.round(fixed[0])).toBe(60);
  });
});
