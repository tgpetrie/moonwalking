import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { resolvePosture } from "./postureResolver.js";
import LevelPlaybook from "./LevelPlaybook.jsx";
import { buildPlaybook, paperPlanFrom } from "./levelPlaybook.js";

const rules = { price_increment: "0.0000001", base_increment: "1" };
const amp = (overrides = {}) => ({
  symbol: "AMP", quantity: 4500000, price_usd: 0.000445, market_value_usd: 2002.5, portfolio_total_usd: 14795, cash_usd: 1678,
  cost_basis: { status: "partial", average_price: 0.0003 },
  briefEntry: { stop_limit: 0.00042 },
  risk_levels: { stop: 0.0004297, support_low: 0.00043411, support_high: 0.00043583, trim: 0.0004818, atr: 0.00000491 },
  ...overrides,
});
const build = (holding = amp(), options = {}) => buildPlaybook({ holding, rules, ...options });

describe("buildPlaybook", () => {
  it("prices a 25% trim at the row's own target", () => {
    const { trim } = build();
    expect(trim).toMatchObject({ target: 0.0004818, quantity: 1125000, reached: false });
    expect(trim.distancePct).toBeCloseTo(8.27, 2);
    expect(trim.gross).toBeCloseTo(542.03, 2);
    expect(trim.fee).toBeCloseTo(3.25, 2);
    expect(trim.net).toBeCloseTo(538.77, 2);
    expect(trim.weightBefore).toBeCloseTo(13.53, 1);
    expect(trim.weightAfter).toBeCloseTo(10.12, 1);
  });

  it("uses the live price once the target is reached", () => {
    const { trim } = build(amp({ price_usd: 0.0005 }));
    expect(trim.reached).toBe(true);
    expect(trim.gross).toBeCloseTo(562.5, 6);
    expect(trim.buyBack).toBe("0.000494"); // from the price, not the 0.0004818 target
  });

  it("gives the stop trigger, a limit under it and the same risk as the table at 100%", () => {
    const { protect } = build(amp(), { slicePct: 100 });
    expect(protect).toMatchObject({ trigger: 0.0004297, limit: 0.0004279, bufferPct: 0.4, estimated: false, basis: null });
    expect(protect.atRisk).toBeCloseTo((0.000445 - 0.0004279 * 0.994) * 4500000, 6);
    expect(protect.atRisk).toBeCloseTo(resolvePosture({ ...amp(), ...rules }).dollarAtRisk, 6);
  });

  it("falls back to support minus one ATR and says it is an estimate", () => {
    const { protect } = build(amp({ briefEntry: null, risk_levels: { support: 0.0004346, resistance: 0.0004818, atr: 0.00000491 } }));
    expect(protect).toMatchObject({ estimated: true, trigger: 0.0004297 });
    expect(protect.limit).toBeLessThan(protect.trigger);
  });

  const zec = {
    symbol: "ZEC", quantity: 2.19, price_usd: 730.66, tier: "large",
    risk_levels: { stop: 575.0986, trim: 844.44 },
    briefEntry: { active_stop: 680.70, deep_structure_floor: 575.0986, stop_limit: 679.33 },
  };
  const zecRules = { price_increment: "0.01", base_increment: "0.000001" };

  it("renders the watched trigger and full-position risk and saves the same paper trigger", () => {
    render(<LevelPlaybook holding={{ ...zec, ...zecRules }} owner="alpha" />);
    const card = screen.getByRole("region", { name: "Protect / stop at" });
    fireEvent.click(screen.getByRole("button", { name: "100%" }));
    expect(card).toHaveTextContent("$680.70");
    expect(card).toHaveTextContent("Deep structure floor$575.10");
    // 2.19 coins from $730.66 to the $677.97 limit, less the 0.6% fee.
    expect(card).toHaveTextContent("Value at risk$124.30");
    const book = buildPlaybook({ holding: zec, rules: zecRules });
    expect(paperPlanFrom(book, { slicePct: 25, assumptions: {} }).stop_trigger_price).toBe(680.70);
  });

  it("pairs the swing stop and a tighter lock-gains stop, each with its limit below it", () => {
    render(<LevelPlaybook holding={{ ...zec, ...zecRules, price_usd: 770, risk_levels: { ...zec.risk_levels, hourly_atr: 12 } }} owner="alpha" />);
    expect(screen.getByRole("region", { name: "Protect / stop at" })).toHaveTextContent("Stop $680.70 / Limit $677.97");
    // 3.5% under 770 beats 1.2 x 12.
    expect(screen.getByRole("region", { name: "Lock gains" })).toHaveTextContent("Stop $743.05 / Limit $740.07");
  });

  it("says on every card that sells how low the price must be to buy the same back", () => {
    render(<LevelPlaybook holding={{ ...zec, ...zecRules, price_usd: 770, risk_levels: { ...zec.risk_levels, hourly_atr: 12 } }} owner="alpha" />);
    const back = (name) => within(screen.getByRole("region", { name })).getByText("Buy the same back at").nextSibling;
    // 0.6% each way, from the target or from a stop's limit: $677.97 and $740.07.
    const read = () => ["Trim at", "Protect / stop at", "Lock gains"].map((name) => back(name).textContent);
    expect(read()).toEqual(["$834.36 or lower", "$669.88 or lower", "$731.24 or lower"]);
    fireEvent.click(screen.getByRole("button", { name: "100%" }));
    expect(read()).toEqual(["$834.36 or lower", "$669.88 or lower", "$731.24 or lower"]);
    fireEvent.change(screen.getByLabelText("Coinbase fee %"), { target: { value: "0" } });
    expect(back("Trim at")).toHaveTextContent("$844.44 or lower");
    expect(within(screen.getByRole("region", { name: "Dip / add zone" })).queryByText("Buy the same back at")).toBeNull();
  });

  it("starts from the account's own fee, and keeps what was typed over it", () => {
    const at = (fee_rate) => <LevelPlaybook holding={{ ...zec, ...zecRules, fee_rate }} owner="alpha" />;
    const { rerender } = render(at(undefined));
    const trim = screen.getByRole("region", { name: "Trim at" });
    const fee = screen.getByLabelText("Coinbase fee %");
    expect(fee).toHaveValue(0.6);
    expect(screen.getByText(/The fee is a guess/)).toBeInTheDocument();
    rerender(at(0.0025));
    expect(fee).toHaveValue(0.25);
    expect(screen.getByText(/what Coinbase charges your account now/)).toBeInTheDocument();
    expect(trim).toHaveTextContent("Buy the same back at$840.22 or lower");
    fireEvent.change(fee, { target: { value: "1" } });
    rerender(at(0.004));
    expect(fee).toHaveValue(1);
    expect(trim).toHaveTextContent("Buy the same back at$827.71 or lower");
  });

  it("widens lock gains to 1.2 hourly ATR and drops it when it adds nothing", () => {
    const at = (price_usd, hourly_atr, extra) => buildPlaybook({ rules: zecRules,
      holding: { ...zec, price_usd, risk_levels: { ...zec.risk_levels, hourly_atr }, ...extra } }).lock;
    expect(at(770, 30)).toMatchObject({ trigger: 734, basis: "1.2x 1H ATR" });
    expect(at(700, 12).unavailable).toMatch(/already this tight/);
    // Under the saved stop it is held against the one that would be set now: 2x 12 under the price, or the $120 loss cap.
    expect(at(679, 12)).toMatchObject({ trigger: 655.23, basis: "3.5% under price" });
    expect(at(770, 12, { price_feed_stale: true }).unavailable).toMatch(/live price/);
  });

  it("flags a capped stop and hides a floor that is the stop itself", () => {
    const briefEntry = { ...zec.briefEntry, deep_structure_floor: 680.70, risk_capped: true };
    render(<LevelPlaybook holding={{ ...zec, ...zecRules, briefEntry }} owner="alpha" />);
    const card = screen.getByRole("region", { name: "Protect / stop at" });
    expect(card).toHaveTextContent("Loss cap is tighter than 2 hourly ATR");
    expect(card).not.toHaveTextContent("Deep structure floor");
  });

  it("uses the watched trigger in triage, and a new one once price has passed it", () => {
    const near = { ...zec, price_usd: 685, orders_known: true, open_orders: [] };
    expect(resolvePosture(near)).toMatchObject({ posture: "SET_STOP" });
    const armed = { ...near, open_orders: [{ side: "SELL", protects_downside: true, stop_price: 680.70, covered_pct_of_holding: 100 }] };
    expect(resolvePosture(armed)).toMatchObject({ posture: "STOP_ARMED" });
    const crossed = buildPlaybook({ holding: { ...zec, price_usd: 679 }, rules: zecRules });
    expect(crossed.protect.trigger).toBeLessThan(679);
    expect(paperPlanFrom(crossed, { slicePct: 25, assumptions: {} }).stop_trigger_price).toBe(crossed.protect.trigger);
  });

  it("counts from the stop it shows once the saved one is passed", () => {
    const playbook = build(amp({ price_usd: 0.0004 }));
    // Three hourly ATR of 0.00000491 under the price.
    expect(playbook.protect).toMatchObject({ trigger: 0.0003852, limit: 0.0003836, basis: "3x hourly ATR under the live price", estimated: false, defended: false });
    expect(playbook.protect.distancePct).toBeCloseTo(-3.7, 6);
    expect(playbook.protect.atRisk).toBeCloseTo((0.0004 - 0.0003836 * 0.994) * 1125000, 6);
    expect(playbook.add.unavailable).toMatch(/below support/);
    expect(paperPlanFrom(playbook, { slicePct: 25, assumptions: {} })).toMatchObject({ stop_trigger_price: 0.0003852, stop_limit_price: 0.0003836 });
  });

  it("saves no plan when no stop can be worked out", () => {
    const stuck = build(amp({ price_usd: 0.0004, risk_levels: { stop: 0.0004297, trim: 0.0004818 } }));
    expect(stuck.protect).toMatchObject({ trigger: null, limit: null, distancePct: null, atRisk: null, net: null });
    expect(paperPlanFrom(stuck, { slicePct: 25, assumptions: {} })).toBeNull();
  });

  it("shows AURORA only a stop under the price, and does not mention the one it has passed", () => {
    const aurora = {
      symbol: "AURORA", quantity: 1000, price_usd: 0.025757, market_value_usd: 25.76, tier: "small", volume_24h_usd: 90000,
      price_increment: "0.000001", base_increment: "0.1", risk_levels: { stop: 0.026309, support_low: 0.0242, support_high: 0.0246, trim: 0.029 },
      briefEntry: { active_stop: 0.026309, deep_structure_floor: 0.023575, hourly_atr: 0.0003, atr_48h: 0.00035 },
    };
    const { rerender } = render(<LevelPlaybook holding={aurora} owner="alpha" />);
    const card = screen.getByRole("region", { name: "Protect / stop at" });
    expect(card).not.toHaveTextContent(/breached|0\.026309|new level/i);
    expect(card.querySelector(".playbook-level strong")).toHaveTextContent("$0.024882");
    expect(card).toHaveTextContent("-3.40% from price · 2.5x hourly ATR under the live price");
    // A quarter of 1,000 coins, from $0.025757 down to the $0.024508 limit, less the fee.
    expect(card).toHaveTextContent("Value at risk$0.35");
    expect(card).toHaveTextContent("Suggested stop-limit (1.5% cushion)Stop $0.024882 / Limit $0.024508");
    expect(card).toHaveTextContent("Buy the same back at$0.024215 or lower");
    // The feed stalls: no level is offered against an old price.
    rerender(<LevelPlaybook holding={{ ...aurora, price_feed_stale: true }} owner="alpha" />);
    expect(card).toHaveTextContent("Waiting for a live price");
    expect(card).not.toHaveTextContent("0.026309");
    expect(card).not.toHaveTextContent("/ Limit");
  });

  it("keeps an add inside the chosen dollars, fee included", () => {
    const { add } = build(amp(), { addUsd: 250 });
    expect(add).toMatchObject({ low: 0.00043411, high: 0.00043583, buyAt: 0.0004358, averageAfter: null, shortOfCash: false });
    expect(add.cost).toBeLessThanOrEqual(250);
    expect(add.cost).toBeGreaterThan(249.9);
  });

  it("measures nothing from a stale price but still shows the levels", () => {
    const { trim, protect, add } = build(amp({ price_feed_stale: true }));
    expect(trim).toMatchObject({ target: 0.0004818, distancePct: null, weightAfter: null });
    expect(protect).toMatchObject({ trigger: 0.0004297, distancePct: null, atRisk: null });
    expect(add.unavailable).toMatch(/live price/);
  });

  it("will not save a plan while no trusted price can confirm its stop", async () => {
    const options = { slicePct: 25, assumptions: { feePct: 0.6, slippagePct: 0.1 } };
    expect(paperPlanFrom(build(), options)).not.toBeNull();
    // Stale, and already under its stop: the case a live price would have caught.
    const stale = amp({ price_usd: 0.0004, price_feed_stale: true, ...rules });
    expect(paperPlanFrom(build(stale), options)).toBeNull();
    await act(async () => { render(<LevelPlaybook holding={stale} owner="alpha" />); });
    expect(screen.getByRole("button", { name: "Save trim + stop as paper plan" })).toBeDisabled();
    expect(screen.getByText(/Waiting for a live price before a plan can be saved/)).toBeInTheDocument();
  });

  it("explains missing levels and rejects a bad fee", () => {
    const bare = build(amp({ briefEntry: null, risk_levels: {} }));
    expect([bare.trim, bare.protect, bare.add].every((card) => card.unavailable)).toBe(true);
    expect(build(amp(), { assumptions: { feePct: "", slippagePct: 0 } }).trim.unavailable).toMatch(/percentages/);
  });
});

