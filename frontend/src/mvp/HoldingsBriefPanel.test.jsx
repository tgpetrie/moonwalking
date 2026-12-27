import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import HoldingsBriefPanel from "./HoldingsBriefPanel.jsx";
import { fetchHoldingsBrief, PortfolioApiError, sendHoldingsBriefTest } from "./portfolioApi.js";

vi.mock("./portfolioApi.js", () => {
  class PortfolioApiError extends Error {
    constructor(message, status) {
      super(message);
      this.status = status;
    }
  }
  return { PortfolioApiError, fetchHoldingsBrief: vi.fn(), sendHoldingsBriefTest: vi.fn() };
});

const BRIEF = {
  status: "live",
  snapshot: {
    created_ts: 1_800_000_000,
    entries: [
      {
        symbol: "SOL",
        available: true,
        price: 96,
        stop_trigger: 95,
        stop_limit: 94.05,
        stop_distance_pct: -1.04,
        first_trim: 110,
        trim_distance_pct: 14.58,
        support_low: 93.1,
        support_high: 95.95,
        value_usd: 9600,
        share_pct: 48,
        tier: "large",
        on_watchlist: true,
      },
      {
        symbol: "ETH",
        available: false,
        price: 3000,
        reason: "Not enough completed candle history yet.",
        value_usd: 300,
        share_pct: 1.5,
        tier: "small",
        on_watchlist: false,
      },
    ],
  },
  recent_changes: [
    { created_ts: 1_800_000_000, delivery: "sent", items: [{ kind: "near_stop", symbol: "SOL", text: "SOL 96.00 is 1.0% above its stop 95.00" }] },
  ],
  recent_alerts: [
    { ts: 1_800_000_100, symbol: "SOL", kind: "near_stop", tier: "large", urgent: true, text: "SOL is 1.0% above its stop", delivery: "sent" },
  ],
  next_run_ts: 1_800_001_800,
  freshness: { stale: false, brief_stale: false, price_feed_stale: false, brief_age_seconds: 720, price_feed_age_seconds: 5 },
  thresholds: { near_stop_pct: { large: 3, medium: 1.5 } },
  delivery: { channel: "telegram", configured: true, chat_last4: "4321", minor_sent_last_24h: 1, max_minor_per_day: 10, missing: [] },
};

