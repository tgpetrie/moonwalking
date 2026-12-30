import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchData } from "../api";
import CoinOutcomeHistory from "./CoinOutcomeHistory.jsx";

vi.mock("../api", () => ({ fetchData: vi.fn() }));

// Local time, as the reader sees it: Wednesday Dec 30, 10:00 PM.
const NOW = new Date(2026, 11, 30, 22, 0);
const at = (day, hour, minute = 0) => new Date(2026, 11, day, hour, minute).getTime() / 1000;

const line = (overrides = {}) => {
  const firstTs = overrides.first_ts ?? at(30, 18);
  return {
    words: "Start of a rise, several signs agree",
    running: false,
    count: 1,
    first_ts: firstTs,
    last_ts: firstTs,
    price: 412.5,
    move_pct: 1.5,
    high_pct: 2.25,
    low_pct: -0.4,
    ...overrides,
  };
};
const runningLine = (overrides = {}) =>
  line({ running: true, first_ts: at(30, 21, 40), move_pct: 0.42, ...overrides });

// What the route sends today: signals are graded, but no control coins are
// collected, so the server withholds every rate.
const answer = (lines, overrides = {}) => ({
  status: "live",
  product_id: "BTC-USD",
  measurement_status: "learning",
  matched_controls_active: false,
  market_period_minutes: 120,
  signal_types: [],
  recent_signals: lines,
  older_signals_left_out: false,
  ...overrides,
});

const list = (props) => (
  <CoinOutcomeHistory symbol="BTC" refreshCount={0} formatPlanPrice={(price) => `$${price}`} {...props} />
);

async function show(lines, overrides) {
  vi.mocked(fetchData).mockResolvedValue(answer(lines, overrides));
  let view;
  await act(async () => { view = render(list()); });
  return view;
}

const rows = () => screen.queryAllByRole("listitem");
// A figure as it is read out, with its own name: "Next hour +1.50%".
const figures = (row) => [...row.querySelectorAll(".coh-fact")].map((fact) => fact.textContent);
const move = (row) => row.querySelector(".coh-fact--move");

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
});

afterEach(() => {
  vi.useRealTimers();
  vi.mocked(fetchData).mockReset();
});

describe("a finished signal", () => {
  it("gives the time, the words, the price then and what the price did next", async () => {
    await show([line({ first_ts: at(30, 21, 10) })]);

    const [row] = rows();
    expect(within(row).getByText("9:10 PM")).toBeInTheDocument();
    expect(within(row).getByText("Start of a rise, several signs agree")).toBeInTheDocument();
    expect(figures(row)).toEqual([
      "Price then $412.5",
      "Next hour +1.50%",
      "Highest +2.25%",
      "Lowest -0.40%",
    ]);
  });

  it.each([
    ["Strong selling, several signs agree", -2, "-2.00%", "down"],
    ["Strong selling, several signs agree", 2, "+2.00%", "up"],
    ["Start of a rise, several signs agree", -2, "-2.00%", "down"],
  ])("%s, then %d%%: shows where the price went, not whether the signal was right", async (words, pct, text, tone) => {
    await show([line({ words, move_pct: pct })]);

    expect(move(rows()[0])).toHaveTextContent(text);
    expect(move(rows()[0])).toHaveAttribute("data-tone", tone);
  });

  it.each([0, -0, 0.004, -0.004])("gives no sign or colour to a move too small to show (%d)", async (pct) => {
    await show([line({ move_pct: pct })]);

    expect(move(rows()[0])).toHaveTextContent(/^Next hour 0\.00%$/);
    expect(move(rows()[0])).toHaveAttribute("data-tone", "flat");
  });

  it("leaves out a highest and lowest point the server can't vouch for", async () => {
    await show([line({ high_pct: null, low_pct: null })]);

    expect(figures(rows()[0])).toEqual(["Price then $412.5", "Next hour +1.50%"]);
  });

  it("says so when the price an hour later wasn't recorded", async () => {
    await show([line({ move_pct: null, high_pct: null, low_pct: null })]);

    expect(figures(rows()[0])).toEqual(["Price then $412.5", "Next hour not recorded"]);
  });
});