describe("LevelPlaybook", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("recalculates from slice buttons and loads Coinbase steps by itself", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ quote_increment: "0.0000001", base_increment: "1" }) });
    vi.stubGlobal("fetch", fetchMock);
    await act(async () => { render(<LevelPlaybook holding={amp()} owner="alpha" />); });
    expect(fetchMock).toHaveBeenCalledWith("https://api.exchange.coinbase.com/products/AMP-USD", { credentials: "omit" });
    expect(screen.queryByText(/Not rounded/)).toBeNull();
    const trim = screen.getByRole("region", { name: "Trim at" });
    expect(trim).toHaveTextContent("1,125,000 AMP");
    fireEvent.click(screen.getByRole("button", { name: "50%" }));
    expect(trim).toHaveTextContent("2,250,000 AMP");
    const add = screen.getByRole("region", { name: "Dip / add zone" });
    fireEvent.click(screen.getByRole("button", { name: "$500" }));
    expect(within(add).getByText("Cost with fee").nextSibling).toHaveTextContent(/^\$(499|500)\./);
    expect(screen.queryByText(/increment/i)).toBeNull();
    expect(screen.getByText("Adjust fee assumptions").closest("details")).not.toHaveAttribute("open");
  });

  it("still gives numbers, marked unrounded, when Coinbase cannot be reached", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("offline")));
    await act(async () => { render(<LevelPlaybook holding={amp({ symbol: "QNT" })} owner="alpha" />); });
    expect(screen.getByText(/Not rounded to Coinbase/)).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Trim at" })).toHaveTextContent("$0.0004818");
  });
});
