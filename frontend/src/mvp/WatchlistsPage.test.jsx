import React from "react";
import { render, screen, fireEvent, waitFor, within, cleanup } from "@testing-library/react";
import { vi, beforeEach, afterEach, expect, test } from "vitest";
import { WatchlistsPage, buildMarketBySymbol, watchlistViewsKey } from "./MvpApp.jsx";
import { CoinDetailProvider } from "./CoinDetail.jsx";

vi.mock("../context/DataContext.jsx", () => ({ DataProvider: ({ children }) => children, useData: () => ({
  connectionStatus: "LIVE", loading: false,
  data: { latest_by_symbol: {
    BTC: { price: 100, pct_1m: 0, pct_3m: 2, pct_1h: -3, sample_ts: Date.now()/1000, live_score: 80, live_label: "Leading" },
    ETH: { price: 50, pct_1m: -1, pct_3m: null, pct_1h: 4, sample_ts: Date.now()/1000, live_score: 40 },
  } },
}) }));

const items = ["BTC", "ETH", "MISSING"].map((symbol, position) => ({ id: symbol, itemKey: symbol, title: symbol, notes: "Auto-added from portfolio", position }));
const props = () => ({ watchlists: [{ id: "one", name: "Main", items }, { id: "two", name: "Short term", items: [] }], selectedWatchlistId: "one", setSelectedWatchlistId: vi.fn(), onCreateWatchlist: vi.fn(), onAddItem: vi.fn(), onRemoveItem: vi.fn(), onRenameWatchlist: vi.fn(), onDeleteWatchlist: vi.fn(), onUpdateItemNotes: vi.fn(), onUpdateWatchlistNotes: vi.fn() });
beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ updated_at: Date.now()/1000, stale: false, products: { "BTC-USD": { price: 100, pct_24h: 5 }, "ETH-USD": { price: 50, pct_24h: -8 } } }) }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const card = (symbol) => screen.getByRole("heading", { name: symbol, exact: true }).closest("article");
const order = () => [...document.querySelectorAll(".mw-watchlist-asset h3")].map((node) => node.textContent);

test("normalizes canonical payload and preserves null versus real zero", () => {
  const result = buildMarketBySymbol({ data: { latest_by_symbol: { BTC: { price: null, pct_1m: 0, pct_3m: null } } } });
  expect(result.get("BTC").price).toBeNull();
  expect(result.get("BTC").changes).toMatchObject({ "1m": 0, "3m": null });
});

test("each period displays its own change and All displays all four", async () => {
  render(<WatchlistsPage {...props()} />);
  fireEvent.click(screen.getByRole("button", { name: "Cards", exact: true }));
  await waitFor(() => expect(card("BTC").textContent).toContain("+5.00%"));
  for (const [label, value] of [["1 min", "0.00%"], ["3 min", "+2.00%"], ["60 min", "-3.00%"]]) {
    fireEvent.click(screen.getByRole("button", { name: label, exact: true }));
    expect(card("BTC").textContent).toContain(value);
  }
  fireEvent.click(screen.getByRole("button", { name: "All", exact: true }));
  expect(card("BTC").querySelectorAll(".mw-market-move")).toHaveLength(4);
  expect(card("ETH").textContent).toContain("Unavailable");
  expect(screen.queryByText("Crypto", { exact: true })).toBeNull();
  expect(document.body.textContent).not.toContain("Auto-added from portfolio");
});

test("a coin at the top of the live ranking reads extended, unproven", async () => {
  render(<WatchlistsPage {...props()} />);
  await waitFor(() => expect(card("BTC")).toHaveTextContent("Extended, unproven"));
  expect(card("BTC")).not.toHaveTextContent("Leading");
});

