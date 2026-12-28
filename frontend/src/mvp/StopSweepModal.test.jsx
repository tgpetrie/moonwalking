import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import StopSweepModal from "./StopSweepModal.jsx";
import { savedTier } from "./stopTiers.js";

// The network is faked at fetch, so these run the real client under the window.

const API = "/api/portfolio/stops/";
const KEY = "bhabit.stop-tier.v1.alpha";

const level = (stop_price, limit_price, distance_pct, risk_usd, too_close = false) => ({ stop_price, limit_price, distance_pct, risk_usd, too_close });
const coin = (symbol, overrides = {}) => ({
  symbol, product_id: `${symbol}-USD`, price: "117.87", value_usd: 1178.7, total: "10", base_size: "10", protects_pct: 100,
  covered_pct: 0, resting_stop: null, skip: null,
  tiers: {
    conservative: level("113.07", "112.61", 4.07, 48), normal: level("114.87", "114.41", 2.55, 30),
    aggressive: level("115.77", "115.3", 1.78, 21), very_aggressive: level("116.67", "116.2", 1.02, 12),
  },
  ...overrides,
});
const skipped = (symbol, code, error, overrides = {}) => coin(symbol, { tiers: {}, base_size: null, protects_pct: null, skip: { code, error }, ...overrides });
const NEAR = coin("NEAR", { tiers: { conservative: level("113", "112.5", 4.13, 48.7), normal: level("117.7", "117.2", 0.14, 1.7, true), aggressive: level("117.7", "117.2", 0.14, 1.7, true), very_aggressive: level("117.7", "117.2", 0.14, 1.7, true) } });

const planned = (overrides = {}) => {
  plans += 1;
  return answer(200, { status: "planned", plan_id: `plan-${plans}`, expires_in_seconds: 180, placing: { allowed: true }, levels_stale: false, coins, ...overrides });
};
const item = (symbol, status, extra = {}) => ({ symbol, tier: "normal", product_id: `${symbol}-USD`, base_size: "10", stop_price: "114.87", limit_price: "114.41", status, code: null, error: null, order_id: null, warnings: [], ...extra });
const run = (state, items, extra = {}) => ({ run_id: "run-1", plan_id: "plan-1", state, halted: false, reason: null, started_at: 1, finished_at: state === "done" ? Date.now() / 1000 : null, coins: items, ...extra });
const answer = (status, payload) => ({ status, ok: status < 300, json: async () => payload });
const refuse = (status, code, error) => answer(status, { status: "rejected", code, error });
const offline = () => { throw new TypeError("Failed to fetch"); };

let coins;
let plans;
let current; // the run the server reports
let on;
let onPlaced;
let onClose;

const calls = (name) => fetch.mock.calls.filter(([url]) => url === API + name);
const bodies = (name) => calls(name).map(([, init]) => JSON.parse(init.body));
const button = (name) => screen.getByRole("button", { name });
const tick = (symbol) => screen.getByRole("checkbox", { name: `Set a stop on ${symbol}` });
const line = (symbol) => screen.getByText(symbol, { selector: ".stop-sweep__coin b" }).closest("li");
const open = (props = {}) => render(<StopSweepModal owner="alpha" onClose={onClose} onPlaced={onPlaced} {...props} />);
const listed = () => screen.findByRole("region", { name: "Stops to set" });
const place = (n) => button(`Place ${n} stop${n === 1 ? "" : "s"} on Coinbase`);
const poll = () => act(async () => { await vi.advanceTimersByTimeAsync(1500); });

