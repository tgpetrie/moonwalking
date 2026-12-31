import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import CoinHeaderStrip, { buildCoinStrip } from "./CoinHeaderStrip.jsx";
import { RiskLevelsPanel } from "./SentimentPopupAdvanced";

vi.mock("../context/DataContext", () => ({ useData: vi.fn(() => ({})) }));
vi.mock("../hooks/useMarketHeat", () => ({ useMarketHeat: () => ({}) }));
vi.mock("../api", () => ({ API_ENDPOINTS: {}, fetchData: vi.fn() }));
vi.mock("./CoinPositioning.jsx", () => ({ default: () => null }));
vi.mock("./AlertsTab", () => ({ default: () => null }));
vi.mock("../config/api.js", () => ({ getBackendBase: () => "" }));

const plan = {
  available: true,
  stop: { trigger_price: 0.120903, limit_price: 0.120661, invalidation_price: 0.1228 },
  profit: { first_trim_price: 0.14643 },
  top_signal: { label: "No top signal", tone: "neutral", action: "No candle-and-signal combination currently meets the top-risk watch threshold." },
};

const stayClear = {
  label: "STAY CLEAR", tone: "negative",
  headline: "The price is falling on every live timeframe.",
  nextLabel: "What would change it",
  upgrade: "The price has to stop falling.",
};
const ranking = { live_rank: 62, universe_size: 107, live_score: 41 };
const changes = { change1m: -0.4, change3m: -1.2, change1h: null };

describe("coin verdict block", () => {
  it("leads with one verdict, its reason and what would change it", () => {
    render(<CoinHeaderStrip posture={stayClear} plan={plan} liveRanking={ranking} changes={changes} />);

    const block = screen.getByTestId("coin-strip");
    expect(block.className).toContain("cp-strip--negative");
    expect(screen.getByTestId("coin-verdict").textContent).toBe("Stay clear");
    expect(screen.getByTestId("coin-strip-headline").textContent).toBe("The price is falling on every live timeframe.");
    expect(screen.getByTestId("coin-strip-next").textContent).toBe("What would change it The price has to stop falling.");
    // The moves the read rests on; a move that is not known is left out.
    expect(screen.getByTestId("coin-strip-facts").textContent).toBe("1m -0.40% · 3m -1.20%");
    expect(screen.queryByTestId("coin-strip-held")).toBeNull();
    // Nothing here competes with the coin's name for the heading.
    expect(screen.queryByRole("heading")).toBeNull();
  });

  it("shows a score only when it backs the verdict", () => {
    const top = { live_rank: 1, universe_size: 219, live_score: 89 };
    const facts = (tone) => buildCoinStrip({ posture: { label: "WAIT", tone }, liveRanking: top, changes }).facts;
    // "Stay clear" or "Wait" with "89/100, rank 1" under it would read as two answers.
    expect(facts("negative")).toBe("1m -0.40% · 3m -1.20%");
    expect(facts("neutral")).toBe("1m -0.40% · 3m -1.20%");
    expect(facts("positive")).toBe("1m -0.40% · 3m -1.20% · strength 89/100, rank 1 of 219");
  });

  it("puts the risk plan's own levels under it", () => {
    render(<CoinHeaderStrip posture={stayClear} plan={plan} />);

    const row = within(screen.getByTestId("coin-strip-levels"));
    expect(row.getAllByRole("term").map((dt) => dt.textContent)).toEqual(["Support fails", "Stop / limit (uncal.)", "First trim"]);
    expect(row.getAllByRole("definition").map((dd) => dd.textContent)).toEqual(["$0.1228", "$0.120903 / $0.120661", "$0.14643"]);
  });

  it("says what the Portfolio page says about a coin that is held", () => {
    render(<CoinHeaderStrip posture={stayClear} held="Your Portfolio says Set stop: Price is pressing the stop level." />);
    expect(screen.getByTestId("coin-strip-held").textContent)
      .toBe("You hold it Your Portfolio says Set stop: Price is pressing the stop level.");
  });

  it("waits, and shows dashes, when there is nothing to read yet", () => {
    const nothing = buildCoinStrip({});
    expect([nothing.verdict, nothing.tone]).toEqual(["Wait", "neutral"]);
    expect(nothing.reason).toBe("Not enough live price history yet.");
    expect(nothing.facts).toBe("");
    expect(nothing.levels.map((l) => l.value)).toEqual(["—", "— / —", "—"]);
    expect(buildCoinStrip({ posture: { label: "CHECKING", tone: "neutral" } }).verdict).toBe("Checking…");
  });
});

describe("compact sell-side row", () => {
  const data = { plan, history: {} };

  it("shows the four prices and the way into the full plan in one row", () => {
    const onOpen = vi.fn();
    render(<RiskLevelsPanel data={data} compact onOpen={onOpen} />);
    const row = screen.getByTestId("risk-levels-compact");
    expect(within(row).getByText("Stop trigger").nextSibling.textContent).toBe("$0.120903");
    expect(within(row).getByText("Sell limit (uncalibrated)").nextSibling.textContent).toBe("$0.120661");
    expect(within(row).getByText("Support fails").nextSibling.textContent).toBe("$0.1228");
    expect(within(row).getByText("First trim").nextSibling.textContent).toBe("$0.14643");
    fireEvent.click(within(row).getByRole("button", { name: "Open risk levels" }));
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it("gives 'no top signal' no space but keeps a real warning", () => {
    const { unmount } = render(<RiskLevelsPanel data={data} compact />);
    expect(screen.queryByText(/No top signal/)).toBeNull();
    expect(screen.queryByText(/top-risk watch threshold/)).toBeNull();
    unmount();
    const warned = { plan: { ...plan, top_signal: { label: "Top watch", tone: "caution", action: "Watch for rejection before adding risk." } } };
    render(<RiskLevelsPanel data={warned} compact />);
    expect(screen.getByText("Top watch.")).toBeTruthy();
    expect(screen.getByText(/Watch for rejection before adding risk\./)).toBeTruthy();
  });
});
