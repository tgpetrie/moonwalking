import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AlertsPage, { foldByDay, linesFor } from "./AlertsPage.jsx";
import { fetchPastAlerts } from "./portfolioApi.js";

vi.mock("./portfolioApi.js", () => ({ fetchPastAlerts: vi.fn() }));
const openCoin = vi.fn();
vi.mock("./CoinDetail.jsx", () => ({ useOpenCoin: () => openCoin }));

const NOW = 1_800_000_000;
const line = (symbol, kind, extra = {}) => ({
  ts: NOW - 7200, symbol, kind, words: "did something", count: 1, small: false,
  price: 100, price_after: 101, move_pct: 1, ...extra,
});
const ALERTS = [
  line("NEW", "near_stop", { ts: NOW - 600, words: "0.8% above its suggested stop", price_after: null, move_pct: null }),
  line("ZEC", "sharp_rise", { words: "rose 1.6% fast", price: 200, price_after: 196, move_pct: -2, count: 3 }),
  line("AMP", "stop_hit"),
  line("SOL", "trim_hit", { move_pct: 4, price_after: 104 }),
  line("LOUD", "volume_spike"),
  line("DUST", "near_stop", { small: true }),
];
const rows = () => screen.getAllByRole("listitem").map((item) => within(item).getByRole("button").querySelector("strong").textContent);

beforeEach(() => {
  openCoin.mockClear();
  fetchPastAlerts.mockReset();
  fetchPastAlerts.mockResolvedValue({ alerts: ALERTS, server_now: NOW });
});

describe("linesFor", () => {
  it("leaves heavy volume and small positions out until asked", () => {
    expect(linesFor(ALERTS).map((item) => item.symbol)).toEqual(["NEW", "ZEC"]);
    expect(linesFor(ALERTS, { view: "volume" }).map((item) => item.symbol)).toEqual(["LOUD"]);
    expect(linesFor(ALERTS, { small: true }).map((item) => item.symbol)).toEqual(["NEW", "ZEC", "DUST"]);
  });

  it("sorts by the size of the move after, either way, with unknown last", () => {
    expect(linesFor(ALERTS, { view: "all", sort: "biggest" }).map((item) => item.symbol)).toEqual(["SOL", "ZEC", "AMP", "LOUD", "NEW"]);
  });
});

describe("foldByDay", () => {
  // Local clock times, so the day is the same wherever the test runs.
  const at = (day, hour) => new Date(2027, 0, day, hour).getTime() / 1000;

  it("counts a level that stays hit once a day, keeping the first time and price", () => {
    const folded = foldByDay([
      line("AMP", "stop_hit", { ts: at(15, 14), price: 90, count: 2, small: false }),
      line("AMP", "stop_hit", { ts: at(15, 9), price: 99, small: true }),
      line("AMP", "stop_hit", { ts: at(14, 9), price: 101 }),
    ]);
    expect(folded.map((item) => [item.ts, item.price, item.count, item.small])).toEqual([
      [at(15, 9), 99, 3, false],
      [at(14, 9), 101, 1, false],
    ]);
  });

  it("keeps every separate jump and drop", () => {
    const jumps = [line("ZEC", "sharp_rise", { ts: at(15, 14) }), line("ZEC", "sharp_rise", { ts: at(15, 9) })];
    expect(foldByDay(jumps)).toHaveLength(2);
  });
});

describe("AlertsPage", () => {
  it("shows each alert with its price then and an hour later", async () => {
    render(<AlertsPage />);
    const zec = (await screen.findByText("ZEC")).closest("button");
    expect(zec.textContent).toContain("Rose 1.6% fast");
    expect(zec.textContent).toContain("3 times");
    expect(zec.textContent).toContain("$200.00");
    expect(zec.textContent).toContain("$196.00");
    expect(zec.textContent).toContain("-2.00%");
    expect(screen.getByText("NEW").closest("button").textContent).toContain("in 50 min");
    expect(rows()).toEqual(["NEW", "ZEC"]);
    fireEvent.click(zec);
    expect(openCoin).toHaveBeenCalledWith("ZEC", { source: "alerts", symbol: "ZEC" });
  });

  it("waits a moment past the hour before calling a later price missing", async () => {
    const waiting = { price_after: null, move_pct: null };
    fetchPastAlerts.mockResolvedValue({ alerts: [
      line("DUE", "near_stop", { ...waiting, ts: NOW - 3630 }),
      line("GONE", "near_stop", { ...waiting, ts: NOW - 4000 }),
    ], server_now: NOW });
    render(<AlertsPage />);
    expect((await screen.findByText("DUE")).closest("button").textContent).toContain("in 1 min");
    expect(screen.getByText("GONE").closest("button").textContent).toContain("not recorded");
  });

  it("switches kinds and can bring small positions back", async () => {
    render(<AlertsPage />);
    fireEvent.click(await screen.findByRole("button", { name: /^At suggested stop/ }));
    expect(rows()).toEqual(["AMP"]);
    // No small position reached a stop, so there is nothing to bring back here.
    expect(screen.queryByRole("button", { name: /^Small positions/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^Moves & near stop/ }));
    expect(screen.getByRole("button", { name: /^Small positions/ }).textContent).toContain("1");
    fireEvent.click(screen.getByRole("button", { name: /^Small positions/ }));
    expect(rows()).toEqual(["NEW", "ZEC", "DUST"]);
  });

  it("tells anyone but the owner that these are private", async () => {
    fetchPastAlerts.mockRejectedValue(Object.assign(new Error("no"), { status: 403 }));
    render(<AlertsPage />);
    expect(await screen.findByText(/only to the portfolio owner/)).toBeTruthy();
    expect(screen.queryByRole("group")).toBeNull();
  });

  it("says so when the list cannot be loaded", async () => {
    fetchPastAlerts.mockRejectedValue(new Error("down"));
    render(<AlertsPage />);
    expect(await screen.findByRole("alert")).toBeTruthy();
    fetchPastAlerts.mockResolvedValue({ alerts: [], server_now: NOW });
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Nothing of this kind in the last 7 days.")).toBeTruthy();
  });
});
