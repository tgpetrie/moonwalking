import { act, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { Telemetry, feedStatus } from "./Desk.jsx";

describe("Telemetry", () => {
  it("calls a just-built portfolio answer live even though it carries age_seconds", () => {
    render(<Telemetry snapshot={{ status: "live", cache: "fresh", age_seconds: 0 }} />);
    expect(screen.getByText(/LIVE/)).toBeInTheDocument();
  });

  it("calls an answer from the server's saved copy cached", () => {
    render(<Telemetry snapshot={{ status: "live", cache: "background", age_seconds: 90 }} />);
    expect(screen.getByText("CACHED 1m")).toBeInTheDocument();
    expect(screen.queryByText(/LIVE/)).not.toBeInTheDocument();
  });

  it("drops off LIVE to DEGRADED while refreshes are failing", () => {
    render(<Telemetry snapshot={{ status: "live", cache: "fresh", age_seconds: 0 }} failing />);
    expect(screen.getByText(/^DEGRADED/)).toBeInTheDocument();
    expect(screen.queryByText(/LIVE/)).not.toBeInTheDocument();
  });

  it("calls an answer past fifteen minutes stale and no answer unavailable", () => {
    const { unmount } = render(<Telemetry snapshot={{ status: "live", cache: "fresh", age_seconds: 1200 }} />);
    expect(screen.getByText("STALE 20m")).toBeInTheDocument();
    unmount();
    render(<Telemetry snapshot={null} />);
    expect(screen.getByText("UNAVAILABLE")).toBeInTheDocument();
  });

  const strip = () => screen.getByLabelText("Market telemetry");

  it("calls a coin at the top of the live ranking extended, unproven", () => {
    render(<Telemetry market={{ latest_by_symbol: { BTC: { live_label: "Leading" }, ETH: { live_label: "Strong" } } }} />);
    expect(strip()).toHaveTextContent("BTC Extended, unproven");
    expect(strip()).toHaveTextContent("ETH Strong");
  });

  it("never calls live prices stale because the balances are old", () => {
    const { rerender } = render(<Telemetry snapshot={{ status: "live", cache: "background", age_seconds: 660 }}
      brief={{ freshness: { stale: false, price_feed_stale: false, price_feed_age_seconds: 4 } }} />);
    expect(strip()).toHaveTextContent("Prices LIVE 4sBalances CACHED 11m");
    expect(strip()).not.toHaveTextContent("STALE");
    rerender(<Telemetry snapshot={{ status: "live", cache: "fresh", age_seconds: 1200 }}
      brief={{ freshness: { stale: false, price_feed_stale: false, price_feed_age_seconds: 4 } }} />);
    expect(strip()).toHaveTextContent("Prices LIVE 4sBalances STALE 20m");
  });

  it("gives late prices and late levels their own age, not that of the balances", () => {
    render(<Telemetry snapshot={{ status: "live", cache: "fresh", age_seconds: 0 }}
      brief={{ freshness: { stale: true, price_feed_stale: true, price_feed_age_seconds: 600, brief_stale: true, brief_age_seconds: 7200 } }} />);
    expect(strip()).toHaveTextContent("Prices STALE 10mBalances LIVE 0sLevels STALE 2h");
  });

  it("lets the price clock run on when no new answer comes", () => {
    vi.useFakeTimers();
    try {
      const freshness = { stale: false, price_feed_stale: false, price_feed_age_seconds: 50 };
      const { rerender } = render(<Telemetry snapshot={{ status: "live", age_seconds: 0 }} brief={{ freshness }} />);
      expect(strip()).toHaveTextContent("Prices LIVE 50s");
      act(() => { vi.advanceTimersByTime(15000); });
      expect(strip()).toHaveTextContent("Prices STALE 1m");
      rerender(<Telemetry snapshot={{ status: "live", age_seconds: 0 }} brief={{ freshness, offline: true }} />);
      expect(strip()).toHaveTextContent("Prices DEGRADED 1m");
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("feedStatus", () => {
  it("lets the strongest true claim win", () => {
    expect(feedStatus({ hasData: false, failing: true })).toBe("UNAVAILABLE");
    expect(feedStatus({ hasData: true, failing: true, cached: true, ageSeconds: 5000 })).toBe("DEGRADED");
    expect(feedStatus({ hasData: true, cached: true, ageSeconds: 901 })).toBe("STALE");
    expect(feedStatus({ hasData: true, stale: true })).toBe("STALE");
    expect(feedStatus({ hasData: true, cached: true, ageSeconds: 60 })).toBe("CACHED");
    expect(feedStatus({ hasData: true, ageSeconds: 0 })).toBe("LIVE");
  });
});
