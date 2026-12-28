import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import StopSweepModal from "./StopSweepModal.jsx";
import { savedPlace } from "./stopTiers.js";

// The network is faked at fetch, so these run the real client under the window.

const API = "/api/portfolio/stops/";
const KEY = "bhabit.stop-tier.v1.alpha";

// 4.07% under the price to 0.41%, with one more stop between each two tiers.
const RUNGS = ["113.07 112.61", "113.97 113.51", "114.87 114.41", "115.32 114.85", "115.77 115.3", "116.22 115.75", "116.67 116.2", "117.03 116.56", "117.39 116.92"];
const tiersAt = (conservative, normal, aggressive, very_aggressive) => ({ conservative: { rung: conservative }, normal: { rung: normal }, aggressive: { rung: aggressive }, very_aggressive: { rung: very_aggressive } });
const coin = (symbol, overrides = {}) => ({
  symbol, product_id: `${symbol}-USD`, price: "117.87", value_usd: 1178.7, total: "10", base_size: "10", protects_pct: 100,
  covered_pct: 0, resting_stop: null, resting: [], hour_swing_pct: 0.8, spread_pct: 0.1, skip: null, rungs: RUNGS, tiers: tiersAt(0, 2, 4, 6),
  ...overrides,
});
const skipped = (symbol, code, error, overrides = {}) => coin(symbol, { rungs: [], tiers: {}, base_size: null, protects_pct: null, hour_swing_pct: null, skip: { code, error }, ...overrides });
const covered = (symbol, ...resting) => skipped(symbol, "already_covered", "Already has a stop on Coinbase.", { covered_pct: 100, resting });
const stop = (order_id, overrides = {}) => ({ order_id, product_id: "BTC-USD", size: "10", stop_price: "110", limit_price: "109.5", movable: true, ...overrides });
// Everything but the first tier is as good as at the price.
const NEAR = coin("NEAR", { rungs: ["113 112.5", "117.7 117.2"], tiers: tiersAt(0, 1, 1, 1) });

// Hit in 90% of cases at 0.25% under the price, in 60% at 1%, in 15% at 2.5%, never past 3%.
const past = (overrides = {}) => ({
  available: true, days: 25, step_pct: 0.25, hit_pct: [90, 80, 70, 60, 50, 40, 30, 25, 20, 15, 10, 5],
  back_pct: [90, 85, 80, 75, 70, 65, 60, 55, 50, 45, 40, null],
  chart: { start: 1798000000, low: [110, 112, 115], high: [114, 118, 119], close: [112, 117, 118] }, ...overrides,
});
const follow = (order_id, overrides = {}) => ({
  order_id, symbol: "BTC", product_id: "BTC-USD", live: true, state: "on", code: null, note: null, distance_pct: 6.7, high: "117.87",
  resting_stop: "110", stop_price: "110", limit_price: "109.5", sent_stop: null, moves_above: 119.4, moves: 0, moved_at: null,
  started_at: 1798000000, checked_at: 1798000000, ...overrides,
});
const movers = (stops = [], extra = {}) => answer(200, { status: "ok", enabled: true, awake: true, stops, log: [], ...extra });

