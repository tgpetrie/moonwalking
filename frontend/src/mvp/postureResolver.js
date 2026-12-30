import { FULL_COVER_PCT, assumptionsFor, coverShare, orderProtection, shortfall, stopCoverage } from "./orderProtection.js";
import { consistentProximityState, deriveProximityState, isStablecoin, normalizeRiskLevels } from "./portfolioRisk.js";
import { limitFor, stopFor } from "./stopGuard.js";

// One plain-English posture per holding. Rules run strictly top-down, so bad
// data is caught before any rule that could read as a trade call. The levels
// describe recent price structure and are not outcome-validated: every brief
// says where price is and what to check, never what it will do.

export const DUST_USD = 1;
// A stop on a few dollars is still worth showing, but it must not outrank a
// real position just because the whole few dollars are already below the stop.
export const SMALL_POSITION_USD = 25;
// Size at which having no stop on Coinbase is worth a warning.
export const MATERIAL_USD = 250;
export const MIN_REWARD_RISK = 1.5;
const RANGE_TOP_PCT = 90;
const MARKET_DOWN_24H_PCT = -3;
const MARKET_DOWN_1H_PCT = -1;

const SORT = { SET_STOP: 10, SET_STOP_SMALL: 15, TRIM: 20, CHECK_DATA: 30, STOP_ARMED: 35, ACCUMULATE: 40, STOP_ARMED_CALM: 45, HOLD: 50, STABLECOIN: 55, NO_MARKET: 60, DUST: 90 };
const VERIFIED_BASIS = new Set(["complete", "manual", "blended"]);

const num = (value) => {
  if (value === null || value === undefined || value === "" || typeof value === "boolean") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
};

/** Level price short enough for one line, with real digits below a dollar. */
export function levelPrice(value) {
  const parsed = num(value);
  if (parsed === null) return "—";
  return `$${parsed.toLocaleString("en-US", Math.abs(parsed) >= 1
    ? { minimumFractionDigits: 2, maximumFractionDigits: 2 }
    : { maximumSignificantDigits: 5 })}`;
}

/** What one of each coin cost on average, { SYMBOL: price }. Null where that is not known for all of it. */
export function knownCosts(holdings) {
  const costs = {};
  for (const { symbol, cost_basis: basis } of holdings) {
    // Held in two places, each has its own average, and neither is the whole.
    const known = !(symbol in costs) && VERIFIED_BASIS.has(basis?.status) && basis.average_price > 0;
    costs[symbol] = known ? basis.average_price : null;
  }
  return costs;
}

const gapPct = (from, to) => `${Math.abs(((to - from) / from) * 100).toFixed(1)}%`;

/**
 * BTC/ETH backdrop: "down", "ok", or null when nothing is known about it.
 * /data carries no 24h change for these two, so the owner's own BTC/ETH rows
 * supply it when held; the 1h move is the last resort.
 */
export function marketTrend(marketContext, holdings = []) {
  const data = marketContext?.data ?? marketContext ?? {};
  const regime = data.market_regime ?? data.regime;
  const labels = [typeof regime === "object" ? regime?.label : regime];
  let known = false;
  for (const symbol of ["BTC", "ETH"]) {
    const quote = data.quotes?.[symbol] ?? data.quotes?.[`${symbol}-USD`]
      ?? data.latest_by_symbol?.[symbol] ?? data.latest_by_symbol?.[`${symbol}-USD`];
    const held = holdings.find((row) => String(row?.symbol || "").toUpperCase() === symbol);
    labels.push(quote?.regime?.label ?? quote?.regime);
    const day = num(quote?.pct_24h ?? quote?.change_24h_pct ?? held?.price_change_24h_pct);
    const hour = num(quote?.pct_1h);
    if (day !== null || hour !== null) known = true;
    if ((day !== null && day <= MARKET_DOWN_24H_PCT) || (hour !== null && hour <= MARKET_DOWN_1H_PCT)) return "down";
  }
  const named = labels.filter((label) => typeof label === "string" && label.trim());
  if (named.some((label) => /risk[\s_-]*off|down|bear/i.test(label))) return "down";
  return known || named.length ? "ok" : null;
}

