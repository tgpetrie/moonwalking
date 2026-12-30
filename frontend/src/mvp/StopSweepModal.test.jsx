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
const line = (symbol) => screen.getByText(symbol, { selector: ".stop-sweep__coin b" }).closest("li");
const open = (props = {}) => render(<StopSweepModal owner="alpha" onClose={onClose} onPlaced={onPlaced} {...props} />);
const listed = () => screen.findAllByRole("slider");
const adjust = (symbol) => button(`Adjust the ${symbol} stop`);
const confirm = (symbol) => button(new RegExp(`^Confirm ${symbol}, stop at `));
const LEAVE = "Leave it out of “Confirm all”";
const leaveOut = (symbol) => { fireEvent.click(adjust(symbol)); fireEvent.click(button(LEAVE)); fireEvent.click(adjust(symbol)); };
const total = () => document.querySelector(".stop-sweep__total");
const slider = (symbol) => screen.getByRole("slider", { name: symbol ? `${symbol} stop, how close to the price` : "How close to the price" });
const slide = (to, symbol) => fireEvent.change(slider(symbol), { target: { value: String(to) } });
// Not the columns of the list, which go by the same names.
const tile = (name) => screen.getByText(name, { selector: ".stop-facts dt" }).nextSibling;
const step = (name) => screen.getByRole("region", { name });
const forAll = () => step("For all coins");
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
    // Like the server: coins of the same plan join the run that is there.
    start: ({ body }) => {
      const { plan_id, coins: asked } = JSON.parse(body);
      const before = current?.plan_id === plan_id ? current.coins : [];
      current = run("running", [...before, ...asked.map(({ symbol }) => item(symbol, "waiting"))], { plan_id });
      return answer(202, { status: "started", run: current });
    },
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
    expect(within(screen.getByRole("list", { name: "Stops to set" })).getAllByRole("listitem")).toHaveLength(2);
    // 10 coins at $113.04 and the fee cost $1,137.18. At $113.05 it is $1,137.28, more than the sale left.
    expect(line("QNT").textContent).toBe("QNT $117.87Stop at$114.87 2.55% underYou keep at least$1,137.24 of $1,178.70Buy back at$113.04 or lowerAdjustConfirm");
    expect(total()).toHaveTextContent("If these 2 sell, you keep at least $2,274.47 of $2,357.40, after about $13.73 in Coinbase fees.");
    expect(screen.getByText("A stop may not sell if the price drops right past its limit.")).toBeInTheDocument();
    expect(confirm("QNT")).toBeEnabled();
    expect(button("Confirm all 2")).toBeEnabled();
    expect(screen.getByRole("timer")).toHaveTextContent(/^Prices are good for (3:00|2:59)$/);
  });

  it("has nothing to tick but whether the stops move up, and folds past prices away", async () => {
    open();
    await listed();
    expect(screen.getAllByRole("checkbox")).toEqual([screen.getByRole("checkbox", { name: /^Move these stops up as prices rise/ })]);
    expect(screen.getAllByRole("button", { name: /^Confirm/ }).map((node) => node.textContent)).toEqual(["Confirm", "Confirm", "Confirm all 2"]);
    expect(screen.getByText("How often are stops like these hit?", { selector: "summary" }).closest("details")).not.toHaveAttribute("open");
  });

  it("says how far under the price the stops are, and what is usual when one is far off", async () => {
    coins = [coin("QNT"), coin("SOL"), coin("JUMP", { rungs: ["70.72 70.4", "71 70.7"], tiers: tiersAt(0, 0, 1, 1) })];
    open();
    await listed();
    const range = () => forAll().querySelector(".stop-picker__line").textContent;
    expect(range()).toBe("Typically 2.5% under the price, from 2.5% to 40.0%");
    leaveOut("SOL");
    expect(range()).toBe("2.5% to 40.0% under the price");
    leaveOut("JUMP");
    expect(range()).toBe("2.5% under the price");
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
    expect(total()).toHaveTextContent("you keep at least $2,283.22 of $2,357.40");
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
    fireEvent.click(button("Confirm all 2"));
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

  it("leaves a coin out of the button for all of them when asked to", async () => {
    open();
    await listed();
    fireEvent.click(adjust("QNT"));
    fireEvent.click(button(LEAVE));
    expect(button("Put it back in “Confirm all”")).toBeInTheDocument();
    fireEvent.click(adjust("QNT"));
    expect(line("QNT")).toHaveTextContent("“Confirm all” leaves it out.");
    expect(line("SOL")).not.toHaveTextContent("leaves it out");
    expect(confirm("QNT")).toBeEnabled();
    expect(total()).toHaveTextContent("If it sells, you keep at least $1,137.24 of $1,178.70, after about $6.86 in Coinbase fees.");
    fireEvent.click(button("Confirm 1 of 2"));
    await waitFor(() => expect(bodies("start")).toEqual([{ plan_id: "plan-1", coins: [{ symbol: "SOL", rung: 2, tier: "normal" }] }]));
  });

  it("takes a coin that was left out back in, and has nothing to confirm without any", async () => {
    open();
    await listed();
    leaveOut("QNT");
    leaveOut("SOL");
    expect(button("Confirm all")).toBeDisabled();
    expect(total()).toHaveTextContent("“Confirm all” has no coins left in it. You can still confirm each one on its own.");
    expect(screen.queryByText("How often are stops like these hit?")).toBeNull();
    expect(screen.getByRole("dialog")).not.toHaveTextContent(/NaN|undefined|of 0/);
    fireEvent.click(adjust("QNT"));
    fireEvent.click(button("Put it back in “Confirm all”"));
    expect(button("Confirm 1 of 2")).toBeEnabled();
    expect(line("QNT")).not.toHaveTextContent("leaves it out");
  });

  it("leaves out a coin whose stop could sell right away, until it has room", async () => {
    coins = [coin("QNT"), NEAR];
    open();
    await listed();
    expect(line("NEAR")).toHaveTextContent("This close to the price it could sell right away.");
    expect(line("NEAR")).toHaveTextContent("“Confirm all” leaves it out.");
    expect(button("Confirm 1 of 2")).toBeEnabled();
    // Putting it back is not on offer. More room is, and so is confirming it on its own.
    fireEvent.click(adjust("NEAR"));
    expect(screen.queryByRole("button", { name: /“Confirm all”/ })).toBeNull();
    fireEvent.click(adjust("NEAR"));
    fireEvent.click(button("Conservative"));
    expect(line("NEAR")).not.toHaveTextContent("leaves it out");
    expect(button("Confirm all 2")).toBeEnabled();
    fireEvent.click(button("Normal"));
    fireEvent.click(confirm("NEAR"));
    await waitFor(() => expect(bodies("start")).toEqual([{ plan_id: "plan-1", coins: [{ symbol: "NEAR", rung: 1, tier: "normal" }] }]));
  });

  it("says when an ordinary dip can hit a stop", async () => {
    coins = [coin("QNT"), coin("ZEC", { hour_swing_pct: 2.9 })];
    open();
    await listed();
    expect(line("QNT")).not.toHaveTextContent("ordinary dip");
    expect(line("ZEC")).toHaveTextContent("Closer than ZEC moves in a normal hour (2.90%), so an ordinary dip can hit it.");
    expect(button("Confirm all 2")).toBeEnabled();
    fireEvent.click(button("Conservative"));
    expect(line("ZEC")).not.toHaveTextContent("ordinary dip");
  });

  it("shows one coin with its own slider, and does not keep that as the pick for all", async () => {
    coins = [coin("SOL"), covered("BTC", stop("order-1"))];
    open();
    await listed();
    expect(screen.getByRole("dialog", { name: "Set stops" })).toHaveTextContent("It sells only if the price falls that far. Confirm a stop, and the order goes to Coinbase.");
    expect(screen.getAllByRole("heading", { level: 3 }).map((heading) => heading.textContent).slice(0, 2)).toEqual([
      "1How far can SOL fall before it sells?", "2Should the stop climb with the price?",
    ]);
    expect(step("Should the stop climb with the price?")).toHaveTextContent("Move this stop up as the price rises");
    expect(screen.queryByRole("slider", { name: "How close to the price" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Adjust/ })).toBeNull();
    expect(total()).toBeNull();
    slide(5, "SOL");
    expect(localStorage.getItem(KEY)).toBeNull();
    fireEvent.click(button("Confirm this stop"));
    await waitFor(() => expect(bodies("start")[0].coins).toEqual([{ symbol: "SOL", rung: 1 }]));
  });

  it("lets the only coin be confirmed however close its stop is, and says what that means", async () => {
    coins = [NEAR];
    open();
    await listed();
    expect(step("What this does")).toHaveTextContent("This close to the price it could sell right away.");
    expect(button("Confirm this stop")).toBeEnabled();
  });

  it("says why a coin is left out, the ones that need a look first", async () => {
    coins = [
      coin("QNT", { protects_pct: 40, covered_pct: 60 }), coin("SOL"),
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
    expect(screen.queryByRole("button", { name: /^Confirm/ })).toBeNull();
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
    for (const press of [confirm("QNT"), confirm("SOL"), button("Confirm all 2")]) {
      expect(press).toBeDisabled();
      fireEvent.click(press);
    }
    expect(calls("start")).toEqual([]);
  });

  it("needs fresh prices after three minutes, and keeps the choices made", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    open();
    await listed();
    leaveOut("QNT");
    act(() => { vi.advanceTimersByTime(180_000); });
    expect(screen.getByText("These prices are too old now. Check them again.")).toBeInTheDocument();
    expect(button("Confirm 1 of 2")).toBeDisabled();
    expect(confirm("QNT")).toBeDisabled();
    fireEvent.click(button("Check prices again"));
    await waitFor(() => expect(button("Confirm 1 of 2")).toBeEnabled());
    expect(line("QNT")).toHaveTextContent("leaves it out");
    fireEvent.click(button("Confirm 1 of 2"));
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
    const about = screen.getByText("How often are stops like these hit?").closest("details");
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
    expect(button("Confirm this stop")).toBeEnabled();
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
    expect(button("Confirm all 8")).toBeEnabled();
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
    fireEvent.click(button("Confirm all 2"));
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

  it("are not all switched off while one of them is out of sight", async () => {
    coins = [covered("BTC", stop("order-1"), stop("order-3", { stop_price: "105" }))];
    on.moving = () => movers([follow("order-1"), follow("order-3"), follow("order-2", { symbol: "ETH" })]);
    open();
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

describe("confirming one coin", () => {
  const begin = async (props) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const view = open(props);
    await listed();
    return view;
  };
  // Long enough for the next click to be meant.
  const pause = () => act(() => { vi.advanceTimersByTime(600); });
  const become = async (state, items, extra) => { current = run(state, items, extra); await poll(); };
  const said = (symbol) => line(symbol).querySelector(".stop-sweep__status");

  it("places that coin only, and the list stays where it is", async () => {
    await begin();
    fireEvent.click(confirm("SOL"));
    expect(said("SOL")).toHaveTextContent("Placing…");
    expect(within(line("SOL")).queryByRole("button")).toBeNull();
    await waitFor(() => expect(bodies("start")).toEqual([{ plan_id: "plan-1", coins: [{ symbol: "SOL", rung: 2, tier: "normal" }] }]));
    // The one button for all goes on with what is left.
    expect(confirm("QNT")).toBeEnabled();
    expect(button("Confirm the last one")).toBeEnabled();
    expect(total()).toHaveTextContent("If it sells, you keep at least $1,137.24 of $1,178.70");
    await become("done", [item("SOL", "placed")]);
    expect(said("SOL")).toHaveTextContent("Placed");
    expect(line("SOL")).toHaveTextContent("Stop at$114.87 2.55% under");
    expect(calls("plan")).toHaveLength(1);
    // The page behind reads the account once, when this is closed.
    expect(onPlaced).not.toHaveBeenCalled();
    fireEvent.click(button("Close"));
    expect(onPlaced).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("takes the next one while the first is on its way, and ends with what became of all", async () => {
    await begin();
    fireEvent.click(confirm("SOL"));
    pause();
    fireEvent.click(confirm("QNT"));
    await waitFor(() => expect(bodies("start").map((body) => body.coins[0].symbol)).toEqual(["SOL", "QNT"]));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Placing stops: 0 of 2 done"));
    await become("done", [item("SOL", "placed"), item("QNT", "placed")]);
    expect(screen.getByRole("status")).toHaveTextContent("2 of 2 stops placed");
    expect(onPlaced).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: "Check the rest" })).toBeNull();
    fireEvent.click(button("Done"));
    expect(onPlaced).toHaveBeenCalledTimes(1);
  });

  it("takes a double click as one", async () => {
    await begin();
    fireEvent.click(confirm("QNT"));
    fireEvent.click(confirm("SOL"));
    pause();
    expect(bodies("start").map((body) => body.coins[0].symbol)).toEqual(["QNT"]);
    expect(confirm("SOL")).toBeEnabled();
  });

  it("leaves the others for one press of the button for all", async () => {
    coins = [coin("QNT"), coin("SOL"), coin("ZEC")];
    await begin();
    expect(button("Confirm all 3")).toBeEnabled();
    fireEvent.click(confirm("SOL"));
    await waitFor(() => expect(calls("start")).toHaveLength(1));
    fireEvent.click(button("Confirm the other 2"));
    await waitFor(() => expect(bodies("start")[1].coins.map((pick) => pick.symbol)).toEqual(["QNT", "ZEC"]));
    expect(await screen.findByText("Placing stops: 0 of 3 done")).toBeInTheDocument();
    await become("done", [item("SOL", "placed"), item("QNT", "placed"), item("ZEC", "placed")]);
    expect(screen.queryByRole("button", { name: "Check the rest" })).toBeNull();
  });

  it("can look for the coins that were left out once the others are placed", async () => {
    coins = [coin("QNT"), coin("SOL"), coin("ZEC")];
    await begin();
    leaveOut("ZEC");
    fireEvent.click(button("Confirm 2 of 3"));
    await screen.findByText(/^Placing stops/);
    await become("done", [item("QNT", "placed"), item("SOL", "placed")]);
    fireEvent.click(button("Check the rest"));
    await waitFor(() => expect(calls("plan")).toHaveLength(2));
  });

  it("keeps showing what was sent, wherever the slider goes next", async () => {
    let begun;
    const start = on.start;
    on.start = (init) => new Promise((resolve) => { begun = () => resolve(start(init)); });
    await begin();
    fireEvent.click(confirm("SOL"));
    slide(0);
    expect(line("QNT")).toHaveTextContent("Stop at$113.07");
    expect(line("SOL")).toHaveTextContent("Stop at$114.87 2.55% under");
    await act(async () => { begun(); });
    slide(20);
    expect(line("QNT")).toHaveTextContent("Stop at$115.77");
    expect(line("SOL")).toHaveTextContent("Stop at$114.87 2.55% under");
    expect(bodies("start")[0].coins).toEqual([{ symbol: "SOL", rung: 2, tier: "normal" }]);
  });

  it("lets it move up when that is switched on, and says whether it does", async () => {
    coins = [coin("QNT"), coin("SOL"), coin("ZEC")];
    await begin();
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(confirm("SOL"));
    await waitFor(() => expect(bodies("start")[0].coins).toEqual([{ symbol: "SOL", rung: 2, tier: "normal", moving: true }]));
    pause();
    fireEvent.click(confirm("ZEC"));
    await waitFor(() => expect(calls("start")).toHaveLength(2));
    await become("done", [item("SOL", "placed", { following: true }), item("ZEC", "placed", { following: false })]);
    expect(line("SOL")).toHaveTextContent("moves up with the price");
    expect(line("ZEC")).toHaveTextContent("It rests on Coinbase, but does not move up.");
  });

  it("says in its row why a coin was not placed, and the others can go on", async () => {
    await begin();
    fireEvent.click(confirm("SOL"));
    await waitFor(() => expect(calls("start")).toHaveLength(1));
    await become("done", [item("SOL", "failed", { code: "stop_reached", error: "The price has already reached this stop." })]);
    expect(said("SOL")).toHaveTextContent("Not placed");
    expect(line("SOL")).toHaveTextContent("The price has already reached this stop.");
    expect(line("SOL")).toHaveTextContent("To try it once more, check prices again.");
    expect(confirm("QNT")).toBeEnabled();
    expect(button("Check prices again")).toBeEnabled();
  });

  it("puts a refusal in the row, with the button back for another try", async () => {
    const start = on.start;
    on.start = () => refuse(503, "coinbase_unavailable", "Coinbase did not answer.");
    await begin();
    fireEvent.click(confirm("SOL"));
    expect(await within(line("SOL")).findByRole("alert")).toHaveTextContent("Not placed. Coinbase did not answer.");
    on.start = start;
    pause();
    fireEvent.click(confirm("SOL"));
    await waitFor(() => expect(calls("start")).toHaveLength(2));
    expect(within(line("SOL")).queryByRole("alert")).toBeNull();
    expect(said("SOL")).toHaveTextContent("Placing…");
  });

  it.each([["plan_expired", 410], ["plan_not_found", 404]])("asks for new prices when the server no longer takes these (%s)", async (code, status) => {
    on.start = () => refuse(status, code, "These prices are too old. Check them again.");
    await begin();
    fireEvent.click(confirm("SOL"));
    expect(await within(line("SOL")).findByRole("alert")).toHaveTextContent("Not placed. These prices are too old.");
    expect(screen.getByText("These prices are too old now. Check them again.")).toBeInTheDocument();
    expect(confirm("QNT")).toBeDisabled();
    fireEvent.click(button("Check prices again"));
    await waitFor(() => expect(confirm("SOL")).toBeEnabled());
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("finds out what happened when the answer got lost", async () => {
    await begin();
    on.start = () => { current = run("done", [item("SOL", "placed")]); return offline(); };
    fireEvent.click(confirm("SOL"));
    await waitFor(() => expect(said("SOL")).toHaveTextContent("Placed"));
    pause();
    on.start = offline;
    fireEvent.click(confirm("QNT"));
    expect(await within(line("QNT")).findByRole("alert")).toHaveTextContent("Not placed. The server did not answer.");
    expect(confirm("QNT")).toBeEnabled();
  });

  it("does not claim either way while it cannot know", async () => {
    await begin();
    on.start = () => { on.status = offline; return offline(); };
    fireEvent.click(confirm("SOL"));
    await waitFor(() => expect(said("SOL")).toHaveTextContent("Not confirmed"));
    expect(line("SOL")).toHaveTextContent("The server did not answer, so this may have been placed. Check prices again to see.");
    // No second try until that is known.
    expect(within(line("SOL")).queryByRole("button")).toBeNull();
    expect(button("Check prices again")).toBeEnabled();
  });

  it("follows the run of another screen, which has to end first", async () => {
    await begin();
    on.start = () => {
      current = run("running", [item("BTC", "placing")], { run_id: "run-9", plan_id: "plan-9" });
      return refuse(409, "sweep_running", "Stops are already being placed.");
    };
    fireEvent.click(confirm("SOL"));
    expect(await screen.findByText("SOL was not placed. Stops are already being placed.")).toBeInTheDocument();
    expect(screen.getByText("Placing stops: 0 of 1 done")).toBeInTheDocument();
    expect(line("BTC")).toHaveTextContent("Placing…");
  });

  it("says when Coinbase has to be asked what became of an order", async () => {
    await begin();
    fireEvent.click(confirm("SOL"));
    await waitFor(() => expect(calls("start")).toHaveLength(1));
    await become("checking", [item("SOL", "unknown")]);
    expect(said("SOL")).toHaveTextContent("Looking it up…");
    expect(line("SOL")).toHaveTextContent("this order is being looked up. That takes about a minute.");
    await become("done", [item("SOL", "unknown", { error: "Check your open orders on Coinbase." })]);
    expect(said("SOL")).toHaveTextContent("Not confirmed");
    expect(line("SOL")).toHaveTextContent("Check your open orders on Coinbase.");
  });

  it("shows how it ended when the server gives up on the rest", async () => {
    await begin();
    fireEvent.click(confirm("SOL"));
    await waitFor(() => expect(calls("start")).toHaveLength(1));
    const reason = { code: "trade_permission_missing", error: "This key cannot trade." };
    await become("done", [item("SOL", "failed", reason)], { reason });
    expect(screen.getByRole("alert")).toHaveTextContent("It ended earlyThis key cannot trade.");
    expect(screen.queryByRole("button", { name: /^Confirm/ })).toBeNull();
    fireEvent.click(button("Check the rest"));
    await listed();
    expect(confirm("SOL")).toBeEnabled();
  });

  it("is not set back by an older answer that comes in late", async () => {
    await begin();
    fireEvent.click(confirm("SOL"));
    await waitFor(() => expect(calls("start")).toHaveLength(1));
    const status = on.status;
    let late;
    const old = current;
    on.status = () => new Promise((resolve) => { late = () => resolve(answer(200, { status: "ok", run: old })); });
    await poll();
    expect(late).toBeDefined();
    on.status = status;
    on.start = () => { current = run("running", [item("SOL", "placed"), item("QNT", "placing")]); return answer(202, { status: "started", run: current }); };
    coins = [];
    fireEvent.click(confirm("QNT"));
    expect(await screen.findByText("Placing stops: 1 of 2 done")).toBeInTheDocument();
    await act(async () => { late(); });
    expect(screen.getByText("Placing stops: 1 of 2 done")).toBeInTheDocument();
  });

  it("goes on with the keyboard from what became of the coin", async () => {
    await begin();
    confirm("SOL").focus();
    fireEvent.click(confirm("SOL"));
    expect(said("SOL")).toHaveFocus();
    // Not for a coin that somebody else moved on.
    slider().focus();
    await become("done", [item("SOL", "placed")]);
    expect(slider()).toHaveFocus();
  });
});

describe("confirming all of them", () => {
  const begin = async (props) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const view = open(props);
    await listed();
    fireEvent.click(button("Confirm all 2"));
    await screen.findByText(/^Placing stops/);
    current = run("running", [item("QNT", "placing"), item("SOL", "waiting")]);
    await poll();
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

  it("tells how it goes from the top, however far down the list was", async () => {
    open();
    await listed();
    const body = document.querySelector(".order-preview__body");
    body.scrollTop = 400;
    fireEvent.click(button("Confirm all 2"));
    await screen.findByText("Placing stops: 0 of 2 done");
    expect(body.scrollTop).toBe(0);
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

describe("confirming all of them without an answer", () => {
  const begin = async () => {
    open();
    await listed();
    fireEvent.click(button("Confirm all 2"));
  };

  it.each([["running"], ["done"]])("shows the run when it did begin and is %s", async (state) => {
    on.start = () => { current = run(state, [item("QNT", "placed"), item("SOL", state === "done" ? "placed" : "placing")]); return offline(); };
    await begin();
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent(state === "done" ? "2 of 2 stops placed" : "Placing stops: 1 of 2 done"));
    expect(calls("start")).toHaveLength(1);
    expect(calls("plan")).toHaveLength(1);
  });

  it("makes a new list when it did not, and says those were not placed", async () => {
    on.start = offline;
    await begin();
    expect(await screen.findByText("That did not go through, so those were not placed. These prices are new.")).toBeInTheDocument();
    expect(calls("plan")).toHaveLength(2);
    expect(button("Confirm all 2")).toBeEnabled();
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
    expect(await screen.findByText("Those were not placed. Live orders are turned off on this server. These prices are new.")).toBeInTheDocument();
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
    expect(button("Confirm all 2")).toHaveFocus();
    fireEvent.keyDown(document.activeElement, { key: "Tab" });
    expect(button("Close")).toHaveFocus();
    // A tick box is inside the window, so Tab is left to the browser there.
    screen.getByRole("checkbox").focus();
    expect(fireEvent.keyDown(screen.getByRole("checkbox"), { key: "Tab" })).toBe(true);
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onPlaced).not.toHaveBeenCalled();
  });
});