const planned = (overrides = {}) => {
  plans += 1;
  return answer(200, { status: "planned", plan_id: `plan-${plans}`, expires_in_seconds: 180, placing: { allowed: true }, can_move: true, fee_rate: 0.006, levels_stale: false, coins, ...overrides });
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
const listed = () => screen.findByRole("list", { name: "Stops to set" });
const place = (n) => button(`Place ${n} stop${n === 1 ? "" : "s"} on Coinbase`);
const slider = (symbol) => screen.getByRole("slider", { name: symbol ? `${symbol} stop, how close to the price` : "How close to the price" });
const slide = (to, symbol) => fireEvent.change(slider(symbol), { target: { value: String(to) } });
// Not the columns of the list, which go by the same names.
const tile = (name) => screen.getByText(name, { selector: ".stop-facts dt" }).nextSibling;
const step = (name) => screen.getByRole("region", { name });
const ALL = "How far can your coins fall before they sell?";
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
    history: ({ body }) => answer(200, { status: "ok", coins: Object.fromEntries(JSON.parse(body).symbols.map((symbol) => [symbol, past()])) }),
    moving: () => movers(),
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
    expect(line("QNT")).toHaveTextContent("QNT 10 coins");
    // 10 coins at $113.04 and the fee cost $1,137.18. At $113.05 it is $1,137.28, more than the sale left.
    expect(line("QNT")).toHaveTextContent("Stop at$114.87 2.55% underYou keep at least$1,137.24 of $1,178.70Buy back at$113.04 or lower");
    expect(tile("You keep at least")).toHaveTextContent("$2,274.47 of the $2,357.40 they are worth now, if both stops sell, after fees.");
    expect(step("What these stops do")).toHaveTextContent("Coinbase fees if they sell: about $");
    expect(step("What these stops do")).toHaveTextContent("A stop may not sell if the price drops right past its limit.");
    expect(place(2)).toBeEnabled();
    expect(screen.getByRole("timer")).toHaveTextContent(/^Prices are good for (3:00|2:59)$/);
  });

  it("asks one thing at a time, and folds past prices away", async () => {
    open();
    await listed();
    expect(screen.getAllByRole("heading", { level: 3 }).map((heading) => heading.textContent)).toEqual([
      `1${ALL}`, "2Should the stops climb with the price?", "3Which coins get a stop?",
    ]);
    expect(step("Which coins get a stop?")).toContainElement(line("QNT"));
    expect(screen.getByText("Show price history", { selector: "summary" }).closest("details")).not.toHaveAttribute("open");
  });

  it("says how far under the price the stops are, and what is usual when one is far off", async () => {
    coins = [coin("QNT"), coin("SOL"), coin("JUMP", { rungs: ["70.72 70.4", "71 70.7"], tiers: tiersAt(0, 0, 1, 1) })];
    open();
    await listed();
    expect(step(ALL)).toHaveTextContent("The stops are 2.5% to 40.0% under the price now, typically 2.5%.");
    fireEvent.click(tick("SOL"));
    expect(step(ALL)).toHaveTextContent("The stops are 2.5% to 40.0% under the price now.");
    fireEvent.click(tick("JUMP"));
    expect(step(ALL)).toHaveTextContent("The stop is 2.5% under the price now.");
  });

  it("moves every stop with the slider, without asking the server, and remembers where it was", async () => {
    open();
    await listed();
    expect(button("Normal")).toHaveAttribute("aria-pressed", "true");
    expect(slider()).toHaveAttribute("aria-valuetext", "Normal, keeps at least $2,274.47");
    slide(15);
    expect(slider()).toHaveAttribute("aria-valuetext", "Normal, keeps at least $2,283.22");
    expect(line("QNT")).toHaveTextContent("Stop at$115.32 2.16% under");
    expect(line("QNT")).toHaveTextContent("Buy back at$113.48 or lower");
    expect(line("SOL")).toHaveTextContent("Stop at$115.32");
    expect(tile("You keep at least")).toHaveTextContent("$2,283.22");
    expect(localStorage.getItem(KEY)).toBe("15");
    slide(16); // closer to Aggressive than to Normal
    expect(slider()).toHaveAttribute("aria-valuetext", "Aggressive, keeps at least $2,283.22");
    expect(button("Aggressive")).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(button("Conservative"));
    expect(line("QNT")).toHaveTextContent("Stop at$113.07 4.07% under");
    expect(localStorage.getItem(KEY)).toBe("0");
    expect(calls("plan")).toHaveLength(1);
  });

  it.each([["30"], ["very_aggressive"]])("opens where it was left (%s)", async (saved) => {
    localStorage.setItem(KEY, saved);
    open();
    await listed();
    expect(button("Very aggressive")).toHaveAttribute("aria-pressed", "true");
    expect(line("QNT")).toHaveTextContent("Stop at$116.67");
  });

  it("falls back to Normal for a setting it does not know, another owner's, or none", () => {
    for (const saved of ["reckless", "41", "-1", ""]) {
      localStorage.setItem(KEY, saved);
      expect(savedPlace("alpha")).toBe(10);
    }
    // The names are how it was kept before there was a slider.
    for (const [saved, at] of [["4", 4], ["40", 40], ["conservative", 0], ["aggressive", 20]]) {
      localStorage.setItem(KEY, saved);
      expect([savedPlace("alpha"), savedPlace("beta"), savedPlace(undefined)]).toEqual([at, 10, 10]);
    }
  });

  it("still works where nothing can be stored", async () => {
    const blocked = () => { throw new Error("blocked"); };
    vi.stubGlobal("localStorage", { getItem: blocked, setItem: blocked, clear: () => {} });
    open();
    await listed();
    fireEvent.click(button("Aggressive"));
    expect(line("QNT")).toHaveTextContent("Stop at$115.77");
  });

  it("lets one coin have its own setting, which the main slider leaves alone", async () => {
    open();
    await listed();
    fireEvent.click(button("Adjust the SOL stop"));
    slide(0, "SOL");
    expect(slider("SOL")).toHaveAttribute("aria-valuetext", "Conservative: stop $113.07, 4.07% under the price, keeps at least $1,119.34");
    slide(15);
    expect(line("SOL")).toHaveTextContent("Stop at $113.07, 4.07% under the price now.");
    fireEvent.click(button("Adjust the SOL stop"));
    expect(line("SOL")).toHaveTextContent("Stop at$113.07 4.07% under");
    expect(line("SOL")).toHaveTextContent("Set on its own. The slider for all coins leaves it alone.");
    expect(line("QNT")).toHaveTextContent("Stop at$115.32");
    expect(localStorage.getItem(KEY)).toBe("15");
    fireEvent.click(place(2));
    await waitFor(() => expect(bodies("start")).toEqual([{ plan_id: "plan-1", coins: [{ symbol: "QNT", rung: 3 }, { symbol: "SOL", rung: 0, tier: "conservative" }] }]));
  });

  it("gives a coin back to the main slider", async () => {
    open();
    await listed();
    fireEvent.click(button("Adjust the SOL stop"));
    slide(0, "SOL");
    fireEvent.click(button("Use the slider for all coins"));
    expect(line("SOL")).toHaveTextContent("Stop at $114.87, 2.55% under the price now.");
    fireEvent.click(button("Adjust the SOL stop"));
    expect(screen.queryByRole("slider", { name: /^SOL/ })).toBeNull();
    expect(line("SOL")).toHaveTextContent("Stop at$114.87 2.55% under");
    expect(line("SOL")).not.toHaveTextContent("Set on its own");
  });

  it("sends only the ticked coins", async () => {
    open();
    await listed();
    fireEvent.click(tick("QNT"));
    expect(screen.getByText("1 of 2 coins")).toBeInTheDocument();
    expect(tile("You keep at least")).toHaveTextContent("$1,137.24 of the $1,178.70 it is worth now, if that stop sells, after fees.");
    fireEvent.click(place(1));
    await waitFor(() => expect(bodies("start")).toEqual([{ plan_id: "plan-1", coins: [{ symbol: "SOL", rung: 2, tier: "normal" }] }]));
  });

  it("unticks and ticks all", async () => {
    coins = [coin("QNT"), NEAR];
    open();
    await listed();
    fireEvent.click(button("Untick all"));
    expect(screen.getByText("No coins ticked")).toBeInTheDocument();
    expect(place(0)).toBeDisabled();
    expect(step(ALL)).toHaveTextContent("Tick a coin to see what its stop would leave you.");
    expect(step(ALL)).not.toHaveTextContent(/NaN|undefined|of 0/);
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

  it("says when an ordinary dip can hit a stop", async () => {
    coins = [coin("QNT"), coin("ZEC", { hour_swing_pct: 2.9 })];
    open();
    await listed();
    expect(line("QNT")).not.toHaveTextContent("ordinary dip");
    expect(line("ZEC")).toHaveTextContent("Closer than ZEC moves in a normal hour (2.90%), so an ordinary dip can hit it.");
    expect(tick("ZEC")).toBeChecked();
    fireEvent.click(button("Conservative"));
    expect(line("ZEC")).not.toHaveTextContent("ordinary dip");
  });

  it("shows one coin with its own slider, and does not keep that as the pick for all", async () => {
    open({ symbols: new Set(["SOL"]) });
    await listed();
    expect(screen.getByRole("dialog", { name: "Set stops on 1 coin" })).toBeInTheDocument();
    expect(screen.getByText("It sells only if the price falls that far.")).toBeInTheDocument();
    expect(step("How far can SOL fall before it sells?")).toContainElement(line("SOL"));
    expect(step("Should the stop climb with the price?")).toHaveTextContent("Move this stop up as the price rises");
    expect(screen.queryByText("QNT")).toBeNull();
    expect(screen.queryByRole("slider", { name: "How close to the price" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Adjust/ })).toBeNull();
    slide(5, "SOL");
    expect(localStorage.getItem(KEY)).toBeNull();
    fireEvent.click(place(1));
    await waitFor(() => expect(bodies("start")[0].coins).toEqual([{ symbol: "SOL", rung: 1 }]));
  });

  it("says why a coin is left out, the ones that need a look first", async () => {
    coins = [
      coin("QNT", { protects_pct: 40, covered_pct: 60 }),
      covered("BTC", stop("order-1")),
      skipped("ABC", "balance_locked", "0 of your 5 ABC is free to sell."),
      skipped("DAI", "stablecoin", "A stablecoin needs no stop."),
      ...["OLD", "OLDER"].map((name) => skipped(name, "not_listed", "Coinbase has no market for it.", { price: null, value_usd: null })),
      skipped("GONE", "market_unavailable", "Coinbase cannot take a sell order for GONE.", { price: null, value_usd: null }),
      ...["D1", "D2", "D3", "D4", "D5", "D6", "D7"].map((name) => skipped(name, "size_too_small", "Worth less than Coinbase's $1 minimum order.", { value_usd: 0.2 })),
    ];
    open();
    await listed();
    expect(line("QNT")).toHaveTextContent("Covers 40% of your QNT. The rest is in other Coinbase orders.");
    expect(within(screen.getByRole("region", { name: "Left out" })).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "ABC, worth $1,178.70: 0 of your 5 ABC is free to sell.",
      "GONE: Coinbase cannot take a sell order for GONE.",
      "Coinbase has no market for: OLD, OLDER",
      "Stablecoins need no stop: DAI",
      "Too small for a Coinbase order: 7 coins",
    ]);
  });

  it("says so when no coin can take a stop", async () => {
    coins = [covered("BTC", stop("order-1"))];
    open();
    expect(await screen.findByText("None of these coins needs or can take a stop right now.")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Left out" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Place/ })).toBeNull();
    expect(button("Check prices again")).toBeEnabled();
  });

  it.each([
    ["live_orders_disabled", "Live orders are turned off on this server.", "Real orders are off, so nothing can be placed yet."],
    ["trade_permission_missing", "The configured Coinbase key does not have Trade permission.", "You can look, but not place yet. The configured Coinbase key does not have Trade permission."],
  ])("shows the stops but cannot place them while the server says so (%s)", async (code, error, said) => {
    on.plan = () => planned({ placing: { allowed: false, code, error }, levels_stale: true });
    open();
    await listed();
    expect(screen.getByText(said)).toBeInTheDocument();
    expect(screen.queryByRole("timer")).toBeNull();
    expect(screen.getByText(/levels are overdue/)).toBeInTheDocument();
    expect(line("QNT")).toHaveTextContent("Stop at$114.87");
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
    await waitFor(() => expect(bodies("start")).toEqual([{ plan_id: "plan-2", coins: [{ symbol: "SOL", rung: 2, tier: "normal" }] }]));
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

describe("past prices", () => {
  const marks = () => [...document.querySelectorAll(".stop-scale__mark")].map((mark) => [mark.textContent, Number.parseFloat(mark.style.left)]);

  it("say how often each stop would have been hit, and what came after", async () => {
    coins = [coin("QNT"), coin("SOL"), coin("ZEC")];
    open({ costs: { QNT: 100, SOL: 116, ZEC: null } });
    await listed();
    await waitFor(() => expect(tile("Hit within 8 hours")).toHaveTextContent("Under 1 of 3 on average, going by the last 25 days"));
    expect(line("QNT")).not.toHaveTextContent("8 hours"); // that is in its own slider's part
    fireEvent.click(button("Adjust the QNT stop"));
    expect(line("QNT")).toHaveTextContent("A stop at this distance was hit within 8 hours 14% of the time, going by the last 25 days.");
    fireEvent.click(button("Adjust the QNT stop"));
    fireEvent.click(button("Very aggressive"));
    expect(tile("Hit within 8 hours")).toHaveTextContent("2 of 3");
    expect(tile("Back up within a day")).toHaveTextContent("75% of the times they were hit");
    // 116.2 less the fee is under the 116 paid for SOL.
    expect(tile("Sold above what you paid")).toHaveTextContent("1 of 2 cost not known for 1");
  });

  it("are marked on the slider next to an ordinary hour and the fees", async () => {
    open();
    await listed();
    // 0.8% and 0.6% twice plus 0.1%: past Very aggressive (1.02%) and between Aggressive (1.78%) and that.
    expect(marks()).toEqual([["Normal hour", expect.closeTo(83.9, 0)], ["Fees", expect.closeTo(65.8, 0)]]);
    const about = step(ALL);
    expect(about).toHaveTextContent("Normal hour: none of 2 stops are closer than its coin moves in a normal hour. Past the line, most are.");
    expect(about).toHaveTextContent("Fees: none of 2 stops are closer than it costs to sell and buy the same coins back (0.6% each way, plus the spread). Past the line, most are.");
    fireEvent.click(button("Very aggressive"));
    expect(about).toHaveTextContent("Fees: 2 of 2 stops are closer than it costs to sell and buy the same coins back");
  });

  it("are shown for one coin against what it cost", async () => {
    coins = [coin("QNT")];
    open({ costs: { QNT: 114 } });
    await listed();
    const about = step("How far can QNT fall before it sells?");
    await waitFor(() => expect(tile("Back up within a day")).toHaveTextContent("45% of the times it was hit"));
    expect(step("What this does")).toHaveTextContent("A stop at this distance was hit within 8 hours 14% of the time, going by the last 25 days.");
    expect(step("What this does")).toHaveTextContent("If one QNT falls to $114.87, this sells 10 QNT for $114.41 or more each.");
    expect(tile("You keep at least")).toHaveTextContent("$1,137.24 after the fee. Worth $1,178.70 now.");
    expect(tile("Buy the same back at")).toHaveTextContent("$113.04 or lower for one QNT, both fees counted.");
    expect(tile("Against what you paid")).toHaveTextContent("-$2.76 at worst, after the fee");
    expect(within(about).getByRole("img", { name: /^Price of one QNT, last 7 days, between \$110\.00 and \$119\.00\. It is \$117\.87 now, the stop \$114\.87\.$/ })).toBeInTheDocument();
    expect(marks().map(([label]) => label)).toEqual(["Normal hour 0.80%", "Fees 1.30%", "You paid $114.00"]);
    expect(about).toHaveTextContent("a stop closer than this mark sells above that, after the fee.");
    slide(15, "QNT");
    expect(tile("Buy the same back at")).toHaveTextContent("$113.48 or lower");
    expect(tile("Against what you paid")).toHaveTextContent("+$1.61 at least, after the fee");
  });

  it("show the hour under the pointer, which a tap leaves standing", async () => {
    coins = [coin("QNT")];
    open();
    await listed();
    const week = await screen.findByRole("img", { name: /^Price of one QNT, last 7 days/ });
    week.getBoundingClientRect = () => ({ left: 100, width: 300 });
    const title = week.previousSibling;
    expect(title).toHaveTextContent("Price of one QNT, last 7 days Now $117.87");
    fireEvent.pointerMove(week, { clientX: 250, pointerType: "mouse" });
    expect(title).toHaveTextContent(/: between \$112\.00 and \$118\.00$/);
    expect(title).not.toHaveTextContent("Now");
    fireEvent.pointerLeave(week, { pointerType: "mouse" });
    expect(title).toHaveTextContent("Price of one QNT, last 7 days");
    fireEvent.pointerDown(week, { clientX: 390, pointerType: "touch" });
    fireEvent.pointerLeave(week, { pointerType: "touch" });
    expect(title).toHaveTextContent(/: between \$115\.00 and \$119\.00$/);
  });

  it("leave out what is not known", async () => {
    coins = [coin("QNT", { hour_swing_pct: null, spread_pct: null })];
    on.plan = () => planned({ fee_rate: null });
    on.history = () => answer(200, { status: "ok", coins: { QNT: { available: false, reason: "Too new for a price history." } } });
    open();
    await listed();
    const about = step("How far can QNT fall before it sells?");
    await waitFor(() => expect(tile("Back up within a day")).toHaveTextContent("Unknown Too new for a price history."));
    expect(step("What this does")).not.toHaveTextContent("8 hours");
    expect(tile("You keep at least")).toHaveTextContent("after the estimated fee.");
    expect(tile("Buy the same back at")).toHaveTextContent("$113.04 or lower");
    expect(tile("Against what you paid")).toHaveTextContent("Unknown cost not known");
    expect(marks().map(([label]) => label)).toEqual(["Fees 1.20%"]);
    expect(about).toHaveTextContent("what selling and buying back costs (0.6% each way, an estimate).");
    expect(about).not.toHaveTextContent(/NaN|null|undefined/);
    expect(place(1)).toBeEnabled();
  });

  it("load a few coins at a time, the biggest first, and are kept for the next list", async () => {
    coins = ["A", "B", "C", "D", "E", "F", "G", "H"].map((symbol) => coin(symbol));
    let next;
    const first = on.history;
    on.history = (init) => (next ? first(init) : new Promise((resolve) => { next = () => resolve(first(init)); }));
    open();
    await listed();
    expect(tile("Hit within 8 hours")).toHaveTextContent("Reading… past prices");
    expect(tile("Back up within a day")).toHaveTextContent("Reading… past prices");
    expect(bodies("history")).toEqual([{ symbols: ["A", "B", "C", "D", "E", "F"] }]);
    next();
    await waitFor(() => expect(bodies("history")[1]).toEqual({ symbols: ["G", "H"] }));
    await waitFor(() => expect(tile("Hit within 8 hours")).toHaveTextContent("1 of 8 on average, going by the last 25 days"));
    fireEvent.click(button("Check prices again"));
    await waitFor(() => expect(calls("plan")).toHaveLength(2));
    await listed();
    expect(tile("Hit within 8 hours")).toHaveTextContent("1 of 8");
    expect(calls("history")).toHaveLength(2);
  });

  it("do not keep asking when they do not load, until the next list", async () => {
    coins = ["A", "B", "C", "D", "E", "F", "G", "H"].map((symbol) => coin(symbol));
    const works = on.history;
    on.history = offline;
    open();
    await listed();
    await waitFor(() => expect(tile("Hit within 8 hours")).toHaveTextContent("Unknown no past prices loaded"));
    expect(tile("Back up within a day")).toHaveTextContent("Unknown no past prices loaded");
    expect(calls("history")).toHaveLength(1);
    expect(place(8)).toBeEnabled();
    on.history = works;
    fireEvent.click(button("Check prices again"));
    await waitFor(() => expect(tile("Hit within 8 hours")).toHaveTextContent("1 of 8"));
  });

  it("can be tapped to put the slider there", async () => {
    open();
    await listed();
    const plot = document.querySelector(".stop-scale__plot");
    plot.getBoundingClientRect = () => ({ left: 100, width: 400 });
    fireEvent.click(plot, { clientX: 250 });
    expect(slider()).toHaveValue("15");
    fireEvent.click(plot, { clientX: 900 });
    expect(slider()).toHaveValue("40");
  });
});

describe("stops that move up", () => {
  const resting = () => screen.findByRole("region", { name: "Stops you already have on Coinbase" });
  const toggle = (name) => screen.getByRole("switch", { name });

  it("are placed that way only when asked to", async () => {
    open();
    await listed();
    const pick = screen.getByRole("checkbox", { name: /^Move these stops up as prices rise/ });
    expect(pick).not.toBeChecked();
    fireEvent.click(pick);
    fireEvent.click(place(2));
    await waitFor(() => expect(bodies("start")[0].coins).toEqual([
      { symbol: "QNT", rung: 2, tier: "normal", moving: true }, { symbol: "SOL", rung: 2, tier: "normal", moving: true },
    ]));
  });

  it("are not offered where the server does not move any", async () => {
    on.plan = () => planned({ can_move: false });
    on.moving = () => movers([], { enabled: false });
    coins = [coin("QNT"), covered("BTC", stop("order-1"))];
    open();
    await listed();
    expect(screen.queryByRole("checkbox", { name: /^Move this stop up/ })).toBeNull();
    expect(screen.getByText(/does not follow the price up/)).toBeInTheDocument();
    expect(await screen.findByText(/Moving stops is switched off on this server/)).toBeInTheDocument();
    expect(screen.queryByRole("switch")).toBeNull();
    expect(line("BTC")).toHaveTextContent("Stop at$110.00 6.68% under");
  });

  it("can be switched on and off for one that rests on Coinbase", async () => {
    coins = [covered("BTC", stop("order-1"))];
    on["moving/on"] = () => movers([follow("order-1")]);
    on["moving/off"] = () => movers();
    open();
    await resting();
    fireEvent.click(await screen.findByRole("switch", { name: "Move the BTC stop at $110.00 up" }));
    await waitFor(() => expect(toggle(/BTC/)).toBeChecked());
    expect(bodies("moving/on")).toEqual([{ order_id: "order-1", live: true }]);
    expect(line("BTC")).toHaveTextContent("Moves up");
    expect(line("BTC")).toHaveTextContent("Moves when an hour closes above $119.40");
    fireEvent.click(toggle(/BTC/));
    await waitFor(() => expect(toggle(/BTC/)).not.toBeChecked());
    expect(bodies("moving/off")).toEqual([{ order_id: "order-1" }]);
    expect(line("BTC")).toHaveTextContent("Stays put");
  });

  it("only practise while live orders are off", async () => {
    coins = [covered("BTC", stop("order-1"))];
    on.plan = () => planned({ placing: { allowed: false, code: "live_orders_disabled", error: "Live orders are turned off on this server." } });
    on["moving/on"] = () => movers([follow("order-1", { live: false, moves: 2, moved_at: 1798003600, stop_price: "112.4", limit_price: "111.9", moves_above: 122 })]);
    open();
    expect(await resting()).toHaveTextContent("Real orders are off, so nothing is sent to Coinbase. Tick Practice to see where a stop would move as the price rises.");
    fireEvent.click(await screen.findByRole("switch", { name: "Practice moving the BTC stop at $110.00 up" }));
    await waitFor(() => expect(toggle(/BTC/)).toBeChecked());
    expect(bodies("moving/on")).toEqual([{ order_id: "order-1", live: false }]);
    expect(line("BTC")).toHaveTextContent("Stop at$110.00"); // what rests there
    expect(line("BTC")).toHaveTextContent("In practice it would be at $112.40 now.");
    expect(line("BTC")).toHaveTextContent(/Moves again when an hour closes above \$122\.00 · moved 2 times, last /);
  });

  it("show where the stop is by now, and what holds one up", async () => {
    coins = [
      covered("BTC", stop("order-1")), covered("ETH", stop("order-2", { product_id: "ETH-USD", stop_price: "100", limit_price: "99.5" })), covered("SOL", stop("order-3", { product_id: "SOL-USD" })),
      covered("ADA", stop("order-4", { product_id: "ADA-USD", movable: false })), coin("ZEC", { covered_pct: 40, protects_pct: 60, resting: [stop("order-5", { size: "4" })] }),
    ];
    on.moving = () => movers([
      follow("order-1", { resting_stop: "111.5", stop_price: "111.5", limit_price: "111", moves: 1, moved_at: 1798003600 }),
      follow("order-2", { symbol: "ETH", state: "paused", code: "stop_changed", note: "This stop was changed on Coinbase." }),
      follow("order-3", { symbol: "SOL", sent_stop: "112", note: "Coinbase took the move, but still shows the old stop." }),
      follow("order-9", { symbol: "OLD", state: "ended", code: "stop_sold", note: "This stop has sold." }),
    ], { awake: false, log: [
      { at: 1798003600, event: "moved", symbol: "BTC", order_id: "order-1", live: true, old_stop: "110", new_stop: "111.5", limit: "111" },
      { at: 1798003000, event: "ended", symbol: "OLD", order_id: "order-9", live: false, note: "This stop has sold." },
    ] });
    open();
    const region = await resting();
    await within(region).findAllByRole("switch");
    expect(line("BTC")).toHaveTextContent("BTC 10 coins");
    expect(line("BTC")).toHaveTextContent("Stop at$111.50 5.40% underYou keep at least$1,103.34 of $1,178.70Buy back at$109.67 or lower");
    expect(line("BTC")).toHaveTextContent("moved once, last");
    expect(line("ETH")).toHaveTextContent("It no longer moves up. This stop was changed on Coinbase.");
    expect(line("ETH")).toHaveTextContent("Stop at$100.00"); // what they changed it to
    expect(toggle(/ETH/)).not.toBeChecked();
    expect(line("SOL")).toHaveTextContent("Coinbase has not confirmed the move to $112.00 yet.");
    expect(line("ADA")).toHaveTextContent("only a plain stop-limit order can");
    expect(within(region).getAllByRole("switch")).toHaveLength(4);
    const part = within(region).getByText("ZEC").closest("li");
    expect(part).toHaveTextContent("ZEC 4 of 10 coins");
    expect(part).toHaveTextContent("You keep at least$435.37 of $471.48Buy back at$108.19 or lower");
    expect(region).toHaveTextContent("No stop is moving right now");
    expect(region).not.toHaveTextContent("OLD stop");
    expect(within(region).getByText("What happened lately").closest("details")).toHaveTextContent(/BTC: moved from \$110\.00 to \$111\.50.*OLD \(practice\): This stop has sold\./);
  });

  it("can all be switched off at once", async () => {
    coins = [covered("BTC", stop("order-1")), covered("ETH", stop("order-2"))];
    on.moving = () => movers([follow("order-1"), follow("order-2", { symbol: "ETH" })]);
    on["moving/off"] = () => movers();
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Switch all off" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Switch all off" })).toBeNull());
    expect(bodies("moving/off")).toEqual([{ all: true }]);
  });

  it("are not all switched off from a window that shows only some", async () => {
    coins = [covered("BTC", stop("order-1"), stop("order-3", { stop_price: "105" })), covered("ETH", stop("order-2"))];
    on.moving = () => movers([follow("order-1"), follow("order-3"), follow("order-2", { symbol: "ETH" })]);
    open({ symbols: new Set(["BTC"]) });
    expect(await screen.findAllByRole("switch")).toHaveLength(2);
    expect(screen.queryByRole("button", { name: "Switch all off" })).toBeNull();
  });

  it("say why one could not be switched on, and how things are after a lost answer", async () => {
    coins = [covered("BTC", stop("order-1"))];
    on["moving/on"] = () => refuse(409, "price_too_near", "Price has already reached the stop at $110.");
    open();
    fireEvent.click(await screen.findByRole("switch"));
    expect(await within(line("BTC")).findByRole("alert")).toHaveTextContent("Price has already reached the stop at $110.");
    expect(toggle(/BTC/)).not.toBeChecked();
    on["moving/on"] = () => { on.moving = () => movers([follow("order-1")]); return offline(); };
    fireEvent.click(toggle(/BTC/));
    await waitFor(() => expect(toggle(/BTC/)).toBeChecked());
  });

  it("are still listed when it cannot be read which ones move", async () => {
    coins = [covered("BTC", stop("order-1"))];
    on.moving = offline;
    open();
    expect(await screen.findByText(/Which of these move up could not be read/)).toBeInTheDocument();
    expect(line("BTC")).toHaveTextContent("Stop at$110.00");
    expect(screen.queryByRole("switch")).toBeNull();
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

  it("says which of the stops move up", async () => {
    await begin();
    current = run("done", [item("QNT", "placed", { moving: true, following: true }), item("SOL", "placed", { moving: true, following: false, tier: null })]);
    await poll();
    expect(line("QNT")).toHaveTextContent("QNT Normal");
    expect(line("QNT")).toHaveTextContent("Moves up as QNT rises.");
    expect(line("SOL")).toHaveTextContent("It rests on Coinbase, but does not move up.");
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
