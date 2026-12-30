import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import LiveStopStructureChart, { chartLines, localTime, normalizeCandlePayload, priceFormat, reachLevels, showRecent } from "./LiveStopStructureChart.jsx";
import { fetchMarketCandles } from "./portfolioApi.js";

vi.mock("./portfolioApi.js", () => ({ fetchMarketCandles: vi.fn() }));

const titles = (input) => chartLines(input).map((line) => line.title);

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

describe("chart lines", () => {
  it("never draws a stop at or over the price", () => {
    expect(titles({ price: 100, stop: 101, resting: [100] })).toEqual([]);
    expect(titles({ price: null, stop: 90, resting: [90] })).toEqual([]);
    expect(titles({ price: 100, stop: 90 })).toEqual(["Suggested stop"]);
    expect(titles({ price: 100, stop: 90, estimated: true })).toEqual(["Estimated stop"]);
  });

  it("shows the stop resting on Coinbase, once", () => {
    expect(titles({ price: 100, stop: 90, resting: [90] })).toEqual(["Your stop"]);
    expect(titles({ price: 100, stop: 90, resting: [85] })).toEqual(["Your stop", "Suggested stop"]);
  });

  it("names a level once when two readings are the same price", () => {
    expect(titles({ price: 100, trim: 110, resistance: 110, supportLow: 92, supportHigh: 95, paid: 80 }))
      .toEqual(["Trim target", "Support", "", "Avg entry"]);
  });

  it("keeps nearby levels on screen and lets far ones fall off", () => {
    const lines = chartLines({ price: 100, stop: 92, trim: 190, paid: 40 });
    expect(reachLevels({ minValue: 98, maxValue: 103 }, lines, 100)).toEqual({ minValue: 92, maxValue: 103 });
  });

  it("leaves room for the line names and shows fewer candles on a narrow screen", () => {
    const view = (width) => {
      const scale = { width: () => width, setVisibleLogicalRange: vi.fn(), fitContent: vi.fn() };
      showRecent(scale, 168);
      return scale.setVisibleLogicalRange.mock.calls[0]?.[0] ?? null;
    };
    const wide = view(580);
    const narrow = view(265);
    expect(wide.to).toBeGreaterThan(190);
    expect(wide.from).toBeCloseTo(7.5);
    expect(narrow.from).toBeCloseTo(112.5);
    expect(narrow.to).toBeGreaterThan(195);
    expect(view(0)).toBeNull();
  });

  it("reads in this device's local time", () => {
    const seconds = 1_800_000_000;
    expect(localTime(seconds)).toBe(seconds - new Date(seconds * 1000).getTimezoneOffset() * 60);
  });

  it("gives a cheap coin enough decimals", () => {
    expect(priceFormat(65000).precision).toBe(2);
    expect(priceFormat(0.025).precision).toBe(6);
    expect(priceFormat(0.0000012).precision).toBe(10);
  });
});

describe("LiveStopStructureChart", () => {
  it("asks for the chosen coin and says when there is no history", async () => {
    fetchMarketCandles.mockRejectedValue(new Error("down"));
    render(<LiveStopStructureChart holding={{ symbol: "abc" }} facts={{ price: 100 }} stop={90} />);
    expect(await screen.findByText("Price history is unavailable right now.")).toBeTruthy();
    expect(fetchMarketCandles).toHaveBeenCalledWith("ABC-USD", "1h", expect.anything());
    expect(screen.getByRole("button", { name: "1H" }).getAttribute("aria-pressed")).toBe("true");
  });
});
