import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { renderToString } from "react-dom/server";

const mockDashboard = vi.hoisted(() => ({ overrides: {} }));

vi.mock("../hooks/useDashboardData", () => ({
  useDashboardData: () => ({
    gainers1m: [],
    gainers3m: [],
    losers3m: [],
    bannerVolume1h: [],
    bannerPrice1h: [],
    alerts: [],
    loading: false,
    error: null,
    lastUpdated: "2026-08-12T12:00:00.000Z",
    fatal: false,
    coverage: {},
    warming: false,
    warming3m: false,
    staleSeconds: 0,
    partial: false,
    lastGoodTs: null,
    alertsMeta: { market_pressure: { index: 72 } },
    liveRankings: [],
    boardOutcomes: { boards: {} },
    lastFetchTs: Date.now(),
    threeMinPublishedAt: { gainers: Date.now(), losers: Date.now() },
    ...mockDashboard.overrides,
  }),
}));

vi.mock("../context/WatchlistContext.jsx", () => ({
  useWatchlist: () => ({ items: [{ symbol: "RENDER" }, { symbol: "FET" }], toggle: vi.fn() }),
}));

vi.mock("../hooks/useMacroCycleScan.js", () => ({
  useMacroCycleScan: () => ({ scan: null, loading: false, error: null }),
}));

vi.mock("./IndustryPulse.jsx", () => ({
  default: ({ symbols, onInfo }) => (
    <div data-testid="industry-pulse-mount" data-symbols={symbols.join(",")} data-clickable={typeof onInfo === "function" ? "yes" : "no"} />
  ),
}));

vi.mock("./VolumeBannerScroll.jsx", () => ({ default: () => null }));
vi.mock("./TopBannerScroll.jsx", () => ({ default: () => null }));
vi.mock("./SentimentPopupAdvanced.jsx", () => ({ default: () => null }));
vi.mock("./AlertsPanelGlobal.jsx", () => ({ default: () => null }));
vi.mock("./AnomalyStream.jsx", () => ({
  default: ({ heldSymbols = [], watchSymbols = [] }) => (
    <div data-testid="anomaly-stream-mount" data-held={heldSymbols.join(",")} data-watch={watchSymbols.join(",")} />
  ),
}));
const { HELD } = vi.hoisted(() => ({ HELD: new Set(["ATOM", "LTC"]) }));
vi.mock("./alerts/useHoldingSymbols.js", () => ({ default: () => HELD }));
vi.mock("./AlertsDock.jsx", () => ({ default: () => null }));
vi.mock("./AskBhabitPanel.jsx", () => ({ default: () => null }));
vi.mock("./BoardWrapper.jsx", () => ({ default: ({ children }) => children }));
vi.mock("./GainersTable1Min.jsx", () => ({
  default: ({ frozen }) => <div data-testid="ignition-rows" data-frozen={frozen} />,
}));
vi.mock("./GainersTable3Min.jsx", () => ({
  default: ({ frozen }) => <div data-testid="gainers-rows" data-frozen={frozen} />,
}));
vi.mock("./LosersTable3Min.jsx", () => ({
  default: ({ frozen }) => <div data-testid="losers-rows" data-frozen={frozen} />,
}));
vi.mock("./WatchlistPanel.jsx", () => ({ default: () => null }));
vi.mock("./LiveLeaderboard.jsx", () => ({ default: () => null }));
vi.mock("./MarketSignalCard.jsx", () => ({
  default: () => <div>Unsupported market verdict</div>,
}));

import DashboardShell from "./DashboardShell.jsx";

describe("DashboardShell market status", () => {
  it("keeps measured market pressure without rendering the unsupported market verdict", () => {
    render(<DashboardShell />);

    expect(screen.getByTitle("Market Pressure: 72")).toHaveTextContent("HOT 72");
    expect(screen.queryByText("Unsupported market verdict")).not.toBeInTheDocument();
  });

  it.each([[61, "WARM"], [60, "NEUTRAL"], [50, "NEUTRAL"], [41, "NEUTRAL"], [40, "COOL"]])(
    "says a pressure of %i is %s", (index, word) => {
      mockDashboard.overrides = { alertsMeta: { market_pressure: { index } } };
      render(<DashboardShell />);
      expect(screen.getByTitle(`Market Pressure: ${index}`)).toHaveTextContent(`${word} ${index}`);
      mockDashboard.overrides = {};
    },
  );

  it("calls the top of the live ranking extended, unproven", () => {
    mockDashboard.overrides = { liveRankings: [{
      symbol: "AAA", live_rank: 1, universe_size: 300, live_score: 84, live_label: "Leading",
      observed_inputs: 6, expected_inputs: 6, live_reasons: [],
    }] };
    render(<DashboardShell />);
    fireEvent.click(screen.getByRole("button", { name: "Cycle Atlas & Pulse" }));
    const coin = screen.getByRole("button", { name: /AAA/ });
    expect(coin).toHaveTextContent("Extended, unproven");
    expect(coin.title).toContain("84/100 Extended, unproven");
    expect(screen.queryByText("Leading")).not.toBeInTheDocument();
    mockDashboard.overrides = {};
  });
});

