import { render, screen, waitFor, fireEvent, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import PortfolioModePage from "./PortfolioModePage.jsx";
import { CoinDetailProvider } from "./CoinDetail.jsx";
import {
  fetchHoldingsBrief,
  fetchPortfolioIntel,
  fetchPortfolioMarketContext,
  fetchCoinbaseOAuthStatus,
  saveManualCostBasis,
} from "./portfolioApi.js";

vi.mock("./portfolioApi.js", () => {
  class PortfolioApiError extends Error {
    constructor(message, status) {
      super(message);
      this.status = status;
    }
  }
  return {
  PortfolioApiError,
  // The holdings brief is owner-only; these page tests run as a non-owner.
  fetchHoldingsBrief: vi.fn(),
  sendHoldingsBriefTest: vi.fn(),
  fetchPortfolioChart: vi.fn().mockResolvedValue({}),
  fetchCoinIntel: vi.fn().mockResolvedValue({}),
  fetchPortfolio: vi.fn(),
  fetchPortfolioIntel: vi.fn(),
  fetchPortfolioMarketContext: vi.fn(),
  fetchCoinbaseOAuthStatus: vi.fn(),
  coinbaseAuthorizeUrl: vi.fn(() => "/api/oauth/coinbase/authorize"),
  disconnectCoinbaseOAuth: vi.fn(),
  saveManualCostBasis: vi.fn(),
  deleteManualCostBasis: vi.fn(),
  };
});

// Stands in for the real coin sheet, showing what the page handed it.
const renderWithSheet = (props = {}) => render(
  <CoinDetailProvider renderDrawer={({ symbol, context, position, onClose }) => {
    const levels = position?.risk_levels || {};
    return (
      <div role="dialog" aria-label={`${symbol} coin sheet`} data-tab={context?.tab ?? "coin"}>
        {[levels.stop, levels.support_low, levels.trim, levels.atr, `total ${position?.portfolio_total_usd}`, `cash ${position?.cash_usd}`, position?.owner].join("/")}
        <button type="button" onClick={onClose}>Close sheet</button>
      </div>
    );
  }}><PortfolioModePage {...props} /></CoinDetailProvider>);

describe("PortfolioModePage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    fetchHoldingsBrief.mockRejectedValue(Object.assign(new Error("forbidden"), { status: 403 }));
    fetchPortfolioMarketContext.mockResolvedValue({ live_rankings: [] });
    fetchCoinbaseOAuthStatus.mockResolvedValue({ connected: false });
  });

  it("offers the OAuth connect path without a trading control", async () => {
    fetchPortfolioIntel.mockRejectedValue({
      payload: {
        code: "portfolio_owner_not_configured",
        error: "Portfolio Mode owner access is not configured on this server.",
      },
    });

    render(<PortfolioModePage />);

    await waitFor(() => {
      expect(screen.getByText("Connect your Coinbase account")).toBeInTheDocument();
    });
    expect(screen.getByRole("button", { name: /connect coinbase oauth/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /buy|sell|trade|transfer/i })).not.toBeInTheDocument();
  });

  it("leaves the connect screen alone instead of re-reading behind it", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    fetchPortfolioIntel.mockRejectedValue({ payload: { code: "portfolio_owner_not_configured", error: "Not configured." } });
    try {
      render(<PortfolioModePage />);
      await screen.findByText("Connect your Coinbase account");
      await vi.advanceTimersByTimeAsync(25 * 60000);
      expect(fetchPortfolioIntel).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows holdings without waiting for the market board, and says a refresh is running", async () => {
    fetchPortfolioMarketContext.mockReturnValue(new Promise(() => {}));
    fetchPortfolioIntel.mockResolvedValue({
      status: "live",
      cache: "background",
      age_seconds: 90,
      updated_at: "2026-07-18T01:00:00Z",
      summary: { total_value_usd: 300, cash_value_usd: 0, open_order_count: 0 },
      holdings: [
        {
          account_id: "btc-account",
          symbol: "BTC",
          name: "BTC Wallet",
          quantity: 2,
          market_value_usd: 300,
          allocation_pct: 100,
          is_cash: false,
          cost_basis: { status: "complete", average_price: 101 },
        },
      ],
      open_orders: [],
    });
    render(<PortfolioModePage />);
    expect(await screen.findByText(/refreshing in the background/)).toBeInTheDocument();
    expect(screen.queryByText("Loading Coinbase portfolio")).not.toBeInTheDocument();
  });

  it("keeps re-reading while the server still answers from the background", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const base = {
      status: "live",
      updated_at: "2026-07-18T01:00:00Z",
      summary: { total_value_usd: 300, cash_value_usd: 0, open_order_count: 0 },
      holdings: [],
      open_orders: [],
    };
    fetchPortfolioIntel
      .mockResolvedValueOnce({ ...base, cache: "background" })
      .mockResolvedValueOnce({ ...base, cache: "background" })
      .mockResolvedValue({ ...base, cache: "fresh" });
    try {
      render(<PortfolioModePage />);
      expect(await screen.findByText(/refreshing in the background/)).toBeInTheDocument();
      await vi.advanceTimersByTimeAsync(20000);
      await waitFor(() => expect(fetchPortfolioIntel).toHaveBeenCalledTimes(2));
      await vi.advanceTimersByTimeAsync(20000);
      await waitFor(() => expect(fetchPortfolioIntel).toHaveBeenCalledTimes(3));
      await waitFor(() => expect(screen.queryByText(/refreshing in the background/)).not.toBeInTheDocument());
      await vi.advanceTimersByTimeAsync(60000);
      expect(fetchPortfolioIntel).toHaveBeenCalledTimes(3);
    } finally {
      vi.useRealTimers();
    }
  });

  it("reads balances again by itself every ten minutes, also after a failure, and waits while the tab is hidden", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    const minutes = (count) => vi.advanceTimersByTimeAsync(count * 60000);
    fetchPortfolioIntel
      .mockResolvedValueOnce({ status: "live", cache: "fresh", age_seconds: 0, holdings: [] })
      .mockRejectedValueOnce(new Error("network down"))
      .mockResolvedValue({ status: "live", cache: "fresh", age_seconds: 0, holdings: [] });
    try {
      render(<PortfolioModePage />);
      await screen.findByText("Portfolio Cockpit");
      await minutes(9);
      expect(fetchPortfolioIntel).toHaveBeenCalledTimes(1);
      await minutes(2);
      expect(fetchPortfolioIntel).toHaveBeenCalledTimes(2);
      await minutes(11);
      expect(fetchPortfolioIntel).toHaveBeenCalledTimes(3);
      // It asks for the server's own copy: only the button forces a Coinbase sync.
      expect(fetchPortfolioIntel.mock.calls.every(([options]) => options.force === false)).toBe(true);
      hidden.mockReturnValue(true);
      await minutes(30);
      expect(fetchPortfolioIntel).toHaveBeenCalledTimes(3);
      hidden.mockReturnValue(false);
      fireEvent(document, new Event("visibilitychange"));
      await waitFor(() => expect(fetchPortfolioIntel).toHaveBeenCalledTimes(4));
    } finally {
      hidden.mockRestore();
      vi.useRealTimers();
    }
  });

  it("renders portfolio truth and live BHABIT holding state", async () => {
    fetchPortfolioIntel.mockResolvedValue({
      status: "live",
      updated_at: "2026-07-18T01:00:00Z",
      summary: {
        total_value_usd: 400,
        cash_value_usd: 100,
        known_unrealized_pnl_usd: 98,
        cost_basis_coverage_pct: 100,
        open_order_count: 0,
      },
      holdings: [
        {
          account_id: "btc-account",
          symbol: "BTC",
          name: "BTC Wallet",
          quantity: 2,
          market_value_usd: 300,
          allocation_pct: 75,
          price_change_24h_pct: 3.2,
          unrealized_pnl_usd: 98,
          unrealized_pnl_pct: 48.5,
          is_cash: false,
          cost_basis: { status: "complete", average_price: 101 },
        },
        {
          account_id: "usd-account",
          symbol: "USD",
          name: "USD Wallet",
          quantity: 100,
          market_value_usd: 100,
          allocation_pct: 25,
          is_cash: true,
          cost_basis: { status: "not_applicable" },
        },
      ],
      open_orders: [],
    });
    fetchPortfolioMarketContext.mockResolvedValue({
      live_rankings: [
        {
          symbol: "BTC",
          live_score: 82,
          data_quality: 84,
          live_reasons: ["3m +1.20%", "spot buying"],
          live_risks: [],
        },
      ],
    });

    render(<PortfolioModePage />);

    await waitFor(() => {
      expect(screen.getByText("HOLD STRONG · 82")).toBeInTheDocument();
    });
    expect(screen.getByText("$400.00")).toBeInTheDocument();
    expect(screen.getByText("Highly concentrated")).toBeInTheDocument();
    // With no comparable-outcome history, the graded gate reads "No history yet".
    expect(screen.getAllByText(/No history yet/i).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: /buy|sell|trade|transfer/i })).not.toBeInTheDocument();
  });

  it("renders position intelligence when the enriched snapshot provides it", async () => {
    fetchPortfolioIntel.mockResolvedValue({
      status: "live",
      updated_at: "2026-07-18T01:00:00Z",
      intel_available: true,
      summary: {
        total_value_usd: 300,
        cash_value_usd: 0,
        known_unrealized_pnl_usd: 50,
        cost_basis_coverage_pct: 100,
        open_order_count: 0,
      },
      intel_summary: {
        holdings_with_signals: 1,
        total_holdings: 1,
        signal_coverage_pct: 100,
      },
      holdings: [
        {
          account_id: "eth-account",
          symbol: "ETH",
          name: "ETH Wallet",
          quantity: 1,
          market_value_usd: 300,
          allocation_pct: 100,
          price_change_24h_pct: 2.0,
          unrealized_pnl_usd: 50,
          unrealized_pnl_pct: 20,
          is_cash: false,
          cost_basis: { status: "complete", average_price: 250 },
          intel: {
            posture: "momentum_favorable",
            signal: {
              state: "Confirmed",
              direction: "up",
              confidence: 72,
              short_read: "Confirmed upside momentum",
            },
            history: {
              follow_through_pct: 64,
              sample_size: 18,
              median_favorable_pct: 3.4,
            },
            board: { change_1m: 0.8, change_3m: 2.1, volume_change_1h_pct: 15 },
            active_alert_count: 1,
          },
        },
      ],
      open_orders: [],
    });

    render(<PortfolioModePage />);

    await waitFor(() => {
      expect(screen.getByText(/Momentum favorable · 72/)).toBeInTheDocument();
    });
    expect(screen.getByText("Confirmed upside momentum")).toBeInTheDocument();
    // 18 comparable outcomes -> "Thin" tier (shown on the intel badge and the
    // Historical-plan cell), and the rate is quotable. The tier grades sample
    // depth, so it must not borrow the live read's vocabulary — this card also
    // renders HOLD STRONG.
    expect(screen.getAllByText("Thin · 18").length).toBeGreaterThan(0);
    expect(screen.getByText(/Follow-through/)).toBeInTheDocument();
    expect(screen.getByText(/Signal coverage/)).toBeInTheDocument();
  });

  it("renders a descriptive 24h read for holdings with no live signal", async () => {
    fetchPortfolioIntel.mockResolvedValue({
      status: "live",
      updated_at: "2026-07-18T01:00:00Z",
      intel_available: true,
      summary: {
        total_value_usd: 100,
        cash_value_usd: 0,
        known_unrealized_pnl_usd: 0,
        cost_basis_coverage_pct: 0,
        open_order_count: 0,
      },
      intel_summary: {
        holdings_with_signals: 0,
        holdings_with_read: 1,
        total_holdings: 1,
        signal_coverage_pct: 0,
        read_coverage_pct: 100,
      },
      holdings: [
        {
          account_id: "arx-account",
          symbol: "ARX",
          name: "ARX Wallet",
          quantity: 1000,
          market_value_usd: 100,
          allocation_pct: 100,
          price_change_24h_pct: 4.2,
          is_cash: false,
          cost_basis: { status: "partial" },
          intel: {
            posture: "descriptive_up",
            read_source: "descriptive",
            read: {
              short: "Up +4.20% over 24h.",
              label: "Up today",
              tone: "positive",
              change_24h_pct: 4.2,
              horizon: "24h",
              source: "descriptive",
            },
          },
        },
      ],
      open_orders: [],
    });

    render(<PortfolioModePage />);

    await waitFor(() => {
      expect(screen.getByText("Up today")).toBeInTheDocument();
    });
    // Descriptive reads are visibly marked as not-a-signal.
    expect(screen.getByText("24h price read")).toBeInTheDocument();
    expect(screen.getByText("Up +4.20% over 24h.")).toBeInTheDocument();
    // Signal coverage stays pure; a separate read-coverage figure is shown.
    expect(screen.getByText(/Signal coverage 0\.00%/)).toBeInTheDocument();
    expect(screen.getByText(/reads 100\.00%/)).toBeInTheDocument();
  });

  it("lets the owner enter manual cost basis on a partial holding", async () => {
    saveManualCostBasis.mockResolvedValue({ status: "saved" });
    fetchPortfolioIntel.mockResolvedValue({
      status: "live",
      updated_at: "2026-07-18T01:00:00Z",
      intel_available: true,
      summary: {
        total_value_usd: 500,
        cash_value_usd: 0,
        known_unrealized_pnl_usd: 0,
        cost_basis_coverage_pct: 0,
        open_order_count: 0,
      },
      holdings: [
        {
          account_id: "ada-account",
          symbol: "ADA",
          name: "ADA Wallet",
          quantity: 1000,
          market_value_usd: 500,
          allocation_pct: 100,
          price_change_24h_pct: 1.0,
          is_cash: false,
          cost_basis: { status: "partial", unknown_quantity: 600, average_price: 0.3 },
        },
      ],
      open_orders: [],
    });

    render(<PortfolioModePage />);

    const openBtn = await screen.findByText(/Add cost basis to unlock/i);
    fireEvent.click(openBtn);

    const input = screen.getByLabelText(/Average price paid per ADA/i);
    fireEvent.change(input, { target: { value: "0.40" } });
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));

    await waitFor(() => {
      expect(saveManualCostBasis).toHaveBeenCalledWith({
        symbol: "ADA",
        averagePrice: 0.4,
      });
    });
  });

  it("renders descriptive price levels labeled not-yet-outcome-validated", async () => {
    fetchPortfolioIntel.mockResolvedValue({
      status: "live",
      updated_at: "2026-07-18T01:00:00Z",
      intel_available: true,
      summary: {
        total_value_usd: 500,
        cash_value_usd: 0,
        known_unrealized_pnl_usd: 0,
        cost_basis_coverage_pct: 0,
        open_order_count: 0,
      },
      holdings: [
        {
          account_id: "arx-account",
          symbol: "ARX",
          name: "ARX Wallet",
          quantity: 1000,
          market_value_usd: 500,
          allocation_pct: 100,
          price_change_24h_pct: 2.0,
          is_cash: false,
          cost_basis: { status: "complete", average_price: 0.4 },
          levels: {
            support: 0.4,
            resistance: 0.6,
            band_low: 0.45,
            band_high: 0.55,
            range_position_pct: 80,
            range_zone: "near_resistance",
            volatility_pct: 5.0,
            momentum_1h_pct: 1.2,
            volume_ratio: 2.0,
            outcome_validated: false,
          },
        },
      ],
      open_orders: [],
    });

    render(<PortfolioModePage />);

    expect(await screen.findByText("Recent levels")).toBeInTheDocument();
    expect(screen.getByText("not yet outcome-validated")).toBeInTheDocument();
    expect(screen.getByText("Near resistance")).toBeInTheDocument();
    expect(screen.getByText("2.00×")).toBeInTheDocument();
  });

  it("rejects a non-positive manual cost basis without calling the API", async () => {
    saveManualCostBasis.mockResolvedValue({ status: "saved" });
    fetchPortfolioIntel.mockResolvedValue({
      status: "live",
      updated_at: "2026-07-18T01:00:00Z",
      intel_available: true,
      summary: {
        total_value_usd: 500,
        cash_value_usd: 0,
        known_unrealized_pnl_usd: 0,
        cost_basis_coverage_pct: 0,
        open_order_count: 0,
      },
      holdings: [
        {
          account_id: "doge-account",
          symbol: "DOGE",
          name: "DOGE Wallet",
          quantity: 1000,
          market_value_usd: 200,
          allocation_pct: 100,
          price_change_24h_pct: 0.5,
          is_cash: false,
          cost_basis: { status: "unavailable" },
        },
      ],
      open_orders: [],
    });

    render(<PortfolioModePage />);

    const openBtn = await screen.findByText(/Add cost basis to unlock/i);
    fireEvent.click(openBtn);
    fireEvent.change(screen.getByLabelText(/Average price paid per DOGE/i), {
      target: { value: "0" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));

    expect(await screen.findByText(/positive average price/i)).toBeInTheDocument();
    expect(saveManualCostBasis).not.toHaveBeenCalled();
  });
});

