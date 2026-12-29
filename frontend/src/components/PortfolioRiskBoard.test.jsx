import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import PortfolioRiskBoard, { cardVerdict } from "./PortfolioRiskBoard.jsx";
import { CoinDetailProvider } from "../mvp/CoinDetail.jsx";

vi.mock("../config/api.js", () => ({ getBackendBase: () => "" }));
vi.mock("../context/WatchlistContext.jsx", () => ({ readGuestItems: () => [{ symbol: "BTC" }, { symbol: "ETH" }] }));

const row = {
  product_id: "BTC-USD", symbol: "BTC", quantity: 2, price_usd: 100,
  market_value_usd: 200, status: "high", distance_to_stop_pct: 5.4,
  distance_to_resistance_pct: 12, capital_to_stop_usd: 10.8,
  plan: {
    available: true, product_id: "BTC-USD", current_price: 100,
    price_as_of: Math.floor(Date.now() / 1000),
    top_signal: { status: "high", label: "Protect now", reasons: ["Hourly momentum is fading."] },
    market_structure: { range_position_pct: 60, support: 95, resistance: 112 },
    stop: { trigger_price: 94.6, limit_price: 94.3, invalidation_price: 95, trigger_source: "volatility_reference", structural_actionable: false, why: ["A buffer below support."] },
    profit: { first_trim_price: 112 },
    chart: { candles: [[1000, 95, 105, 99, 100, 10], [4600, 94, 106, 100, 102, 11], [8200, 96, 108, 102, 103, 12]], granularity_seconds: 3600, last_close_at: 11800 },
  },
};
const unavailable = { product_id: "ETH-USD", symbol: "ETH", quantity: 1, price_usd: null, status: "unavailable", plan: { available: false, reason: "Not enough completed candle history yet, or history is still loading." } };
function payload(overrides = {}) {
  return { source: "portfolio", updated_at: 1800000000, rows: [row, unavailable], summary: { counts: { high: 1, unavailable: 1 }, capital_to_stop_usd: 10.8, sized_plan_count: 1, excluded_symbols: ["ETH"], breached_symbols: [] }, ...overrides };
}
function respond(body) { return Promise.resolve({ ok: true, json: async () => body }); }
afterEach(() => { vi.unstubAllGlobals(); sessionStorage.clear(); });
const openDetails = (card) => fireEvent.click(within(card).getByRole("button", { name: "Details" }));

