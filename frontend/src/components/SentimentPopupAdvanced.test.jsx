import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, it, expect, vi } from "vitest";
import PaperExecutionControls from "./PaperExecutionControls.jsx";
import { fetchData } from "../api";
import { useData } from "../context/DataContext";
import SentimentPopupAdvanced, { DEFAULT_CHART_HORIZON, RiskLevelsPanel } from "./SentimentPopupAdvanced";
import ChartReadPanel from "./ChartReadPanel.jsx";

// Keep the popup's broad dependency surface deterministic for the rendered
// popup regressions below.
vi.mock("../context/DataContext", () => ({ useData: vi.fn(() => ({})) }));
vi.mock("../hooks/useMarketHeat", () => ({ useMarketHeat: () => ({ refresh: () => {} }) }));
vi.mock("../api", () => ({ API_ENDPOINTS: {}, fetchData: vi.fn() }));
vi.mock("../utils/coinHistoryCache", async (importOriginal) => ({
  ...(await importOriginal()),
  getCoinEvents: vi.fn(() => []),
}));
vi.mock("../utils/marketPressure", () => ({ getMarketPressure: vi.fn() }));
vi.mock("./CoinPositioning.jsx", () => ({ default: () => null }));
vi.mock("./AlertsTab", () => ({ default: () => null }));
vi.mock("./ChartReadPanel.jsx", () => ({ default: vi.fn(() => null) }));
vi.mock("../config/api.js", () => ({ getBackendBase: () => "" }));

describe("owner controls", () => {
  it("keeps operational errors visible rather than treating them as anonymous access", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: false, status: 500, json: async () => ({ error: "Paper store unavailable" }),
    }));
    try {
      render(<PaperExecutionControls collapsible />);
      expect(await screen.findByRole("alert")).toHaveTextContent("Paper store unavailable");
    } finally { vi.unstubAllGlobals(); }
  });

  it.each([401, 403])("hides paper boilerplate on HTTP %s", async (status) => {
    const fetch = vi.fn().mockResolvedValue({ ok: false, status, json: async () => ({ error: "Not authenticated" }) });
    vi.stubGlobal("fetch", fetch);
    try {
      render(<PaperExecutionControls collapsible />);
      await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
      expect(screen.queryByText("Paper execution")).not.toBeInTheDocument();
      expect(screen.queryByText("Owner paper controls")).not.toBeInTheDocument();
      expect(screen.queryByText("Not authenticated")).not.toBeInTheDocument();
    } finally { vi.unstubAllGlobals(); }
  });
});

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

const RISK_LEVELS = {
  status: "live",
  plan: {
    available: true,
    current_price: 100,
    top_signal: {
      label: "Top watch",
      tone: "caution",
      score: 4,
      action: "Watch for rejection before adding risk.",
      reasons: ["Price is in the top 15% of its recent candle range."],
    },
    stop: {
      trigger_price: 94.6,
      limit_price: 94.2,
      invalidation_price: 95,
      distance_pct: -5.4,
      risk_band: "standard",
      why: ["Recent structural support is $95."],
      execution_warning: "A fast gap can pass the limit without a fill.",
    },
    profit: {
      first_trim_price: 112,
      reward_pct: 12,
      reward_risk_ratio: 2.22,
    },
    support_zone: {
      low: 94.8,
      high: 95.5,
      why: "Require a hold or reclaim.",
    },
    market_structure: {
      resistance: 112,
      atr: 2,
      range_position_pct: 90,
      window_hours: 50,
    },
    methodology: { disclosure: "Descriptive decision support, not an order." },
  },
  history: {
    total_plans: 3,
    open_plans: 1,
    outcomes: { target_first: 1, stop_first: 1, expired: 0 },
    disclosure: "Raw boundary counts only.",
    history: [],
  },
};

