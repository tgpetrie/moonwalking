import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

describe("DataProvider", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.restoreAllMocks();
    vi.stubEnv("VITE_PUBLISH_UI_MS", "0");
    vi.stubEnv("VITE_FAST_1M_MS", "8000");
    vi.stubEnv("VITE_ALERTS_POLL_MS", "8000");
  });

  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("publishes /data snapshots immediately when UI cadence is zero", async () => {
    const fetchMock = vi.fn(async (url) => {
      const href = String(url);

      if (href.includes("/api/alerts")) {
        return {
          ok: true,
          status: 200,
          headers: { get: () => "application/json" },
          json: async () => ({
            active: [],
            recent: [],
            meta: { ok: true },
          }),
        };
      }

      if (href.includes("/data")) {
        return {
          ok: true,
          status: 200,
          headers: { get: () => "application/json" },
          json: async () => ({
            gainers_1m: [{ symbol: "BTC", price: 100000 }],
            gainers_3m: [],
            losers_3m: [],
            banner_1h_price: [],
            banner_1h_volume: [],
            alerts: [],
            updated_at: "2026-03-11T16:00:00.000Z",
            meta: {},
            coverage: {},
          }),
        };
      }

      throw new Error(`Unexpected fetch: ${href}`);
    });

    vi.stubGlobal("fetch", fetchMock);

    const { DataProvider, useData } = await import("./DataContext.jsx");

    function Probe() {
      const { oneMinRows } = useData();
      return <div>{oneMinRows.length}</div>;
    }

    render(
      <DataProvider>
        <Probe />
      </DataProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("1")).toBeInTheDocument();
    });

    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/data"),
      expect.objectContaining({
        cache: "no-store",
        headers: { Accept: "application/json" },
      })
    );
  });

  it("advances only the 3M board whose rows arrived", async () => {
    const { nextThreeMinPublishedAt } = await import("./DataContext.jsx");
    const start = { gainers: 100, losers: 100 };
    const row = [{ symbol: "SOL", price: 1 }];
    expect(nextThreeMinPublishedAt(start, { gainers_3m: row, losers_3m: [] }, 200)).toEqual({ gainers: 200, losers: 100 });
    expect(nextThreeMinPublishedAt(start, { gainers_3m: [], losers_3m: row }, 200)).toEqual({ gainers: 100, losers: 200 });
    expect(nextThreeMinPublishedAt(start, { gainers_3m: row, losers_3m: row }, 200)).toEqual({ gainers: 200, losers: 200 });
    expect(nextThreeMinPublishedAt(start, { gainers_3m: [], losers_3m: [] }, 200)).toBe(start);
    expect(nextThreeMinPublishedAt(null, {}, 200)).toEqual({ gainers: null, losers: null });
  });

  it("publishes a gainers-only 3M response without advancing the losers board", async () => {
    const fetchMock = vi.fn(async (url) => {
      const href = String(url);
      const ok = (body) => ({ ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => body });
      if (href.includes("/api/alerts")) return ok({ active: [], recent: [], meta: { ok: true } });
      if (href.includes("/data")) {
        return ok({
          gainers_1m: [{ symbol: "BTC", price: 100000 }],
          gainers_3m: [{ symbol: "SOL", price: 150, price_change_percentage_3min: 2 }],
          losers_3m: [],
          banner_1h_price: [],
          banner_1h_volume: [],
          alerts: [],
          updated_at: "2026-03-11T16:00:00.000Z",
          meta: {},
          coverage: {},
        });
      }
      throw new Error(`Unexpected fetch: ${href}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    const { DataProvider, useData } = await import("./DataContext.jsx");
    function Probe() {
      const { threeMinPublishedAt } = useData();
      return (
        <div>
          <span data-testid="g">{String(Number.isFinite(threeMinPublishedAt?.gainers))}</span>
          <span data-testid="l">{String(threeMinPublishedAt?.losers)}</span>
        </div>
      );
    }
    render(
      <DataProvider>
        <Probe />
      </DataProvider>
    );
    await waitFor(() => expect(screen.getByTestId("g")).toHaveTextContent("true"));
    expect(screen.getByTestId("l")).toHaveTextContent("null");
  });
});
