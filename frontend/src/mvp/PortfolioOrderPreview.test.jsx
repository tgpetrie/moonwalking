import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CoinDetailProvider } from "./CoinDetail.jsx";
import PortfolioModePage from "./PortfolioModePage.jsx";
// The app loads these two on demand. Loaded here, no test waits for them.
import "../components/SentimentPopupAdvanced.jsx";
import "./PositionPlaybook.jsx";

// The real page, coin sheet, playbook and order preview together. Only the
// network is faked, plus the sheet's own chart and market feeds.
vi.mock("../context/DataContext.jsx", () => ({ useData: () => ({}), DataProvider: ({ children }) => children }));
vi.mock("../hooks/useMarketHeat", () => ({ useMarketHeat: () => ({}) }));
vi.mock("../components/CoinPositioning.jsx", () => ({ default: () => null }));
vi.mock("../components/AlertsTab", () => ({ default: () => null }));
vi.mock("../components/ChartReadPanel.jsx", () => ({ default: () => null }));

const PREVIEW = "/api/portfolio/orders/preview";
const SUBMIT = "/api/portfolio/orders/submit";
const STOPS = "/api/portfolio/stops/";
const levels = { stop: 90, support_low: 95, support_high: 98, trim: 120, hourly_atr: 1 };
const row = (symbol, price_usd, overrides = {}) => ({
  account_id: `${symbol}-id`, symbol, name: symbol, quantity: 10, available_quantity: 10, held_quantity: 0,
  orders_known: true, open_orders: [], price_usd, market_value_usd: price_usd * 10, volume_24h_usd: 9_000_000, price_increment: "0.01",
  cost_basis: { status: "complete", average_price: 80 }, unrealized_pnl_usd: (price_usd - 80) * 10, risk_levels: levels, ...overrides,
});
const resting = (size) => ({
  available_quantity: 10 - size, held_quantity: size,
  open_orders: [{
    order_id: "resting", side: "SELL", product_id: "X-USD", order_type: "stop_limit", stop_price: 89.5, limit_price: 89,
    remaining_size: size, covered_pct_of_holding: size * 10, protects_downside: true, stop_triggered: false, pending_cancel: false,
  }],
});
const press = () => row("PRESS", 90.4);
const bare = () => row("BARE", 108);

let holdings;
let permissions;
let feeRate;
let plan;
let onPreview;
const json = (status, payload) => new Response(JSON.stringify(payload), { status, headers: { "Content-Type": "application/json" } });
const previewed = (body) => json(200, {
  status: "previewed", preview_id: "preview-1", client_order_id: "client-1", expires_in_seconds: 30, product_id: `${body.symbol}-USD`,
  best_bid: "100", balance: null, estimated_fee: "1", commission_rate_pct: 0.4, gross_proceeds: "900", net_proceeds: "899", ...body,
});

// One stop for each tier, the furthest first.
const rungs = ["83 82.66", "85 84.66", "86 85.65", "87 86.65"];
const tiers = { conservative: { rung: 0 }, normal: { rung: 1 }, aggressive: { rung: 2 }, very_aggressive: { rung: 3 } };
/** The server's list for the stop sweep, one line per holding. */
const planned = () => json(200, {
  status: "planned", plan_id: "plan-1", expires_in_seconds: 180, placing: { allowed: true }, can_move: true, fee_rate: 0.006, levels_stale: false,
  coins: holdings.map(({ symbol, price_usd, market_value_usd }) => ({
    symbol, product_id: `${symbol}-USD`, price: String(price_usd), value_usd: market_value_usd, total: "10", base_size: "10",
    protects_pct: 100, covered_pct: 0, resting_stop: null, resting: [], hour_swing_pct: 0.8, spread_pct: 0.1, rungs, tiers, skip: null,
  })),
});
const placed = (coins) => ({
  run_id: "run-1", plan_id: "plan-1", state: "done", halted: false, reason: null, started_at: 1, finished_at: 2,
  coins: coins.map((coin) => ({
    ...coin, product_id: `${coin.symbol}-USD`, base_size: "10", stop_price: "85", limit_price: "84.66",
    status: "placed", code: null, error: null, order_id: "x", warnings: [],
  })),
});