describe("RiskLevelsPanel", () => {
  it("clearly separates the stop trigger, limit, invalidation, and trim area", () => {
    render(<RiskLevelsPanel data={RISK_LEVELS} />);

    expect(screen.getByText("Top watch")).toBeInTheDocument();
    expect(screen.getByText("Stop trigger")).toBeInTheDocument();
    expect(screen.getByText("Sell limit (uncalibrated)")).toBeInTheDocument();
    expect(screen.queryByText("Sell limit", { exact: true })).not.toBeInTheDocument();
    expect(screen.getByText("Structure invalidates")).toBeInTheDocument();
    expect(screen.getByText("First trim area")).toBeInTheDocument();
    expect(screen.getByText(/fast gap can pass the limit/i)).toBeInTheDocument();
  });

  it("shows raw plan history counts without inventing a success rate", () => {
    render(<RiskLevelsPanel data={RISK_LEVELS} />);

    expect(screen.getByText("3 recorded plans")).toBeInTheDocument();
    expect(screen.getByText("Target first")).toBeInTheDocument();
    expect(screen.getByText("Stop first")).toBeInTheDocument();
    expect(screen.queryByText(/win rate/i)).not.toBeInTheDocument();
  });
});

describe("SentimentPopupAdvanced - missing price changes", () => {
  it("says a change is unavailable instead of printing 0.00%", async () => {
    vi.mocked(useData).mockReturnValue({});
    vi.mocked(fetchData).mockImplementation(async (endpoint) => (String(endpoint).includes("/api/insights/")
      ? { symbol: "QNT", price: 117.87, change_1m: null, change_3m: null, change_1h: 0.4, volume_change_1h: null } : null));
    const { container } = render(<SentimentPopupAdvanced isOpen onClose={vi.fn()} symbol="QNT" />);
    expect(await screen.findByTestId("coin-identity-change")).toHaveTextContent("+0.400% 1H");
    // The moves that are not known are left out, not shown as zero.
    expect(screen.getByTestId("coin-strip-facts").textContent).toBe("1h +0.400%");
    expect(container).not.toHaveTextContent("0.00% 1M");
  });
});

describe("SentimentPopupAdvanced - Track Record", () => {
  const record = () => screen.getByRole("region", { name: "Track Record" });
  const asked = (symbol) => vi.mocked(fetchData).mock.calls
    .filter(([url]) => url === `/api/coin-history/${symbol}`).length;
  const signals = {
    status: "live",
    market_period_minutes: 120,
    older_signals_left_out: false,
    recent_signals: [{
      words: "Strong selling, several signs agree", running: false, count: 1,
      first_ts: 1_800_000_000, last_ts: 1_800_000_000,
      price: 1234.5, move_pct: -1.5, high_pct: 0.25, low_pct: -2,
    }],
  };

  afterEach(() => {
    vi.mocked(fetchData).mockReset();
  });

  it("lists the coin's signals, and asks again when the window is refreshed", async () => {
    vi.mocked(fetchData).mockImplementation(async (url) => (String(url).includes("/coin-history/") ? signals : null));
    render(<SentimentPopupAdvanced isOpen onClose={vi.fn()} symbol="BTC" />);

    expect(await within(record()).findByText("Strong selling, several signs agree")).toBeInTheDocument();
    expect(within(record()).getByText("$1,234.5")).toBeInTheDocument();
    expect(asked("BTC")).toBe(1);

    fireEvent.click(screen.getByRole("button", { name: "Refresh data" }));
    await waitFor(() => expect(asked("BTC")).toBe(2));
    expect(within(record()).getByText("Strong selling, several signs agree")).toBeInTheDocument();
  });

  it("never shows one coin's signals under another", async () => {
    vi.mocked(fetchData).mockImplementation((url) => {
      if (url === "/api/coin-history/BTC") return Promise.resolve(signals);
      if (url === "/api/coin-history/SOL") return new Promise(() => {});
      return Promise.resolve(null);
    });
    const { rerender } = render(<SentimentPopupAdvanced isOpen onClose={vi.fn()} symbol="BTC" />);
    expect(await within(record()).findByText("Strong selling, several signs agree")).toBeInTheDocument();

    rerender(<SentimentPopupAdvanced isOpen onClose={vi.fn()} symbol="SOL" />);
    await waitFor(() => expect(asked("SOL")).toBe(1));
    expect(within(record()).getByText("Loading track record…")).toBeInTheDocument();
    expect(within(record()).queryByText("Strong selling, several signs agree")).not.toBeInTheDocument();
  });
});

