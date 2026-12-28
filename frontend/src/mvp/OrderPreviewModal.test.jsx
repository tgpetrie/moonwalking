import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import Decimal from "decimal.js";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import OrderPreviewModal from "./OrderPreviewModal.jsx";
import { buildOrderTicket, previewOrder, submitOrder } from "./coinbaseOrdersClient.js";
import { CLOSEST, TIERS } from "./stopTiers.js";

// The network is faked at fetch, so these run the real client under the modal.

const PREVIEW = "/api/portfolio/orders/preview";
const SUBMIT = "/api/portfolio/orders/submit";
const HISTORY = "/api/portfolio/stops/history";
const RULES = { price_increment: "0.01", base_increment: "0.001" };

const qnt = (overrides = {}) => ({
  symbol: "QNT", quantity: 15.19, available_quantity: 15.19, held_quantity: 0, orders_known: true, open_orders: [],
  price_usd: 115, market_value_usd: 1746.85, volume_24h_usd: 9_000_000, ...RULES,
  risk_levels: { stop: 108.5, support_low: 109, support_high: 111, trim: 130, hourly_atr: 1 },
  ...overrides,
});
const partlyLocked = (overrides = {}) => qnt({
  available_quantity: 5.19, held_quantity: 10,
  open_orders: [{ order_id: "resting-1", side: "SELL", product_id: "QNT-USDC", order_type: "stop_limit", remaining_size: 10, stop_price: 105, limit_price: 104 }],
  ...overrides,
});
const lockedBalance = {
  total: "15.19", free: "5.19", locked: "10", locked_in_orders: "10", locked_other: "0", orders_known: true,
  open_sells: [{ order_id: "resting-1", product_id: "QNT-USDC", order_type: "stop_limit", size: "10", stop_price: "105", limit_price: "104", stranded: false }],
};
const answer = (status, payload) => ({ status, ok: status === 200, json: async () => payload });
const refuse = (status, code, error, details = {}) => answer(status, { status: "rejected", code, error, ...details });
const html = (status) => ({ status, ok: false, json: async () => { throw new SyntaxError("not JSON"); } });

let previews = 0;
function previewed(body, overrides = {}) {
  previews += 1;
  const gross = new Decimal(body.base_size).times(body.limit_price);
  const stop = body.stop_price ?? null;
  const gap = stop && new Decimal(stop).minus(body.limit_price);
  return answer(200, {
    status: "previewed", preview_id: `preview-${previews}`, client_order_id: `client-${previews}`, expires_in_seconds: 30,
    symbol: body.symbol, intent: body.intent, product_id: `${body.symbol}-USDC`, side: "SELL",
    base_size: body.base_size, limit_price: body.limit_price, stop_price: stop, best_bid: "114.98", best_ask: "115.02",
    limit_buffer: gap ? { per_coin: gap.toFixed(), pct: gap.div(stop).times(100).toNumber(), ticks: 44, value: gap.times(body.base_size).toFixed() } : null,
    balance: { total: "15.19", free: "15.19", locked: "0", open_sells: [], orders_known: true },
    gross_proceeds: gross.toFixed(), estimated_fee: "6.57", commission_rate_pct: 0.4, net_proceeds: gross.minus("6.57").toFixed(),
    warnings: [], adjustments: [], ...overrides,
  });
}
const placed = (overrides = {}) => answer(200, {
  status: "submitted", order_id: "venue-order-9", client_order_id: "client-1", symbol: "QNT", product_id: "QNT-USDC",
  base_size: "15.19", limit_price: "108.06", stop_price: "108.5", ...overrides,
});

// Hit in 90% of cases at 0.5% under the price, in 20% at 5.5% and in 15% at 6%.
const past = {
  available: true, days: 25, step_pct: 0.5, hit_pct: [90, 80, 70, 60, 55, 50, 45, 40, 35, 30, 20, 15, 10, 5],
  back_pct: Array(14).fill(60), chart: { start: 1798000000, low: [108, 110, 113], high: [112, 115, 116], close: [111, 114, 115] },
};

let onPreview;
let onSubmit;
let onHistory;
const sent = (path) => fetch.mock.calls.filter(([url]) => url === path).map(([, init]) => JSON.parse(init.body));
const button = (name) => screen.getByRole("button", { name });
const confirmButton = () => button("Confirm & Place on Coinbase");
const row = (name) => screen.getByText(name, { selector: "dt" }).nextElementSibling;
const ready = async () => { await screen.findByText(/^Preview expires in/); };
const slider = () => screen.getByRole("slider", { name: "QNT stop, how close to the price" });
const slide = (to) => fireEvent.change(slider(), { target: { value: String(to) } });
const names = () => screen.getByRole("group", { name: "QNT stop, how close to the price, by name" });
const open = (holding = qnt(), props = {}) => render(<OrderPreviewModal holding={holding} onClose={() => {}} {...props} />);