describe("HoldingsBriefPanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("shows sell levels, flags a coin near its stop, and lists recent changes", async () => {
    fetchHoldingsBrief.mockResolvedValue(BRIEF);
    render(<HoldingsBriefPanel />);

    const solRow = (await screen.findByRole("rowheader", { name: "SOL" })).closest("tr");
    expect(solRow).toHaveClass("is-near");
    expect(within(solRow).getByText("95.00")).toBeInTheDocument();
    expect(within(solRow).getByText("110.00")).toBeInTheDocument();
    expect(within(solRow).getByText("-1.0%")).toBeInTheDocument();

    const ethRow = screen.getByRole("rowheader", { name: "ETH" }).closest("tr");
    expect(within(ethRow).getByText(/not enough completed candle history/i)).toBeInTheDocument();

    expect(within(solRow).getByText(/\$9,600 · 48%/)).toBeInTheDocument();
    expect(within(solRow).getByText("Large")).toBeInTheDocument();

    expect(screen.getByText(/SOL 96.00 is 1.0% above its stop/)).toBeInTheDocument();
    expect(screen.getByText("is 1.0% above its stop", { exact: false, selector: ".mw-holdings-brief__alerts span" }).closest("li")).toHaveClass("is-urgent");
    expect(screen.getByText(/Telegram on · …4321 · 1\/10 minor today/)).toBeInTheDocument();
    expect(screen.getByText(/not proven to predict anything/i)).toBeInTheDocument();
  });

  it("names a passed stop and prints only a new stop and limit under the price", async () => {
    const aurora = {
      ...BRIEF.snapshot.entries[0], symbol: "AURORA", price: 0.025757, stop_trigger: 0.026309, stop_limit: 0.025914, stop_distance_pct: 2.14,
      deep_structure_floor: 0.023575, hourly_atr: 0.0003, atr_48h: 0.00035, quantity: 1000, tier: "small", price_increment: "0.000001",
      volume_24h_usd: 90000, feed_state: "LIVE",
    };
    const rowFor = async (entry) => {
      fetchHoldingsBrief.mockResolvedValue({ ...BRIEF, snapshot: { ...BRIEF.snapshot, entries: [entry] } });
      const { unmount } = render(<HoldingsBriefPanel />);
      const text = (await screen.findByRole("rowheader", { name: /AURORA/ })).closest("tr").textContent;
      unmount();
      return text;
    };
    const live = await rowFor(aurora);
    expect(live).toContain("0.024882Stop already breached ($0.026309 passed)");
    expect(live).toContain("0.024508-3.4%");
    expect(live).not.toContain("0.0259");
    // Against an old price the breach is still named, but no level is offered.
    expect(await rowFor({ ...aurora, feed_state: "STALE_FEED" })).toContain("—Stop already breached ($0.026309 passed)");
  });

  it("shows how old the brief is and does not dim fresh data", async () => {
    fetchHoldingsBrief.mockResolvedValue(BRIEF);
    const { container } = render(<HoldingsBriefPanel />);
    expect(await screen.findByText(/Brief as of .* · 12 min ago · next/)).toBeInTheDocument();
    expect(container.querySelector(".mw-holdings-brief")).not.toHaveClass("is-stale");
    expect(screen.queryByText("Stale")).not.toBeInTheDocument();
  });

  it("dims values and says why when the data goes stale", async () => {
    fetchHoldingsBrief.mockResolvedValue({
      ...BRIEF,
      freshness: { stale: true, brief_stale: true, price_feed_stale: true, brief_age_seconds: 7200, price_feed_age_seconds: 600 },
    });
    const { container } = render(<HoldingsBriefPanel />);
    expect(await screen.findByText("Stale")).toBeInTheDocument();
    expect(container.querySelector(".mw-holdings-brief")).toHaveClass("is-stale");
    const note = screen.getByRole("status");
    expect(note).toHaveTextContent(/later runs were missed/);
    expect(note).toHaveTextContent(/live price feed last updated 10 min ago/);
  });

  it("hides itself for anyone but the owner", async () => {
    fetchHoldingsBrief.mockRejectedValue(new PortfolioApiError("forbidden", 403));
    const { container } = render(<HoldingsBriefPanel />);
    await waitFor(() => expect(container).toBeEmptyDOMElement());
  });

  it("does not flag a small position near its stop", async () => {
    const small = { ...BRIEF.snapshot.entries[0], tier: "small" };
    fetchHoldingsBrief.mockResolvedValue({ ...BRIEF, snapshot: { ...BRIEF.snapshot, entries: [small] } });
    render(<HoldingsBriefPanel />);
    const row = (await screen.findByRole("rowheader", { name: "SOL" })).closest("tr");
    expect(row).not.toHaveClass("is-near");
  });

  it("filters to watchlist coins", async () => {
    fetchHoldingsBrief.mockResolvedValue(BRIEF);
    render(<HoldingsBriefPanel />);
    expect(await screen.findByRole("rowheader", { name: "ETH" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "On my watchlist (1)" }));
    expect(screen.queryByRole("rowheader", { name: "ETH" })).not.toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "SOL" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "On my watchlist (1)" })).toHaveAttribute("aria-pressed", "true");
  });

  it("says when Telegram is not set up and offers no test button", async () => {
    fetchHoldingsBrief.mockResolvedValue({
      ...BRIEF,
      delivery: { configured: false, missing: ["MW_TELEGRAM_BOT_TOKEN"], minor_sent_last_24h: 0, max_minor_per_day: 10 },
    });
    render(<HoldingsBriefPanel />);
    expect(await screen.findByText("Telegram not set up")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /send test message/i })).not.toBeInTheDocument();
  });

  it("sends a test message and reports the result", async () => {
    fetchHoldingsBrief.mockResolvedValue(BRIEF);
    sendHoldingsBriefTest.mockResolvedValue({ ok: true, detail: "sent" });
    render(<HoldingsBriefPanel />);
    fireEvent.click(await screen.findByRole("button", { name: /send test message/i }));
    expect(await screen.findByText(/Test message sent/)).toBeInTheDocument();
    expect(sendHoldingsBriefTest).toHaveBeenCalledTimes(1);
  });

  it("explains an empty brief", async () => {
    fetchHoldingsBrief.mockResolvedValue({ ...BRIEF, snapshot: { created_ts: 1, entries: [] }, recent_changes: [], recent_alerts: [] });
    render(<HoldingsBriefPanel />);
    expect(await screen.findByText(/No coin holdings found in Coinbase/)).toBeInTheDocument();
  });
});