test("performance sorting keeps missing data last for both directions", async () => {
  // Both coins in one group, so the sort alone decides their order.
  fetch.mockResolvedValue({ ok: true, json: async () => ({ updated_at: Date.now()/1000, stale: false, products: { "BTC-USD": { price: 100, pct_24h: 9 }, "ETH-USD": { price: 50, pct_24h: 5 } } }) });
  localStorage.setItem(watchlistViewsKey("guest"), JSON.stringify({ one: { open: { unknown: true } } }));
  render(<WatchlistsPage {...props()} />);
  await waitFor(() => expect(card("BTC").textContent).toContain("+9.00%"));
  expect(order()).toEqual(["BTC", "ETH", "MISSING"]);
  fireEvent.click(screen.getByRole("button", { name: "Top losers" }));
  expect(order()).toEqual(["ETH", "BTC", "MISSING"]);
  fireEvent.click(screen.getByRole("button", { name: "Biggest moves" }));
  expect(order()).toEqual(["BTC", "ETH", "MISSING"]);
});

test("a coin has a box only while coins are being copied to another list", async () => {
  const handlers = props();
  const page = render(<WatchlistsPage {...handlers} />);
  const boxes = () => screen.queryAllByRole("checkbox", { name: /^Select / });
  const copy = () => screen.getByRole("button", { name: "Copy coins to another list" });
  const create = () => screen.getByRole("button", { name: "Create list from selection" });
  expect(boxes()).toHaveLength(0);
  expect(screen.queryByRole("button", { name: "Create list from selection" })).toBeNull();

  fireEvent.click(copy());
  expect(boxes()).toHaveLength(3);
  expect(screen.getByRole("status")).toHaveTextContent("Tick the coins to copy");
  expect(create()).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", { name: "Select BTC" }));
  expect(screen.getByRole("status")).toHaveTextContent("1 selected");
  fireEvent.click(create());
  await waitFor(() => expect(handlers.onCreateWatchlist).toHaveBeenCalledWith(["BTC"]));
  await waitFor(() => expect(boxes()).toHaveLength(0));

  fireEvent.click(copy());
  fireEvent.click(screen.getByRole("checkbox", { name: "Select ETH" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Select BTC" }));
  fireEvent.change(screen.getByRole("combobox", { name: "Copy selected assets to watchlist" }), { target: { value: "two" } });
  await waitFor(() => expect(handlers.onAddItem.mock.calls).toEqual([["two", "ETH"], ["two", "BTC"]]));
  await waitFor(() => expect(boxes()).toHaveLength(0));

  // Cancelled, or left behind with the list it was for, nothing stays ticked.
  fireEvent.click(copy());
  fireEvent.click(screen.getByRole("checkbox", { name: "Select BTC" }));
  fireEvent.click(screen.getByRole("button", { name: "Cancel copying" }));
  fireEvent.click(copy());
  expect(screen.getByRole("status")).toHaveTextContent("Tick the coins to copy");
  page.rerender(<WatchlistsPage {...handlers} selectedWatchlistId="two" />);
  expect(screen.queryByRole("button", { name: /copying|Copy coins/ })).toBeNull(); // nothing in it to copy
  page.rerender(<WatchlistsPage {...handlers} />);
  expect(boxes()).toHaveLength(0);
});

test("view settings remain specific to each list", () => {
  const handlers = props();
  const page = render(<WatchlistsPage {...handlers} />);
  fireEvent.click(screen.getByRole("button", { name: "Cards", exact: true }));
  expect(document.querySelector(".mw-watchlist-grid--cards")).not.toBeNull();
  page.rerender(<WatchlistsPage {...handlers} selectedWatchlistId="two" />);
  expect(screen.getByRole("button", { name: "List", exact: true }).getAttribute("aria-pressed")).toBe("true");
  page.rerender(<WatchlistsPage {...handlers} />);
  expect(screen.getByRole("button", { name: "Cards", exact: true }).getAttribute("aria-pressed")).toBe("true");
});

test("list view shows every window as aligned columns and highlights the sort window", async () => {
  render(<WatchlistsPage {...props()} />);
  fireEvent.click(screen.getByRole("button", { name: "List", exact: true }));
  await waitFor(() => expect(card("BTC").textContent).toContain("+5.00%"));
  const head = document.querySelector(".mw-watchlist-listhead");
  expect(head.textContent).toContain("1 min");
  expect(head.querySelector(".is-selected").textContent).toBe("24 hr");
  expect(card("BTC").querySelectorAll(".mw-market-move")).toHaveLength(4);
  expect(card("BTC").querySelector(".mw-market-move.is-selected").textContent).toContain("+5.00%");
  // Missing changes are a dash in the table, with the reason on hover.
  expect(card("ETH").textContent).not.toContain("Unavailable");
  expect(card("ETH").querySelector('[title="3 min: change unavailable"]')).not.toBeNull();
});

test("view settings belong to the account, so a shared browser never mixes them", () => {
  const first = render(<WatchlistsPage key="a" owner="a@example.test" {...props()} />);
  fireEvent.click(screen.getByRole("button", { name: "Compact", exact: true }));
  expect(JSON.parse(localStorage.getItem(watchlistViewsKey("a@example.test")))).toMatchObject({ one: { view: "compact" } });
  first.unmount();

  const second = render(<WatchlistsPage key="b" owner="b@example.test" {...props()} />);
  expect(screen.getByRole("button", { name: "List", exact: true }).getAttribute("aria-pressed")).toBe("true");
  second.unmount();

  render(<WatchlistsPage key="a2" owner="a@example.test" {...props()} />);
  expect(screen.getByRole("button", { name: "Compact", exact: true }).getAttribute("aria-pressed")).toBe("true");
});

const withDrawer = (ui) => render(<CoinDetailProvider renderDrawer={({ symbol, context }) =>
  <div role="dialog" aria-label={`${symbol} coin detail`}>{context?.source}</div>}>{ui}</CoinDetailProvider>);

test.each(["cards", "compact", "list"])("in %s view a coin's name and logo open the coin drawer", (view) => {
  localStorage.setItem(watchlistViewsKey("guest"), JSON.stringify({ one: { view } }));
  withDrawer(<WatchlistsPage {...props()} />);
  fireEvent.click(within(card("BTC")).getByRole("button", { name: "BTC" }));
  expect(screen.getByRole("dialog", { name: "BTC coin detail" })).toHaveTextContent("watchlists");
  fireEvent.click(card("ETH").querySelector(".cp-coin-open--mark"));
  expect(screen.getByRole("dialog", { name: "ETH coin detail" })).toBeInTheDocument();
});

test("selecting or removing a coin never opens its drawer", () => {
  const handlers = props();
  withDrawer(<WatchlistsPage {...handlers} />);
  fireEvent.click(screen.getByRole("button", { name: "Copy coins to another list" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Select BTC" }));
  expect(screen.getByRole("checkbox", { name: "Select BTC" })).toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: "Remove BTC" }));
  expect(handlers.onRemoveItem).toHaveBeenCalledWith("one", "BTC");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test("coins sit under Hot, In between and Cold with profit and loss, tiny holdings folded", async () => {
  const day = { updated_at: Date.now()/1000, stale: false, products: { "BTC-USD": { price: 100, pct_24h: 5 }, "ETH-USD": { price: 50, pct_24h: -8 }, "MISSING-USD": { price: 1, pct_24h: -4 } } };
  const holdings = [
    { symbol: "BTC", quantity: 1, market_value_usd: 100, unrealized_pnl_usd: 20 },
    { symbol: "MISSING", quantity: 0.5, market_value_usd: 0.5, unrealized_pnl_usd: -2 },
  ];
  fetch.mockImplementation(async (url) => ({ ok: true, status: 200, headers: { get: () => "application/json" },
    json: async () => (String(url).includes("/api/portfolio") ? { holdings } : day), text: async () => JSON.stringify({ holdings }) }));
  render(<WatchlistsPage {...props()} />);
  const group = (name) => screen.getByRole("region", { name });
  await waitFor(() => expect(group("Hot").textContent).toContain("+$20.00"));
  expect(card("BTC").querySelector(".mw-watchlist-pnl").textContent).toBe("+$20.00+25.00%");
  expect(card("ETH").querySelector(".mw-watchlist-pnl").textContent).toBe("Not held");
  expect(group("Cold").textContent).not.toContain("MISSING");
  fireEvent.click(within(group("Cold")).getByRole("button", { name: "Show 1 worth under $1" }));
  expect(card("MISSING").textContent).toContain("-$2.00");
  fireEvent.click(within(group("Cold")).getByRole("button", { name: /Cold/ }));
  expect(group("Cold").querySelector("article")).toBeNull();
});