describe("PortfolioModePage owner table against the holdings brief", () => {
  const solHolding = {
    account_id: "sol-account",
    symbol: "SOL",
    name: "SOL Wallet",
    quantity: 10,
    market_value_usd: 1040,
    allocation_pct: 100,
    price_usd: 104,
    is_cash: false,
    cost_basis: { status: "complete", average_price: 80 },
  };
  const briefWith = (entry) => ({
    status: "ok",
    snapshot: { created_ts: 1_800_000_000, entries: [{ symbol: "SOL", available: true, tier: "large", ...entry }] },
    freshness: { stale: false },
    recent_changes: [],
    recent_alerts: [],
  });

  beforeEach(() => {
    vi.clearAllMocks();
    fetchPortfolioMarketContext.mockResolvedValue({ live_rankings: [] });
    fetchCoinbaseOAuthStatus.mockResolvedValue({ connected: false });
    fetchPortfolioIntel.mockResolvedValue({
      status: "live",
      updated_at: "2026-07-18T01:00:00Z",
      summary: { total_value_usd: 1040, cash_value_usd: 0, open_order_count: 0 },
      holdings: [solHolding],
      open_orders: [],
    });
  });

  const solRow = async () => (await screen.findByRole("checkbox", { name: "Select SOL" })).closest("tr");

  it("marks carried-over levels with when they were last calculated", async () => {
    fetchHoldingsBrief.mockResolvedValue(briefWith({
      stale: true,
      as_of: 1_800_000_000,
      price: 104,
      feed_state: "LIVE",
      stop_trigger: 90,
      first_trim: 120,
      support_low: 95,
      support_high: 98,
    }));
    render(<PortfolioModePage />);
    const row = await solRow();
    await waitFor(() => expect(row.textContent).toMatch(/levels from/i));
    expect(row.querySelector(".desk-stale-levels")).not.toBeNull();
  });

  it("shows no stale note when the levels were recalculated this cycle", async () => {
    fetchHoldingsBrief.mockResolvedValue(briefWith({
      as_of: 1_800_000_000, price: 104, feed_state: "LIVE", stop_trigger: 90, first_trim: 120,
    }));
    render(<PortfolioModePage />);
    const row = await solRow();
    await waitFor(() => expect(row.textContent).toContain("$90"));
    expect(row.textContent).not.toMatch(/levels from/i);
  });

  it("never shows Stop Hit next to a price still above the stop", async () => {
    // The watch's saved state still says STOP_HIT, but the price has recovered.
    fetchHoldingsBrief.mockResolvedValue(briefWith({
      proximity_state: "STOP_HIT", price: 104, feed_state: "LIVE",
      stop_trigger: 100, first_trim: 130, support_low: 101, support_high: 102,
    }));
    render(<PortfolioModePage />);
    const row = await solRow();
    await waitFor(() => expect(row).toHaveAttribute("data-posture", "CHECK_DATA"));
    expect(within(row).getByTitle("Stop $100.00")).toBeInTheDocument();
    expect(row.textContent).not.toMatch(/new stop/i);
  });

  it("shows the brief's live price that its stop was judged against, and no stop above it", async () => {
    // The portfolio snapshot still has an older $104; the live feed is at $95, below the $100 stop.
    fetchHoldingsBrief.mockResolvedValue(briefWith({
      proximity_state: "STOP_HIT", price: 95, feed_state: "LIVE",
      stop_trigger: 100, first_trim: 130, support_low: 101, support_high: 102,
    }));
    render(<PortfolioModePage />);
    const row = await solRow();
    await waitFor(() => expect(row).toHaveTextContent("This coin needs a new stop."));
    expect(row.textContent).toContain("$95");
    expect(row.textContent).not.toContain("$104");
    expect(within(row).queryByTitle("Stop $100.00")).toBeNull();
  });

  it("keeps the portfolio price when the brief's feed is stale", async () => {
    fetchHoldingsBrief.mockResolvedValue(briefWith({
      proximity_state: "STOP_HIT", price: 95, feed_state: "STALE_FEED",
      stop_trigger: 100, first_trim: 130, support_low: 101, support_high: 102,
    }));
    render(<PortfolioModePage />);
    const row = await solRow();
    await waitFor(() => expect(row).toHaveAttribute("data-posture", "CHECK_DATA"));
    expect(within(row).getByTitle("Stop $100.00")).toBeInTheDocument();
    expect(row.textContent).toContain("$104");
    expect(row.textContent).not.toMatch(/new stop/i);
  });
});