const requests = (path) => fetch.mock.calls.filter(([url]) => String(url).startsWith(path));
const orders = () => requests(PREVIEW).map(([, init]) => JSON.parse(init.body));
const openPage = () => render(<CoinDetailProvider><PortfolioModePage owner="alpha" /></CoinDetailProvider>);
const rowButton = (name) => screen.findByRole("button", { name });
const orderScreen = (symbol) => screen.findByRole("dialog", { name: `Sell ${symbol} on Coinbase` });
const previewReady = () => screen.findByText(/^Preview expires in/);
const line = (name, region = "Order details") => within(screen.getByRole("region", { name: region })).getByText(name, { selector: "dt" }).nextElementSibling;
const click = (name) => fireEvent.click(screen.getByRole("button", { name }));
/** Opens the coin sheet from the row, then its order button. */
async function openFromPlaybook(symbol) {
  fireEvent.click((await screen.findByLabelText(`Select ${symbol}`)).closest("tr"));
  const playbook = await screen.findByRole("region", { name: `${symbol} position playbook` });
  const button = within(playbook).getByRole("button", { name: "Preview on Coinbase" });
  button.focus();
  fireEvent.click(button);
  await orderScreen(symbol);
  return { playbook, button };
}

beforeEach(() => {
  holdings = [press(), bare()];
  permissions = { can_view: true, can_trade: true, can_transfer: false };
  feeRate = null;
  plan = null;
  onPreview = previewed;
  vi.stubGlobal("fetch", vi.fn(async (input, init) => {
    const url = String(input);
    if (url.startsWith("/api/portfolio/intel")) return json(200, { status: "live", permissions, fee_rate: feeRate, holdings });
    if (url.startsWith("/api/holdings-brief")) return json(403, { error: "owner only" });
    if (url === PREVIEW) return onPreview(JSON.parse(init.body));
    if (url === `${STOPS}status`) return json(200, { status: "ok", run: null });
    if (url === `${STOPS}plan`) return planned();
    if (url === `${STOPS}history`) return json(200, { status: "ok", coins: {} });
    if (url === `${STOPS}moving`) return json(200, { status: "ok", enabled: true, awake: true, stops: [], log: [] });
    if (url === `${STOPS}start`) return json(202, { status: "started", run: placed(JSON.parse(init.body).coins) });
    if (url === SUBMIT) return json(200, { status: "submitted", order_id: "venue-order-9", symbol: "PRESS", product_id: "PRESS-USD", base_size: "10", stop_price: "90", limit_price: "89.64" });
    if (url.startsWith("https://api.exchange.coinbase.com/")) return json(200, { quote_increment: "0.01", base_increment: "0.001" });
    if (url.includes("risk-levels")) return json(200, { plan });
    return json(200, {});
  }));
});
afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  window.history.replaceState({}, "", "/");
});