describe("repeats", () => {
  it.each([
    ["in the evening", at(30, 21, 10), at(30, 21, 55), "6 times, 9:10 to 9:55 PM"],
    ["across noon", at(30, 11, 50), at(30, 12, 20), "6 times, 11:50 AM to 12:20 PM"],
    ["across midnight", at(29, 23, 50), at(30, 0, 20), "6 times, 11:50 PM to 12:20 AM"],
    ["within a minute", at(30, 21, 10), at(30, 21, 10) + 40, "6 times at 9:10 PM"],
  ])("share one line that says how many there were and when, %s", async (_, first, last, text) => {
    await show([line({ count: 6, first_ts: first, last_ts: last })]);

    expect(rows()).toHaveLength(1);
    expect(within(rows()[0]).getByText(text)).toBeInTheDocument();
  });

  it("aren't mentioned for a signal that came once", async () => {
    await show([line()]);
    expect(rows()[0]).not.toHaveTextContent("times");
  });
});

describe("a signal less than an hour old", () => {
  it("is on top as still running, with the move so far", async () => {
    await show([runningLine(), line()]);

    expect(screen.getAllByRole("heading", { level: 4 }).map((h) => h.textContent)).toEqual([
      "Still runningLess than an hour old",
      "Today",
    ]);
    expect(figures(rows()[0])).toEqual(["Price then $412.5", "So far +0.42%"]);
  });

  it("doesn't call a missing later price a move of zero", async () => {
    await show([runningLine({ move_pct: null })]);
    expect(figures(rows()[0])).toEqual(["Price then $412.5", "So far no later price yet"]);
  });
});

describe("the list", () => {
  it("puts signals under the day they came, newest first", async () => {
    await show([
      line({ first_ts: at(30, 0, 5) }),
      line({ first_ts: at(29, 23, 55) }),
      line({ first_ts: at(29, 8) }),
      line({ first_ts: at(27, 8) }),
      line({ first_ts: new Date(2025, 11, 31, 8).getTime() / 1000 }),
    ]);

    const days = screen.getAllByRole("heading", { level: 4 }).map((heading) => [
      heading.textContent,
      [...heading.parentElement.nextElementSibling.querySelectorAll("time")].map((t) => t.textContent),
    ]);
    expect(days).toEqual([
      ["Today", ["12:05 AM"]],
      ["Yesterday", ["11:55 PM", "8:00 AM"]],
      ["Dec 27", ["8:00 AM"]],
      ["Dec 31, 2025", ["8:00 AM"]],
    ]);
  });

  it("shows 20 lines, then 20 more at a time, and owns up to what it leaves out", async () => {
    const lines = Array.from({ length: 45 }, (_, i) => line({ first_ts: at(30, 18) - i * 7200 }));
    await show(lines, { older_signals_left_out: true });
    const more = () => screen.queryByRole("button", { name: "Show more" });

    expect(rows()).toHaveLength(20);
    fireEvent.click(more());
    expect(rows()).toHaveLength(40);
    expect(screen.queryByText("Older signals are not listed.")).not.toBeInTheDocument();
    fireEvent.click(more());
    expect(rows()).toHaveLength(45);
    expect(more()).not.toBeInTheDocument();
    expect(screen.getByText("Older signals are not listed.")).toBeInTheDocument();
  });

  it("has no 'Show more' and leaves nothing out when it is short", async () => {
    await show([line()]);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByText("Older signals are not listed.")).not.toBeInTheDocument();
  });
});