describe("PortfolioModePage sub-cent prices", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    fetchPortfolioMarketContext.mockResolvedValue({ live_rankings: [] });
    fetchCoinbaseOAuthStatus.mockResolvedValue({ connected: false });
  });

  // Regression: unit prices were formatted at a fixed 2 decimals, so every
  // sub-cent coin rendered "$0.00" — cost basis, support/resistance and the
  // ATR band all collapsed to the same meaningless value.
  it("shows real digits for a sub-cent holding instead of $0.00", async () => {
    fetchPortfolioIntel.mockResolvedValue({
      status: "live",
      updated_at: "2026-07-18T01:00:00Z",
      summary: {
        total_value_usd: 715.52,
        cash_value_usd: 0,
        known_unrealized_pnl_usd: 0,
        cost_basis_coverage_pct: 0,
        open_order_count: 0,
      },
      holdings: [
        {
          account_id: "amp-account",
          symbol: "AMP",
          name: "AMP Wallet",
          quantity: 1671385.44,
          price_usd: 0.0004281,
          market_value_usd: 715.52,
          allocation_pct: 100,
          price_change_24h_pct: 6.83,
          is_cash: false,
          cost_basis: { status: "partial", average_price: 0.0004281 },
        },
      ],
      open_orders: [],
    });

    render(<PortfolioModePage />);

    await waitFor(() => {
      expect(screen.getAllByText(/0\.0004281/).length).toBeGreaterThan(0);
    });
    // The aggregate keeps grouped, cents-accurate formatting.
    expect(screen.getAllByText("$715.52").length).toBeGreaterThan(0);
  });
});