/** The measured numbers behind a posture, shared with the row's details. */
export function postureFacts(holding) {
  const levels = normalizeRiskLevels(holding);
  const raw = isStablecoin(holding?.symbol) ? {} : holding?.risk_levels || holding?.levels || {};
  const { price, stop, trim } = levels;
  const quantity = num(holding?.quantity);
  const marketValue = num(holding?.market_value_usd);
  const value = marketValue ?? (price !== null && quantity !== null ? price * quantity : null);
  const units = quantity ?? (value !== null && price > 0 ? value / price : null);
  const rewardRisk = price !== null && stop !== null && trim !== null && price > stop && trim > price
    ? (trim - price) / (price - stop) : null;
  const support = num(raw.support);
  const resistance = num(raw.resistance) ?? trim;
  const rangePct = price !== null && support !== null && resistance > support
    ? ((price - support) / (resistance - support)) * 100 : num(raw.range_position_pct);
  const atrPct = num(holding?.briefEntry?.atr_pct ?? raw.volatility_pct);
  const atr = num(raw.atr) ?? (atrPct !== null && price !== null ? (price * atrPct) / 100 : null);
  // No stop on file: one ATR under support is a stand-in, always labelled as an estimate.
  const derivedStop = stop === null && levels.supportLow !== null && atr > 0 && levels.supportLow > atr
    ? levels.supportLow - atr : null;
  const reported = String(holding?.reported_proximity_state ?? "").toUpperCase();
  const priceTrusted = price > 0 && !holding?.price_feed_stale
    && !(reported === "STOP_HIT" && (stop === null || price > stop));
  const basisStatus = String(holding?.cost_basis?.status || "unavailable");
  return {
    ...levels, marketValue, value, units, rewardRisk, resistance, rangePct, atr, atrPct, basisStatus, derivedStop, priceTrusted,
    basisVerified: VERIFIED_BASIS.has(basisStatus),
  };
}

// Only levels still ahead of price are something to watch for.
function tripwireFor({ price, stop, trim }) {
  if (stop !== null && price <= stop) return null;
  const parts = [];
  if (stop !== null) parts.push(`< ${levelPrice(stop)} stop`);
  if (trim !== null && price < trim) parts.push(`> ${levelPrice(trim)} trim`);
  return parts.length ? `Watch ${parts.join(" or ")}` : null;
}

/** What Coinbase's own open orders change about a position pressing its stop. */
function orderBrief({ known, stopPrice, passed, nearCoveredPct, nearStopPrice }, { breached, broke, gap }) {
  if (passed.length) return `Your Coinbase stop at ${levelPrice(passed[0].stop_price)} was reached. Check whether it filled.`;
  if (nearCoveredPct > 0) return `Your Coinbase stop at ${levelPrice(nearStopPrice)} covers only ${coverShare(nearCoveredPct)} of this.`;
  if (stopPrice !== null) return `Your Coinbase stop at ${levelPrice(stopPrice)} is far below this level.`;
  if (known !== true) return null;
  if (breached) return "Unprotected: no Coinbase stop is open on this coin.";
  if (broke) return "Unprotected: support has broken with no Coinbase stop open.";
  return gap ? `Unprotected: ${gap} above the stop level with no Coinbase stop open.`
    : "Unprotected: pressing the stop level with no Coinbase stop open.";
}

const wholeDollars = (value) => `~$${Math.round(value).toLocaleString("en-US")}`;
const amount = (value) => value.toLocaleString("en-US", value >= 1 ? { maximumFractionDigits: 2 } : { maximumSignificantDigits: 4 });

/**
 * What the row says about Coinbase protection when price is not pressing a
 * level: a badge and one line, or null when there is nothing worth saying.
 */
