import { describe, expect, it } from "vitest";
import { normalizeCandlePayload } from "./LiveStopStructureChart.jsx";

describe("normalizeCandlePayload", () => {
  it("sorts Coinbase candles ascending and removes duplicate timestamps", () => {
    expect(normalizeCandlePayload({ candles: [
      { start: "120", open: "12", high: "14", low: "11", close: "13" },
      { start: "60", open: "10", high: "12", low: "9", close: "11" },
      { start: "120", open: "12", high: "15", low: "11", close: "14" },
    ] })).toEqual([
      { time: 60, open: 10, high: 12, low: 9, close: 11 },
      { time: 120, open: 12, high: 15, low: 11, close: 14 },
    ]);
  });

  it("accepts the legacy array candle shape and drops invalid bars", () => {
    expect(normalizeCandlePayload([
      [120, 11, 14, 12, 13, 20],
      [60, 9, 12, 10, 11, 18],
      [180, 20, 19, 19, 20, 1],
    ])).toEqual([
      { time: 60, open: 10, high: 12, low: 9, close: 11 },
      { time: 120, open: 12, high: 14, low: 11, close: 13 },
    ]);
  });
});
