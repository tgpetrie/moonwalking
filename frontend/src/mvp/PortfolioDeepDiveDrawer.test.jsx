import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import PortfolioDeepDiveDrawer from "./PortfolioDeepDiveDrawer.jsx";
import { fetchCoinIntel, fetchPortfolioChart } from "./portfolioApi.js";

vi.mock("./portfolioApi.js", () => ({ fetchCoinIntel: vi.fn(), fetchPortfolioChart: vi.fn() }));

const chart = {
  candles: [[1, 0.0004, 0.0005, 0.00044, 0.00046, 1], [2, 0.00042, 0.00051, 0.00046, 0.00048, 1], [3, 0.00043, 0.00052, 0.00048, 0.0005, 1]],
  lower_area: { zone: [0.0004, 0.00043] },
  upper_area: { zone: [0.00051, 0.00052] },
  multi_year_context: { major_historical_zones: [{ kind: "support", low: 0.00039, high: 0.00044, touches: 5 }] },
};

describe("PortfolioDeepDiveDrawer", () => {
  it("renders micro-price overlays and recalculates on timeframe toggle", async () => {
    fetchPortfolioChart.mockResolvedValue(chart);
    fetchCoinIntel.mockResolvedValue({ status: "offline", social: { status: "offline" } });
    render(<PortfolioDeepDiveDrawer holding={{ symbol: "AMP", price_usd: 0.0005, cost_basis: { average_price: 0.0003 }, risk_levels: { stop: 0.0004, trim: 0.00052 } }} onClose={() => {}} />);

    expect(await screen.findByText("Why these levels?")).toBeInTheDocument();
    expect(screen.getAllByText(/\$0\.0004/).length).toBeGreaterThan(0);
    expect(screen.getByText(/5 observed touches/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Swing \(Daily ATR\)/i }));
    await waitFor(() => expect(fetchPortfolioChart).toHaveBeenCalledWith("AMP", "swing"));
  });
});