function guardFor(coverage, { price, units, value }, { shown: level, estimated }, { limit, fee }) {
  const { kind, prices, pct, coveredUnits, riskUsd } = coverage;
  const at = prices.length > 1 ? `${levelPrice(prices.at(-1))} to ${levelPrice(prices[0])}` : levelPrice(prices[0]);
  if (kind === "passed") return { label: "Check stop", tone: "warm", text: "Coinbase stop reached. Check whether it filled." };
  if (kind === "full") {
    const detail = [`-${gapPct(price, prices[0])}`, riskUsd !== null && `${wholeDollars(riskUsd)} risk`].filter(Boolean).join(" · ");
    return { label: "Stop armed", tone: "armed", text: `Coinbase stop armed at ${at} (${detail})` };
  }
  if (kind === "partial") {
    const rest = coverage.known === false ? "other orders could not be checked" : units === null ? "rest unarmed" : `${amount(units - coveredUnits)} unarmed`;
    return {
      label: `Partial stop (${coverShare(pct)})`, tone: "warm",
      text: `${units === null ? "Covered" : `${amount(coveredUnits)} / ${amount(units)} covered`} @ ${at} · ${rest}`,
    };
  }
  if (kind !== "none" || !(value >= MATERIAL_USD)) return null;
  const risk = level !== null && units !== null ? ` · ${wholeDollars(shortfall(price, limit, fee) * units)} risk` : "";
  return {
    label: "No CB stop", tone: "warm",
    text: level === null ? "Unprotected · No stop level yet"
      : `Unprotected · ${estimated ? "Est." : "Rec"} stop ${levelPrice(level)} (-${gapPct(price, level)}${risk})`,
  };
}

/**
 * The posture, plus `coverage` (Coinbase stop cover, once data is trusted) and
 * `guard` (its badge and line). A calm row leads with its guard: fully covered
 * reads "Stop armed", and the passive hold reason moves to `context`.
 */
export function resolvePosture(holding, options) {
  const facts = postureFacts(holding);
  // The stop every screen shows: under the live price, or none. A level the
  // price has passed still asks for a new stop, but is never counted or printed.
  const stop = stopFor(holding);
  // What that stop's sale would bring is counted as `Set stops` counts it.
  const sale = { limit: limitFor(holding, stop), fee: assumptionsFor(holding).feePct / 100 };
  const read = positionPosture(holding, facts, stop, sale, options);
  if (["DUST", "CHECK_DATA"].includes(read.posture) || isStablecoin(holding?.symbol)) return read;
  const coverage = stopCoverage(holding, { price: facts.price, units: facts.units, stop: stop.shown, ...sale });
  if (read.posture === "SET_STOP" || read.posture === "STOP_ARMED") return { ...read, coverage };
  const guard = guardFor(coverage, facts, stop, sale);
  if (read.posture !== "HOLD" || !guard) return { ...read, coverage, guard };
  const lead = { ...read, coverage, brief: guard.text, context: read.brief };
  // "Hold" stays the posture of an unprotected bag; the warning sits beside it.
  if (coverage.kind === "none") return { ...lead, guard: { ...guard, text: null } };
  if (coverage.kind === "full") Object.assign(lead, { posture: "STOP_ARMED", sortRank: SORT.STOP_ARMED_CALM });
  return { ...lead, label: guard.label, tempTone: guard.tone };
}

/**
 * The Coinbase order a row's own label asks for, with that label and why: a
 * stop for "Set stop", "No CB stop" and "Partial stop", a sale for "Trim".
 * Null for every other label.
 */
export function orderAction({ posture, label, brief, coverage, guard }) {
  if (posture === "TRIM") return { intent: "trim", label, reason: brief };
  if (posture === "SET_STOP") return { intent: "protect", label, reason: brief };
  const unarmed = coverage?.kind === "partial" || (coverage?.kind === "none" && guard);
  return unarmed ? { intent: "protect", label: guard?.label ?? label, reason: guard?.text ?? brief } : null;
}