describe("SentimentPopupAdvanced - rendered semantic consistency", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.mocked(useData).mockReset();
    vi.mocked(useData).mockReturnValue({});
    vi.mocked(fetchData).mockReset();
  });

  it.each(["America/New_York", undefined])("sets the TradingView time zone from the browser (%s)", async (timeZone) => {
    vi.spyOn(Intl.DateTimeFormat.prototype, "resolvedOptions").mockReturnValue({ timeZone });
    vi.mocked(fetchData).mockResolvedValue(null);
    await act(async () => {
      render(<SentimentPopupAdvanced isOpen onClose={vi.fn()} symbol="SOL" />);
    });
    const src = screen.getByTitle("SOL chart").getAttribute("src");
    expect(new URL(src).searchParams.get("timezone")).toBe(timeZone || "America/Los_Angeles");
  });

  it("opens RENDER's exact USD spot page from the modal Trade link", () => {
    vi.mocked(useData).mockReturnValue({});
    vi.mocked(fetchData).mockResolvedValue(null);
    render(<SentimentPopupAdvanced isOpen onClose={vi.fn()} symbol="RENDER" />);
    const link = screen.getByRole("link", { name: "Trade RENDER on Coinbase Advanced" });
    expect(link).toHaveAttribute("href", "https://www.coinbase.com/advanced-trade/spot/RENDER-USD");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("opens the dossier chart on the multi-year cycle and never loses it when switching views", async () => {
    vi.mocked(useData).mockReturnValue({});
    vi.mocked(ChartReadPanel).mockClear();
    const anatomy = { available: true, pivots: [], accumulation_base: { floor: 10, ceiling: 25 } };
    const reads = {
      cycle: { horizon: "cycle", multiyear_cycle_anatomy: anatomy },
      swing: { horizon: "swing", wave_analysis: { available: false } },
      short: { horizon: "short" },
    };
    vi.mocked(fetchData).mockImplementation(async (endpoint) => {
      const url = String(endpoint);
      if (!url.includes("/api/chart-read/")) return null;
      return reads[url.match(/horizon=(\w+)/)?.[1] || "swing"];
    });
    const chartCalls = () => vi.mocked(fetchData).mock.calls.map(([url]) => String(url)).filter((url) => url.includes("/api/chart-read/"));
    const props = () => vi.mocked(ChartReadPanel).mock.calls.at(-1)[0];

    render(<SentimentPopupAdvanced isOpen onClose={vi.fn()} symbol="SOL" />);
    expect(DEFAULT_CHART_HORIZON).toBe("cycle");
    expect(props().horizon).toBe("cycle");
    // The cycle view is asked for first; the swing read loads beside it.
    expect(chartCalls()[0]).toBe("/api/chart-read/SOL?horizon=cycle");
    expect(chartCalls()).toContain("/api/chart-read/SOL");
    await waitFor(() => expect(props().data).toBe(reads.cycle));
    expect(props().loading).toBe(false);

    // Switching keeps the last read on screen while the next one loads...
    act(() => props().onHorizonChange("short"));
    expect(props().horizon).toBe("short");
    expect(props().loading).toBe(true);
    expect(props().data).toBe(reads.cycle);
    // ...and every view carries the cycle anatomy for the multi-year levels.
    await waitFor(() => expect(props().data).toBe(reads.short));
    expect(props().cycleAnatomy).toBe(anatomy);

    // Back to a cached view: instant, no second request.
    act(() => props().onHorizonChange("cycle"));
    expect(props().data).toBe(reads.cycle);
    expect(props().loading).toBe(false);
    expect(chartCalls().filter((url) => url.endsWith("horizon=cycle"))).toHaveLength(1);
    expect(chartCalls().filter((url) => url === "/api/chart-read/SOL")).toHaveLength(1);
  });
  it("keeps Reversal Risk negative when positive 3m tape activates bullish fallbacks", async () => {
    const nowMs = 1_800_000_000_000;
    vi.spyOn(Date, "now").mockReturnValue(nowMs);

    vi.mocked(useData).mockReturnValue({
      activeAlerts: [
        {
          id: "btc-social-divergence",
          symbol: "BTC-USD",
          type_key: "social_divergence",
          severity: "high",
          ts_ms: nowMs - 30_000,
          expires_at: new Date(nowMs + 5 * 60_000).toISOString(),
          evidence: {
            pct_3m: 2.4,
            volume_change_1h_pct: -20,
            streak: 4,
          },
        },
        {
          id: "btc-breadth-thrust",
          symbol: "BTC-USD",
          type_key: "breadth_thrust",
          severity: "info",
          ts_ms: nowMs - 20_000,
          expires_at: new Date(nowMs + 5 * 60_000).toISOString(),
          evidence: { pct_1m: 0.1 },
        },
        {
          id: "btc-breakout",
          symbol: "BTC-USD",
          type_key: "breakout",
          severity: "info",
          ts_ms: nowMs - 40_000,
          expires_at: new Date(nowMs + 5 * 60_000).toISOString(),
          evidence: { pct_1m: 0.1 },
        },
      ],
      alertsRecent: [],
      connectionStatus: "LIVE",
      gainers_1m: [{ symbol: "BTC-USD", rank: 1 }],
      gainers_3m: [{ symbol: "BTC-USD", rank: 1 }],
      losers_3m: [],
      liveRankings: [{
        symbol: "BTC-USD",
        live_rank: 1,
        universe_size: 100,
        live_score: 88,
        data_quality: 100,
        observed_inputs: 6,
        expected_inputs: 6,
      }],
    });
    vi.mocked(fetchData).mockImplementation(async (endpoint) => {
      if (String(endpoint).includes("/api/insights/")) {
        return {
          symbol: "BTC",
          change_1m: 0.8,
          change_3m: 2.4,
          change_1h: 4.1,
          volume_change_1h: 20,
          updated_at: nowMs,
        };
      }
      if (String(endpoint).includes("/api/positioning/")) return { available: false };
      return null;
    });

    render(
      <SentimentPopupAdvanced
        isOpen
        onClose={vi.fn()}
        symbol="BTC"
      />
    );

    // One verdict, with its reason, ahead of the chart.
    await waitFor(() => expect(screen.getByTestId("coin-verdict")).toHaveTextContent("Stay clear"));
    const headline = screen.getByTestId("coin-strip-headline");
    expect(headline).toHaveTextContent("A reversal warning is on, even though the price is ticking up.");
    expect(screen.getByTestId("coin-strip-next")).toHaveTextContent("The warning has to clear.");
    const hero = screen.getByTestId("coin-chart-hero");
    expect(hero.closest("details")).toBeNull();
    expect(screen.getByTestId("coin-strip").compareDocumentPosition(hero) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    // The reasons are still there, under "See the evidence".
    const posture = screen.getByTestId("coin-tape-posture");
    expect(posture.closest("details")).not.toBeNull();
    expect(within(posture).getByRole("heading", { name: "Why it says Stay clear" })).toBeInTheDocument();
    expect(within(posture).getByText("What blocks it")).toBeInTheDocument();
    expect(within(posture).getByText("Reversal risk pattern is still active.")).toBeInTheDocument();

    // Nothing else in the window gives a second answer.
    expect(screen.queryByRole("region", { name: "Composite Conviction Score" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("coin-header-conviction")).not.toBeInTheDocument();
    for (const gone of ["Pulse evidence", "Action Bias", "Quick Buy Read", "BUY WATCH", "Conviction", "TAPE UP", "Priority", "Setup", "REVERSAL RISK"]) {
      expect(screen.queryByText(gone)).not.toBeInTheDocument();
    }
    expect(screen.getByRole("heading", { level: 1, name: "BTC" })).toBeInTheDocument();
    expect(screen.getByTestId("coin-identity").closest(".header-left")).not.toBeNull();
  });
});