describe("honesty", () => {
  it("says the moves aren't proof that the signals work", async () => {
    await show([line()]);
    expect(screen.getByText(
      "This is what the price did in the hour after each signal, not proof that the signals work."
    )).toBeInTheDocument();
  });

  it("shows no rate or grade, even one the server sent", async () => {
    const { container } = await show([line({ outcome: "target_first" })], {
      measurement_status: "measured",
      total_outcomes: 150,
      signal_types: [{ state: "Breakout", direction: "up", win_rate: 0.75, peer_status: "measured" }],
    });

    expect(container).not.toHaveTextContent(/75|150|target|win rate|follow-through/i);
  });

  it.each([
    [{}, /There are no success rates\..*none are being collected yet\./],
    [{ matched_controls_active: true }, /There are no success rates\..*those are still being collected\./],
  ])("explains, folded away, why there are no success rates (%o)", async (state, reason) => {
    await show([line()], state);

    const fold = screen.getByText("How this list works").closest("details");
    expect(fold).not.toHaveAttribute("open");
    expect(fold).toHaveTextContent(reason);
  });

  it("stops saying there are none once the server publishes them", async () => {
    await show([line()], { measurement_status: "measured" });
    expect(screen.queryByText(/no success rates/)).not.toBeInTheDocument();
  });
});

describe("with nothing to list", () => {
  it("says it is loading until the first answer", async () => {
    vi.mocked(fetchData).mockReturnValue(new Promise(() => {}));
    await act(async () => { render(list()); });
    expect(screen.getByText("Loading track record…")).toBeInTheDocument();
  });

  it("says when a coin has no signals yet", async () => {
    await show([]);
    expect(screen.getByText("No signals on BTC yet.")).toBeInTheDocument();
    expect(screen.queryByText(/what the price did/)).not.toBeInTheDocument();
  });

  it.each([
    ["the request fails", () => Promise.reject(new Error("HTTP error! status: 502"))],
    ["the server can't read its records", async () => ({ status: "degraded", error: "database is locked" })],
    ["the server is too old to send the list", async () => ({ status: "live", signal_types: [] })],
    ["the answer is empty", async () => null],
  ])("says it is unavailable when %s", async (_, reply) => {
    vi.mocked(fetchData).mockImplementation(reply);
    const { container } = await act(async () => render(list()));

    expect(screen.getByText("Track record temporarily unavailable.")).toBeInTheDocument();
    expect(container).not.toHaveTextContent(/database|502|No signals/);
  });
});

describe("staying current", () => {
  const minute = () => act(async () => { await vi.advanceTimersByTimeAsync(60_000); });

  it("asks again every minute while it is open, and stops when it closes", async () => {
    const { unmount } = await show([runningLine()]);
    expect(fetchData).toHaveBeenCalledTimes(1);
    expect(fetchData).toHaveBeenCalledWith("/api/coin-history/BTC");

    vi.mocked(fetchData).mockResolvedValue(answer([runningLine({ move_pct: -1.1 })]));
    await minute();
    expect(move(rows()[0])).toHaveTextContent("So far -1.10%");

    unmount();
    await minute();
    expect(fetchData).toHaveBeenCalledTimes(2);
  });

  it("asks at once when the window is refreshed", async () => {
    const { rerender } = await show([line()]);
    await act(async () => { rerender(list({ refreshCount: 1 })); });
    expect(fetchData).toHaveBeenCalledTimes(2);
    expect(rows()).toHaveLength(1);
  });

  it("keeps the list when it can't be refreshed, and says how old it is", async () => {
    await show([line()]);

    vi.mocked(fetchData).mockRejectedValue(new Error("offline"));
    await minute();
    expect(rows()).toHaveLength(1);
    expect(screen.getByText("Not updating right now. Last updated 10:00 PM.")).toBeInTheDocument();

    vi.mocked(fetchData).mockResolvedValue(answer([line(), line({ first_ts: at(30, 12) })]));
    await minute();
    expect(rows()).toHaveLength(2);
    expect(screen.queryByText(/Not updating/)).not.toBeInTheDocument();
  });

  it("doesn't let a slow old answer replace a newer one", async () => {
    let slowReply;
    vi.mocked(fetchData).mockReturnValueOnce(new Promise((resolve) => { slowReply = resolve; }));
    const { rerender } = await act(async () => render(list()));

    vi.mocked(fetchData).mockResolvedValue(answer([line({ words: "Newer" })]));
    await act(async () => { rerender(list({ refreshCount: 1 })); });
    await act(async () => { slowReply(answer([line({ words: "Older" })])); });

    expect(rows()).toHaveLength(1);
    expect(rows()[0]).toHaveTextContent("Newer");
  });
});
