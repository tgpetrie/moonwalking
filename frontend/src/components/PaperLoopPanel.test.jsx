import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import PaperLoopPanel from "./PaperLoopPanel.jsx";

vi.mock("../config/api.js", () => ({ getBackendBase: () => "" }));

const summary = {
  status: "live",
  paper: true,
  order_submitted: false,
  enabled: true,
  mode: "autonomous",
  kill_switch: false,
  feed_running: true,
  last_tick: { at: 1800000000 },
  performance: {
    closed_trades: 2, open_positions: 1, wins: 1, win_rate: 0.5,
    net_r: -0.4, average_r: -0.2, net_usd_after_fees: -3.2, fees_usd: 1.5,
  },
  positions: [{ ticket_id: "t1", product_id: "BTC-USD", entry_price: 100, opened_ts: 1800000000, closed_ts: null }],
  decisions: [{
    id: "d1", evaluated_ts: 1800000000, verdict: "rejected", reasons: ["cooldown_active"],
    envelope: { product_id: "ETH-USD" },
  }],
};

const respond = (status, body) =>
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: status < 400, status, json: async () => body })));

afterEach(() => vi.unstubAllGlobals());

describe("PaperLoopPanel", () => {
  it("shows net results, decisions with their reasons, and positions", async () => {
    respond(200, summary);
    render(<PaperLoopPanel />);
    expect(await screen.findByText("Paper decision loop")).toBeTruthy();
    expect(screen.getByText("-0.40R")).toBeTruthy();
    expect(screen.getByText("-$3.20")).toBeTruthy();
    expect(screen.getByText("50%")).toBeTruthy();
    expect(screen.getByText("cooldown_active")).toBeTruthy();
    expect(screen.getByText("ETH")).toBeTruthy();
    expect(screen.getByText("BTC")).toBeTruthy();
    expect(screen.getByText("open")).toBeTruthy();
    expect(screen.getByText(/mode autonomous/)).toBeTruthy();
  });

  it("renders nothing for a signed-out visitor", async () => {
    respond(401, { error: "Sign in" });
    const { container } = render(<PaperLoopPanel />);
    // Let the 401 be handled before checking, so an error message would show.
    await act(async () => { await new Promise((done) => setTimeout(done, 0)); });
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(container.textContent).toBe("");
  });

  it("appears on the next poll after the visitor signs in", async () => {
    vi.useFakeTimers();
    try {
      respond(401, { error: "Sign in" });
      const { container } = render(<PaperLoopPanel />);
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      expect(container.textContent).toBe("");
      respond(200, summary);
      await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
      expect(screen.getByText("Paper decision loop")).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });

  it("warns when the loop is on but the candle feed is not running", async () => {
    respond(200, { ...summary, feed_running: false });
    render(<PaperLoopPanel />);
    expect(await screen.findByText(/candle feed not running/)).toBeTruthy();
  });
});