describe("Preview on Coinbase", () => {
  it.each([
    ["PRESS", "Set stop", "Set stop", press(), { intent: "protect", base_size: "10", stop_price: "90", limit_price: "89.64" }],
    ["BARE", "Set stop", "No CB stop", bare(), { intent: "protect", base_size: "10", stop_price: "90", limit_price: "89.64" }],
    // Six of ten already rest under a stop, so only the other four can be sold.
    ["HALF", "Cover the rest", "Partial stop (60%)", row("HALF", 108, resting(6)), { intent: "protect", base_size: "4", stop_price: "90", limit_price: "89.64" }],
    ["FADE", "Take profit", "Trim", row("FADE", 119, { risk_levels: { ...levels, momentum_1h_pct: -1 }, proximity_state: "NEAR_TRIM" }), { intent: "trim", base_size: "2.5", limit_price: "120" }],
    // Past its target, a sale at the target would fill at once.
    ["TOP", "Take profit", "Trim", row("TOP", 121), { intent: "trim", base_size: "2.5", limit_price: "121.13" }],
    // At the target but under what it cost: a sale, not a profit.
    ["UNDER", "Trim", "Trim", row("UNDER", 121, { unrealized_pnl_usd: -50 }), { intent: "trim", base_size: "2.5", limit_price: "121.13" }],
  ])("opens %s's %s order, from its row and from its playbook", async (symbol, text, label, holding, order) => {
    holdings = [holding];
    openPage();
    const button = await rowButton(`${text}: ${symbol}`);
    button.focus();
    fireEvent.click(button);
    const modal = await orderScreen(symbol);
    await previewReady();
    expect(screen.getAllByRole("dialog")).toEqual([modal]); // the row did not open its coin sheet too
    expect(window.location.search).toBe("");
    click("Close order preview");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(button).toHaveFocus();

    const { playbook } = await openFromPlaybook(symbol);
    expect(playbook).toHaveTextContent(label);
    await previewReady();
    expect(orders()).toEqual([{ symbol, ...order }, { symbol, ...order }]);
    expect(requests(SUBMIT)).toEqual([]);
  });

  it("is offered only where the row asks for a stop or a sale", async () => {
    holdings = [
      bare(), row("ARMED", 108, resting(10)), row("SMALL", 108, { quantity: 2, market_value_usd: 216 }), row("BLIND", 108, { orders_known: false }),
      row("STALE", null, { market_value_usd: null }), row("USDT", 1, { risk_levels: { stop: 0.99, trim: 1.01 } }),
    ];
    openPage();
    await rowButton("Set stop: BARE");
    for (const { symbol } of holdings) expect(screen.getByLabelText(`Select ${symbol}`)).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^(Set stop|Cover the rest|Take profit|Trim): / })).toHaveLength(1);
    fireEvent.click(screen.getByLabelText("Select ARMED").closest("tr"));
    const playbook = await screen.findByRole("region", { name: "ARMED position playbook" });
    expect(within(playbook).queryByRole("button", { name: "Preview on Coinbase" })).toBeNull();
  });

  it("closes on Escape without closing the coin sheet under it", async () => {
    openPage();
    const { button } = await openFromPlaybook("PRESS");
    await previewReady();
    expect(screen.getAllByRole("dialog")).toHaveLength(2);
    fireEvent.keyDown(document.activeElement, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Sell PRESS on Coinbase" })).toBeNull();
    expect(screen.getByRole("region", { name: "PRESS position playbook" })).toBeInTheDocument();
    expect(button).toHaveFocus();
    fireEvent.keyDown(document.activeElement, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("uses the page's newest levels on Refresh Preview, and never before", async () => {
    openPage();
    fireEvent.click(await rowButton("Set stop: PRESS"));
    await previewReady();
    holdings = [row("PRESS", 93, { risk_levels: { ...levels, stop: 92 } })];
    click("Refresh Coinbase");
    await waitFor(() => expect(screen.getByLabelText("Select PRESS").closest("tr")).toHaveTextContent("$930.00"));
    expect(line("Stop")).toHaveTextContent("$90.00");
    expect(orders()).toHaveLength(1);
    click("Refresh Preview");
    await waitFor(() => expect(line("Stop")).toHaveTextContent("$92.00"));
    expect(orders().at(-1)).toMatchObject({ stop_price: "92", limit_price: "91.63" });
  });

  it("rereads the portfolio once an order is placed, and keeps its ID on screen if the coin is gone", async () => {
    openPage();
    await openFromPlaybook("PRESS");
    await previewReady();
    expect(requests("/api/portfolio/intel?refresh=1")).toHaveLength(0);
    holdings = [bare()];
    click("Confirm & Place on Coinbase");
    expect(await screen.findByText("Order placed on Coinbase")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByLabelText("Select PRESS")).toBeNull());
    expect(requests("/api/portfolio/intel?refresh=1")).toHaveLength(1);
    expect(requests(SUBMIT).map(([, init]) => JSON.parse(init.body))).toEqual([{ preview_id: "preview-1", client_order_id: "client-1" }]);
    expect(screen.getByText("venue-order-9")).toBeInTheDocument();
    click("Done");
    expect(screen.queryByText("venue-order-9")).toBeNull();
    expect(screen.queryByText(/View only/)).toBeNull(); // this key can trade
  });

  it("shows the numbers and places nothing while live orders are off", async () => {
    permissions = { ...permissions, can_trade: false };
    onPreview = () => json(403, { status: "rejected", code: "live_orders_disabled", error: "Live orders are turned off on this server." });
    openPage();
    fireEvent.click(await rowButton("Set stop: PRESS"));
    expect(await screen.findByText(/^Real orders are off/)).toBeInTheDocument();
    expect(line("Sell")).toHaveTextContent("10 PRESS");
    expect(line("Stop")).toHaveTextContent("$90.00");
    expect(line("Limit")).toHaveTextContent("$89.64");
    expect(screen.getByRole("button", { name: "Confirm & Place on Coinbase" })).toBeDisabled();
    expect(screen.getByText(/2 coins · View only/)).toBeInTheDocument();
    expect(requests(SUBMIT)).toEqual([]);
  });

  it("counts with what Coinbase charges this account, in the window and on the cards", async () => {
    feeRate = 0.004;
    onPreview = () => json(403, { status: "rejected", code: "live_orders_disabled", error: "Live orders are turned off on this server." });
    openPage();
    const { playbook } = await openFromPlaybook("PRESS");
    await screen.findByText(/^Real orders are off/);
    expect(line("Estimated fee")).toHaveTextContent("$3.59 (0.40%)");
    // 10 sold at $89.64 leave $892.81. At $88.92 they cost $892.76 with the fee, at $88.93 $892.86.
    expect(line("Buy the same back at", "What this does")).toHaveTextContent("$88.92 or lower");
    expect(within(playbook).getByRole("region", { name: "Trim at" })).toHaveTextContent("Buy the same back at$119.04 or lower");
    expect(within(playbook).getByLabelText("Coinbase fee %")).toHaveValue(0.4);
  });

  it("uses the levels the playbook borrowed when the row has none", async () => {
    holdings = [row("NEWCOIN", 108, { risk_levels: {} })];
    plan = { available: true, product_id: "NEWCOIN-USD", current_price: 108, stop: { trigger_price: 99 }, profit: { first_trim_price: 150 } };
    openPage();
    fireEvent.click(await rowButton("Set stop: NEWCOIN"));
    expect(await screen.findByText(/No stop level yet/, { selector: ".order-preview__message" })).toBeInTheDocument();
    expect(orders()).toEqual([]);
    click("Close order preview");

    fireEvent.click(screen.getByLabelText("Select NEWCOIN").closest("tr"));
    const playbook = await screen.findByRole("region", { name: "NEWCOIN position playbook" });
    await waitFor(() => expect(playbook).toHaveTextContent("These come from its own recent candles."));
    fireEvent.click(within(playbook).getByRole("button", { name: "Preview on Coinbase" }));
    await previewReady();
    expect(orders()).toEqual([{ symbol: "NEWCOIN", intent: "protect", base_size: "10", stop_price: "99", limit_price: "98.6" }]);
  });
});

describe("Set stops", () => {
  const listed = () => screen.findByRole("list", { name: "Stops to set" });
  const coins = () => screen.getAllByRole("checkbox", { name: /^Set a stop on/ }).map((box) => box.getAttribute("aria-label").split(" ").at(-1));
  const starts = () => requests(`${STOPS}start`).map(([, init]) => JSON.parse(init.body));

  it("covers every coin from the top of the page, then rereads the portfolio once", async () => {
    openPage();
    const button = await screen.findByRole("button", { name: "Set stops" });
    button.focus();
    fireEvent.click(button);
    await listed();
    expect(coins()).toEqual(["PRESS", "BARE"]);
    expect(starts()).toEqual([]);
    expect(requests("/api/portfolio/intel?refresh=1")).toHaveLength(0);
    click("Place 2 stops on Coinbase");
    expect(await screen.findByText("2 of 2 stops placed")).toBeInTheDocument();
    expect(starts()).toEqual([{ plan_id: "plan-1", coins: [{ symbol: "PRESS", rung: 1, tier: "normal" }, { symbol: "BARE", rung: 1, tier: "normal" }] }]);
    await waitFor(() => expect(requests("/api/portfolio/intel?refresh=1")).toHaveLength(1));
    click("Done");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(button).toHaveFocus();
    expect(requests("/api/portfolio/intel?refresh=1")).toHaveLength(1);
  });

  it("covers only the ticked coins from the list", async () => {
    openPage();
    fireEvent.click(await screen.findByLabelText("Select BARE"));
    click("Set stops on this coin");
    await listed();
    expect(coins()).toEqual(["BARE"]);
    click("Close");
    fireEvent.click(screen.getByLabelText("Select PRESS"));
    click("Set stops on these 2");
    await listed();
    expect(coins()).toEqual(["PRESS", "BARE"]);
  });

  it("says which of the stops sell above what the coin cost", async () => {
    holdings = [press(), row("BARE", 108, { cost_basis: { status: "complete", average_price: 90 } }), row("AIR", 108, { cost_basis: { status: "unavailable" } })];
    openPage();
    fireEvent.click(await screen.findByRole("button", { name: "Set stops" }));
    await listed();
    // Each brings $84.66 less the fee. PRESS cost $80.
    expect(screen.getByText("Sold above what you paid").nextSibling).toHaveTextContent("1 of 2 cost not known for 1");
  });

  it("remembers where the slider was for single orders too, which never change it back", async () => {
    openPage();
    fireEvent.click(await screen.findByRole("button", { name: "Set stops" }));
    await listed();
    click("Very aggressive");
    click("Close");
    fireEvent.click(await rowButton("Set stop: PRESS"));
    await previewReady();
    expect(screen.getByRole("button", { name: "Very aggressive" })).toHaveAttribute("aria-pressed", "true");
    click("Normal");
    await waitFor(() => expect(orders()).toHaveLength(2));
    click("Close order preview");
    fireEvent.click(await rowButton("Set stop: PRESS"));
    await waitFor(() => expect(orders()).toHaveLength(3));
    expect(screen.getByRole("button", { name: "Very aggressive" })).toHaveAttribute("aria-pressed", "true");
  });

  it("is not offered with nothing to protect", async () => {
    holdings = [];
    openPage();
    await screen.findByRole("button", { name: "Refresh Coinbase" });
    expect(screen.queryByRole("button", { name: "Set stops" })).toBeNull();
  });
});
