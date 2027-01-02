import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AlertsPage, { foldByDay, linesFor } from "./AlertsPage.jsx";
import { fetchAlertLimits, fetchHoldingsBrief, fetchPastAlerts } from "./portfolioApi.js";

vi.mock("./portfolioApi.js", () => ({ fetchPastAlerts: vi.fn(), fetchHoldingsBrief: vi.fn(), fetchAlertLimits: vi.fn(), saveAlertLimits: vi.fn() }));
const openCoin = vi.fn();
vi.mock("./CoinDetail.jsx", () => ({ useOpenCoin: () => openCoin }));

// Made-up coins on a made-up Friday at noon. Each has its stop at 90 and its
// take-profit level at 120, so the price alone decides what its alert is now.
const NOON = new Date(2027, 0, 15, 12).getTime() / 1000;
const HOUR = 3600;
const line = (symbol, kind, extra = {}) => ({
  ts: NOON - 2 * HOUR, symbol, kind, words: "did something", count: 1, small: false,
  price: 100, price_after: 101, move_pct: 1, ...extra,
});
const coin = (symbol, price, extra = {}) => ({
  symbol, price, quantity: 20, value_usd: 2000, tier: "medium", available: true,
  stop_trigger: 90, active_stop: 90, first_trim: 120, support_low: 85, support_high: 88,
  near_stop: false, near_trim: false, feed_state: "LIVE", product_status: "online", proximity_state: "ABOVE_SUPPORT",
  orders_known: true, stop_orders: [], ...extra,
});

const ALERTS = [
  line("MID", "stop_hit", { ts: NOON - 600, words: "at or below its suggested stop", price: 89, price_after: null, move_pct: null }),
  line("LAST", "stop_hit", { ts: NOON - 1200, words: "at or below its suggested stop", move_pct: -6, price_after: 94 }),
  line("BIG", "stop_hit", { ts: NOON - HOUR * 1.5, words: "at or below its suggested stop", price: 88, price_after: 86, move_pct: -2.27, count: 2 }),
  line("BACK", "near_stop", { words: "0.8% above its suggested stop" }),
  line("FAST", "sharp_rise", { ts: NOON - 3 * HOUR, words: "rose 1.6% fast", price: 200, price_after: 196, move_pct: -2, count: 3 }),
  line("LOUD", "volume_spike", { ts: NOON - 3 * HOUR }),
  line("TINY", "stop_hit", { ts: NOON - 3 * HOUR, small: true }),
  line("TRIM", "trim_hit", { ts: NOON - 30 * HOUR, move_pct: 4, price_after: 104 }),
  line("SOLD", "near_stop", { ts: NOON - 50 * HOUR }),
];
const COINS = [
  coin("MID", 85), coin("LAST", 84), coin("BIG", 80, { tier: "large", value_usd: 9000 }), coin("BACK", 110), coin("FAST", 110),
  coin("LOUD", 110), coin("TINY", 80, { tier: "small", value_usd: 40 }), coin("TRIM", 121),
];
const serve = (alerts, coins) => {
  fetchPastAlerts.mockResolvedValue({ alerts, server_now: NOON });
  fetchHoldingsBrief.mockResolvedValue({ status: "ok", snapshot: { entries: coins } });
};
const ready = () => screen.findByRole("group", { name: "Show alerts" });
const show = async (alerts = ALERTS, coins = COINS) => {
  serve(alerts, coins);
  const page = render(<AlertsPage />);
  await ready();
  return page;
};
const phoneLimits = (sharp_rise, sharp_drop) => ({
  limits: {
    sharp_rise: { per_day: sharp_rise, saved: true, sent_24h: 0 },
    sharp_drop: { per_day: sharp_drop, saved: true, sent_24h: 0 },
  },
  most: 200,
  unreadable: false,
});
const nameOf = (button) => button.querySelector("strong").textContent;
const rows = () => screen.queryAllByRole("listitem").map((item) => nameOf(within(item).getByRole("button")));
const row = (name) => screen.getAllByRole("listitem").map((item) => within(item).getByRole("button")).find((button) => nameOf(button) === name);
const filter = (name) => screen.getByRole("button", { name: new RegExp(`^${name} \\d+$`) });
const sortBy = (label) => fireEvent.change(screen.getByLabelText("Sort"), { target: { value: screen.getByRole("option", { name: label }).value } });
const top = () => document.querySelector(".mw-alerts__top");

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"], now: NOON * 1000 });
  window.sessionStorage.clear();
  openCoin.mockClear();
  fetchPastAlerts.mockReset();
  fetchHoldingsBrief.mockReset();
  fetchAlertLimits.mockReset().mockResolvedValue(phoneLimits(3, 8));
});
afterEach(() => { vi.useRealTimers(); });

