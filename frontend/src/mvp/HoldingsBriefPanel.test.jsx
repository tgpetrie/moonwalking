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
      },
      { symbol: "ETH", available: false, price: 3000, reason: "Not enough completed candle history yet." },
    ],
  },
  recent_changes: [
    { created_ts: 1_800_000_000, delivery: "sent", items: [{ kind: "near_stop", symbol: "SOL", text: "SOL 96.00 is 1.0% above its stop 95.00" }] },
  ],
  next_run_ts: 1_800_001_800,
  freshness: { stale: false, brief_stale: false, price_feed_stale: false, brief_age_seconds: 720, price_feed_age_seconds: 5 },
  thresholds: { near_pct: 2, move_pct: 1 },
  delivery: { configured: true, recipient_last4: "0199", sent_last_24h: 1, max_per_day: 6, missing: [] },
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

    expect(screen.getByText(/SOL 96.00 is 1.0% above its stop/)).toBeInTheDocument();
    expect(screen.getByText(/WhatsApp on · …0199 · 1\/6 today/)).toBeInTheDocument();
    expect(screen.getByText(/not proven to predict anything/i)).toBeInTheDocument();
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

  it("says when WhatsApp is not set up and offers no test button", async () => {
    fetchHoldingsBrief.mockResolvedValue({
      ...BRIEF,
      delivery: { configured: false, missing: ["MW_WHATSAPP_ACCESS_TOKEN"], sent_last_24h: 0, max_per_day: 6 },
    });
    render(<HoldingsBriefPanel />);
    expect(await screen.findByText("WhatsApp not set up")).toBeInTheDocument();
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
    fetchHoldingsBrief.mockResolvedValue({ ...BRIEF, snapshot: { created_ts: 1, entries: [] }, recent_changes: [] });
    render(<HoldingsBriefPanel />);
    expect(await screen.findByText(/None of your watchlist coins are in your Coinbase holdings/)).toBeInTheDocument();
  });
});