beforeEach(() => {
  localStorage.clear();
  coins = [coin("QNT"), coin("SOL", { value_usd: 200 })];
  plans = 0;
  current = null;
  onPlaced = vi.fn();
  onClose = vi.fn();
  on = {
    plan: () => planned(),
    status: () => answer(200, { status: "ok", run: current }),
    start: () => { current = run("running", [item("QNT", "placing"), item("SOL", "waiting")]); return answer(202, { status: "started", run: current }); },
    halt: () => { current = { ...current, halted: true }; return answer(200, { status: "ok", run: current }); },
  };
  vi.stubGlobal("fetch", vi.fn(async (url, init) => on[url.replace(API, "")](init)));
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

describe("the list", () => {
  it("shows every coin's stop to the digit and sends nothing", async () => {
    open();
    expect(screen.getByRole("status")).toHaveTextContent(/^Reading your coins/);
    await listed();
    expect(calls("status")[0][1].method).toBe("GET");
    expect(bodies("plan")).toEqual([{}]);
    expect(calls("start")).toEqual([]);
    expect(line("QNT")).toHaveTextContent("QNT $1,178.70");
    expect(line("QNT")).toHaveTextContent("Stop $114.87 · limit $114.41");
    expect(line("QNT")).toHaveTextContent("2.55% under $117.87 · $30.00 at risk");
    expect(screen.getByText("2 of 2 coins").closest("p")).toHaveTextContent("about $60.00 less than now if every stop is hit");
    expect(place(2)).toBeEnabled();
    expect(screen.getByRole("timer")).toHaveTextContent(/^Prices are good for (3:00|2:59)$/);
    expect(screen.getByText(/does not follow the price up/)).toBeInTheDocument();
  });

  it("switches tier at once, without asking the server, and remembers it", async () => {
    open();
    await listed();
    expect(button("Normal")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText(/about 1 in 5 of these stops were hit within 8 hours/)).toBeInTheDocument();
    fireEvent.click(button("Conservative"));
    expect(line("QNT")).toHaveTextContent("Stop $113.07 · limit $112.61");
    expect(screen.getByText(/about 1 in 16 of these stops/)).toBeInTheDocument();
    expect(calls("plan")).toHaveLength(1);
    expect(localStorage.getItem(KEY)).toBe("conservative");
  });

  it("opens at the remembered tier", async () => {
    localStorage.setItem(KEY, "very_aggressive");
    open();
    await listed();
    expect(button("Very aggressive")).toHaveAttribute("aria-pressed", "true");
    expect(line("QNT")).toHaveTextContent("Stop $116.67");
  });

  it("falls back to Normal for a setting it does not know, another owner's, or none", () => {
    localStorage.setItem(KEY, "reckless");
    expect(savedTier("alpha")).toBe("normal");
    localStorage.setItem(KEY, "aggressive");
    expect([savedTier("alpha"), savedTier("beta"), savedTier(undefined)]).toEqual(["aggressive", "normal", "normal"]);
  });

  it("still works where nothing can be stored", async () => {
    const blocked = () => { throw new Error("blocked"); };
    vi.stubGlobal("localStorage", { getItem: blocked, setItem: blocked, clear: () => {} });
    open();
    await listed();
    fireEvent.click(button("Aggressive"));
    expect(line("QNT")).toHaveTextContent("Stop $115.77");
  });

  it("lets one coin have its own tier, which the main one leaves alone", async () => {
    open();
    await listed();
    const pick = screen.getByRole("combobox", { name: "SOL tier" });
    expect(within(pick).getAllByRole("option").map((o) => o.textContent)).toEqual(["Conservative 4.1%", "Normal 2.5%", "Aggressive 1.8%", "Very aggressive 1.0%"]);
    fireEvent.change(pick, { target: { value: "conservative" } });
    fireEvent.click(button("Aggressive"));
    expect(line("SOL")).toHaveTextContent("Stop $113.07");
    expect(line("QNT")).toHaveTextContent("Stop $115.77");
    fireEvent.click(place(2));
    await waitFor(() => expect(bodies("start")).toEqual([{ plan_id: "plan-1", coins: [{ symbol: "QNT", tier: "aggressive" }, { symbol: "SOL", tier: "conservative" }] }]));
  });

  it("sends only the ticked coins", async () => {
    open();
    await listed();
    fireEvent.click(tick("QNT"));
    expect(screen.getByText("1 of 2 coins").closest("p")).toHaveTextContent("about $30.00 less");
    fireEvent.click(place(1));
    await waitFor(() => expect(bodies("start")).toEqual([{ plan_id: "plan-1", coins: [{ symbol: "SOL", tier: "normal" }] }]));
  });

  it("unticks and ticks all", async () => {
    coins = [coin("QNT"), NEAR];
    open();
    await listed();
    fireEvent.click(button("Untick all"));
    expect(screen.getByText("No coins ticked")).toBeInTheDocument();
    expect(place(0)).toBeDisabled();
    fireEvent.click(button("Tick all"));
    // Never the one that could sell right away. That takes its own tick.
    expect([tick("QNT").checked, tick("NEAR").checked]).toEqual([true, false]);
  });

  it("leaves out a coin whose stop could sell right away, until it is ticked or given room", async () => {
    coins = [coin("QNT"), NEAR];
    open();
    await listed();
    expect(tick("NEAR")).not.toBeChecked();
    expect(line("NEAR")).toHaveTextContent("it could sell right away");
    fireEvent.click(button("Conservative"));
    expect(tick("NEAR")).toBeChecked();
    fireEvent.click(button("Normal"));
    expect(tick("NEAR")).not.toBeChecked();
    fireEvent.click(tick("NEAR"));
    expect(place(2)).toBeEnabled();
  });

  it("says when a coin's stop is closer than its tier usually is", async () => {
    const at = level("117", "116.5", 0.74, 8.7);
    coins = [
      coin("QNT"),
      coin("ZEC", { tiers: { conservative: level("113", "112.5", 4.13, 48.7), normal: at, aggressive: at, very_aggressive: at } }),
      coin("AMP", { tiers: { conservative: at, normal: at, aggressive: at, very_aggressive: at } }),
    ];
    open();
    await listed();
    expect(line("QNT")).not.toHaveTextContent("As close as");
    expect(line("ZEC")).toHaveTextContent("As close as Very aggressive on this coin, so an ordinary dip could hit it. Conservative gives it more room.");
    expect(line("AMP")).toHaveTextContent(/so an ordinary dip could hit it\.$/); // no tier has more room
    expect(tick("ZEC")).toBeChecked();
    for (const tier of ["Conservative", "Very aggressive"]) {
      fireEvent.click(button(tier));
      expect(line("ZEC")).not.toHaveTextContent("As close as");
    }
  });

  it("asks for another tier where this one does not fit", async () => {
    coins = [coin("QNT", { tiers: { conservative: level("113.07", "112.61", 4.07, 48) } })];
    open();
    await listed();
    expect(line("QNT")).toHaveTextContent("No Normal stop fits under this price. Pick another tier.");
    expect(tick("QNT")).toBeDisabled();
    expect(place(0)).toBeDisabled();
    fireEvent.change(screen.getByRole("combobox", { name: "QNT tier" }), { target: { value: "conservative" } });
    expect(place(1)).toBeEnabled();
  });

  it("limits itself to the coins it was opened for", async () => {
    open({ symbols: new Set(["SOL"]) });
    await listed();
    expect(screen.getByRole("dialog", { name: "Set stops on 1 coin" })).toBeInTheDocument();
    expect(screen.queryByText("QNT")).toBeNull();
    fireEvent.click(place(1));
    await waitFor(() => expect(bodies("start")[0].coins).toEqual([{ symbol: "SOL", tier: "normal" }]));
  });

  it("says why a coin is left out, the ones that need a look first", async () => {
    coins = [
      coin("QNT", { protects_pct: 40, covered_pct: 60 }),
      skipped("BTC", "already_covered", "Already has a stop on Coinbase.", { resting_stop: "58000" }),
      skipped("ABC", "balance_locked", "0 of your 5 ABC is free to sell."),
      skipped("DAI", "stablecoin", "A stablecoin needs no stop."),
      skipped("GONE", "market_unavailable", "Coinbase cannot take a sell order for GONE.", { price: null, value_usd: null }),
      ...["D1", "D2", "D3", "D4", "D5", "D6", "D7"].map((name) => skipped(name, "size_too_small", "Worth less than Coinbase's $1 minimum order.", { value_usd: 0.2 })),
    ];
    open();
    await listed();
    expect(line("QNT")).toHaveTextContent("covers 40% of your QNT, the rest is in other Coinbase orders");
    expect(within(screen.getByRole("region", { name: "Left out" })).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "ABC $1,178.70: 0 of your 5 ABC is free to sell.",
      "GONE: Coinbase cannot take a sell order for GONE.",
      "Already protected, and left as they are: BTC (stop $58,000.00)",
      "Stablecoins need no stop: DAI",
      "Too small for a Coinbase order: 7 coins",
    ]);
  });

  it("says so when no coin can take a stop", async () => {
    coins = [skipped("BTC", "already_covered", "Already has a stop on Coinbase.", { resting_stop: "58000" })];
    open();
    expect(await screen.findByText("None of these coins needs or can take a stop right now.")).toBeInTheDocument();
    expect(place(0)).toBeDisabled();
  });

  it("shows the stops but cannot place them while the server says so", async () => {
    on.plan = () => planned({ placing: { allowed: false, code: "live_orders_disabled", error: "Live orders are turned off on this server." }, levels_stale: true });
    open();
    await listed();
    expect(screen.getByText("You can look, but not place yet").closest("section")).toHaveTextContent("Live orders are turned off on this server. These are the stops it would set.");
    expect(screen.getByText(/levels are overdue/)).toBeInTheDocument();
    expect(line("QNT")).toHaveTextContent("Stop $114.87");
    expect(place(2)).toBeDisabled();
    fireEvent.click(place(2));
    expect(calls("start")).toEqual([]);
  });

  it("needs fresh prices after three minutes, and keeps the choices made", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    open();
    await listed();
    fireEvent.click(tick("QNT"));
    act(() => { vi.advanceTimersByTime(180_000); });
    expect(screen.getByText("These prices are too old now. Check them again.")).toBeInTheDocument();
    expect(place(1)).toBeDisabled();
    fireEvent.click(button("Check prices again"));
    await waitFor(() => expect(place(1)).toBeEnabled());
    expect(tick("QNT")).not.toBeChecked();
    fireEvent.click(place(1));
    await waitFor(() => expect(bodies("start")).toEqual([{ plan_id: "plan-2", coins: [{ symbol: "SOL", tier: "normal" }] }]));
  });

  it("offers another try when the list cannot be made", async () => {
    on.plan = () => refuse(503, "levels_unavailable", "BHABIT's stop levels could not be read.");
    open();
    expect(await screen.findByRole("alert")).toHaveTextContent("BHABIT's stop levels could not be read.");
    expect(screen.queryByText(/may already be placing/)).toBeNull();
    on.plan = () => planned();
    fireEvent.click(button("Try again"));
    await listed();
  });

  it("never treats a broken answer as a list", async () => {
    on.plan = () => answer(200, { status: "planned" });
    open();
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be read");
  });
});

