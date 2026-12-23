import { describe, expect, it } from "vitest";
import { clampView, futureSlots, maxHi, placeBoxes, restView, spreadLabels } from "./chartSpacing.js";

describe("chart spacing", () => {
  it("rests with about 15% of the plot empty for any series length", () => {
    for (const n of [20, 48, 60, 168, 720]) {
      const { lo, hi } = restView(n);
      const share = futureSlots(n) / (hi - lo + 1);
      expect(lo).toBe(0);
      expect(share).toBeGreaterThan(0.12);
      expect(share).toBeLessThan(0.18);
    }
    expect(restView(0)).toEqual({ lo: 0, hi: 0 });
  });

  it("stops a pan at 45% empty and at the first candle, keeping the zoom", () => {
    const right = clampView(500, 599, 200);
    expect(right.hi).toBe(maxHi(100, 200));
    expect((right.hi - 199) / 100).toBeCloseTo(0.45, 2);
    expect(clampView(-40, 59, 200)).toEqual({ lo: 0, hi: 99 });
    expect(clampView(0, 9999, 200)).toEqual(restView(200));
  });

  it("gives crowded pivot badges a free spot each, inside the plot", () => {
    const area = { xMin: 8, xMax: 652, yMin: 12, yMax: 244 };
    const box = (x, y, w, high) => ({ x, y, w, h: 13, high });
    const placed = placeBoxes([box(500, 12, 35, true), box(508, 16, 16, true), box(640, 20, 16, true), box(530, 150, 16, false), box(534, 152, 16, false)], area);
    placed.forEach((a, i) => {
      expect(a.x).toBeGreaterThanOrEqual(8);
      expect(a.x + a.w).toBeLessThanOrEqual(652);
      placed.slice(i + 1).forEach((b) => {
        expect(a.x + a.w <= b.x || b.x + b.w <= a.x || a.y + a.h <= b.y || b.y + b.h <= a.y).toBe(true);
      });
    });
  });

  it("spreads crowded labels in order, inside the plot, and leaves clear ones alone", () => {
    expect(spreadLabels([{ key: "a", y: 50 }, { key: "b", y: 100 }], { min: 10, max: 240 })).toEqual({ a: 50, b: 100 });
    expect(spreadLabels([{ key: "b", y: 104 }, { key: "a", y: 100 }, { key: "c", y: NaN }])).toEqual({ a: 100, b: 116 });
    expect(spreadLabels([{ key: "a", y: 238 }, { key: "b", y: 239 }], { min: 10, max: 240 })).toEqual({ a: 224, b: 240 });
  });
});
