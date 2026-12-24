import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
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
  });

  it("gives the stop trigger, the feed's limit and the same risk as the table at 100%", () => {
    const { protect } = build(amp(), { slicePct: 100 });
    expect(protect).toMatchObject({ trigger: 0.0004297, limit: 0.00042, limitFromFeed: true, estimated: false, breached: false });
    expect(protect.atRisk).toBeCloseTo((0.000445 - 0.0004297) * 4500000, 6);
  });

  it("falls back to support minus one ATR and says it is an estimate", () => {
    const { protect } = build(amp({ briefEntry: null, risk_levels: { support: 0.0004346, resistance: 0.0004818, atr: 0.00000491 } }));
    expect(protect).toMatchObject({ estimated: true, trigger: 0.0004297, limitFromFeed: false });
    expect(protect.limit).toBeLessThan(protect.trigger);
  });

  const zec = {
    symbol: "ZEC", quantity: 2, price_usd: 730.66, tier: "large",
    risk_levels: { stop: 575.0986, trim: 844.44 },
    briefEntry: { plan_spot: 730.66, volatility_reference_price: 718.4586, stop_limit: 573.8784 },
  };
  const zecRules = { price_increment: "0.01", base_increment: "0.000001" };

  it("separates protection from the structural stop and prices the paper plan from protection", () => {
    const book = buildPlaybook({ holding: zec, rules: zecRules });
    expect(book.protect).toMatchObject({ structural: 575.0986, trigger: 718.46, limitFromFeed: false, limit: 715.94 });
    expect(book.protect.atRisk).toBeCloseTo(2 * 0.25 * (730.66 - 718.46), 2);
    expect(paperPlanFrom(book, { slicePct: 25, assumptions: {} }).stop_trigger_price).toBe(718.46);
    const crossed = buildPlaybook({ holding: { ...zec, price_usd: 710 }, rules: zecRules });
    expect(crossed.protect).toMatchObject({ trigger: 718.46, breached: true });
    expect(paperPlanFrom(crossed, { slicePct: 25, assumptions: {} })).toBeNull();
  });

  it("keeps small positions and closer active stops on their own plan", () => {
    expect(buildPlaybook({ holding: { ...zec, tier: "small" } }).protect.trigger).toBe(575.0986);
    const active = { ...zec, risk_levels: { stop: 720 }, briefEntry: { ...zec.briefEntry, active_mode: "v2", stop_limit: 718 } };
    expect(buildPlaybook({ holding: active }).protect).toMatchObject({ trigger: 720, limit: 718, structural: null });
  });

  it("shows both levels and identifies the source of the Protect price", () => {
    render(<LevelPlaybook holding={{ ...zec, ...zecRules }} owner="alpha" />);
    const card = screen.getByRole("region", { name: "Protect / stop at" });
    expect(card).toHaveTextContent("$718.46");
    expect(card).toHaveTextContent("Brief spot minus 1 hourly ATR");
    expect(card).toHaveTextContent("Structural stop$575.10");
  });

  it("labels deep structure and withholds an actionable estimate when the closer reference is missing, distant or stale", () => {
    for (const briefEntry of [{}, { ...zec.briefEntry, volatility_reference_price: 600 }, { ...zec.briefEntry, stale: true }]) {
      const { protect } = buildPlaybook({ holding: { ...zec, briefEntry } });
      expect(protect).toMatchObject({ structural: 575.0986, unavailable: "Waiting for a closer protection level." });
      expect(protect.trigger).toBeUndefined();
    }
  });

  it("puts the whole slice at risk below the stop and will not save that plan", () => {
    const playbook = build(amp({ price_usd: 0.0004 }));
    expect(playbook.protect).toMatchObject({ breached: true, net: null });
    expect(playbook.protect.atRisk).toBeCloseTo(450, 6);
    expect(playbook.add.unavailable).toMatch(/below support/);
    expect(paperPlanFrom(playbook, { slicePct: 25, assumptions: {} })).toBeNull();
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