describe("DashboardShell brand alignment", () => {
  it("brands the page once, in the header, with the moon-rabbit mark and wordmark", () => {
    const { container } = render(<DashboardShell />);

    // The header carries the brand, so there is no second, centred hero lockup.
    expect(container.querySelector(".bh-brand-hero")).toBeNull();
    expect(screen.queryByRole("img", { name: "BHABIT" })).not.toBeInTheDocument();

    const brand = screen.getByRole("link", { name: "BHABIT home" });
    const [mark, wordmark] = brand.querySelectorAll("img");
    expect(mark.getAttribute("src")).toMatch(/moon-rabbit-mark.*\.svg/);
    expect(wordmark.getAttribute("src")).toMatch(/bhabit-wordmark.*\.svg/);
    // The Aug 9 tagline stacks under the wordmark, inside the same link.
    const tagline = brand.querySelector(".bh-brand__lockup > .bh-brand__tagline");
    expect(tagline).toHaveTextContent("Profit Buying Impulse");
    expect(tagline.previousElementSibling).toBe(wordmark);
    expect(container.querySelector('img[src*="bhabit-logo"], img[src$=".png"]')).toBeNull();
  });

  it("puts the workspace views and desk pages in one top navigation row", () => {
    render(<DashboardShell />);

    const header = screen.getByRole("banner");
    const views = screen.getByRole("navigation", { name: "Workspace views" });
    const desk = screen.getByRole("navigation", { name: "Desk pages" });
    expect(header).toContainElement(views);
    expect(header).toContainElement(desk);
    expect(views).toHaveClass("bh-utabs");
    expect(desk).toHaveClass("bh-utabs");
    expect(views.parentElement).toBe(desk.parentElement);
    expect(views.nextElementSibling).toHaveClass("bh-topnav__divider");

    expect(Array.from(views.querySelectorAll("button"), (b) => b.textContent)).toEqual([
      "Live Tape",
      "Cycle Atlas & Pulse",
    ]);
    expect(screen.getByRole("button", { name: "Live Tape" })).toHaveAttribute("aria-pressed", "true");
    expect(Array.from(desk.querySelectorAll("a"), (a) => [a.textContent, a.getAttribute("href")])).toEqual([
      ["Watchlists", "/app/watchlists"],
      ["Portfolio", "/app/portfolio"],
      ["Scorecard", "/app/scorecard"],
    ]);
    expect(document.querySelector(".board-core .bh-workspace-tabs")).toBeNull();
  });

  it("labels the assistant ASK BHABIT", async () => {
    const { default: AskBhabitPanel } = await vi.importActual("./AskBhabitPanel.jsx");
    render(<AskBhabitPanel />);

    expect(screen.getByText("ASK BHABIT")).toBeInTheDocument();
    expect(screen.queryByText(/codex/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByTitle("Ask Bhabit"));
    expect(screen.getByRole("dialog", { name: "Ask Bhabit" })).toBeInTheDocument();
  });
});

describe("DashboardShell industry pulse", () => {
  it("mounts the cycle scanner on the board with the watchlist symbols and a coin opener", () => {
    render(<DashboardShell />);

    expect(screen.queryByTestId("industry-pulse-mount")).not.toBeInTheDocument();
    expect(screen.getByText("IGNITION (1M)")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Cycle Atlas & Pulse" }));
    const pulse = screen.getByTestId("industry-pulse-mount");
    expect(pulse).toHaveAttribute("data-symbols", "RENDER,FET");
    expect(pulse).toHaveAttribute("data-clickable", "yes");
    expect(pulse.closest(".bh-rail-stack")).not.toBeNull();
    expect(screen.queryByText("IGNITION (1M)")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Live Tape" }));
    expect(screen.getByText("IGNITION (1M)")).toBeInTheDocument();
  });

  it("feeds Coinbase holdings and the watchlist into the intelligence log", () => {
    render(<DashboardShell />);

    fireEvent.click(screen.getByRole("button", { name: "Cycle Atlas & Pulse" }));
    const stream = screen.getByTestId("anomaly-stream-mount");
    expect(stream).toHaveAttribute("data-held", "ATOM,LTC");
    expect(stream).toHaveAttribute("data-watch", "RENDER,FET");
  });

  it("shows a freshness stamp on each board and keeps the pill LIVE when data is fresh", () => {
    mockDashboard.overrides = {};
    const { container } = render(<DashboardShell />);
    expect(container.querySelectorAll(".board-section-freshness")).toHaveLength(3);
    expect(container.querySelector(".bh-status-pill")).toHaveTextContent("LIVE");
  });

  it("never reads LIVE once the last successful fetch is past the offline limit", () => {
    const old = Date.now() - 65_000;
    mockDashboard.overrides = { lastFetchTs: old, threeMinPublishedAt: { gainers: old, losers: old } };
    const { container } = render(<DashboardShell />);
    expect(container.querySelector(".bh-status-pill")).toHaveTextContent("OFFLINE");
    expect(container.querySelectorAll('.bh-panel[data-freshness="offline"]')).toHaveLength(3);
    for (const id of ["ignition-rows", "gainers-rows", "losers-rows"]) {
      expect(screen.getByTestId(id)).toHaveAttribute("data-frozen", "true");
    }
    mockDashboard.overrides = {};
  });

  it("reads OFFLINE on the very first paint, before any stamp effect runs", () => {
    // Server rendering runs no effects, so this is exactly the first paint.
    const old = Date.now() - 65_000;
    mockDashboard.overrides = { lastFetchTs: old, threeMinPublishedAt: { gainers: old, losers: old } };
    const html = renderToString(<DashboardShell />);
    const pill = html.match(/bh-status-pill--(\w+)/);
    expect(pill?.[1]).toBe("offline");
    // Three panels plus the three stamps inside them.
    expect(html.match(/class="bh-panel[^"]*"[^>]*data-freshness="offline"/g)).toHaveLength(3);
    mockDashboard.overrides = {};
  });

  it("times each 3M board on its own rows, so a board with only cached rows ages", () => {
    const now = Date.now();
    mockDashboard.overrides = {
      gainers3m: [{ symbol: "SOL", price: 1 }],
      losers3m: [{ symbol: "ADA", price: 1 }],
      threeMinPublishedAt: { gainers: now, losers: now - 50_000 },
    };
    const { container, rerender } = render(<DashboardShell />);
    const panels = container.querySelectorAll(".bh-3m-grid .bh-panel");
    expect(panels[0]).toHaveAttribute("data-freshness", "live");
    expect(panels[1]).toHaveAttribute("data-freshness", "stale");
    expect(screen.getByTestId("ignition-rows")).toHaveAttribute("data-frozen", "false");
    expect(screen.getByTestId("gainers-rows")).toHaveAttribute("data-frozen", "false");
    expect(screen.getByTestId("losers-rows")).toHaveAttribute("data-frozen", "true");

    // A reconnect can pass through warming before a new board is published.
    mockDashboard.overrides.warming3m = true;
    rerender(<DashboardShell />);
    expect(panels[1]).toHaveAttribute("data-freshness", "warming");
    expect(screen.getByTestId("gainers-rows")).toHaveAttribute("data-frozen", "false");
    expect(screen.getByTestId("losers-rows")).toHaveAttribute("data-frozen", "true");

    mockDashboard.overrides.warming3m = false;
    mockDashboard.overrides.threeMinPublishedAt = { gainers: now, losers: now - 37_000 };
    rerender(<DashboardShell />);
    expect(panels[1]).toHaveAttribute("data-freshness", "delayed");
    expect(screen.getByTestId("losers-rows")).toHaveAttribute("data-frozen", "false");
    mockDashboard.overrides = {};
  });

  it("ages cached boards from the cached last-good time when no fetch has succeeded", () => {
    mockDashboard.overrides = { lastFetchTs: null, threeMinPublishedAt: { gainers: null, losers: null }, lastGoodTs: Date.now() - 90_000, gainers1m: [{ symbol: "SOL", price: 1 }] };
    const { container } = render(<DashboardShell />);
    expect(container.querySelector(".bh-status-pill")).toHaveTextContent("OFFLINE");
    mockDashboard.overrides = {};
  });

  it("does not read LIVE while a 3M board is warming", () => {
    mockDashboard.overrides = { warming3m: true };
    const { container } = render(<DashboardShell />);
    expect(container.querySelector(".bh-status-pill")).toHaveTextContent("WARMING");
    mockDashboard.overrides = {};
  });
});
