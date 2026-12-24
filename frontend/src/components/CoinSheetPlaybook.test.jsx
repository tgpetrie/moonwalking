import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import SentimentPopupAdvanced from "./SentimentPopupAdvanced.jsx";
import { fetchData } from "../api";

vi.mock("../context/DataContext", () => ({ useData: () => ({}) }));
vi.mock("../hooks/useMarketHeat", () => ({ useMarketHeat: () => ({}) }));
vi.mock("../api", () => ({ API_ENDPOINTS: {}, fetchData: vi.fn() }));
vi.mock("./CoinPositioning.jsx", () => ({ default: () => null }));
vi.mock("./AlertsTab", () => ({ default: () => null }));
vi.mock("./ChartReadPanel.jsx", () => ({ default: ({ afterSetup }) => <div data-testid="chart">{afterSetup}</div> }));
vi.mock("../mvp/levelPlaybook.js", async (original) => ({ ...(await original()), loadProductRules: async () => ({}) }));

const position = {
  symbol: "QNT", quantity: 10, price_usd: 120, market_value_usd: 1200, allocation_pct: 12, portfolio_total_usd: 10000, cash_usd: 500, owner: "alpha",
  cost_basis: { status: "partial", average_price: 90 },
  risk_levels: { stop: 111.21, support_low: 113.52, support_high: 114.42, trim: 125.9, atr: 2.29 },
};

it("holds the chart and the position playbook in one dialog, at the row's levels", async () => {
  // The coin's own endpoint disagrees and must not win.
  fetchData.mockImplementation(async (url) => (String(url).includes("risk-levels")
    ? { plan: { available: true, product_id: "QNT-USD", current_price: 119, stop: { trigger_price: 99 }, profit: { first_trim_price: 150 } } } : {}));
  const view = (props) => <SentimentPopupAdvanced isOpen symbol="QNT" onClose={() => {}} {...props} />;
  const { rerender } = render(view({ position, defaultTab: "playbook" }));
  const playbook = await screen.findByRole("region", { name: "QNT position playbook" }, { timeout: 4000 }); // Lazy chunk: slow on a busy machine.
  expect(screen.getAllByRole("dialog")).toHaveLength(1);
  expect(within(playbook).getByText("Stop", { selector: "dt" }).nextSibling).toHaveTextContent("$111.21");
  expect(within(playbook).getByText("Trim target").nextSibling).toHaveTextContent("$125.90");
  expect(within(playbook).getByText("Typical swing (ATR)").nextSibling).toHaveTextContent("$2.29");
  expect(within(playbook).getByText("Dollars at risk").nextSibling).toHaveTextContent("$87.90");
  expect(within(playbook).getByRole("group", { name: "Share of position" })).toHaveTextContent("25%50%100%");
  expect(within(playbook).getByText("Adjust fee assumptions").closest("details")).not.toHaveAttribute("open");
  expect(screen.queryByTestId("chart")).toBeNull();

  fireEvent.click(screen.getByRole("tab", { name: "Chart & read" }));
  const strip = await screen.findByTestId("risk-levels-compact");
  await waitFor(() => expect(strip).toHaveTextContent("$111.21"));
  expect(strip).toHaveTextContent("$125.9");
  expect(strip).not.toHaveTextContent("$99");

  // A coin that is not held is the plain dossier.
  rerender(view({ position: null }));
  expect(screen.queryByRole("tab")).toBeNull();
  await waitFor(() => expect(screen.getByTestId("risk-levels-compact")).toHaveTextContent("$99"));
});