describe("Portfolio Risk Board", () => {
  it("shows real sizes and separately names positions excluded from the dollar total", async () => {
    const fetcher = vi.fn(() => respond(payload()));
    vi.stubGlobal("fetch", fetcher);
    render(<PortfolioRiskBoard />);
    const btc = await screen.findByRole("article", { name: "BTC risk levels" });
    const summary = screen.getByRole("region", { name: "Risk summary" });
    expect(within(summary).getByText("$10.80")).toBeInTheDocument();
    // Collapsed by default: one verdict line, the stop distance and the value.
    expect(within(btc).getByLabelText("Verdict: Check now, Warning signs")).toBeInTheDocument();
    expect(within(btc).getByText("Stop 5.4% down")).toBeInTheDocument();
    expect(within(btc).getByText("$200.00 held")).toBeInTheDocument();
    expect(within(btc).queryByRole("region", { name: "BTC protection read" })).not.toBeInTheDocument();
    openDetails(btc);
    expect(within(btc).getByRole("button", { name: "Less" })).toHaveAttribute("aria-expanded", "true");
    expect(within(summary).getByText(/Excluded from the dollar total: ETH/)).toBeInTheDocument();
    expect(screen.getByText("2 held · $200.00")).toBeInTheDocument();
    expect(screen.getByText("5.4% lower · $94.6")).toBeInTheDocument();
    expect(screen.getByText("Drop to the stop line (set from volatility)")).toBeInTheDocument();
    expect(screen.getByText("High risk")).toHaveAttribute("title", "Protect now");
    expect(screen.getByText("60% of the way from floor to ceiling")).toBeInTheDocument();
    expect(screen.getByText("12.0% higher")).toBeInTheDocument();
    expect(within(summary).getByText("If every coin fell to its stop line, you'd lose")).toBeInTheDocument();
    expect(within(summary).getByText("high risk")).toBeInTheDocument();
    expect(screen.getByText(/The stop line is far away: more than 6% below the price/)).toBeInTheDocument();
    const thin = screen.getByRole("article", { name: "ETH risk levels" });
    expect(within(thin).getByLabelText("Verdict: No read, No price")).toBeInTheDocument();
    expect(thin).toHaveTextContent(/Not enough completed candle history/);
    openDetails(thin);
    expect(within(thin).getByText("Price unavailable")).toBeInTheDocument();
    expect(within(thin).queryByRole("button", { name: "Explore levels" })).not.toBeInTheDocument();
    expect(fetcher.mock.calls[0][0]).toContain("symbols=BTC%2CETH");
    expect(fetcher.mock.calls[0][1].credentials).toBe("include");
  });

  it("expands the existing interactive chart in place and collapses it", async () => {
    vi.stubGlobal("fetch", vi.fn(() => respond(payload())));
    render(<PortfolioRiskBoard />);
    openDetails(await screen.findByRole("article", { name: "BTC risk levels" }));
    fireEvent.click(screen.getByRole("button", { name: "Explore levels" }));
    expect(screen.getByRole("button", { name: "Hide chart" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("button", { name: /^Suggested stop trigger/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^Suggested sell limit/ }));
    expect(screen.getByRole("heading", { name: /Suggested sell limit \(uncalibrated\)/ })).toBeInTheDocument();
    expect(screen.getByText(/uncalibrated legacy placeholder/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Hide chart" }));
    expect(screen.queryByRole("button", { name: /^Suggested sell limit/ })).not.toBeInTheDocument();
  });

  it("labels watchlist fallback and never implies an unknown position has zero risk", async () => {
    vi.stubGlobal("fetch", vi.fn(() => respond(payload({ source: "watchlist", fallback_reason: "Showing your saved watchlist without position sizes.", rows: [{ ...row, quantity: null, market_value_usd: null, capital_to_stop_usd: null }], summary: { counts: { high: 1 }, capital_to_stop_usd: null, sized_plan_count: 0, excluded_symbols: [] } }))));
    render(<PortfolioRiskBoard />);
    expect(await screen.findByText("Position sizes needed")).toBeInTheDocument();
    openDetails(screen.getByRole("article", { name: "BTC risk levels" }));
    expect(screen.getByText("Watchlist coin · position size unknown")).toBeInTheDocument();
    expect(screen.queryByText("$0.00")).not.toBeInTheDocument();
  });

  it("preserves the last snapshot with a stale label after refresh fails", async () => {
    const board = vi.fn().mockImplementationOnce(() => respond(payload())).mockResolvedValueOnce({ ok: false, status: 503 });
    const fetcher = vi.fn((url) => String(url).includes("/api/coin-icons") ? respond({ icons: {}, pending: [] }) : board(url));
    vi.stubGlobal("fetch", fetcher);
    render(<PortfolioRiskBoard />);
    await screen.findByRole("article", { name: "BTC risk levels" });
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent(/levels from .*may be stale/));
    // A failing refresh with older levels on screen is degraded, never live.
    expect(screen.getByRole("status")).toHaveTextContent("DEGRADED");
    expect(screen.getByRole("status")).not.toHaveTextContent("LIVE");
    expect(screen.getByRole("article", { name: "BTC risk levels" })).toBeInTheDocument();
    expect(board.mock.calls[1][0]).toContain("refresh=1");
  });

  it("shows the last snapshot from this tab at once while the new read loads", async () => {
    sessionStorage.setItem("mw_risk_board_snapshot:guest", JSON.stringify(payload({ updated_at: Date.now() / 1000 - 120 })));
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    render(<PortfolioRiskBoard />);
    expect(screen.getByRole("article", { name: "BTC risk levels" })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(/Showing levels from .*Updating/);
    expect(screen.getByRole("status")).toHaveTextContent("CACHED 2m");
  });

  it("calls a saved snapshot past fifteen minutes stale", () => {
    sessionStorage.setItem("mw_risk_board_snapshot:guest", JSON.stringify(payload({ updated_at: Date.now() / 1000 - 3600 })));
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    render(<PortfolioRiskBoard />);
    expect(screen.getByRole("status")).toHaveTextContent("STALE 1h");
  });

  it("never shows another account's snapshot", () => {
    sessionStorage.setItem("mw_risk_board_snapshot:a@example.test", JSON.stringify(payload()));
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    render(<PortfolioRiskBoard owner="b@example.test" />);
    expect(screen.queryByRole("article", { name: "BTC risk levels" })).not.toBeInTheDocument();
  });

  it("shows placeholders and a running timer instead of a blank page on the first load", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    const { container } = render(<PortfolioRiskBoard />);
    expect(screen.getByRole("status")).toHaveTextContent(/Reading your positions and price history/);
    expect(container.querySelectorAll(".prb-card--skeleton")).toHaveLength(6);
  });

  it("shows an actionable empty guest watchlist without creating sample holdings", async () => {
    vi.stubGlobal("fetch", vi.fn(() => respond(payload({ source: "watchlist", rows: [], summary: { counts: {}, capital_to_stop_usd: null } }))));
    render(<PortfolioRiskBoard />);
    expect(await screen.findByRole("heading", { name: "No watchlist coins yet" })).toBeInTheDocument();
    expect(screen.queryByRole("article")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open live board" })).toHaveAttribute("href", "/");
  });

  it("drops a saved snapshot when the session is no longer allowed", async () => {
    sessionStorage.setItem("mw_risk_board_snapshot:a@example.test", JSON.stringify(payload({ updated_at: Date.now() / 1000 - 60 })));
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve({ ok: false, status: 401, json: async () => ({}) })));
    render(<PortfolioRiskBoard owner="a@example.test" />);
    expect(await screen.findByText("Sign in again to see your risk levels.")).toBeInTheDocument();
    expect(screen.queryByRole("article", { name: "BTC risk levels" })).not.toBeInTheDocument();
    expect(sessionStorage.getItem("mw_risk_board_snapshot:a@example.test")).toBeNull();
  });

  it("keeps sub-dollar positions behind a dust toggle but never hides unpriced ones", async () => {
    const dust = { ...row, product_id: "SHIB-USD", symbol: "SHIB", market_value_usd: 0.42 };
    vi.stubGlobal("fetch", vi.fn(() => respond(payload({ rows: [row, unavailable, dust] }))));
    render(<PortfolioRiskBoard />);
    await screen.findByRole("article", { name: "BTC risk levels" });
    expect(screen.getByRole("article", { name: "ETH risk levels" })).toBeInTheDocument();
    expect(screen.queryByRole("article", { name: "SHIB risk levels" })).not.toBeInTheDocument();
    const toggle = screen.getByRole("button", { name: "Show dust (1)" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(screen.getByRole("article", { name: "SHIB risk levels" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Hide dust (1)" })).toHaveAttribute("aria-expanded", "true");
  });

  it("never treats watchlist coins as dust", async () => {
    vi.stubGlobal("fetch", vi.fn(() => respond(payload({ source: "watchlist", rows: [{ ...row, market_value_usd: 0.5 }] }))));
    render(<PortfolioRiskBoard />);
    expect(await screen.findByRole("article", { name: "BTC risk levels" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /dust/ })).not.toBeInTheDocument();
  });

  it("opens the coin drawer from a card's name or logo", async () => {
    vi.stubGlobal("fetch", vi.fn(() => respond(payload())));
    render(<CoinDetailProvider renderDrawer={({ symbol, context }) =>
      <div role="dialog" aria-label={`${symbol} coin detail`}>{context?.source}</div>}><PortfolioRiskBoard /></CoinDetailProvider>);
    const btc = await screen.findByRole("article", { name: "BTC risk levels" });
    expect(within(btc).getByRole("heading", { name: "BTC" })).toBeInTheDocument();
    fireEvent.click(within(btc).getByRole("button", { name: "BTC" }));
    expect(screen.getByRole("dialog", { name: "BTC coin detail" })).toHaveTextContent("risk_board");
    const eth = screen.getByRole("article", { name: "ETH risk levels" });
    fireEvent.click(eth.querySelector(".cp-coin-open--mark"));
    expect(screen.getByRole("dialog", { name: "ETH coin detail" })).toBeInTheDocument();
  });

  it("keeps the chart disclosure separate from the coin drawer", async () => {
    vi.stubGlobal("fetch", vi.fn(() => respond(payload())));
    render(<CoinDetailProvider renderDrawer={({ symbol }) => <div role="dialog" aria-label={`${symbol} coin detail`} />}><PortfolioRiskBoard /></CoinDetailProvider>);
    openDetails(await screen.findByRole("article", { name: "BTC risk levels" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Explore levels" }));
    expect(screen.getByRole("button", { name: "Hide chart" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

describe("a stop the price has passed", () => {
  it("asks for a new one", () => {
    expect(cardVerdict({ plan: { available: true }, stop_passed: true, status: "clear" }))
      .toEqual({ tone: "negative", word: "Check now", reason: "Needs a new stop" });
  });
});