function positionPosture(holding, facts, { shown }, { limit, fee }, { market = null } = {}) {
  const { price, stop, trim, supportLow, supportHigh, value, units, rewardRisk, rangePct } = facts;
  const result = (posture, tempTone, label, brief, sortRank, extra = {}) => ({
    posture, tempTone, label, brief, tripwire: null, dollarAtRisk: null, sortRank, ...extra,
  });

  if (facts.marketValue !== null && facts.marketValue < DUST_USD) {
    return result("DUST", "muted", "Dust", "Under $1. Too small to manage.", SORT.DUST);
  }

  // Bad data: say so and stop. No tripwire either, since it cannot be judged.
  const check = (brief) => result("CHECK_DATA", "muted", "Check data", brief, SORT.CHECK_DATA);
  const reported = String(holding?.reported_proximity_state ?? holding?.proximity_state ?? "").toUpperCase();
  if (price === null || price <= 0) {
    // No price and no levels means nothing trades here, usually a delisted coin.
    // It cannot be acted on, so it must not push real positions down the page.
    const noMarket = stop === null && trim === null && supportLow === null;
    return { ...check("No live price. Check this coin on Coinbase."), ...(noMarket && { sortRank: SORT.NO_MARKET }) };
  }
  if (holding?.briefEntry?.feed_state === "NO_MARKET") {
    return { ...check("Coinbase has no open USD or USDC market for this coin, so it has no live price."), sortRank: SORT.NO_MARKET };
  }
  if (holding?.price_feed_stale) return check("Price feed is stale. Wait for a fresh price before acting.");
  if (isStablecoin(holding?.symbol)) return result("HOLD", "neutral", "Hold", "Stablecoin. No stop or trim levels.", SORT.STABLECOIN);
  if (reported === "STOP_HIT" && (stop === null || price > stop)) {
    return check("Stop signal and live price disagree. Check before acting.");
  }

  let state = consistentProximityState(reported, holding) || deriveProximityState(holding);
  // A saved break can lag a price that is already back at or above support.
  if (["NEAR_STOP", "BROKE_SUPPORT"].includes(state) && supportLow !== null
    && (stop === null || supportLow > stop) && price >= supportLow) state = deriveProximityState(holding);
  const breached = stop !== null && price <= stop;
  const toStop = shown !== null && units !== null ? shortfall(price, limit, fee) * units : null;
  const tripwire = tripwireFor(facts);

  if (breached || state === "NEAR_STOP" || state === "BROKE_SUPPORT") {
    const small = value !== null && value < SMALL_POSITION_USD;
    const protection = orderProtection(holding, { price, level: shown ?? supportLow });
    if (!protection.passed.length && protection.nearCoveredPct >= FULL_COVER_PCT) {
      return result("STOP_ARMED", "armed", "Stop armed",
        `Coinbase stop at ${levelPrice(protection.nearStopPrice)} covers ${coverShare(protection.nearCoveredPct)}.`,
        SORT.STOP_ARMED, { tripwire, dollarAtRisk: toStop });
    }
    const brief = orderBrief(protection, {
      breached, broke: state === "BROKE_SUPPORT", gap: stop === null ? null : gapPct(price, stop),
    }) ?? (breached
      ? "This coin needs a new stop. Check your Coinbase orders."
      : state === "BROKE_SUPPORT"
        ? stop === null ? "Support has broken and no stop level is set."
          : `Support has broken. The stop level is ${gapPct(price, stop)} below.`
        : stop === null ? "Price is pressing the stop level. Check your stop order."
          : `Only ${gapPct(price, stop)} above the stop level. Check your stop order.`);
    return result("SET_STOP", "hot", "Set stop", brief, small ? SORT.SET_STOP_SMALL : SORT.SET_STOP, {
      tripwire, dollarAtRisk: toStop, broke: !breached && state === "BROKE_SUPPORT",
    });
  }

  const intelPosture = holding?.intel?.posture;
  const momentum = num((holding?.risk_levels || holding?.levels || {}).momentum_1h_pct);
  const reversal = intelPosture === "momentum_fading" || intelPosture === "pressure_adverse";
  const atTrim = trim !== null && price >= trim;
  const nearTop = state === "NEAR_TRIM" || (rangePct !== null && rangePct >= RANGE_TOP_PCT);
  if (atTrim || (nearTop && (reversal || momentum < 0))) {
    const where = atTrim ? "At the trim target" : "Near the top and fading";
    const extra = { tripwire, dollarAtRisk: toStop };
    if (!facts.basisVerified) {
      return result("REVIEW_RESISTANCE", "warm", "Review", `${where}. Cost basis is incomplete, so profit is unknown.`, SORT.TRIM, extra);
    }
    const pnl = num(holding?.unrealized_pnl_usd) ?? (facts.entry !== null ? price - facts.entry : null);
    const action = pnl === null ? "Review how much to keep."
      : pnl > 0 ? "Consider taking some profit." : "You are below cost, so review first.";
    return result("TRIM", "warm", "Trim", `${where}. ${action}`, SORT.TRIM, extra);
  }

  const hold = (brief) => result("HOLD", "neutral", "Hold", brief, SORT.HOLD, { tripwire, dollarAtRisk: toStop });
  const inSupport = supportLow > 0 && stop !== null && stop < supportLow && price >= supportLow && price <= supportHigh;
  if (inSupport) {
    if (reversal) return hold("Near support, but selling pressure is showing.");
    if (rewardRisk === null) return hold("Near support, but there is no upside level to measure.");
    if (rewardRisk < MIN_REWARD_RISK) return hold("Near support, but the reward is thin for the risk.");
    if (holding?.levels_stale_as_of !== undefined) return hold("Near support, but these levels need a refresh.");
    if (market === "down") return hold("Near support, waiting on BTC/ETH trend.");
    if (market !== "ok") return hold("Near support, but the BTC/ETH trend is unavailable.");
    return result("ACCUMULATE", "cool", "Accumulate",
      `In the support zone with ${rewardRisk.toFixed(1)}x reward for the risk.`, SORT.ACCUMULATE, { tripwire, dollarAtRisk: toStop });
  }

  if (stop === null && trim === null && supportLow === null) return hold("No price levels yet, so nothing to act on.");
  // Levels load after the holdings do, so never call a coin calm without its stop.
  if (stop === null) return hold("No stop level yet, so downside is not checked.");
  if (nearTop) return hold("Close to the trim level. No trigger yet.");
  if (state === "TESTING_SUPPORT") return hold("Just above support. No trigger yet.");
  return { ...hold("Between levels."), calm: true };
}