describe("alert history", () => {
  const now = 1_800_000_000;
  const alert = (symbol, ts, text = `${symbol} fell 6.0% in 15 min`) => ({ ts, symbol, kind: "sharp_drop", urgent: false, text });
  const held = (symbol, value, open_orders = []) => ({
    symbol, quantity: 10, price_usd: value / 10, market_value_usd: value, orders_known: true, open_orders,
  });
  const setup = async (alerts, controls = { quiet: false, until: 0 }) => {
    fetchHoldingsBrief.mockResolvedValue({ ...BRIEF, freshness: { stale: false, server_now: now }, recent_alerts: alerts });
    const onOpenCoin = vi.fn();
    render(<HoldingsBriefPanel controls={controls} onOpenCoin={onOpenCoin}
      holdings={[held("ZEC", 1000, [{ product_id: "ZEC-USD", protects_downside: true, stop_price: 90 }]), held("RSC", 0.4)]} />);
    await screen.findByText("Alert history");
    return onOpenCoin;
  };
  const alerts = [alert("ZEC", now - 60), alert("RSC", now - 120), alert("MORPHO", now - 180)];

  it("opens the coin from any row, held or not, and from the headline without unfolding", async () => {
    const onOpenCoin = await setup(alerts);
    const list = document.querySelector(".mw-holdings-brief__alerts");
    fireEvent.click(within(list).getByRole("button", { name: /ZEC fell/, hidden: true }));
    fireEvent.click(within(list).getByRole("button", { name: /MORPHO fell/, hidden: true }));
    const summary = document.querySelector(".desk-log > summary");
    const headline = within(summary).getByRole("button", { name: /ZEC fell/ });
    expect(headline.querySelector("b")).toHaveTextContent(/^ZEC$/);
    expect(fireEvent.click(headline)).toBe(false);
    expect(onOpenCoin.mock.calls).toEqual([["ZEC"], ["MORPHO"], ["ZEC"]]);
  });

  it("links each row to its Coinbase book without opening the coin", async () => {
    const onOpenCoin = await setup(alerts);
    const link = (symbol) => screen.getByRole("link", { name: `Open ${symbol} on Coinbase`, hidden: true });
    expect(link("ZEC")).toHaveAttribute("href", "https://www.coinbase.com/advanced-trade/spot/ZEC-USD");
    expect(link("MORPHO")).toHaveAttribute("href", "https://www.coinbase.com/advanced-trade/spot/MORPHO-USDC");
    expect(link("ZEC").closest("button")).toBeNull();
    fireEvent.click(link("ZEC"));
    expect(onOpenCoin).not.toHaveBeenCalled();
  });

  it("hides dust until asked, and leaves it out of the count", async () => {
    const onOpenCoin = await setup(alerts.slice(1));
    expect(document.querySelector(".desk-log > summary")).toHaveTextContent("1 earlier in History");
    const toggle = screen.getByRole("button", { name: "Hide dust (1)", hidden: true });
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: /RSC fell/, hidden: true })).toBeNull();
    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole("button", { name: /RSC fell/, hidden: true }));
    expect(onOpenCoin).toHaveBeenCalledWith("RSC");
  });

  it("lists market movers, held or not, without headlining them", async () => {
    const mover = (symbol) => ({ ...alert(symbol, now - 30, `${symbol} is up 58.0% in 24 hours`), kind: "market_mover" });
    const onOpenCoin = await setup([mover("META"), mover("RSC")]);
    const summary = document.querySelector(".desk-log > summary");
    expect(summary).toHaveTextContent("Live alerts · 0None active for your holdings · 2 earlier in History");
    const row = screen.getByRole("button", { name: /META is up 58.0% in 24 hours/, hidden: true });
    expect(row).toHaveTextContent("Market mover · just now");
    fireEvent.click(row);
    expect(onOpenCoin).toHaveBeenCalledWith("META");
    // News about a coin held as dust is still news.
    expect(screen.getByRole("button", { name: /RSC is up/, hidden: true })).toBeInTheDocument();
  });

  it("keeps a snoozed banner as plain text", async () => {
    await setup(alerts, { quiet: false, until: Date.now() + 60_000 });
    const summary = document.querySelector(".desk-log > summary");
    expect(summary).toHaveTextContent("Summary snoozed");
    expect(within(summary).queryByRole("button")).toBeNull();
  });
});

it("keeps loaded levels through a missed refresh and marks them offline after a minute", async () => {
  vi.useFakeTimers();
  try {
    fetchHoldingsBrief.mockReset();
    fetchHoldingsBrief.mockResolvedValueOnce(BRIEF).mockRejectedValue(new Error("Failed to fetch"));
    let brief = null;
    const onBrief = vi.fn((next) => { brief = typeof next === "function" ? next(brief) : next; });
    render(<HoldingsBriefPanel onBrief={onBrief} />);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(brief).toBe(BRIEF);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(brief).toMatchObject({ offline: true, snapshot: BRIEF.snapshot });
  } finally {
    vi.useRealTimers();
  }
});