it("opens a mixed-case deep link and preserves unrelated URL state through close and row click", async () => {
  window.history.replaceState({}, "", "/app/portfolio?tab=all&focus=aMp#board");
  fetchPortfolioIntel.mockResolvedValue({ holdings: [{ symbol: "AMP", quantity: 1, price_usd: 0.00044658, average_entry_price: 0.0002, risk_levels: { stop: 0.00045, trim: 0.0006 } }] });
  try {
    renderWithSheet();
    const sheet = await screen.findByRole("dialog", { name: "AMP coin sheet" });
    expect(sheet).toHaveAttribute("data-tab", "playbook");
    const row = screen.getByTitle("Live $0.00044658").closest("tr");
    expect(row).toHaveAttribute("aria-current", "true");
    fireEvent.click(screen.getByRole("button", { name: "Close sheet" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(window.location.search).toBe("?tab=all");
    fireEvent.click(row);
    expect(window.location.search).toBe("?tab=all&focus=AMP");
    expect(window.location.hash).toBe("#board");
  } finally {
    window.history.replaceState({}, "", "/");
  }
});

it("opens a linked coin that is not held once the portfolio is known", async () => {
  window.history.replaceState({}, "", "/app/portfolio?focus=META");
  fetchPortfolioIntel.mockResolvedValue({ holdings: [{ symbol: "AMP", quantity: 1, price_usd: 0.0004 }] });
  try {
    renderWithSheet();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(await screen.findByRole("dialog", { name: "META coin sheet" })).toHaveAttribute("data-tab", "coin");
    fireEvent.click(screen.getByRole("button", { name: "Close sheet" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(window.location.search).toBe("");
  } finally {
    window.history.replaceState({}, "", "/");
  }
});

it("shows cached age, folds only priced dust and keeps selection separate from focus", async () => {
  fetchPortfolioIntel.mockResolvedValue({
    status: "live", cache: "background", age_seconds: 120,
    holdings: [
      { symbol: "AMP", market_value_usd: 0.25 },
      { symbol: "ZEC", market_value_usd: 100 },
      { symbol: "ETH", market_value_usd: null },
    ],
  });
  render(<PortfolioModePage owner="alpha" />);
  expect(await screen.findByText("CACHED 2m")).toBeInTheDocument();
  expect(screen.queryByLabelText("Select AMP")).toBeNull();
  fireEvent.click(screen.getByLabelText("Select visible holdings"));
  expect(screen.getByLabelText("Select ETH")).toBeChecked();
  // ETH has no market price: it is left out of the total, not added as $0.
  expect(screen.getByText(/2 selected · \$100\.00 · 1 unpriced excluded/)).toBeInTheDocument();
  expect(screen.queryByRole("complementary")).toBeNull();
  fireEvent.click(screen.getByText("Show dust (1)"));
  expect(screen.getByLabelText("Select AMP")).not.toBeChecked();
});

it("gives a selection of unpriced holdings no total instead of $0.00", async () => {
  fetchPortfolioIntel.mockResolvedValue({
    status: "live", cache: "fresh", age_seconds: 0,
    holdings: [{ symbol: "ETH", market_value_usd: null }, { symbol: "ZEC", market_value_usd: 100 }],
  });
  render(<PortfolioModePage owner="alpha" />);
  fireEvent.click(await screen.findByLabelText("Select ETH"));
  const footer = screen.getByText(/^1 selected/);
  expect(footer).toHaveTextContent("1 selected · Total unavailable (1 unpriced)");
  expect(footer).not.toHaveTextContent("$0.00");
});

it("keeps every column header and the select-all control in the accessibility tree", async () => {
  fetchPortfolioIntel.mockResolvedValue({
    status: "live", cache: "fresh", age_seconds: 0,
    holdings: [{ symbol: "ZEC", market_value_usd: 100 }],
  });
  render(<PortfolioModePage owner="alpha" />);
  const table = await screen.findByRole("table", { name: "Holdings by urgency" });
  const headers = within(table).getAllByRole("columnheader").map(th => th.textContent);
  expect(headers.slice(1)).toEqual(["Coin", "Price", "Value", "Profit / loss", "Stop", "Do this", "Stop → Support → Price → Trim", "Details"]);
  expect(within(table).getByRole("checkbox", { name: "Select visible holdings" })).toBeEnabled();
  expect(within(table).getByRole("rowheader", { name: /ZEC/ })).toBeInTheDocument();
});

it("marks the strip degraded, not live, when a refresh fails over a loaded portfolio", async () => {
  fetchPortfolioIntel
    .mockResolvedValueOnce({ status: "live", cache: "fresh", age_seconds: 0, holdings: [{ symbol: "ZEC", market_value_usd: 100 }] })
    .mockRejectedValueOnce(new Error("network down"));
  render(<PortfolioModePage owner="alpha" />);
  // The balances' chip: with a brief on the page, prices have their own before it.
  const chip = () => [...document.querySelectorAll(".desk-strip .cp-status")].at(-1);
  await waitFor(() => expect(chip()).toHaveAttribute("data-status", "live"));
  fireEvent.click(screen.getByRole("button", { name: "Refresh Coinbase" }));
  await waitFor(() => expect(chip()).toHaveAttribute("data-status", "degraded"));
  expect(chip()).toHaveTextContent(/^DEGRADED/);
});

it("opens one sheet, with the same live position, from the symbol, the mark, the row and Open deep dive", async () => {
  const risk_levels = { stop: 550, support_low: 570, support_high: 580, trim: 700, atr: 12 };
  fetchPortfolioIntel.mockResolvedValue({ status: "live", summary: { cash_value_usd: 40 }, holdings: [{ symbol: "ZEC", quantity: 1, market_value_usd: 600, price_usd: 600, risk_levels }] });
  try {
    renderWithSheet({ owner: "alpha" });
    const row = (await screen.findByRole("checkbox", { name: "Select ZEC" })).closest("tr");
    fireEvent.click(screen.getByRole("button", { name: "ZEC details" }));
    const openers = {
      coin: [within(row).getByRole("button", { name: "ZEC" }), row.querySelector(".cp-coin-open--mark")],
      playbook: [row, screen.getByRole("button", { name: "Open ZEC deep dive" })],
    };
    for (const [tab, targets] of Object.entries(openers)) {
      for (const target of targets) {
        fireEvent.click(target);
        expect(screen.getAllByRole("dialog")).toHaveLength(1);
        const sheet = screen.getByRole("dialog", { name: "ZEC coin sheet" });
        expect(sheet).toHaveAttribute("data-tab", tab);
        expect(sheet).toHaveTextContent("550/570/700/12/total 640/cash 40/alpha");
        expect(window.location.search).toBe("?focus=ZEC");
        expect(document.querySelector(".mw-deep-dive")).toBeNull();
        fireEvent.click(screen.getByRole("button", { name: "Close sheet" }));
        expect(window.location.search).toBe("");
      }
    }
    // Back and Forward move the same sheet.
    fireEvent.click(row);
    window.history.replaceState({}, "", "/");
    fireEvent.popState(window);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  } finally {
    window.history.replaceState({}, "", "/");
  }
});

it("adds the header up from the same live prices as the rows, with cash and gaps named", async () => {
  fetchPortfolioIntel.mockResolvedValue({
    status: "live",
    // Coinbase's own snapshot, taken before the live price moved.
    summary: { total_value_usd: 2500.4, cash_value_usd: 500 },
    holdings: [
      { symbol: "ZEC", quantity: 2, price_usd: 500, market_value_usd: 1000, unrealized_pnl_usd: 100, cost_basis: { status: "complete", average_price: 450 } },
      { symbol: "QNT", quantity: 10, price_usd: 100, market_value_usd: 1000 },
      { symbol: "BONK", quantity: 1, price_usd: 0.4, market_value_usd: 0.4 },
      { symbol: "GONE", quantity: 5, price_usd: null, market_value_usd: null },
      { symbol: "USDC", quantity: 500, market_value_usd: 500, is_cash: true },
    ],
  });
  fetchHoldingsBrief.mockResolvedValue({
    status: "ok", freshness: { stale: false }, recent_changes: [], recent_alerts: [],
    snapshot: { created_ts: 1, entries: [{ symbol: "ZEC", price: 550, feed_state: "LIVE" }, { symbol: "QNT", price: 90, feed_state: "STALE_FEED" }] },
  });
  render(<PortfolioModePage owner="alpha" />);
  const title = () => document.querySelector(".desk-title");
  await waitFor(() => expect(title()).toHaveTextContent("$2,600.40 total = coins $2,100.40 + cash $500.00"));
  // Two ZEC for $900 are worth $1,100. What the QNT cost is not known, and the page says so.
  expect(title()).toHaveTextContent("Your coins are worth $2,100, up $200 (22.22%)");
  expect(title()).toHaveTextContent("profit leaves out 1 coin with no known cost");
  expect(title()).toHaveTextContent("includes $1,000.00 in 1 coin at an older price");
  expect(title()).toHaveTextContent("1 unpriced coin not counted");
  const dollars = (node) => Number(node.textContent.match(/\$([\d,.]+)/)[1].replaceAll(",", ""));
  const pill = (name) => screen.getByRole("button", { name });
  expect(dollars(pill(/^All /)) + dollars(pill(/dust/)) + 500).toBeCloseTo(2600.4, 2);
  // $100 profit in the snapshot, plus $50 on each of two coins since.
  expect(screen.getByText("Known unrealized P&L").closest("article")).toHaveTextContent("$200.00");
  const row = screen.getByLabelText("Select ZEC").closest("tr");
  expect(row).toHaveTextContent("$550.00$1,100.00+$200.00+22.22%");
  // Its last price, marked as an older one, and no profit made up for it.
  const old = screen.getByLabelText("Select QNT").closest("tr");
  expect(old).toHaveTextContent("$100.00$1,000.00—");
  expect(old.querySelector(".triage-price")).toHaveAttribute("data-old");
  expect(row.querySelector(".triage-price")).not.toHaveAttribute("data-old");
  fireEvent.click(screen.getByRole("button", { name: "ZEC details" }));
  expect(screen.getByText("Share of portfolio").nextSibling).toHaveTextContent("42.30%");
  expect(screen.getByText("You paid").nextSibling).toHaveTextContent("$450.00 each on average · $900.00 in all");
});

it("keeps prices and stop distances live between balance syncs, with dust that has no market set apart", async () => {
  // Made-up sizes. The balances are eleven minutes old, on a view-only key.
  const liquid = [["QNT", 117.87, 100], ["SOL", 142.5, 120], ["ZEC", 610, 540]];
  fetchPortfolioIntel.mockResolvedValue({
    status: "live", cache: "background", age_seconds: 660, permissions: { can_trade: false }, orders_known: true,
    summary: { cash_value_usd: 0 },
    holdings: [
      ...liquid.map(([symbol, price]) => ({ symbol, quantity: 10, price_usd: price * 1.05, market_value_usd: price * 10.5, open_orders: [] })),
      { symbol: "OLDDUST", quantity: 900, price_usd: 0.01, market_value_usd: 9 },
    ],
  });
  fetchHoldingsBrief.mockResolvedValue({
    status: "live", recent_changes: [], recent_alerts: [],
    freshness: { stale: false, brief_stale: false, price_feed_stale: false, price_feed_age_seconds: 3 },
    snapshot: { created_ts: 1, entries: [
      ...liquid.map(([symbol, price, stop_trigger]) => ({ symbol, available: true, price, stop_trigger, first_trim: price * 1.2, feed_state: "LIVE" })),
      { symbol: "OLDDUST", available: false, price: 0.01, feed_state: "NO_MARKET" },
    ] },
  });
  render(<PortfolioModePage owner="alpha" />);
  const strip = () => document.querySelector(".desk-strip");
  await waitFor(() => expect(strip()).toHaveTextContent("Prices LIVE 3sBalances CACHED 11m"));
  expect(screen.queryByText(/Price feed is stale/)).not.toBeInTheDocument();
  const row = (symbol) => screen.getByLabelText(`Select ${symbol}`).closest("tr");
  for (const [symbol] of liquid) expect(row(symbol)).not.toHaveTextContent("Check data");
  expect(row("QNT")).toHaveTextContent("$1,178.70");
  // Only the coin nobody can trade is at an older price, and it says why.
  expect(document.querySelector(".desk-title")).toHaveTextContent("includes $9.00 in 1 coin at an older price");
  expect(row("OLDDUST")).toHaveTextContent("Coinbase has no open USD or USDC market for this coin");
});

it("headlines only alerts that are still true of a held position", async () => {
  const now = 1_800_000_000;
  fetchPortfolioIntel.mockResolvedValue({ status: "live", holdings: [
    { symbol: "ALEO", quantity: 1000, price_usd: 0.2, market_value_usd: 200 },
  ] });
  const brief = (price) => ({
    status: "ok", freshness: { stale: false, server_now: now }, recent_changes: [],
    recent_alerts: [{ ts: now - 7200, symbol: "ALEO", kind: "trim_hit", urgent: false, text: "ALEO reached its first trim" }],
    snapshot: { created_ts: 1, entries: [{ symbol: "ALEO", available: true, price, feed_state: "LIVE", stop_trigger: 0.18, first_trim: 0.22, support_low: 0.185, support_high: 0.19 }] },
  });
  fetchHoldingsBrief.mockResolvedValue(brief(0.2));
  const { unmount } = render(<PortfolioModePage owner="alpha" />);
  const strip = () => document.querySelector(".desk-log > summary");
  await waitFor(() => expect(strip()).toHaveTextContent("Live alerts · 0None active for your holdings · 1 earlier in History"));
  expect(screen.queryByRole("button", { name: /^Trim Zone/ })).toBeNull();
  expect(screen.getByText(/Price has moved on · 2 h ago/)).toBeInTheDocument();
  unmount();
  fetchHoldingsBrief.mockResolvedValue(brief(0.23));
  render(<PortfolioModePage owner="alpha" />);
  await waitFor(() => expect(strip()).toHaveTextContent("Live alerts · 1▲ALEO reached its first trim · 2 h ago"));
  expect(strip().querySelector("[data-tone]")).toHaveAttribute("data-tone", "up");
  expect(screen.getByRole("button", { name: /^Trim Zone/ })).toHaveTextContent("Trim Zone 1");
});

it("opens alert coins in the page: a held one at its playbook, an unheld one at its chart", async () => {
  fetchPortfolioIntel.mockResolvedValue({ status: "live", holdings: [
    { symbol: "ZEC", quantity: 2, price_usd: 700, market_value_usd: 1400 }, { symbol: "RSC", quantity: 1, price_usd: 0.4, market_value_usd: 0.4 },
  ] });
  const now = 1_800_000_000;
  fetchHoldingsBrief.mockResolvedValue({
    status: "ok", freshness: { stale: false, server_now: now }, recent_changes: [], snapshot: { created_ts: 1, entries: [] },
    recent_alerts: ["ZEC", "RSC", "META"].map((symbol) => ({ ts: now - 60, symbol, kind: "sharp_rise", text: `${symbol} rose 9.0% in 15 min` })),
  });
  try {
    renderWithSheet({ owner: "alpha" });
    fireEvent.click(await screen.findByRole("button", { name: "Hide dust (1)", hidden: true }));
    for (const [symbol, tab] of [["ZEC", "playbook"], ["RSC", "playbook"], ["META", "coin"]]) {
      const list = document.querySelector(".mw-holdings-brief__alerts");
      fireEvent.click(within(list).getByRole("button", { name: new RegExp(`${symbol} rose`), hidden: true }));
      expect(screen.getByRole("dialog", { name: `${symbol} coin sheet` })).toHaveAttribute("data-tab", tab);
      fireEvent.click(screen.getByRole("button", { name: "Close sheet" }));
      expect(screen.queryByRole("dialog")).toBeNull();
    }
  } finally {
    window.history.replaceState({}, "", "/");
  }
});

describe("Portfolio triage", () => {
  const levels = { stop: 90, support_low: 95, support_high: 98, trim: 120, hourly_atr: 1, atr: 2, volatility_pct: 1.85 };
  const holding = (symbol, price_usd, market_value_usd, extra = {}) => ({
    account_id: `${symbol}-id`, symbol, price_usd, market_value_usd, quantity: price_usd ? market_value_usd / price_usd : 5,
    allocation_pct: 10, risk_levels: levels, cost_basis: { status: "complete", average_price: 80 }, unrealized_pnl_usd: 50, ...extra,
  });
  const symbols = () => [...document.querySelectorAll(".triage-row")].map((row) => row.querySelector("input").getAttribute("aria-label").slice(7));
  const show = async (holdings, market = { latest_by_symbol: { BTC: { pct_1h: 0.1 } } }) => {
    fetchPortfolioIntel.mockResolvedValue({ status: "live", cache: "fresh", age_seconds: 0, holdings });
    fetchPortfolioMarketContext.mockResolvedValue(market);
    render(<PortfolioModePage owner="alpha" />);
    await screen.findByRole("table", { name: "Holdings by urgency" });
  };
  const book = () => [
    holding("CALM", 108, 3000),
    holding("DIP", 96, 400),
    holding("TOP", 121, 600, { cost_basis: { status: "partial", average_price: 80 } }),
    holding("TINY", 85, 5),
    holding("RISK", 90.3, 1000),
    holding("DARK", null, null),
    holding("CRUMB", 100, 0.4),
  ];

  beforeEach(() => {
    vi.clearAllMocks();
    fetchHoldingsBrief.mockRejectedValue(Object.assign(new Error("forbidden"), { status: 403 }));
    fetchCoinbaseOAuthStatus.mockResolvedValue({ connected: false });
  });

  const transitionOwner = "transition-test";
  const transitionKey = `bhabit.posture-transitions.v1.${transitionOwner}`;
  const snapshot = (price, value) => ({
    status: "live", holdings: [holding("SOL", price, value), holding("ETH", 108, 200)],
  });
  const refreshPosture = async (price, value, posture) => {
    fetchPortfolioIntel.mockResolvedValue(snapshot(price, value));
    fireEvent.click(screen.getByRole("button", { name: "Refresh Coinbase" }));
    if (posture === "DUST") fireEvent.click(await screen.findByRole("button", { name: /Show dust/ }));
    await waitFor(() => expect(screen.getByLabelText("Select SOL").closest("tr")).toHaveAttribute("data-posture", posture));
  };

  it("preserves a held coin's transition time through data drops, dust and a page reload", async () => {
    localStorage.removeItem(transitionKey);
    const clock = vi.spyOn(Date, "now");
    const start = Date.now();
    try {
      clock.mockReturnValue(start);
      fetchPortfolioMarketContext.mockResolvedValue({});
      fetchPortfolioIntel.mockResolvedValue(snapshot(108, 400));
      const page = render(<PortfolioModePage owner={transitionOwner} />);
      await screen.findByLabelText("Select SOL");
      expect(document.querySelector(".triage-transition")).toBeNull();
      await refreshPosture(121, 400, "TRIM");
      const badge = await screen.findByText("Entered Trim Zone just now");
      expect(badge.closest("tr")).toBe(screen.getByLabelText("Select SOL").closest("tr"));
      expect(badge).toHaveAttribute("datetime", new Date(start).toISOString());
      expect(screen.getByLabelText("Select ETH").closest("tr").querySelector("time")).toBeNull();

      clock.mockReturnValue(start + 14 * 60000);
      await refreshPosture(null, null, "CHECK_DATA");
      expect(document.querySelector(".triage-transition")).toBeNull();
      await refreshPosture(121, 0.4, "DUST");
      expect(document.querySelector(".triage-transition")).toBeNull();
      await refreshPosture(121, 400, "TRIM");
      expect(document.querySelector(".triage-transition")).toHaveAttribute("datetime", new Date(start).toISOString());

      page.unmount();
      const reloaded = render(<PortfolioModePage owner={transitionOwner} />);
      expect(await screen.findByText("Entered Trim Zone 14m ago")).toBeInTheDocument();
      reloaded.unmount();
      render(<PortfolioModePage owner="different-owner" />);
      await screen.findByLabelText("Select SOL");
      expect(document.querySelector(".triage-transition")).toBeNull();
    } finally {
      clock.mockRestore();
      localStorage.removeItem(transitionKey);
      localStorage.removeItem("bhabit.posture-transitions.v1.different-owner");
    }
  });

  it("tracks changes in memory when saved history is corrupt and storage writes fail", async () => {
    localStorage.setItem(transitionKey, "{");
    const writes = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("Quota exceeded"); });
    try {
      fetchPortfolioMarketContext.mockResolvedValue({});
      fetchPortfolioIntel.mockResolvedValue(snapshot(108, 400));
      render(<PortfolioModePage owner={transitionOwner} />);
      await screen.findByLabelText("Select SOL");
      await refreshPosture(89, 400, "SET_STOP");
      expect(await screen.findByText("Entered Set Stop just now")).toBeInTheDocument();
    } finally {
      writes.mockRestore();
      localStorage.removeItem(transitionKey);
    }
  });

  it("sorts by urgency and filters with count and total per bucket", async () => {
    await show(book());
    await waitFor(() => expect(symbols()).toEqual(["RISK", "TINY", "TOP", "DARK", "DIP", "CALM"]));
    const pill = (name) => screen.getByRole("button", { name });
    expect(pill(/^All 6/)).toHaveTextContent("$5,005.00 · 1 unpriced excluded");
    expect(pill(/^Protect \/ Set Stop 2/)).toHaveTextContent("$1,005.00");
    expect(pill(/^Check Data 1/)).toHaveTextContent("Total unavailable (1 unpriced)");
    fireEvent.click(pill(/^Trim Zone 1/));
    expect(symbols()).toEqual(["TOP"]);
    expect(screen.getByText(/Cost basis is incomplete/)).toBeInTheDocument();
    fireEvent.click(pill(/^Accumulate 1/));
    expect(symbols()).toEqual(["DIP"]);
    fireEvent.click(pill(/^Show dust/));
    expect(symbols()).toEqual(["DIP", "CRUMB"]);
  });

  it("sums up Coinbase stops in the header and re-sorts the list", async () => {
    const order = (extra) => ({ side: "SELL", order_type: "stop_limit", protects_downside: true, stop_price: 100, limit_price: 99.6, covered_pct_of_holding: 100, ...extra });
    await show([
      holding("FULL", 108, 1080, { orders_known: true, open_orders: [order({ product_id: "FULL-USDC" })] }),
      holding("BARE", 108, 2160, { orders_known: true, open_orders: [] }),
      holding("USDT", 1, 900, { orders_known: true, open_orders: [] }),
    ]);
    expect(document.querySelector(".desk-title")).toHaveTextContent("Stops armed: 1/2 held · Est. risk to stops: ~$440 · 1 over $250 without a stop");
    const bare = screen.getByLabelText("Select BARE").closest("tr");
    expect(bare).toHaveTextContent("$90.0016.7% under · not setSet stop");
    expect(screen.getByLabelText("Select FULL").closest("tr")).toHaveTextContent("$100.007.4% under · setStop armed");
    const sort = screen.getByRole("combobox", { name: "Sort by" });
    fireEvent.change(sort, { target: { value: "closest" } });
    expect(symbols()).toEqual(["FULL", "BARE", "USDT"]);
    fireEvent.change(sort, { target: { value: "risk" } });
    expect(symbols()).toEqual(["BARE", "FULL", "USDT"]);
  });

  it("colors a coin by its own result, and leaves one with no known cost alone", async () => {
    await show([
      holding("GAIN", 108, 1080, { unrealized_pnl_usd: 280 }),
      holding("LOSS", 108, 1080, { unrealized_pnl_usd: -120, unrealized_pnl_pct: -10 }),
      holding("BLIND", 108, 1080, { unrealized_pnl_usd: null, cost_basis: { status: "unavailable" } }),
    ]);
    const row = (symbol) => screen.getByLabelText(`Select ${symbol}`).closest("tr");
    expect(row("GAIN")).toHaveClass("is-positive");
    expect(row("LOSS")).toHaveClass("is-negative");
    expect(row("LOSS")).toHaveTextContent("-$120.00-10.00%");
    expect(row("BLIND")).toHaveClass("is-neutral");
    expect(within(row("BLIND")).getByTitle("What this coin cost is not known")).toHaveTextContent("—");
    const sort = screen.getByRole("combobox", { name: "Sort by" });
    fireEvent.change(sort, { target: { value: "gain" } });
    expect(symbols()).toEqual(["GAIN", "LOSS", "BLIND"]);
    fireEvent.change(sort, { target: { value: "loss" } });
    expect(symbols()).toEqual(["LOSS", "GAIN", "BLIND"]);
    expect(within(screen.getByRole("list", { name: "What the colors mean" })).getAllByRole("listitem").map((item) => item.textContent))
      .toEqual(["Price now", "Up, gain", "Down, loss", "Needs you"]);
  });

  it.each([
    ["a loss", { unrealized_pnl_usd: -240 }, "Your coins are worth $960, down $240 (20.00%)", "is-negative"],
    ["no change", { unrealized_pnl_usd: 0 }, "Your coins are worth $960, just what they cost", "is-neutral"],
    ["cents", { market_value_usd: 9.6, quantity: 0.1, unrealized_pnl_usd: 0.6 }, "Your coins are worth $9.60, up $0.60 (6.67%)", "is-positive"],
    ["no known cost", { unrealized_pnl_usd: null }, "Your coins are worth $960", null],
    ["no price", { price_usd: null, market_value_usd: null, unrealized_pnl_usd: null }, "Your coins have no price right now.", null],
  ])("says first what the coins are worth and what that means: %s", async (_name, overrides, sentence, tone) => {
    await show([holding("DIP", 96, 960, overrides)]);
    const worth = document.querySelector(".desk-worth");
    expect(worth.textContent).toBe(sentence);
    expect(worth.querySelector("strong")?.className ?? null).toBe(tone);
  });

  it("puts a held coin that asks for a stop under Protect, not under Hold", async () => {
    await show([holding("BARE", 108, 2160, { orders_known: true, open_orders: [] }), holding("CALM", 108, 200)]);
    const pills = () => screen.getAllByRole("button", { name: /^(All|Protect|Hold)/ }).map((pill) => pill.querySelector("span").textContent);
    expect(pills()).toEqual(["All 2", "Protect / Set Stop 1", "Hold 1"]);
    fireEvent.click(screen.getByRole("button", { name: /^Protect/ }));
    expect(symbols()).toEqual(["BARE"]);
  });

  it("does not suggest accumulating while BTC is falling", async () => {
    await show([holding("DIP", 96, 400)], { latest_by_symbol: { BTC: { pct_1h: -2 } } });
    expect(await screen.findByText("Near support, waiting on BTC/ETH trend.")).toBeInTheDocument();
  });

  it("opens the risk stats inline without opening the deep dive", async () => {
    await show([holding("DIP", 96, 400)]);
    const chevron = screen.getByRole("button", { name: "DIP details" });
    expect(chevron).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(chevron);
    expect(chevron).toHaveAttribute("aria-expanded", "true");
    const details = document.getElementById(chevron.getAttribute("aria-controls"));
    expect(within(details).getByText("Reward vs risk").nextSibling).toHaveTextContent("4.0x");
    expect(within(details).getByText("Typical swing (ATR)").nextSibling).toHaveTextContent("$2.00 · 1.85%");
    expect(window.location.search).not.toContain("focus=");
    fireEvent.click(chevron);
    expect(details).not.toBeVisible();
  });

  it("does not measure distances from a stale price", async () => {
    fetchHoldingsBrief.mockResolvedValue({
      status: "live", freshness: { stale: true, price_feed_stale: true },
      snapshot: { created_ts: 1, entries: [{ symbol: "DIP", available: true, stop_trigger: 90, first_trim: 120, feed_state: "STALE_FEED", price: 85 }] },
    });
    await show([holding("DIP", 96, 400)]);
    expect(await screen.findByText(/Price feed is stale/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "DIP details" }));
    expect(screen.getByText("Reward vs risk").nextSibling).toHaveTextContent("Unavailable");
    expect(screen.getByText("Stop level").nextSibling).toHaveTextContent(/^\$90\.00$/);
  });
});
