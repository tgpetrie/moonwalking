import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CoinDetailProvider, useOpenCoin } from "./CoinDetail.jsx";
import { heldPosition } from "./heldPosition.js";
import { stopFor } from "./stopGuard.js";
import { fetchHoldingsBrief, fetchPortfolio } from "./portfolioApi.js";

vi.mock("./portfolioApi.js", () => ({ fetchPortfolio: vi.fn(), fetchHoldingsBrief: vi.fn() }));

const holding = { symbol: "SOL", quantity: 10, price_usd: 100, market_value_usd: 1000, risk_levels: { stop: 80, trim: 130 } };
const entry = { symbol: "SOL", available: true, price: 108, feed_state: "LIVE", stop_trigger: 90, active_stop: 92, first_trim: 120 };
const brief = { snapshot: { entries: [entry] } };

function Opener() {
  const open = useOpenCoin();
  return <button type="button" onClick={() => open("SOL")}>Open SOL</button>;
}

const show = (owner) => render(
  <CoinDetailProvider owner={owner} renderDrawer={({ position }) => (
    <p>{position ? `stop ${position.risk_levels.stop} at ${position.price_usd}` : "no holding"}</p>
  )}>
    <Opener />
  </CoinDetailProvider>,
);

afterEach(() => { vi.useRealTimers(); vi.clearAllMocks(); });

describe("a coin opened away from the Portfolio page", () => {
  it("shows the Portfolio page's levels and live price for a held coin", async () => {
    fetchPortfolio.mockResolvedValue({ holdings: [holding] });
    fetchHoldingsBrief.mockResolvedValue(brief);
    show("owner@example.test");
    fireEvent.click(screen.getByRole("button", { name: "Open SOL" }));
    await waitFor(() => expect(screen.getByText("stop 92 at 108")).toBeTruthy());
  });

  it("asks for nothing when nobody is signed in", () => {
    show(null);
    fireEvent.click(screen.getByRole("button", { name: "Open SOL" }));
    expect(screen.getByText("no holding")).toBeTruthy();
    expect(fetchPortfolio).not.toHaveBeenCalled();
  });

  it("stays as it was when the account may not read holdings", async () => {
    fetchPortfolio.mockRejectedValue(new Error("403"));
    fetchHoldingsBrief.mockRejectedValue(new Error("403"));
    show("someone@example.test");
    fireEvent.click(screen.getByRole("button", { name: "Open SOL" }));
    await waitFor(() => expect(fetchPortfolio).toHaveBeenCalled());
    expect(screen.getByText("no holding")).toBeTruthy();
  });

  it("stays current while the sheet is open, and stops when it closes", async () => {
    vi.useFakeTimers();
    fetchPortfolio.mockResolvedValue({ holdings: [holding] });
    fetchHoldingsBrief.mockResolvedValue(brief);
    const view = show("owner@example.test");
    const wait = (ms) => act(() => vi.advanceTimersByTimeAsync(ms));
    fireEvent.click(screen.getByRole("button", { name: "Open SOL" }));
    await wait(0);
    expect(screen.getByText("stop 92 at 108")).toBeTruthy();

    fetchHoldingsBrief.mockResolvedValue({ snapshot: { entries: [{ ...entry, price: 91 }] } });
    await wait(8_000);
    expect(screen.getByText("stop 92 at 91")).toBeTruthy();
    expect(fetchPortfolio).toHaveBeenCalledTimes(1);

    view.unmount();
    const reads = fetchHoldingsBrief.mock.calls.length;
    await wait(60_000);
    expect(fetchHoldingsBrief).toHaveBeenCalledTimes(reads);
  });

  it("stops treating the price as live when the levels cannot be read for a minute", async () => {
    vi.useFakeTimers();
    fetchPortfolio.mockResolvedValue({ holdings: [holding] });
    fetchHoldingsBrief.mockResolvedValue(brief);
    render(
      <CoinDetailProvider owner="owner@example.test" renderDrawer={({ position }) => (
        <p>{position?.price_feed_stale ? "old price" : position ? "live price" : "no holding"}</p>
      )}>
        <Opener />
      </CoinDetailProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Open SOL" }));
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(screen.getByText("live price")).toBeTruthy();
    fetchHoldingsBrief.mockRejectedValue(new Error("offline"));
    await act(() => vi.advanceTimersByTimeAsync(72_000));
    expect(screen.getByText("old price")).toBeTruthy();
  });

  it.each([
    ["the levels never load", () => fetchHoldingsBrief.mockRejectedValue(new Error("403"))],
    ["the levels do not cover the coin yet", () => fetchHoldingsBrief.mockResolvedValue({ snapshot: { entries: [] } })],
  ])("does not call the balance price live for long when %s", async (_, levels) => {
    vi.useFakeTimers();
    fetchPortfolio.mockResolvedValue({ holdings: [holding] });
    levels();
    render(
      <CoinDetailProvider owner="owner@example.test" renderDrawer={({ position }) => (
        <p>{position?.price_feed_stale ? "old price" : position ? "live price" : "no holding"}</p>
      )}>
        <Opener />
      </CoinDetailProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Open SOL" }));
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(screen.getByText("live price")).toBeTruthy();
    await act(() => vi.advanceTimersByTimeAsync(72_000));
    expect(screen.getByText("old price")).toBeTruthy();
  });

  it("builds the same row the page builds", () => {
    expect(heldPosition(holding, { brief, portfolio: {} })).toMatchObject({
      price_usd: 108, market_value_usd: 1080, price_feed_stale: false,
      risk_levels: { stop: 92, trim: 120 },
    });
  });

  it("rounds a replacement stop to the coin's price step, as Set stops does", () => {
    const passed = { ...entry, price: 89, stop_trigger: 90, active_stop: 90, atr_48h: 1.37, hourly_atr: 0.41, price_increment: "0.5" };
    const row = heldPosition(holding, { brief: { snapshot: { entries: [passed] } }, portfolio: {} });
    expect(stopFor(row).shown).toBe(85.5);
  });
});
