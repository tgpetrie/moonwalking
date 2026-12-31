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

it("shows only a stop under the price in every tab once QNT's trailing stop is passed", async () => {
  fetchData.mockImplementation(async (url) => (String(url).includes("risk-levels")
    ? { plan: { available: true, product_id: "QNT-USD", current_price: 117.9, stop: { trigger_price: 111, limit_price: 110.5 }, profit: {} } } : {}));
  const held = {
    ...position, price_usd: 117.87, tier: "medium", volume_24h_usd: 9e6, price_increment: "0.01",
    risk_levels: { ...position.risk_levels, stop: 118.65 },
    briefEntry: { active_stop: 118.65, deep_structure_floor: 108.4, hourly_atr: 1.1, atr_48h: 1.2 },
  };
  render(<SentimentPopupAdvanced isOpen symbol="QNT" onClose={() => {}} position={held} defaultTab="playbook" />);
  const playbook = await screen.findByRole("region", { name: "QNT position playbook" }, { timeout: 4000 });
  expect(playbook).toHaveTextContent("Price 2.6% above stop");
  expect(within(playbook).getByText("Stop", { selector: "dt" }).nextSibling).toHaveTextContent("$114.87");
  expect(playbook).toHaveTextContent("Stop $114.87 / Limit $114.41");
  expect(playbook).not.toHaveTextContent(/breached|\$118\.17|\$118\.65/);

  fireEvent.click(screen.getByRole("tab", { name: "Chart & read" }));
  const strip = within(await screen.findByTestId("coin-strip-levels"));
  await waitFor(() => expect(strip.getByText("Stop / limit (uncal.)").nextSibling).toHaveTextContent("$114.87 / $114.41"));
  const compact = screen.getByTestId("risk-levels-compact");
  expect(within(compact).getByText("Stop trigger").nextSibling).toHaveTextContent("$114.87");
  expect(within(compact).getByText("Sell limit (uncalibrated)").nextSibling).toHaveTextContent("$114.41");

  fireEvent.click(within(compact).getByRole("button", { name: "Open risk levels" }));
  const levels = await screen.findByLabelText("Suggested risk levels");
  expect(within(levels).getByText("Stop trigger").nextSibling).toHaveTextContent("$114.87");
  expect(within(levels).getByText("Sell limit (uncalibrated)").nextSibling).toHaveTextContent("$114.41");
  expect(screen.queryByText(/breached|\$118\.17|\$118\.65/)).toBeNull();
});

it("checks the coin's own plan against its live price when no page row comes with it", async () => {
  // Opened from the live board: the plan was worked out at $119, and QNT has slipped since.
  let price = 117.87;
  fetchData.mockClear();
  fetchData.mockImplementation(async (url) => {
    if (String(url).includes("risk-levels")) {
      return { plan: { available: true, product_id: "QNT-USD", current_price: 119, stop: { trigger_price: 118.65, limit_price: 118.17 }, profit: { first_trim_price: 130 } } };
    }
    return String(url).includes("/api/insights/") ? { price } : {};
  });
  const { unmount } = render(<SentimentPopupAdvanced isOpen symbol="QNT" onClose={() => {}} />);
  const strip = within(await screen.findByTestId("coin-strip-levels"));
  await waitFor(() => expect(strip.getByText("Stop / limit (uncal.)").nextSibling).toHaveTextContent("— / —"));
  expect(screen.getAllByText("No stop can be worked out yet.").length).toBeGreaterThan(0);
  expect(screen.queryByText(/\$118\.17/)).toBeNull();
  // It asks once for levels at the new price, and does not keep asking.
  expect(fetchData.mock.calls.filter(([url]) => String(url).includes("risk-levels"))).toHaveLength(2);
  unmount();

  price = 119.2;
  render(<SentimentPopupAdvanced isOpen symbol="QNT" onClose={() => {}} />);
  expect(await screen.findByText("$118.65 / $118.17")).toBeInTheDocument();
});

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
  // 10 coins from $120 to the limit 0.4% under the $111.21 stop, less the 0.6% fee.
  expect(within(playbook).getByText("Dollars at risk").nextSibling).toHaveTextContent("$98.99");
  fireEvent.click(within(playbook).getByRole("button", { name: "100%" }));
  expect(within(playbook).getByText("Value at risk").nextSibling).toHaveTextContent("$98.99");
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

// A coin falling on every timeframe: the window's read is "Stay clear".
const falling = async (url) => (String(url).includes("/api/insights/")
  ? { price: 117.87, change_1m: -0.4, change_3m: -1.1, change_1h: -2, volume_change_1h: -20, updated_at: Date.now() }
  : {});

it.each([
  [{ posture: "ACCUMULATE", label: "Accumulate", brief: "In the support zone with 2.0x reward for the risk." },
    "You hold it Your Portfolio says Accumulate because the price is in its support zone. Wait for this read to turn before adding."],
  [{ posture: "SET_STOP", label: "Set stop", brief: "Price is pressing the stop level. Check your stop order." },
    "You hold it Your Portfolio says Set stop: Price is pressing the stop level. Check your stop order."],
  [{ posture: "SET_STOP", label: "Set stop", brief: "Unprotected: no Coinbase stop is open on this coin." },
    "You hold it Your Portfolio says Set stop: no Coinbase stop is open on this coin."],
  [{ posture: "HOLD", label: "Hold", brief: "Between levels." },
    "You hold it This is about buying more. Your stop and trim levels are in Position Playbook."],
])("puts the Portfolio page's own call beside the verdict on a held coin (%o)", async (pageRead, line) => {
  fetchData.mockImplementation(falling);
  render(<SentimentPopupAdvanced isOpen symbol="QNT" onClose={() => {}} position={{ ...position, page_read: pageRead }} />);
  await waitFor(() => expect(screen.getByTestId("coin-verdict")).toHaveTextContent("Stay clear"));
  expect(screen.getByTestId("coin-strip-held").textContent).toBe(line);
});

it("works out the call itself when the Portfolio page did not send one", async () => {
  fetchData.mockImplementation(falling);
  // Under its stop: the call is the same one the playbook shows.
  render(<SentimentPopupAdvanced isOpen symbol="QNT" onClose={() => {}}
    position={{ ...position, price_usd: 111, risk_levels: { ...position.risk_levels, stop: 111.21 } }} />);
  await waitFor(() => expect(screen.getByTestId("coin-strip-held")).toHaveTextContent("Your Portfolio says Set stop:"));
});