describe("placing", () => {
  const begin = async (props) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const view = open(props);
    await listed();
    fireEvent.click(place(2));
    await screen.findByText(/^Placing stops/);
    return view;
  };

  it("follows the run to the end, then refreshes the page once", async () => {
    await begin();
    expect(screen.getByRole("status")).toHaveTextContent("Placing stops: 0 of 2 done");
    expect(screen.getByRole("status")).toHaveTextContent("lock your phone");
    expect(line("QNT")).toHaveTextContent("Placing…");
    current = run("running", [item("QNT", "placed"), item("SOL", "placing")]);
    await poll();
    expect(screen.getByRole("status")).toHaveTextContent("Placing stops: 1 of 2 done");
    expect(onPlaced).not.toHaveBeenCalled();
    current = run("done", [item("QNT", "placed", { warnings: ["WIDE_SPREAD"] }), item("SOL", "placed")]);
    await poll();
    expect(screen.getByRole("status")).toHaveTextContent("2 of 2 stops placed");
    expect(line("QNT")).toHaveTextContent("gap between buyers and sellers is wide");
    expect(onPlaced).toHaveBeenCalledTimes(1);
    const asked = calls("status").length;
    await poll();
    expect(calls("status")).toHaveLength(asked);
    expect(screen.queryByRole("button", { name: "Check the rest" })).toBeNull();
    fireEvent.click(button("Done"));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onPlaced).toHaveBeenCalledTimes(1);
  });

  it("says what was not placed and why, and can look again", async () => {
    await begin();
    current = run("done", [item("QNT", "failed", { code: "trade_permission_missing", error: "This key cannot trade." }), item("SOL", "not_sent")],
      { reason: { code: "trade_permission_missing", error: "This key cannot trade." } });
    await poll();
    expect(screen.getByRole("status")).toHaveTextContent("0 of 2 stops placed");
    expect(screen.getByRole("alert")).toHaveTextContent("It ended early");
    expect(line("QNT")).toHaveTextContent("Not placed");
    expect(line("QNT")).toHaveTextContent("This key cannot trade.");
    expect(line("SOL")).toHaveTextContent("Not sent");
    fireEvent.click(button("Check the rest"));
    await listed();
    const last = screen.getByRole("region", { name: "Last run" });
    expect(last).toHaveTextContent("0 of 2 stops placed");
    expect(within(last).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["QNT: This key cannot trade.", "SOL: Not sent"]);
  });

  it("sends the owner to Coinbase for an order it could not confirm", async () => {
    await begin();
    current = run("checking", [item("QNT", "unknown"), item("SOL", "placed")]);
    await poll();
    expect(screen.getByRole("status")).toHaveTextContent("Looking that order up");
    expect(button("Stop the rest")).toBeDisabled();
    current = run("done", [item("QNT", "unknown", { error: "Check your open orders on Coinbase." }), item("SOL", "placed")]);
    await poll();
    expect(screen.getByRole("alert")).toHaveTextContent("Look for those in your open orders on Coinbase before placing another.");
    expect(line("QNT")).toHaveTextContent("Not confirmed");
  });

  it("stops the rest", async () => {
    await begin();
    fireEvent.click(button("Stop the rest"));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Stopping. The order on its way still finishes."));
    expect(button("Stop the rest")).toBeDisabled();
    current = run("done", [item("QNT", "placed"), item("SOL", "not_sent")], { halted: true });
    await poll();
    expect(screen.getByRole("status")).toHaveTextContent("1 of 2 stops placed");
    expect(screen.getByRole("status")).toHaveTextContent("You stopped the rest.");
  });

  it("does not claim to have stopped when the server did not hear it", async () => {
    await begin();
    on.halt = offline;
    fireEvent.click(button("Stop the rest"));
    expect(await screen.findByText(/It may still be placing stops/)).toBeInTheDocument();
    expect(button("Stop the rest")).toBeEnabled();
  });

  it("keeps asking through a lost connection", async () => {
    await begin();
    const status = on.status;
    on.status = offline;
    await poll();
    expect(screen.getByText(/No answer from the server/)).toBeInTheDocument();
    expect(line("QNT")).toHaveTextContent("Placing…");
    on.status = status;
    current = run("done", [item("QNT", "placed"), item("SOL", "placed")]);
    await poll();
    expect(screen.queryByText(/No answer from the server/)).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent("2 of 2 stops placed");
  });

  it("reads the account again after the server restarted halfway", async () => {
    await begin();
    current = null;
    await poll();
    await listed();
    expect(screen.getByText(/server restarted while it was placing stops/)).toBeInTheDocument();
    expect(calls("start")).toHaveLength(1);
  });

  it("can be closed while it runs, and shows the run again when reopened", async () => {
    const view = await begin();
    fireEvent.click(button("Close, keep placing"));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onPlaced).toHaveBeenCalledTimes(1); // so the page shows what is there by now
    view.unmount();
    const asked = calls("plan").length;
    open();
    await screen.findByText(/^Placing stops/);
    expect(calls("plan")).toHaveLength(asked);
  });
});