beforeEach(() => {
  previews = 0;
  onPreview = (body) => previewed(body);
  onSubmit = () => placed();
  onHistory = ({ symbols }) => answer(200, { status: "ok", coins: Object.fromEntries(symbols.map((symbol) => [symbol, past])) });
  const server = { [PREVIEW]: (...asked) => onPreview(...asked), [SUBMIT]: (...asked) => onSubmit(...asked), [HISTORY]: (...asked) => onHistory(...asked) };
  vi.stubGlobal("fetch", vi.fn(async (url, init) => server[url](JSON.parse(init.body), init)));
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

describe("the ticket", () => {
  const ticket = (holding, choice = {}) => buildOrderTicket({ holding, rules: holding, intent: "protect", slicePct: 100, ...choice });
  const penny = (symbol, price, tick, stop) => qnt({
    symbol, quantity: 250000, price_usd: price, market_value_usd: price * 250000, price_increment: tick, base_increment: "1",
    risk_levels: { stop, support_low: stop, support_high: price, trim: price * 1.2, hourly_atr: price * 0.01 },
  });

  it.each([
    ["AMP", 0.00045, "0.0000001", 0.00043],
    ["AMP on a coarse step", 0.00045, "0.00001", 0.00043],
    ["COTI", 0.00595, "0.000001", 0.0057],
    ["COTI on a coarse step", 0.00595, "0.0001", 0.0057],
    ["LMTS", 0.013, "0.00001", 0.0125],
    ["LMTS on a coarse step", 0.013, "0.0001", 0.0125],
  ])("keeps 2 price steps between stop and limit for %s", (_name, price, tick, stop) => {
    for (const { place } of TIERS) {
      const { body } = ticket(penny("AMP", price, tick, stop), { place });
      const gap = new Decimal(body.stop_price).minus(body.limit_price);
      expect(gap.gte(new Decimal(tick).times(2))).toBe(true);
      for (const value of [body.stop_price, body.limit_price]) {
        expect(value).toMatch(/^\d+(\.\d+)?$/); // never 4.5e-7
        expect(new Decimal(value).mod(tick).isZero()).toBe(true);
      }
    }
  });

  it("says so when the price step leaves no room for a limit", () => {
    expect(ticket(penny("AMP", 0.00045, "0.0002", 0.0004)).unavailable).toMatch(/leaves no room/);
  });

  it("widens the limit buffer for thinly traded coins", () => {
    expect(ticket(qnt()).body).toEqual({ symbol: "QNT", intent: "protect", base_size: "15.19", stop_price: "108.5", limit_price: "108.06" });
    expect(ticket(qnt({ volume_24h_usd: 600_000 }))).toMatchObject({ bufferPct: 1, body: { limit_price: "107.41" } });
    expect(ticket(qnt({ volume_24h_usd: 100_000 }))).toMatchObject({ bufferPct: 1.5, body: { limit_price: "106.87" } });
  });

  it.each([
    [25, "3.797"], [50, "7.595"], [100, "15.19"],
  ])("rounds a %i%% trim down to the size step", (slicePct, base_size) => {
    expect(ticket(qnt(), { intent: "trim", slicePct }).body).toEqual({ symbol: "QNT", intent: "trim", base_size, limit_price: "130" });
  });

  it.each([
    ["a stale price", { price_feed_stale: true }, {}, /no live price for this coin right now/],
    ["a passed stop with nothing to work a new one out from", { price_usd: 108, risk_levels: { stop: 108.5 } }, {}, /^No stop under the live price can be worked out for this coin yet\.$/],
    ["a slice under one size step", { base_increment: "100" }, {}, /smaller than Coinbase can sell/],
    ["no levels", { risk_levels: {} }, {}, /No stop level yet/],
  ])("makes no order for %s", (_name, holding, choice, reason) => {
    const result = ticket(qnt(holding), choice);
    expect(result.unavailable).toMatch(reason);
    expect(result.body).toBeUndefined();
  });
});

describe("the stop tiers", () => {
  const ticket = (holding, place) => buildOrderTicket({ holding: qnt(holding), rules: RULES, intent: "protect", slicePct: 100, place });
  const deep = { risk_levels: { ...qnt().risk_levels, stop: 114 } };

  it.each([
    ["conservative", 0, deep, "110.2", "Conservative: 4.8x hourly ATR under the live price"],
    ["normal", 10, deep, "114", "Your swing stop level"],
    ["aggressive", 20, {}, "111.15", "Aggressive: Halfway between Normal and Very aggressive"],
    ["very aggressive", 30, {}, "113.8", "Very aggressive: 1.2x hourly ATR under the live price"],
    // The saved stop is already further away than this tier would start.
    ["conservative", 0, {}, "108.5", "Same as Normal for this coin. Your swing stop level"],
    // And here it is already closer.
    ["very aggressive", 30, deep, "114", "Same as Normal for this coin. Your swing stop level"],
  ])("rests a %s stop where the shared rule puts it", (_name, place, holding, stop_price, basis) => {
    expect(ticket(holding, place)).toMatchObject({ basis, body: { stop_price } });
  });

  it("starts every tier under the price once the saved stop is passed", () => {
    const stops = TIERS.map(({ place }) => ticket({ price_usd: 108 }, place).body.stop_price);
    expect(stops).toEqual(["103.2", "105", "105.9", "106.8"]);
  });

  it("never gets further from the price as the slider goes up, and ends right under it", () => {
    const stops = Array.from({ length: CLOSEST + 1 }, (_, place) => Number(ticket({}, place).body.stop_price));
    expect(stops).toEqual([...stops].sort((a, b) => a - b));
    expect(new Set(stops).size).toBeGreaterThan(20);
    expect(stops.at(-1)).toBeCloseTo(115 * 0.996, 1); // 0.4% under it
  });
});

describe("a stop the price has already passed", () => {
  const ticket = (holding, choice = {}) => buildOrderTicket({ holding, rules: holding, intent: "protect", slicePct: 100, ...choice });
  const aurora = {
    symbol: "AURORA", quantity: 1000, available_quantity: 1000, price_usd: 0.025757, volume_24h_usd: 90_000, tier: "small",
    price_increment: "0.000001", base_increment: "0.1", risk_levels: { stop: 0.026309, support_low: 0.0242, support_high: 0.0246, trim: 0.029 },
    briefEntry: { active_stop: 0.026309, deep_structure_floor: 0.023575, hourly_atr: 0.0003, atr_48h: 0.00035 },
  };

  it("previews AURORA at a level under the price", () => {
    const result = ticket(aurora);
    expect(result.body).toEqual({ symbol: "AURORA", intent: "protect", base_size: "1000", stop_price: "0.024882", limit_price: "0.024508" });
    expect(result.basis).toBe("2.5x hourly ATR under the live price");
    expect(ticket({ ...aurora, price_usd: 0.028 }).body.stop_price).toBe("0.026309");
  });

  it("goes by a live bid that is newer and lower than the page's price", () => {
    expect(ticket(qnt(), { bid: "108.2" }).body).toMatchObject({ stop_price: "105.2", limit_price: "104.77" });
    expect(ticket(qnt(), { bid: "116" }).body.stop_price).toBe("108.5");
  });

  it("shows and sends only the level under the price, without a word about the old one", async () => {
    open(qnt({ price_usd: 108 }));
    await ready();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("dialog")).not.toHaveTextContent(/breached|passed|108\.50/);
    expect(row("Stop")).toHaveTextContent("$105.00");
    expect(sent(PREVIEW)).toEqual([expect.objectContaining({ stop_price: "105", limit_price: "104.58" })]);
    expect(confirmButton()).toBeEnabled();
  });

  it("locks Confirm when price falls to the previewed stop, until a refresh", async () => {
    const view = open();
    await ready();
    const fallen = qnt({ price_usd: 108.5 });
    view.rerender(<OrderPreviewModal holding={fallen} onClose={() => {}} />);
    expect(screen.getByRole("alert")).toHaveTextContent(/QNT is at \$108\.50, at or below the \$108\.50 stop\. Refresh/);
    expect(confirmButton()).toBeDisabled();
    fireEvent.click(confirmButton());
    expect(sent(SUBMIT)).toEqual([]);
    fireEvent.click(button("Refresh Preview"));
    await waitFor(() => expect(row("Stop")).toHaveTextContent("$105.50"));
    await ready();
    expect(confirmButton()).toBeEnabled();
  });

  it("moves under the live bid after the server refuses a passed stop", async () => {
    onPreview = (body) => (Number(body.stop_price) >= 108
      ? refuse(422, "invalid_stop_price", "Price has reached this stop: it is $108 now.", { best_bid: "108" }) : previewed(body, { best_bid: "108" }));
    open();
    expect(await screen.findByText("Price has reached this stop: it is $108 now.")).toBeInTheDocument();
    expect(confirmButton()).toBeDisabled();
    fireEvent.click(button("Refresh Preview"));
    await ready();
    expect(row("Stop")).toHaveTextContent("$105.00");
  });

  it("shows only the level under the price on a server with live orders off", async () => {
    onPreview = () => refuse(403, "live_orders_disabled", "Live orders are off.");
    open(qnt({ price_usd: 108 }));
    expect(await screen.findByText(/^Real orders are off/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(row("Stop")).toHaveTextContent("$105.00");
    expect(confirmButton()).toBeDisabled();
  });
});

describe("a trim's limit", () => {
  const trim = (holding, choice = {}) => buildOrderTicket({ holding: qnt(holding), rules: RULES, intent: "trim", slicePct: 100, ...choice });
  const reached = /^Trim target reached, so this rests just above the live price$/;

  it.each([
    ["at the target while price is under it", {}, {}, "130", /^Your trim target$/],
    ["above a price that is past the target", { price_usd: 131 }, {}, "131.14", reached],
    ["above a price that is exactly at the target", { price_usd: 130 }, {}, "130.13", reached],
    ["above a live bid newer than the page's price", {}, { bid: "131.2" }, "131.34", reached],
    ["above the page's price when that is the higher one", { price_usd: 131 }, { bid: "130.5" }, "131.14", reached],
    ["above the price when the price steps are unknown", { price_usd: 131 }, { rules: null }, "131.131", reached],
  ])("rests %s", (_name, holding, choice, limit_price, basis) => {
    const result = trim(holding, choice);
    expect(result.body).toEqual({ symbol: "QNT", intent: "trim", base_size: "15.19", limit_price });
    expect(result.basis).toMatch(basis);
  });

  it("moves up a whole step on a coarse sub-penny coin", () => {
    const amp = { symbol: "AMP", price_usd: 0.00051, risk_levels: { stop: 0.0004, trim: 0.0005 } };
    expect(trim(amp, { rules: { price_increment: "0.00001", base_increment: "1" } }).body.limit_price).toBe("0.00052");
  });
});

describe("the client", () => {
  const ids = { preview_id: "p", client_order_id: "c" };

  it.each([
    ["an accepted order", () => placed(), false, "placed"],
    ["a refusal", () => refuse(422, "venue_rejected", "No"), false, "refused"],
    ["an expired preview", () => refuse(410, "preview_expired", "Expired"), true, "refused"],
    ["the server's own unknown", () => answer(502, { status: "unknown", code: "order_outcome_unknown", error: "?" }), false, "unknown"],
    ["a submit already running", () => refuse(409, "submit_in_progress", "Busy"), false, "unknown"],
    ["a crash page", () => html(500), false, "unknown"],
    ["a proxy error", () => answer(502, { ok: false, error: "backend_unreachable" }), false, "unknown"],
    ["a success without an order id", () => placed({ order_id: null }), false, "unknown"],
    ["no connection", () => { throw new TypeError("Failed to fetch"); }, false, "unknown"],
    ["signed out before sending", () => refuse(401, "unauthorized", "Sign in"), false, "refused"],
    ["signed out while checking a lost order", () => refuse(401, "unauthorized", "Sign in"), true, "unknown"],
    ["a restarted server while checking a lost order", () => refuse(404, "preview_not_found", "Gone"), true, "unknown"],
  ])("reads %s", async (_name, reply, retry, outcome) => {
    onSubmit = reply;
    await expect(submitOrder(ids, { retry })).resolves.toMatchObject({ outcome });
    expect(sent(SUBMIT)).toEqual([ids]);
  });

  it("gives up on a server that never answers, without calling it a refusal", async () => {
    vi.useFakeTimers();
    onSubmit = (_body, { signal }) => new Promise((_, reject) => { signal.addEventListener("abort", () => reject(new Error("aborted"))); });
    const result = submitOrder(ids);
    await vi.advanceTimersByTimeAsync(60_000);
    await expect(result).resolves.toMatchObject({ outcome: "unknown" });
  });

  it("never treats a broken preview answer as a preview", async () => {
    onPreview = () => answer(200, { status: "previewed" });
    await expect(previewOrder({})).rejects.toMatchObject({ code: "unreadable" });
    onPreview = (body) => previewed(body, { expires_in_seconds: undefined }); // no countdown, no confirm
    await expect(previewOrder({ symbol: "QNT", base_size: "1", limit_price: "1" })).rejects.toMatchObject({ code: "unreadable" });
    onPreview = () => { throw new TypeError("Failed to fetch"); };
    await expect(previewOrder({})).rejects.toMatchObject({ code: "unreachable", message: expect.stringMatching(/No order was sent/) });
  });
});

describe("OrderPreviewModal", () => {
  it("shows nothing without a holding", () => {
    open(null);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("previews a full swing stop with Coinbase's fee, buffer and net", async () => {
    open();
    await ready();
    expect(sent(PREVIEW)).toEqual([{ symbol: "QNT", intent: "protect", base_size: "15.19", stop_price: "108.5", limit_price: "108.06" }]);
    expect(screen.getByRole("dialog", { name: "Sell QNT on Coinbase" })).toBeInTheDocument();
    expect(screen.getByText("Coinbase preview")).toBeInTheDocument();
    expect(row("Sell")).toHaveTextContent("15.19 QNT on QNT-USDC");
    expect(row("Stop")).toHaveTextContent("$108.50");
    expect(row("Limit")).toHaveTextContent("$108.06");
    expect(row("Slippage buffer")).toHaveTextContent("0.41% · up to $6.68");
    expect(row("Coinbase fee")).toHaveTextContent("$6.57 (0.40%)");
    expect(row("You keep at least")).toHaveTextContent("$1,634.86 after the fee. Worth $1,746.85 now.");
    // In sight before anything is pressed, not only inside the folded details.
    expect(screen.getByText(/^Coinbase fee if it sells/)).toHaveTextContent("Coinbase fee if it sells: about $6.57, already taken off what you keep.");
    // 15.19 coins at $107.19 cost $1,634.73 with Coinbase's 0.4%.
    expect(row("Buy the same back at")).toHaveTextContent("$107.19 or lower for one QNT, both fees counted.");
    expect(screen.getByText(/^Price has to drop/)).toHaveTextContent("Price has to drop 0.81% below your limit before that money buys the same 15.19 QNT again. The fee is counted both times.");
    expect(sent(SUBMIT)).toEqual([]);
  });

  it("asks one thing at a time, and folds away what only some want to see", async () => {
    open();
    await ready();
    expect(screen.getByText("You have 15.19 QNT, worth $1,746.85. One QNT is $115.00 now.")).toBeInTheDocument();
    for (const question of ["What do you want to do?", "How much of your QNT?", "How far can QNT fall before it sells?"]) {
      expect(screen.getByRole("region", { name: question })).toBeInTheDocument();
    }
    expect(screen.getByRole("region", { name: "How much of your QNT?" })).toHaveTextContent("15.19 QNT · $1,746.85");
    expect(button("Protect / Stop-Limit")).toHaveAccessibleDescription("Sells only if the price falls to your stop.");
    expect(button("Trim / Limit Sell")).toHaveAccessibleDescription("Sells once the price rises to your target.");
    const outcome = screen.getByRole("region", { name: "What this does" });
    expect(outcome).toHaveTextContent("If one QNT falls to $108.50, this sells 15.19 QNT for $108.06 or more each. If the price drops right past that, it may not sell.");
    for (const name of ["Order details", "Show price history"]) expect(screen.getByText(name, { selector: "summary" }).closest("details")).not.toHaveAttribute("open");

    fireEvent.click(button("Trim / Limit Sell"));
    await ready();
    expect(screen.getByRole("region", { name: "At what price?" })).toHaveTextContent("$130.00Your trim target, 13.04% above the price now.");
    expect(screen.queryByRole("slider")).toBeNull();
    expect(outcome).toHaveTextContent("Once one QNT rises to $130.00, this sells 3.797 QNT, never for less than that.");
  });

  it.each([
    ["the account's fee when the sale is charged less", 0.006, "$106.98"],
    ["the sale's own fee when that is higher", 0.0025, "$107.19"],
  ])("buys back at %s", async (_name, fee_rate, most) => {
    open(qnt({ fee_rate }));
    await ready();
    expect(row("Coinbase fee")).toHaveTextContent("$6.57 (0.40%)");
    expect(row("Buy the same back at")).toHaveTextContent(`${most} or lower`);
  });

  it.each([
    ["a busy coin", 9_000_000, "0.4% under the stop so a fast drop can still fill."],
    ["a mid-size coin", 600_000, "1% under the stop so a fast drop can still fill. It is wider here because this coin trades under $1M a day."],
    ["a thin coin", 100_000, "1.5% under the stop so a fast drop can still fill. It is wider here because this coin trades under $250K a day."],
  ])("says how far under the stop the limit sits, and why, for %s", async (_name, volume_24h_usd, words) => {
    open(qnt({ volume_24h_usd }));
    await ready();
    expect(screen.getByText(/^The limit sits/).textContent).toBe(`The limit sits about ${words}`);
  });

  it("opens where the slider was left", async () => {
    open(qnt(), { initialPlace: 30 });
    await ready();
    expect(slider()).toHaveValue("30");
    expect(button("Very aggressive")).toHaveAttribute("aria-pressed", "true");
    expect(sent(PREVIEW)).toEqual([expect.objectContaining({ stop_price: "113.8", limit_price: "113.34" })]);
  });

  it("changes its name and its numbers as the slider moves", async () => {
    onPreview = () => refuse(403, "live_orders_disabled", "Live orders are off.");
    open();
    await screen.findByText(/^Real orders are off/);
    const seen = [0, 5, 6, 15, 16, 25, 26, 40].map((at) => {
      slide(at);
      const [lit, ...others] = within(names()).getAllByRole("button").filter((name) => name.getAttribute("aria-pressed") === "true");
      expect(others).toEqual([]);
      expect(slider().getAttribute("aria-valuetext")).toBe(`${lit.textContent}: stop ${row("Stop").textContent}, keeps at least ${row("You keep at least").querySelector("b").textContent}`);
      return [lit.textContent, row("Stop").textContent];
    });
    expect(seen).toEqual([
      ["Conservative", "$108.50"], ["Conservative", "$108.50"], ["Normal", "$108.50"], ["Normal", "$109.85"],
      ["Aggressive", "$110.16"], ["Aggressive", "$112.42"], ["Very aggressive", "$112.72"], ["Very aggressive", "$114.54"],
    ]);
    fireEvent.click(button("Aggressive"));
    expect(slider()).toHaveValue("20");
    expect(screen.getByText(/^Stop at/)).toHaveTextContent("Stop at $111.15, 3.35% under the price now.");
    fireEvent.click(button("Conservative"));
    expect(screen.getByText(/^Stop at/)).toHaveTextContent("Stop at $108.50, 5.65% under the price now. For this coin that is the same as Normal.");
  });

  it("asks Coinbase once the slider is still, not at every step", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    open();
    await ready();
    for (const at of [12, 15, 18, 20]) {
      slide(at);
      act(() => { vi.advanceTimersByTime(100); });
    }
    expect(sent(PREVIEW)).toHaveLength(1);
    // What shows is where the slider is by now, and that has no preview to confirm yet.
    expect(row("Stop")).toHaveTextContent("$111.15");
    expect(confirmButton()).toBeDisabled();
    act(() => { vi.advanceTimersByTime(400); });
    await ready();
    expect(sent(PREVIEW)).toHaveLength(2);
    expect(sent(PREVIEW)[1]).toMatchObject({ stop_price: "111.15", limit_price: "110.7" });
    expect(confirmButton()).toBeEnabled();
  });

  it("says how often a stop there was hit, and when one is very close", async () => {
    open(qnt({ risk_levels: { ...qnt().risk_levels, hourly_atr: 1.5 } }));
    await ready();
    const outcome = screen.getByRole("region", { name: "What this does" });
    await waitFor(() => expect(outcome).toHaveTextContent("A stop at this distance was hit within 8 hours 18% of the time, going by the last 25 days."));
    expect(fetch.mock.calls.filter(([url]) => url === HISTORY).map(([, init]) => JSON.parse(init.body))).toEqual([{ symbols: ["QNT"] }]);
    expect(outcome).not.toHaveTextContent(/ordinary dip|costs in fees|right away/);
    expect(screen.getByRole("img", { name: /^Price of one QNT, last 7 days.* It is \$115\.00 now, the stop \$108\.50\.$/ })).toBeInTheDocument();
    slide(CLOSEST);
    expect(outcome).toHaveTextContent("Closer than QNT moves in a normal hour (1.30%), so an ordinary dip can hit it.");
  });

  it("works without past prices", async () => {
    onHistory = () => { throw new TypeError("Failed to fetch"); };
    open();
    await ready();
    // In the chart's place, and again where a number would come from it.
    expect(await screen.findAllByText(/Past prices did not load\.$/)).toHaveLength(2);
    expect(screen.getByRole("region", { name: "What this does" })).not.toHaveTextContent(/8 hours/);
    expect(confirmButton()).toBeEnabled();
  });

  it("re-previews for another stop, a trim and each share", async () => {
    open();
    await ready();
    expect(button("Normal")).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(button("Aggressive"));
    await waitFor(() => expect(sent(PREVIEW)).toHaveLength(2));
    expect(sent(PREVIEW)[1]).toMatchObject({ intent: "protect", stop_price: "111.15", limit_price: "110.7" });

    fireEvent.click(button("Trim / Limit Sell"));
    await waitFor(() => expect(sent(PREVIEW)).toHaveLength(3));
    expect(screen.queryByRole("slider")).toBeNull();
    fireEvent.click(button("50%"));
    fireEvent.click(button("100%"));
    await waitFor(() => expect(sent(PREVIEW)).toHaveLength(5));
    expect(sent(PREVIEW).slice(2)).toEqual(["3.797", "7.595", "15.19"].map((base_size) => ({ symbol: "QNT", intent: "trim", base_size, limit_price: "130" })));
    await ready();
    expect(row("Buy the same back at")).toHaveTextContent("$129.05 or lower");
    expect(row("Slippage buffer")).toHaveTextContent("can't sell below the limit");
    expect(button("100%")).toHaveAttribute("aria-pressed", "true");
  });

  it("shows every digit of a sub-penny price", async () => {
    open(qnt({ symbol: "AMP", quantity: 250000, available_quantity: 250000, price_usd: 0.00045, market_value_usd: 112.5, price_increment: "0.0000001",
      base_increment: "1", risk_levels: { stop: 0.0004301, support_low: 0.00043, support_high: 0.00044, trim: 0.0005, hourly_atr: 0.000004 } }));
    await ready();
    expect(row("Stop")).toHaveTextContent("$0.0004301");
    expect(row("Limit")).toHaveTextContent("$0.0004283");
    expect(row("Buy the same back at")).toHaveTextContent("$0.0004004 or lower");
    expect(row("Sell")).toHaveTextContent("250,000 AMP");
  });

  it("ignores a preview that arrives after the choice changed", async () => {
    let answerFirst;
    onPreview = (body) => (body.intent === "protect" ? new Promise((resolve) => { answerFirst = () => resolve(previewed(body)); }) : previewed(body));
    open();
    await waitFor(() => expect(answerFirst).toBeTypeOf("function"));
    fireEvent.click(button("Trim / Limit Sell"));
    await ready();
    await act(async () => { answerFirst(); });
    expect(row("Limit")).toHaveTextContent("$130.00");
    fireEvent.click(confirmButton());
    await screen.findByText("Order placed on Coinbase");
    expect(row("Buy the same back at")).toHaveTextContent("$127.75 or lower");
    expect(sent(SUBMIT)).toEqual([{ preview_id: "preview-1", client_order_id: "client-1" }]);
  });

  it("does not move the order when the live price does, until Refresh", async () => {
    const view = open();
    await ready();
    view.rerender(<OrderPreviewModal holding={qnt({ price_usd: 116, risk_levels: { ...qnt().risk_levels, stop: 109.5 } })} onClose={() => {}} />);
    expect(row("Stop")).toHaveTextContent("$108.50");
    expect(sent(PREVIEW)).toHaveLength(1);
    fireEvent.click(button("Refresh Preview"));
    await waitFor(() => expect(row("Stop")).toHaveTextContent("$109.50"));
    expect(sent(PREVIEW)).toHaveLength(2);
  });

  it("counts down 30 seconds, then needs a new preview", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    open();
    await ready();
    expect(screen.getByRole("timer")).toHaveTextContent(/expires in (30|29)s/);
    act(() => { vi.advanceTimersByTime(20_000); });
    expect(screen.getByRole("timer")).toHaveTextContent(/expires in (10|9)s/);
    expect(confirmButton()).toBeEnabled();
    act(() => { vi.advanceTimersByTime(10_000); });
    expect(screen.getByText("Preview expired. Refresh it to continue.")).toBeInTheDocument();
    expect(confirmButton()).toBeDisabled();
    fireEvent.click(button("Refresh Preview"));
    await ready();
    expect(confirmButton()).toBeEnabled();
    fireEvent.click(confirmButton());
    await screen.findByText("Order placed on Coinbase");
    expect(sent(SUBMIT)).toEqual([{ preview_id: "preview-2", client_order_id: "client-2" }]);
  });

  it("is read-only with estimates while live orders are off", async () => {
    onPreview = () => refuse(403, "live_orders_disabled", "Live orders are turned off on this server.");
    const view = open();
    expect(await screen.findByText("Real orders are off, so nothing can be placed yet. These numbers are estimates.")).toBeInTheDocument();
    expect(screen.getByText("Estimate")).toBeInTheDocument();
    expect(row("Estimated fee")).toHaveTextContent("$9.85 (0.60%)");
    expect(row("You keep at least")).toHaveTextContent("$1,631.58 after the estimated fee. Worth $1,746.85 now.");
    expect(row("Buy the same back at")).toHaveTextContent("$106.77 or lower");
    expect(confirmButton()).toBeDisabled();
    expect(screen.queryByRole("timer")).toBeNull();
    fireEvent.click(button("Aggressive"));
    expect(row("Stop")).toHaveTextContent("$111.15");
    // With nothing to confirm there is nothing to refresh: the numbers follow the price.
    expect(screen.queryByRole("button", { name: "Refresh Preview" })).toBeNull();
    view.rerender(<OrderPreviewModal holding={qnt({ price_usd: 120, risk_levels: { ...qnt().risk_levels, stop: 112 } })} onClose={() => {}} />);
    expect(row("Stop")).toHaveTextContent("$115.40");
    expect(row("You keep at least")).toHaveTextContent("Worth $1,822.80 now.");
    fireEvent.click(button("50%"));
    expect(row("Sell")).toHaveTextContent("7.595 QNT");
    expect(sent(PREVIEW)).toHaveLength(1);
  });

  it("starts a partly locked coin at what is free", async () => {
    onPreview = (body) => previewed(body, { balance: lockedBalance });
    open(partlyLocked());
    await ready();
    expect(sent(PREVIEW)[0]).toMatchObject({ intent: "protect", base_size: "5.19", stop_price: "108.5" });
    expect(screen.getByRole("region", { name: "How much of your QNT?" })).toHaveTextContent("5.19 QNT · $596.85 · all that is free");
    expect(screen.getByRole("region", { name: "Locked balance" })).toHaveTextContent("5.19 of 15.19 QNT is free to sell");
    expect(confirmButton()).toBeEnabled();

    fireEvent.click(button("Trim / Limit Sell")); // a quarter fits inside the free part
    await waitFor(() => expect(sent(PREVIEW)).toHaveLength(2));
    expect(sent(PREVIEW)[1]).toMatchObject({ intent: "trim", base_size: "3.797" });
    expect(button("25%")).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(button("Protect / Stop-Limit"));
    await waitFor(() => expect(sent(PREVIEW)).toHaveLength(3));
    expect(sent(PREVIEW)[2]).toMatchObject({ intent: "protect", base_size: "5.19" });
    fireEvent.click(button("100%")); // asked for in so many words, so it is sent as asked
    await waitFor(() => expect(sent(PREVIEW)).toHaveLength(4));
    expect(sent(PREVIEW)[3]).toMatchObject({ base_size: "15.19" });
  });

  it("explains a lock the page had not heard of, and offers the free part", async () => {
    onPreview = (body) => (new Decimal(body.base_size).gt("5.19")
      ? refuse(422, "balance_locked", "5.19 of your 15.19 QNT is free to sell.", { available_size: "5.19", balance: lockedBalance })
      : previewed(body, { balance: lockedBalance }));
    open();
    const notice = await screen.findByRole("alert", { name: "Locked balance" });
    expect(notice).toHaveTextContent("5.19 of 15.19 QNT is free to sell");
    expect(within(notice).getByRole("listitem")).toHaveTextContent("10 QNT · QNT-USDC · stop $105.00 · limit $104.00");
    await waitFor(() => expect(button("Refresh Preview")).toBeEnabled());
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    expect(confirmButton()).toBeDisabled();

    fireEvent.click(button("Use the free 5.19 QNT"));
    await ready();
    expect(sent(PREVIEW).at(-1)).toMatchObject({ base_size: "5.19", stop_price: "108.5" });
    expect(confirmButton()).toBeEnabled();
    expect(screen.getByRole("region", { name: "Locked balance" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Use the free/ })).toBeNull();
  });

  describe("a trim the market has already passed", () => {
    const wouldSellNow = "The limit is at or below the live bid, so it would sell at once.";
    beforeEach(() => {
      onPreview = (body) => (new Decimal(body.limit_price).lte("131.2")
        ? refuse(422, "invalid_limit_price", wouldSellNow, { best_bid: "131.2" }) : previewed(body, { best_bid: "131.2" }));
    });

    it("moves above the live bid on Refresh, and stays there for the next choice", async () => {
      open(qnt(), { initialIntent: "trim" });
      expect(await screen.findByRole("alert")).toHaveTextContent(wouldSellNow);
      expect(sent(PREVIEW)[0]).toMatchObject({ limit_price: "130" });
      fireEvent.click(button("Refresh Preview"));
      await ready();
      expect(row("Limit")).toHaveTextContent("$131.34");
      expect(screen.getByRole("region", { name: "At what price?" })).toHaveTextContent("$131.34Trim target reached, so this rests just above the live price, 14.21% above the price now.");
      fireEvent.click(button("50%"));
      await waitFor(() => expect(sent(PREVIEW)).toHaveLength(3));
      expect(sent(PREVIEW)[2]).toMatchObject({ base_size: "7.595", limit_price: "131.34" });
    });

    it("does not price an order from a bid that is over 30 seconds old", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      open(qnt(), { initialIntent: "trim" });
      await screen.findByRole("alert");
      act(() => { vi.advanceTimersByTime(30_000); });
      fireEvent.click(button("Refresh Preview"));
      await waitFor(() => expect(sent(PREVIEW)).toHaveLength(2));
      expect(sent(PREVIEW)[1]).toMatchObject({ limit_price: "130" });
    });
  });

  it("names a stranded stop that holds the whole position", async () => {
    const balance = { total: "900", free: "0", locked: "900", orders_known: true,
      open_sells: [{ order_id: "s", product_id: "LMTS-USDC", size: "900", stop_price: "0.0135", limit_price: "0.0134", stranded: true }] };
    onPreview = () => refuse(422, "balance_locked", "0 is free", { available_size: "0", balance });
    open(qnt());
    const notice = await screen.findByRole("alert", { name: "Locked balance" });
    expect(notice).toHaveTextContent("All 900 QNT is locked");
    expect(notice).toHaveTextContent("Cancel an open order there to free it.");
    expect(notice).toHaveTextContent("stop reached but not filled, so it no longer protects you");
    expect(screen.queryByRole("button", { name: /^Use the free/ })).toBeNull();
  });

  it("puts Coinbase's warnings in plain words", async () => {
    onPreview = (body) => previewed(body, { warnings: ["WIDE_SPREAD", "SMALL_ORDER"], adjustments: ["LIMIT_LOWERED_TO_KEEP_GAP"] });
    open();
    await ready();
    expect(screen.getByText(/gap between buyers and sellers is wide/)).toBeInTheDocument();
    expect(screen.getByText("Coinbase says: small order")).toBeInTheDocument();
    expect(screen.getByText(/lowered to stay 2 price steps/)).toBeInTheDocument();
  });

  it("sends one order for a double click, and cannot be closed while sending", async () => {
    let finish;
    onSubmit = () => new Promise((resolve) => { finish = () => resolve(placed()); });
    const onClose = vi.fn();
    const onPlaced = vi.fn();
    open(qnt(), { onClose, onPlaced });
    await ready();
    const confirm = confirmButton();
    // Both clicks inside one batch: the button has not been disabled yet.
    act(() => { confirm.click(); confirm.click(); });
    expect(button("Placing…")).toBeDisabled();
    expect(button("Refresh Preview")).toBeDisabled();
    expect(button("50%")).toBeDisabled();
    expect(slider()).toBeDisabled();
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(onClose).not.toHaveBeenCalled();

    await act(async () => { finish(); });
    expect(await screen.findByText("Order placed on Coinbase")).toBeInTheDocument();
    expect(screen.getByText("venue-order-9")).toBeInTheDocument();
    expect(sent(SUBMIT)).toEqual([{ preview_id: "preview-1", client_order_id: "client-1" }]);
    expect(onPlaced).toHaveBeenCalledTimes(1);
    expect(onPlaced).toHaveBeenCalledWith(expect.objectContaining({ order_id: "venue-order-9" }));
    fireEvent.click(button("Done"));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("checks a lost order with the same ids, never with a new preview", async () => {
    const replies = [html(504), refuse(401, "unauthorized", "Authentication required."), placed({ reconciled: true, venue_status: "OPEN" })];
    onSubmit = () => replies.shift();
    open();
    await ready();
    fireEvent.click(confirmButton());
    expect(await screen.findByText("Coinbase has not confirmed this order")).toBeInTheDocument();
    expect(screen.getByText("client-1")).toBeInTheDocument();
    // Nothing to choose any more, only what was sent.
    for (const gone of ["Refresh Preview", "Trim / Limit Sell", "50%"]) expect(screen.queryByRole("button", { name: gone })).toBeNull();
    expect(screen.getByRole("region", { name: "Order details" })).toHaveTextContent("Sell15.19 QNT on QNT-USDC");

    fireEvent.click(button("Check again"));
    expect(await screen.findByText("Authentication required.")).toBeInTheDocument();
    fireEvent.click(button("Check again"));
    expect(await screen.findByText("Order placed on Coinbase")).toBeInTheDocument();
    expect(row("Status")).toHaveTextContent("open");
    expect(sent(SUBMIT)).toEqual(Array(3).fill({ preview_id: "preview-1", client_order_id: "client-1" }));
    expect(sent(PREVIEW)).toHaveLength(1);
  });

  it.each([
    ["mounts it only while open", (orderFor, props) => orderFor && <OrderPreviewModal {...props} />],
    ["passes null to close it", (orderFor, props) => <OrderPreviewModal {...props} holding={orderFor ? props.holding : null} />],
  ])("keeps a lost order on screen when its coin leaves a page that %s", async (_name, draw) => {
    function Page({ rows }) {
      const [orderFor, setOrderFor] = useState("QNT");
      return draw(orderFor, { holding: rows[orderFor], onClose: () => setOrderFor(null) });
    }
    const replies = [html(504), placed({ reconciled: true, venue_status: "FILLED" })];
    onSubmit = () => replies.shift();
    const view = render(<Page rows={{ QNT: qnt() }} />);
    await ready();
    fireEvent.click(confirmButton());
    await screen.findByText("Coinbase has not confirmed this order");
    view.rerender(<Page rows={{}} />); // it sold out
    fireEvent.click(button("Check again"));
    await screen.findByText("Order placed on Coinbase");
    expect(row("Status")).toHaveTextContent("filled");
    fireEvent.click(button("Done"));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("stops offering a check once the server has forgotten the order", async () => {
    const replies = [html(502), refuse(404, "preview_not_found", "Preview the order again.")];
    onSubmit = () => replies.shift();
    open();
    await ready();
    fireEvent.click(confirmButton());
    fireEvent.click(await screen.findByRole("button", { name: "Check again" }));
    expect(await screen.findByText(/server no longer remembers it/)).toBeInTheDocument();
    expect(screen.queryByText("Preview the order again.")).toBeNull();
    expect(screen.queryByRole("button", { name: "Check again" })).toBeNull();
  });

  it("shows a refusal and needs a new preview before another try", async () => {
    onSubmit = () => refuse(410, "preview_expired", "This preview has expired. Preview the order again.");
    open();
    await ready();
    fireEvent.click(confirmButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("This preview has expired");
    expect(confirmButton()).toBeDisabled();
    fireEvent.click(button("Refresh Preview"));
    await ready();
    expect(confirmButton()).toBeEnabled();
  });

  it("reports an earlier order that did reach Coinbase", async () => {
    onPreview = () => refuse(409, "earlier_order_placed", "Your earlier QNT order did reach Coinbase.", { order: { order_id: "earlier-7" } });
    open();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("did reach Coinbase");
    expect(alert).toHaveTextContent("earlier-7");
    expect(confirmButton()).toBeDisabled();
  });

  it("closes on Escape and on the backdrop, and gives focus back", async () => {
    const opener = document.body.appendChild(document.createElement("button"));
    opener.focus();
    const onClose = vi.fn();
    const view = open(qnt(), { onClose });
    await ready();
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveFocus();
    fireEvent.keyDown(dialog, { key: "Tab", shiftKey: true });
    expect(confirmButton()).toHaveFocus();
    fireEvent.keyDown(confirmButton(), { key: "Tab" });
    expect(button("Close order preview")).toHaveFocus();
    fireEvent.mouseDown(dialog);
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.keyDown(dialog, { key: "Escape" });
    fireEvent.mouseDown(dialog.parentElement);
    expect(onClose).toHaveBeenCalledTimes(2);
    view.unmount();
    expect(opener).toHaveFocus();
    opener.remove();
  });
});