/** Header numbers: how many real positions have a full Coinbase stop, and what selling at every stop would leave short of today. */
export function stopRollup(holdings) {
  const total = { held: 0, armed: 0, unprotected: 0, unchecked: 0, unmeasured: 0, riskUsd: 0 };
  for (const holding of holdings) {
    const { value } = postureFacts(holding);
    const { posture, coverage } = resolvePosture(holding);
    if (value === null || posture === "DUST" || isStablecoin(holding.symbol)) continue;
    total.held += 1;
    if (coverage?.kind === "full") total.armed += 1;
    else if (!coverage || coverage.kind === "unknown") total.unchecked += 1;
    else if (value >= MATERIAL_USD && coverage.kind === "none") total.unprotected += 1;
    if (coverage && coverage.riskUsd !== null) total.riskUsd += coverage.riskUsd;
    else total.unmeasured += 1;
  }
  return total;
}

export const SORTS = {
  urgency: "Urgency", value: "Value", gain: "Biggest gain", loss: "Biggest loss", closest: "Closest to Stop (%)", risk: "$ at Risk",
};

/** `rows` arrive in urgency order, which also breaks ties. Unmeasured rows go last. */
export function sortRows(rows, by) {
  const profit = ({ holding }) => num(holding.unrealized_pnl_usd);
  const measure = {
    value: ({ holding }) => num(holding.market_value_usd),
    gain: profit,
    loss: (row) => (profit(row) === null ? null : -profit(row)),
    risk: ({ read }) => read.coverage?.riskUsd ?? null,
    closest: ({ read }) => (read.coverage?.distancePct == null ? null : -read.coverage.distancePct),
  }[by];
  if (!measure) return rows;
  return [...rows].sort((a, b) => (measure(b) ?? -Infinity) - (measure(a) ?? -Infinity) || 0);
}

/** Most urgent first; then dollars at risk; then position size. */
export function sortByPosture(rows) {
  // With no measurable stop distance, the whole position counts as exposed.
  const exposure = ({ read, holding }) => read.dollarAtRisk ?? num(holding.market_value_usd) ?? 0;
  return [...rows].sort((a, b) => a.read.sortRank - b.read.sortRank
    || exposure(b) - exposure(a)
    || (num(b.holding.market_value_usd) ?? 0) - (num(a.holding.market_value_usd) ?? 0));
}