describe("a start without an answer", () => {
  const begin = async () => {
    open();
    await listed();
    fireEvent.click(place(2));
  };

  it.each([["running"], ["done"]])("shows the run when it did begin and is %s", async (state) => {
    on.start = () => { current = run(state, [item("QNT", "placed"), item("SOL", state === "done" ? "placed" : "placing")]); return offline(); };
    await begin();
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent(state === "done" ? "2 of 2 stops placed" : "Placing stops: 1 of 2 done"));
    expect(calls("start")).toHaveLength(1);
    expect(calls("plan")).toHaveLength(1);
  });

  it("makes a new list when it did not, and says nothing was placed", async () => {
    on.start = offline;
    await begin();
    expect(await screen.findByText("That did not go through, so nothing was placed. These prices are new.")).toBeInTheDocument();
    expect(calls("plan")).toHaveLength(2);
    expect(place(2)).toBeEnabled();
  });

  it("does not say nothing was placed while it cannot know", async () => {
    on.start = () => { on.status = offline; return offline(); };
    await begin();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The server did not answer.");
    expect(alert).toHaveTextContent("It may already be placing your stops.");
    current = run("done", [item("QNT", "placed"), item("SOL", "placed")]);
    on.status = () => answer(200, { status: "ok", run: current });
    fireEvent.click(button("Try again"));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("2 of 2 stops placed"));
  });

  it("passes on why the server refused", async () => {
    on.start = () => refuse(403, "live_orders_disabled", "Live orders are turned off on this server.");
    await begin();
    expect(await screen.findByText("Nothing was placed. Live orders are turned off on this server.")).toBeInTheDocument();
  });
});

describe("the last run", () => {
  it("is summed up above a new list for a day", async () => {
    current = run("done", [item("QNT", "placed"), item("SOL", "placed")]);
    const view = open();
    await listed();
    expect(screen.getByRole("region", { name: "Last run" })).toHaveTextContent(/^Last run, .+: 2 of 2 stops placed$/);
    view.unmount();
    current = { ...current, finished_at: Date.now() / 1000 - 90_000 };
    open();
    await listed();
    expect(screen.queryByRole("region", { name: "Last run" })).toBeNull();
  });
});

describe("the keyboard", () => {
  it("stays inside the window, reaches every control, and closes on Escape", async () => {
    open();
    await listed();
    button("Close").focus();
    fireEvent.keyDown(document.activeElement, { key: "Tab", shiftKey: true });
    expect(place(2)).toHaveFocus();
    fireEvent.keyDown(document.activeElement, { key: "Tab" });
    expect(button("Close")).toHaveFocus();
    // A tick box is inside the window, so Tab is left to the browser there.
    tick("QNT").focus();
    expect(fireEvent.keyDown(tick("QNT"), { key: "Tab" })).toBe(true);
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onPlaced).not.toHaveBeenCalled();
  });
});