describe("linesFor", () => {
  const names = (options) => linesFor(ALERTS, options).map((item) => item.symbol);

  it("leaves heavy volume and small positions out until asked", () => {
    expect(names()).not.toContain("LOUD");
    expect(names()).not.toContain("TINY");
    expect(names({ view: "volume" })).toEqual(["LOUD"]);
    expect(names({ small: true })).toContain("TINY");
  });

  it("sorts by the size of the move after, either way, with unknown last", () => {
    expect(names({ sort: "biggest" })).toEqual(["LAST", "TRIM", "BIG", "FAST", "BACK", "SOLD", "MID"]);
  });

  it("gives equal alerts one fixed order, whatever order they arrive in", () => {
    const same = [line("B", "trim_hit"), line("A", "trim_hit"), line("A", "near_stop")];
    for (const sort of ["urgent", "newest", "biggest", "coin"]) {
      const order = (lines) => linesFor(lines, { sort }).map((item) => `${item.symbol} ${item.kind}`);
      expect(order(same)).toEqual(["A near_stop", "A trim_hit", "B trim_hit"]);
      expect(order([...same].reverse())).toEqual(order(same));
    }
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

  it("keeps the latest time beside the first, also when the server counted some already", () => {
    const [folded] = foldByDay([
      line("AMP", "stop_hit", { ts: at(15, 14), last_ts: at(15, 14.5), count: 2 }),
      line("AMP", "stop_hit", { ts: at(15, 9), last_ts: at(15, 9.5), count: 2 }),
    ]);
    expect(folded).toMatchObject({ ts: at(15, 9), last_ts: at(15, 14.5), count: 4 });
    expect(foldByDay([line("AMP", "stop_hit", { ts: at(15, 14) }), line("AMP", "stop_hit", { ts: at(15, 9) })])[0].last_ts).toBe(at(15, 14));
  });

  it("keeps every separate jump and drop", () => {
    const jumps = [line("ZEC", "sharp_rise", { ts: at(15, 14) }), line("ZEC", "sharp_rise", { ts: at(15, 9) })];
    expect(foldByDay(jumps)).toHaveLength(2);
  });
});

describe("the top of the page", () => {
  it("is the most urgent alert, the large holding before a newer one", async () => {
    await show();
    expect(top().textContent).toContain("Act now");
    expect(top().textContent).toContain("BIG At or below its suggested stop");
    expect(top().textContent).toContain("Then $88.00");
    expect(top().textContent).toContain("Now $80.00");
    expect(top().textContent).toContain("-9.09%");
    expect(within(top()).getByText("Today, 10:30 AM").getAttribute("datetime")).toBe(new Date((NOON - HOUR * 1.5) * 1000).toISOString());
    fireEvent.click(top());
    expect(openCoin).toHaveBeenCalledWith("BIG", { source: "alerts", symbol: "BIG" });
    // Counted in the filter, shown once.
    expect(filter("Needs attention").textContent).toContain("3");
    expect(rows()).not.toContain("BIG");
  });

  it("is an alert that came back, over one that fired in between", async () => {
    await show([
      line("MID", "stop_hit", { ts: NOON - HOUR, price: 86 }),
      line("MID", "near_stop", { ts: NOON - 2 * HOUR, price: 91 }),
      line("MID", "stop_hit", { ts: NOON - 4 * HOUR, price: 88 }),
    ], [coin("MID", 85)]);
    // It counts from the first time, and shows the price it had then.
    expect(top().textContent).toContain("$88.00");
    expect(row("MID").textContent).toContain("Earlier alert");
    expect(row("MID").textContent).toContain("$91.00");
  });

  it("says nothing needs you on a quiet day, and promotes nothing in its place", async () => {
    await show(ALERTS, COINS.map((held) => (["MID", "LAST", "BIG", "TINY"].includes(held.symbol) ? { ...held, price: 110 } : held)));
    expect(top().textContent).toBe("Nothing needs you right now");
    expect(screen.getAllByRole("heading", { level: 2 })[0].textContent).toBe("Active now");
    expect(rows()[0]).toBe("TRIM");
  });

  it("can't tell while a stop cannot be checked, and names the coin", async () => {
    await show([ALERTS[0]], [coin("MID", null)]);
    expect(top().textContent).toContain("Can't tell right now");
    expect(top().textContent).toContain("The stop on MID can't be checked right now.");
    expect(row("MID").textContent).toContain("Can't tell right now");
    expect(row("MID").textContent).toContain("No fresh price");
  });

  it("can't tell without any prices", async () => {
    fetchPastAlerts.mockResolvedValue({ alerts: ALERTS, server_now: NOON });
    fetchHoldingsBrief.mockRejectedValue(new Error("down"));
    render(<AlertsPage />);
    await ready();
    expect(top().textContent).toContain("Can't tell right now");
    expect(filter("Needs attention").textContent).toContain("0");
    expect(rows()).toContain("BIG");
  });

  it("names a coin still at its stop after its alert has left the page", async () => {
    await show([], [coin("QUIET", 80), coin("TINY", 80, { tier: "small", value_usd: 40 })]);
    expect(top().textContent).toBe("No new alert needs you");
    expect(screen.queryByRole("button", { name: "TINY" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "QUIET" }));
    expect(openCoin).toHaveBeenCalledWith("QUIET", { source: "alerts", symbol: "QUIET" });
  });

  it("counts a small position at its stop after its alert has left the page too", async () => {
    await show(ALERTS, [...COINS, coin("SLOW", 70, { tier: "small", value_usd: 30 })]);
    expect(screen.getByText(/2 small positions are at a suggested stop too/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show small positions" }));
    expect(screen.queryByText(/small positions are at/)).toBeNull();
    expect(screen.getByRole("button", { name: "SLOW" })).toBeTruthy();
  });

  it("counts small positions at their stop, and can show them", async () => {
    await show();
    expect(screen.getByText(/1 small position is at a suggested stop too/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show small positions" }));
    expect(rows()).toContain("TINY");
  });
});

describe("the list", () => {
  it("has what is active first, then each day", async () => {
    await show();
    expect(rows()).toEqual(["MID", "LAST", "TRIM", "BACK", "FAST", "SOLD"]);
    expect(screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent)).toEqual(["Also active", "Today", "Jan 13"]);
    expect(row("MID").textContent).toContain("Act now");
    expect(row("TRIM").textContent).toContain("WatchTRIMAt its take-profit level");
    expect(row("BACK").textContent).toContain("Resolved");
    expect(row("SOLD").textContent).toContain("Not held now");
    expect(row("FAST").textContent).toContain("No action");
  });

  it("shows the price now on active rows and an hour later on the others", async () => {
    await show();
    expect(row("TRIM").textContent).toContain("Then $100.00→Now $121.00+21.00%");
    expect(row("FAST").textContent).toContain("Rose 1.6% fast3 times");
    expect(row("FAST").textContent).toContain("Then $200.00→1h later $196.00-2.00%");
    fireEvent.click(row("FAST"));
    expect(openCoin).toHaveBeenCalledWith("FAST", { source: "alerts", symbol: "FAST" });
  });

  it("waits a moment past the hour before calling a later price missing", async () => {
    const waiting = { price_after: null, move_pct: null };
    await show([
      line("SOON", "near_stop", { ...waiting, ts: NOON - 600 }),
      line("DUE", "near_stop", { ...waiting, ts: NOON - 3630 }),
      line("GONE", "near_stop", { ...waiting, ts: NOON - 4000 }),
    ], []);
    expect(row("SOON").textContent).toContain("in 50 min");
    expect(row("DUE").textContent).toContain("in 1 min");
    expect(row("GONE").textContent).toContain("not recorded");
  });

  it("puts a readable time on every row, quieter for earlier days", async () => {
    await show();
    fireEvent.click(screen.getByRole("button", { name: "Show small positions" }));
    for (const item of screen.getAllByRole("listitem")) {
      const time = item.querySelector("time");
      expect(Number.isNaN(Date.parse(time.getAttribute("datetime")))).toBe(false);
      expect(time.textContent).toMatch(/\d{1,2}:\d{2} [AP]M$/);
    }
    expect(row("SOLD").dataset.old).toBe("true");
    expect(row("BACK").dataset.old).toBeUndefined();
    // Still true is never old news.
    expect(row("TRIM").dataset.old).toBeUndefined();
  });
});

describe("filters and sort", () => {
  it("filters by status, with a count on each", async () => {
    await show();
    expect(["All", "Needs attention", "Watch", "Resolved"].map((name) => filter(name).textContent))
      .toEqual(["All 7", "Needs attention 3", "Watch 1", "Resolved 2"]);
    fireEvent.click(filter("Needs attention"));
    expect(filter("Needs attention").getAttribute("aria-pressed")).toBe("true");
    expect(rows()).toEqual(["MID", "LAST"]);
    fireEvent.click(filter("Watch"));
    expect(rows()).toEqual(["TRIM"]);
    fireEvent.click(filter("Resolved"));
    expect(rows()).toEqual(["BACK", "SOLD"]);
  });

  it("keeps the kind of alert and small positions under More filters", async () => {
    await show();
    expect(screen.getByText("Hidden: heavy volume, small positions")).toBeTruthy();
    const kind = screen.getByLabelText("Kind of alert");
    expect(kind.closest("details").open).toBe(false);
    fireEvent.change(kind, { target: { value: "volume" } });
    expect(rows()).toEqual(["LOUD"]);
    expect(screen.getByText("Only heavy volume. Hidden: small positions")).toBeTruthy();
    fireEvent.change(kind, { target: { value: "stops" } });
    fireEvent.click(screen.getByLabelText("Small positions (1)"));
    expect(rows()).toEqual(["MID", "LAST", "TINY", "BACK", "SOLD"]);
  });

  it("sorts by time, by the move in the hour after, and by coin", async () => {
    await show();
    sortBy("Newest");
    expect(rows()).toEqual(["MID", "LAST", "BIG", "BACK", "FAST", "TRIM", "SOLD"]);
    sortBy("Biggest move in the hour after");
    expect(rows()).toEqual(["LAST", "TRIM", "BIG", "FAST", "BACK", "SOLD", "MID"]);
    sortBy("Coin");
    expect(rows()).toEqual(["BACK", "BIG", "FAST", "LAST", "MID", "SOLD", "TRIM"]);
  });

  it("says why a list is empty and how to get back", async () => {
    await show([ALERTS[4], ALERTS[5], ALERTS[6]]);
    fireEvent.click(filter("Watch"));
    expect(screen.getByText("Nothing to watch right now.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show all alerts" }));
    expect(rows()).toEqual(["FAST"]);
    fireEvent.change(screen.getByLabelText("Kind of alert"), { target: { value: "halted" } });
    expect(screen.getByText("No alerts in the last 7 days. Only coins that can't be sold.")).toBeTruthy();
  });

  it("does not call the week empty while something is hidden", async () => {
    await show([ALERTS[5], ALERTS[6]]);
    expect(screen.getByText("No alerts in the last 7 days.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Show 1 on small positions" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show 1 for heavy volume" }));
    expect(rows()).toEqual(["LOUD"]);
  });

  it("opens on the same filter and sort after a reload, and ignores a bad saved one", async () => {
    const page = await show();
    fireEvent.click(filter("Resolved"));
    sortBy("Coin");
    page.unmount();
    const again = await show();
    expect(filter("Resolved").getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByLabelText("Sort").value).toBe("coin");
    again.unmount();
    for (const saved of ["{", "null", '{"status":"toString","sort":"toString","view":7,"small":"yes"}']) {
      window.sessionStorage.setItem("mw_alerts_choice", saved);
      const fresh = await show();
      expect(filter("All").getAttribute("aria-pressed")).toBe("true");
      expect(screen.getByLabelText("Sort").value).toBe("urgent");
      expect(rows()).toEqual(["MID", "LAST", "TRIM", "BACK", "FAST", "SOLD"]);
      fresh.unmount();
    }
  });
});

describe("refreshing", () => {
  beforeEach(() => { vi.useFakeTimers({ now: NOON * 1000 }); });
  const pass = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

  it("keeps the filter, the sort and the order of the rows while prices move", async () => {
    serve(ALERTS, COINS);
    render(<AlertsPage />);
    await pass(0);
    const before = rows();
    // Closer, further, and the other way around: still at the same levels.
    serve([...ALERTS].reverse().reverse(), COINS.map((held) => ({ ...held, price: { MID: 60, LAST: 89.9, TRIM: 150 }[held.symbol] ?? held.price })));
    await pass(30_000);
    expect(row("MID").textContent).toContain("Now $60.00");
    expect(rows()).toEqual(before);

    fireEvent.click(filter("Needs attention"));
    sortBy("Coin");
    await pass(30_000);
    expect(fetchPastAlerts).toHaveBeenCalledTimes(3);
    expect(filter("Needs attention").getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByLabelText("Sort").value).toBe("coin");
    expect(rows()).toEqual(["BIG", "LAST", "MID"]);
  });

  it("keeps the lines when a refresh fails, and stops trusting prices over a minute old", async () => {
    serve(ALERTS, COINS);
    render(<AlertsPage />);
    await pass(0);
    fetchPastAlerts.mockRejectedValue(new Error("down"));
    fetchHoldingsBrief.mockRejectedValue(new Error("down"));
    await pass(30_000);
    expect(top().textContent).toContain("BIG");
    await pass(60_000);
    expect(top().textContent).toContain("Can't tell right now");
    expect(rows()).toContain("BIG");
    expect(screen.queryByText(/Now \$/)).toBeNull();
  });

  it("shows the alerts without prices that do not come, and adds them when they do", async () => {
    serve(ALERTS, COINS);
    let answer;
    fetchHoldingsBrief.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
    render(<AlertsPage />);
    // Prices are seldom far behind, so the page does not say it can't tell at once.
    await pass(2_900);
    expect(screen.getByRole("status").textContent).toBe("Loading alerts…");
    await pass(200);
    expect(top().textContent).toContain("Can't tell right now");
    expect(rows()).toEqual(expect.arrayContaining(["BIG", "MID", "FAST"]));
    expect(screen.queryByText(/Now \$/)).toBeNull();

    await act(async () => { answer({ status: "ok", snapshot: { entries: COINS } }); });
    expect(top().textContent).toContain("BIG");
    expect(row("MID").textContent).toContain("Now $85.00");
  });

  it("goes on showing new alerts while the prices hang", async () => {
    serve(ALERTS, COINS);
    render(<AlertsPage />);
    await pass(0);
    serve([line("NEW", "near_stop", { ts: NOON + 20 }), ...ALERTS], COINS);
    fetchHoldingsBrief.mockReturnValue(new Promise(() => {}));
    await pass(33_000);
    expect(rows()).toContain("NEW");
    expect(row("MID").textContent).toContain("Now $85.00"); // Half a minute old is still fine.
  });

  it("goes on showing new prices while the alerts can't be loaded", async () => {
    serve(ALERTS, COINS);
    render(<AlertsPage />);
    await pass(0);
    serve(ALERTS, COINS.map((held) => (held.symbol === "MID" ? { ...held, price: 60 } : held)));
    fetchPastAlerts.mockRejectedValue(new Error("down"));
    await pass(90_000);
    expect(row("MID").textContent).toContain("Now $60.00");
  });

  it("does not go back to older prices or alerts that arrive late", async () => {
    serve(ALERTS, COINS);
    render(<AlertsPage />);
    await pass(0);
    const late = {};
    fetchPastAlerts.mockReturnValueOnce(new Promise((resolve) => { late.alerts = resolve; }));
    fetchHoldingsBrief.mockReturnValueOnce(new Promise((resolve) => { late.prices = resolve; }));
    await pass(30_000);
    serve([line("NEW", "near_stop", { ts: NOON + 40 }), ...ALERTS], COINS.map((held) => (held.symbol === "MID" ? { ...held, price: 60 } : held)));
    await pass(30_000);
    await act(async () => {
      late.prices({ status: "ok", snapshot: { entries: COINS } });
      late.alerts({ alerts: ALERTS, server_now: NOON });
    });
    expect(row("MID").textContent).toContain("Now $60.00");
    expect(rows()).toContain("NEW");
  });

  it.each([
    ["the prices hang", [fetchHoldingsBrief]],
    ["both requests hang", [fetchHoldingsBrief, fetchPastAlerts]],
  ])("lets prices grow old while %s", async (_, hanging) => {
    serve(ALERTS, COINS);
    render(<AlertsPage />);
    await pass(0);
    hanging.forEach((request) => request.mockReturnValue(new Promise(() => {})));
    await pass(90_000);
    expect(top().textContent).toContain("Can't tell right now");
  });
});

describe("my limits", () => {
  it("are about the phone: 0 hides no alert and changes no count", async () => {
    const moves = [...ALERTS, line("FALL", "sharp_drop", { ts: NOON - 4 * HOUR })];
    const seen = [];
    for (const [rise, drop, words] of [[3, 8, "3 sharp rises"], [0, 0, "no sharp rises"]]) {
      fetchAlertLimits.mockResolvedValue(phoneLimits(rise, drop));
      const page = await show(moves);
      expect(await screen.findByText(new RegExp(`^${words}, `))).toBeTruthy();
      seen.push([rows(), ...["All", "Needs attention", "Watch", "Resolved"].map((name) => filter(name).textContent)]);
      page.unmount();
    }
    expect(seen[0][0]).toEqual(expect.arrayContaining(["FAST", "FALL"]));
    expect(seen[1]).toEqual(seen[0]);
  });

  it("stay out of the way: folded, and no trouble for the page when they can't be loaded", async () => {
    fetchAlertLimits.mockRejectedValue(new Error("down"));
    await show();
    expect(await screen.findByText("can't be loaded right now")).toBeTruthy();
    expect(screen.getByText("My limits").closest("details").open).toBe(false);
    expect(rows().length).toBeGreaterThan(0);
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("when there is no list", () => {
  it("says it is loading", () => {
    fetchPastAlerts.mockReturnValue(new Promise(() => {}));
    fetchHoldingsBrief.mockReturnValue(new Promise(() => {}));
    render(<AlertsPage />);
    expect(screen.getByRole("status").textContent).toBe("Loading alerts…");
  });

  it("tells anyone but the owner that these are private", async () => {
    const no = Object.assign(new Error("no"), { status: 403 });
    fetchPastAlerts.mockRejectedValue(no);
    fetchHoldingsBrief.mockRejectedValue(no);
    render(<AlertsPage />);
    expect(await screen.findByText(/only to the portfolio owner/)).toBeTruthy();
    expect(screen.queryByRole("group")).toBeNull();
    expect(top()).toBeNull();
  });

  it("says so when the list cannot be loaded", async () => {
    fetchPastAlerts.mockRejectedValue(new Error("down"));
    fetchHoldingsBrief.mockRejectedValue(new Error("down"));
    render(<AlertsPage />);
    expect(await screen.findByRole("alert")).toBeTruthy();
    serve([], []);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(top().textContent).toBe("Nothing needs you right now"));
    expect(screen.getByText("No alerts in the last 7 days.")).toBeTruthy();
  });
});
