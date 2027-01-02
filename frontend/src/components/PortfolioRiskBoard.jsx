import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { CoinOpen } from "../mvp/CoinDetail.jsx";
import { getBackendBase } from "../config/api.js";
import { deriveDashboardCadence } from "../config/cadence.js";
import { readGuestItems } from "../context/WatchlistContext.jsx";
import { formatPrice } from "../utils/format.js";
import { glide, wantsLessMotion } from "../utils/glide.js";
import { tokenIconUrl } from "../utils/tokenIcon.js";
import { useCoinIconMap } from "../utils/coinIcons.js";
import RiskLevelsChart from "./RiskLevelsChart.jsx";
import ManualRefreshButton from "./ManualRefreshButton.jsx";
import { StatusChip, feedStatus } from "../mvp/Desk.jsx";
import "../styles/sentiment-popup-advanced.css";
import "../styles/portfolio-risk-board.css";

const money = (value) => value == null ? "Unavailable" : new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(value);
const price = (value) => value == null ? "Unavailable" : formatPrice(value, { fallback: "Unavailable" });
// Mirrors entry_signal_intelligence.STRONG_REWARD_RISK.
const STRONG_REWARD_RISK = 2.0;
const cadence = deriveDashboardCadence(import.meta.env).PUBLISH_BANNER_MS;
// The board can take half a minute to build (portfolio read plus candle history
// per coin), so keep the last good answer for this tab and show it at once.
// Scoped to the signed-in account and cleared on logout, so one member never
// sees another's positions in a shared tab.
const SNAPSHOT_PREFIX = "mw_risk_board_snapshot:";

export function clearRiskBoardSnapshots() {
  try {
    for (const key of Object.keys(sessionStorage)) if (key.startsWith(SNAPSHOT_PREFIX)) sessionStorage.removeItem(key);
  } catch {
    // Storage blocked: nothing was saved.
  }
}

function readSnapshot(owner) {
  try {
    const raw = sessionStorage.getItem(SNAPSHOT_PREFIX + owner);
    const payload = raw ? JSON.parse(raw) : null;
    return payload && Array.isArray(payload.rows) && payload.summary ? payload : null;
  } catch {
    return null;
  }
}

function saveSnapshot(owner, payload) {
  try {
    clearRiskBoardSnapshots();
    sessionStorage.setItem(SNAPSHOT_PREFIX + owner, JSON.stringify(payload));
  } catch {
    // Too large or storage blocked: the board still works, just without the head start.
  }
}

// Confirmed sub-dollar positions are dust, as on the Portfolio page. Unpriced
// or unsized rows stay visible: an unknown value is not a small one.
export function splitDust(data) {
  const rows = data?.rows || [];
  if (data?.source !== "portfolio") return { material: rows, dust: [] };
  const isDust = (row) => {
    const value = Number(row.market_value_usd);
    return row.market_value_usd != null && Number.isFinite(value) && value < 1;
  };
  return { material: rows.filter((row) => !isDust(row)), dust: rows.filter(isDust) };
}

function useElapsedSeconds(running) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    if (!running) return undefined;
    const started = Date.now();
    setSeconds(0);
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => clearInterval(timer);
  }, [running]);
  return seconds;
}

// The board's own answer is built fresh per request; what can be old is the
// copy this tab saved, shown while a new read loads or after one fails.
export function riskBoardStatus({ error, data, fromStorage, nowSeconds = Date.now() / 1000 }) {
  const age = data?.updated_at ? Math.max(0, Math.floor(nowSeconds - data.updated_at)) : null;
  return {
    age,
    status: feedStatus({ hasData: Boolean(data), ageSeconds: age, cached: fromStorage, failing: Boolean(error && data) }),
  };
}

function statusLine({ error, loading, data, elapsed }) {
  const updated = data?.updated_at ? new Date(data.updated_at * 1000).toLocaleTimeString() : null;
  if (error) return `${error}${data ? ` Showing levels from ${updated}; they may be stale.` : ""}`;
  if (loading && data) return `Showing levels from ${updated}. Updating… ${elapsed}s`;
  if (loading) return `Reading your positions and price history… ${elapsed}s${elapsed >= 8 ? " · the first load can take up to a minute" : ""}`;
  return updated ? `Updated ${updated}` : "";
}

// Plain words for the downside read. The backend label ("Protect now", "Top
// watch", "No top signal") stays as the chip's tooltip.
const RISK_WORDS = {
  high: { chip: "High risk", count: "high risk" },
  watch: { chip: "Watch", count: "watch" },
  clear: { chip: "Calm", count: "calm" },
  unavailable: { chip: "No read", count: "no data" },
};

export function rangeWords(position) {
  if (position == null || !Number.isFinite(position)) return "Floor and ceiling unavailable";
  if (position < 0) return "Below the floor";
  if (position > 100) return "Above the ceiling";
  if (position <= 10) return "Sitting on the floor";
  if (position >= 90) return "At the ceiling";
  return `${position.toFixed(0)}% of the way from floor to ceiling`;
}

// The one-line "worth looking?" read for a collapsed card. Downside warnings on
// a coin come first; then the entry read. These describe the measured levels;
// they are not orders or instructions.
export function cardVerdict(row) {
  const plan = row.plan || {};
  const entry = row.entry || {};
  const signal = entry.entry_signal || {};
  const rr = entry.target_reference?.reward_risk_ratio;
  // A held coin's stop does not wait for its chart history to load.
  if (row.stop_passed) return { tone: "negative", word: "Check now", reason: "Needs a new stop" };
  if (!plan.available) return { tone: "muted", word: "No read", reason: row.price_usd == null ? "No price" : "Not enough history" };
  if (row.trigger_breached) return { tone: "negative", word: "Check now", reason: "Below the stop line" };
  if (row.status === "high") return { tone: "negative", word: "Check now", reason: (plan.market_structure?.range_position_pct ?? 1) <= 0 ? "Below support" : "Warning signs" };
  if (entry.available) {
    const clean = rr != null && rr >= STRONG_REWARD_RISK;
    if ((signal.status === "breakout" || signal.status === "entry_watch") && clean) return { tone: "positive", word: "Worth a look", reason: "Clean R:R" };
    if (signal.status === "entry_watch") return { tone: "caution", word: "Watch", reason: "Near support" };
    if (signal.status === "breakout") return { tone: "caution", word: "Watch", reason: "Breakout forming" };
    if (signal.status === "pullback") return { tone: "caution", word: "Watch", reason: "Pulling back" };
  }
  if (row.status === "watch") return { tone: "caution", word: "Watch", reason: "Some warning signs" };
  if (!entry.available) return { tone: "muted", word: "Skip", reason: "No entry read" };
  if (signal.status === "invalidated") return { tone: "muted", word: "Skip", reason: "Below support" };
  if (signal.status === "extended") return { tone: "muted", word: "Skip", reason: signal.label === "Too extended" ? "Too extended" : "Poor R:R" };
  return { tone: "muted", word: "Skip", reason: "No clean entry" };
}

function rewardWords(signal, target) {
  if (signal.status === "invalidated") return "No clean entry";
  const rr = target.reward_risk_ratio;
  if (rr == null) return "No ceiling to measure against";
  const quality = rr >= STRONG_REWARD_RISK ? "Clean" : rr < 1 ? "Poor" : "Thin";
  return `${quality} · ${rr}x to ${price(target.first_resistance)}`;
}

function stopWords(row) {
  if (row.trigger_breached) return "Below the stop line";
  if (row.distance_to_stop_pct == null) return "Stop unavailable";
  const name = row.stop_source === "coinbase" ? "Coinbase stop" : row.stop_passed ? "New stop" : "Stop";
  return `${name} ${Math.abs(row.distance_to_stop_pct).toFixed(1)}% down`;
}

// The lanes in portfolio-risk-board.css are built from rows of 2px. A card takes
// as many as its own height needs, plus the 18px gap under it.
const fitLane = (card, height) => card.style.setProperty("--prb-rows", Math.ceil((height + 18) / 2));

// A card that takes part in a glide cannot be clicked until the glide is over, so cards that will not move stay out of it.
function chooseMovers(board, moves) {
  const cards = [...board.children];
  const moving = cards.map(moves);
  cards.forEach((card, index) => card.toggleAttribute("data-still", !moving[index]));
}

export function RiskLevelCard({ row, source, iconUrl }) {
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const cardRef = useRef(null);
  useLayoutEffect(() => {
    if (typeof ResizeObserver === "undefined") return undefined;
    const card = cardRef.current;
    const sizes = new ResizeObserver(([entry]) => fitLane(card, entry.borderBoxSize[0].blockSize));
    sizes.observe(card, { box: "border-box" });
    return () => sizes.disconnect();
  }, []);
  const move = (change, chart) => {
    const card = cardRef.current;
    const board = card.parentElement;
    // Details only move the cards below in the same column. A chart spans all columns, so with one open any card can move.
    const anyCard = chart || board.querySelector(".prb-card--expanded");
    chooseMovers(board, (other) => anyCard || (other.offsetLeft === card.offsetLeft && other.offsetTop >= card.offsetTop));
    return glide(change, () => fitLane(card, card.getBoundingClientRect().height));
  };
  // The chart takes the card out of its lane onto a full-width row, and back. Either way, keep it in view.
  const follow = () => cardRef.current?.scrollIntoView?.({ block: "nearest", behavior: wantsLessMotion() ? "auto" : "smooth" });
  const toggleDetails = () => {
    const moved = move(() => { setOpen((shown) => !shown); setExpanded(false); });
    if (expanded) moved.then(follow);
  };
  const toggleChart = () => move(() => setExpanded((shown) => !shown), true).then(follow);
  const plan = row.plan || {};
  const entry = row.entry || {};
  const signal = plan.top_signal || {};
  const entrySignal = entry.entry_signal || {};
  const zone = entry.entry_zone || {};
  const invalidation = entry.invalidation || {};
  const target = entry.target_reference || {};
  const position = plan.market_structure?.range_position_pct;
  const stopDistance = row.distance_to_stop_pct;
  const resistanceDistance = row.distance_to_resistance_pct;
  const entryLabel = entry.available ? entrySignal.label : "Entry read unavailable";
  const entryTone = entry.available ? entrySignal.tone || "neutral" : "neutral";
  const hasZone = zone.low != null && zone.high != null;
  const support = plan.market_structure?.support;
  const resistance = plan.market_structure?.resistance;
  // A coin you hold carries the stop your Portfolio page shows; others use the plan's.
  const held = row.stop_source === "holding" || row.stop_source === "coinbase";
  const stopPrice = row.stop_price !== undefined ? row.stop_price : plan.stop?.trigger_price;
  const stopLabel = held ? "Drop to your stop" : plan.stop?.trigger_source === "volatility_reference"
    ? "Drop to the stop line (set from volatility)"
    : "Drop to the stop line";
  const chartPlan = held && plan.stop ? {
    ...plan,
    stop: {
      ...plan.stop, trigger_price: row.stop_price, limit_price: row.stop_limit_price, trigger_source: "holding",
      why: [plan.stop.why?.[0], "This is the same stop your Portfolio page and Set stops show."].filter(Boolean),
    },
  } : plan;
  const riskWords = RISK_WORDS[plan.available ? row.status : "unavailable"] || RISK_WORDS.unavailable;
  const verdict = cardVerdict(row);
  const detailsId = `risk-details-${row.product_id || row.symbol}`;
  const glideName = `coin-card-${String(row.product_id || row.symbol).toLowerCase().replace(/[^a-z0-9]+/g, "-")}`;
  return (
    <article ref={cardRef} style={{ viewTransitionName: glideName }} className={`mw-panel prb-card prb-card--${row.status}${open ? " prb-card--open" : ""}${expanded ? " prb-card--expanded" : ""}`} aria-label={`${row.symbol} risk levels`}>
      <div className="prb-card__body">
      <div className="prb-card__heading">
        <div className="prb-card__title">
          <CoinOpen symbol={row.symbol} source="risk_board" mark>
            <img
              key={iconUrl || "guess"}
              className="prb-card__icon"
              src={iconUrl || tokenIconUrl(row.symbol)}
              alt=""
              aria-hidden="true"
              onError={(e) => { e.currentTarget.style.display = "none"; }}
            />
          </CoinOpen>
          <h3><CoinOpen symbol={row.symbol} source="risk_board">{row.symbol}</CoinOpen></h3>
          {row.price_usd == null
            ? <span className="prb-price prb-price--missing">Price unavailable</span>
            : <span className="prb-price">{price(row.price_usd)}</span>}
        </div>
        <span className={`prb-verdict prb-verdict--${verdict.tone}`} aria-label={`Verdict: ${verdict.word}, ${verdict.reason}`}><b>{verdict.word}</b> · {verdict.reason}</span>
      </div>
      <div className="prb-card__line">
        <span>{plan.available || (held && row.stop_price != null) ? stopWords(row) : (plan.reason || "Not enough history yet.")}</span>
        {source === "portfolio" && row.market_value_usd != null && <span>{money(row.market_value_usd)} held</span>}
        <button type="button" className="prb-more" aria-expanded={open} aria-controls={detailsId} onClick={toggleDetails}>
          {open ? "Less" : "Details"}
        </button>
      </div>
      {open && <div id={detailsId} className="prb-details">
      <div className="prb-chips">
        <span className={`prb-chip prb-chip--${row.status}`} title={plan.available ? signal.label : undefined} aria-label={`Downside risk: ${riskWords.chip}`}>{riskWords.chip}</span>
        <span className={`prb-chip prb-chip--tone-${entryTone}`} aria-label={`Entry read: ${entryLabel}`}><span className="prb-chip__kind">Entry: </span><span>{entryLabel}</span></span>
      </div>
      <p className="prb-position">{source === "portfolio"
        ? `${row.quantity == null ? "Unknown quantity" : row.quantity.toLocaleString(undefined, { maximumFractionDigits: 8 }) + " held"} · ${money(row.market_value_usd)}`
        : "Watchlist coin · position size unknown"}</p>
      {plan.available ? <>
        <section className="prb-read" aria-label={`${row.symbol} protection read`}>
          <h4 className="prb-read__title">Downside risk</h4>
          <p className="prb-reason">{signal.reasons?.[0] || signal.action || "No warning signs in the available data."}</p>
          {position != null && Number.isFinite(position) ? <div className="prb-range" role="img" aria-label={`${row.symbol}: ${rangeWords(position)}`}>
            <div className="prb-range__labels"><span><b>Floor</b> {price(support)}</span><span><b>Ceiling</b> {price(resistance)}</span></div>
            <div className="prb-range__track"><span style={{ left: `${Math.min(100, Math.max(0, position))}%` }} /></div>
            <p>{rangeWords(position)}</p>
          </div> : <p>Floor and ceiling unavailable</p>}
          <dl className="prb-distances">
            <div><dt>{stopLabel}</dt><dd>{stopDistance == null ? "Unavailable" : row.trigger_breached ? "Already below it" : `${Math.abs(stopDistance).toFixed(1)}% lower${stopPrice != null ? ` · ${price(stopPrice)}` : ""}`}</dd></div>
            <div><dt>Room up to the ceiling</dt><dd>{resistanceDistance == null ? "Unavailable" : resistanceDistance >= 0 ? `${resistanceDistance.toFixed(1)}% higher` : `Already ${Math.abs(resistanceDistance).toFixed(1)}% above it`}</dd></div>
            {source === "portfolio" && <div><dt>You&apos;d lose if it drops there</dt><dd>{money(row.capital_to_stop_usd)}</dd></div>}
            {row.coinbase_covered_pct > 0 && <div><dt>Covered by your Coinbase stops</dt><dd>{Math.round(row.coinbase_covered_pct)}% of it</dd></div>}
          </dl>
          {!held && plan.stop?.structural_actionable === false && <p className="prb-unavailable">The stop line is far away: more than 6% below the price. <span className="prb-muted">6% is this board&apos;s rule of thumb, not a sizing recommendation.</span></p>}
        </section>
        <section className="prb-read prb-read--entry" aria-label={`${row.symbol} entry read`}>
          <h4 className="prb-read__title">Entry</h4>
          {entry.available ? <>
            <p className="prb-reason">{entrySignal.reasons?.[0] || entrySignal.action || "No entry pattern in the measured levels."}</p>
            <dl className="prb-distances">
              <div><dt>{hasZone ? zone.label : "Entry zone"}</dt><dd>{hasZone ? `${price(zone.low)} to ${price(zone.high)}` : "No clean entry zone"}</dd></div>
              <div><dt>Setup fails at</dt><dd>{invalidation.price == null ? "Unavailable" : invalidation.distance_pct == null ? price(invalidation.price) : `${price(invalidation.price)} · ${Math.abs(invalidation.distance_pct).toFixed(1)}% ${invalidation.distance_pct >= 0 ? "above" : "under"} price`}</dd></div>
              <div><dt>Reward vs risk</dt><dd>{rewardWords(entrySignal, target)}</dd></div>
              <div><dt>Entry signs</dt><dd>{`${entrySignal.score ?? 0} of 10`}</dd></div>
            </dl>
            <p className="prb-entry-note">{entrySignal.action}</p>
          </> : <p className="prb-unavailable">{entry.reason || "Not enough history for an entry read yet."}</p>}
        </section>
        <button type="button" className="mw-button mw-button--ghost mw-button--sm prb-toggle" aria-expanded={expanded} aria-controls={`risk-chart-${row.product_id}`} onClick={toggleChart}>
          {expanded ? "Hide chart" : "Explore levels"}
        </button>
      </> : <p className="prb-unavailable">{plan.reason || "Not enough history yet."}</p>}
      </div>}
      </div>
      {plan.available && open && expanded && <div id={`risk-chart-${row.product_id}`} className="prb-expanded"><RiskLevelsChart plan={chartPlan} entry={entry} /></div>}
    </article>
  );
}

export default function PortfolioRiskBoard({ owner = "guest" }) {
  const [data, setData] = useState(() => readSnapshot(owner));
  const [fromStorage, setFromStorage] = useState(() => Boolean(readSnapshot(owner)));
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [showDust, setShowDust] = useState(false);
  const gridRef = useRef(null);
  const refresh = useRef(() => {});
  useEffect(() => {
    let disposed = false;
    let active = null;
    async function load(force = false) {
      if (active || document.hidden) return;
      const controller = new AbortController();
      active = controller;
      const timeout = setTimeout(() => controller.abort(), 60000);
      setLoading(true);
      try {
        const symbols = readGuestItems().map((item) => item.symbol).join(",");
        const query = new URLSearchParams({ symbols, ...(force ? { refresh: "1" } : {}) });
        const response = await fetch(`${getBackendBase()}/api/risk-levels/portfolio?${query}`, { credentials: "include", signal: controller.signal, headers: { Accept: "application/json" } });
        if (response.status === 401 || response.status === 403) {
          // Signed out or no longer allowed: never keep showing this account's positions.
          clearRiskBoardSnapshots();
          if (!disposed) { setData(null); setFromStorage(false); }
          throw new Error("Sign in again to see your risk levels.");
        }
        if (!response.ok) throw new Error(`Could not refresh risk levels (HTTP ${response.status}).`);
        const payload = await response.json();
        if (!Array.isArray(payload.rows) || !payload.summary || !["portfolio", "watchlist"].includes(payload.source)) throw new Error("The risk board response is unavailable.");
        if (!disposed) { setData(payload); setFromStorage(false); setError(""); saveSnapshot(owner, payload); }
      } catch (cause) {
        if (!disposed) setError(cause.name === "AbortError" ? "Refresh timed out. Try again." : cause.message);
      } finally {
        clearTimeout(timeout);
        active = null;
        if (!disposed) setLoading(false);
      }
    }
    refresh.current = () => load(true);
    const onVisible = () => { if (!document.hidden) load(); };
    const onStorage = (event) => { if (event.key === "mw_watchlist") load(); };
    load();
    const timer = setInterval(load, cadence);
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("storage", onStorage);
    return () => { disposed = true; clearInterval(timer); active?.abort(); document.removeEventListener("visibilitychange", onVisible); window.removeEventListener("storage", onStorage); };
  }, []);
  const elapsed = useElapsedSeconds(loading);
  const { material, dust } = useMemo(() => splitDust(data), [data]);
  const visibleRows = useMemo(() => (showDust ? [...material, ...dust] : material), [showDust, material, dust]);
  const symbols = useMemo(() => visibleRows.map((row) => row.symbol), [visibleRows]);
  const icons = useCoinIconMap(symbols);
  const toggleDust = () => {
    // Dust always comes last, so no other card moves for it. Fewer than four cards are the exception:
    // they share the whole width, and make room for it.
    chooseMovers(gridRef.current, (_card, index) => index >= material.length || material.length < 4);
    glide(() => setShowDust((shown) => !shown));
  };
  const counts = data?.summary?.counts || {};
  const entryCounts = data?.summary?.entry_counts || {};
  const entryTotal = Object.values(entryCounts).reduce((sum, value) => sum + (value || 0), 0);
  return (
    <main className="prb-page" aria-busy={loading}>
      <header className="prb-header">
        <div><span className="prb-eyebrow">Your risk map</span><h1>Portfolio Risk Board</h1><p>Review support, resistance, stop distances, and entry conditions across your coins.</p></div>
        <fieldset disabled={loading} className="prb-refresh"><ManualRefreshButton onAfterRefresh={() => refresh.current()} /></fieldset>
      </header>
      <div role="status" className={`prb-update${loading ? " prb-update--busy" : ""}`}>
        {(data || error) && (() => { const { status, age } = riskBoardStatus({ error, data, fromStorage }); return <StatusChip status={status} age={age} />; })()}
        <span>{statusLine({ error, loading, data, elapsed })}</span></div>
      {!data && loading && <div className="prb-grid prb-grid--skeleton" aria-hidden="true">{Array.from({ length: 6 }, (_, index) => <div key={index} className="mw-panel prb-card prb-card--skeleton"><span /><span /><span /></div>)}</div>}
      {data?.fallback_reason && <p className="prb-fallback">{data.fallback_reason}</p>}
      {data && <>
        <section className="mw-panel prb-summary" aria-label="Risk summary">
          <div className="prb-counts">{["high", "watch", "clear", "unavailable"].map((key) => <span key={key}><strong>{counts[key] || 0}</strong> {RISK_WORDS[key].count}</span>)}</div>
          <div className="prb-total"><span>If every coin fell to its stop line, you&apos;d lose</span><strong>{data.source === "portfolio" ? money(data.summary.capital_to_stop_usd) : "Position sizes needed"}</strong></div>
          <p>{data.source === "portfolio" ? `Counts ${data.summary.sized_plan_count} positions with a known size and plan. ` : "Watchlist coins have no known position sizes. "}It&apos;s the drop to each stop line, not a guaranteed loss limit: a stop order can go unfilled.</p>
          <details className="prb-glossary">
            <summary>What these words mean</summary>
            <dl>
              <div><dt>Floor (support)</dt><dd>The price this coin has recently bounced up from.</dd></div>
              <div><dt>Ceiling (resistance)</dt><dd>The price where its recent rises have stalled.</dd></div>
              <div><dt>Stop line (stop trigger)</dt><dd>A little under the floor: the price where the plan treats the drop as real, not a dip. A reference, not an order.</dd></div>
              <div><dt>High risk · Watch · Calm</dt><dd>How many warning signs the coin shows right now: fading momentum, heavy selling, a reversal warning, or price at or under its floor.</dd></div>
            </dl>
          </details>
          {data.summary.excluded_symbols?.length > 0 && <p>Excluded from the dollar total: {data.summary.excluded_symbols.join(", ")}.</p>}
          {data.summary.breached_symbols?.length > 0 && <p>{data.source === "portfolio" ? "Price passed the old stop on these, so they show a new one: " : "Triggers already reached: "}{data.summary.breached_symbols.join(", ")}.</p>}
        </section>
        {entryTotal > 0 && <section className="mw-panel prb-summary prb-summary--entry" aria-label="Entry summary">
          <div className="prb-counts">
            <span><strong>{entryCounts.breakout || 0}</strong> breakout watch</span>
            <span><strong>{entryCounts.entry_watch || 0}</strong> support reclaim</span>
            <span><strong>{entryCounts.pullback || 0}</strong> pullback watch</span>
            <span><strong>{entryCounts.extended || 0}</strong> no chase</span>
            <span><strong>{entryCounts.invalidated || 0}</strong> invalidated</span>
          </div>
          <p>Entry reads describe where price sits against its own measured support, resistance, volume baseline, and live signal state. They are not buy instructions, forecasts, or orders, and no entry outcome has been measured yet.</p>
        </section>}
        {data.rows.length ? <>
          <div className="prb-lanes"><div className="prb-grid" ref={gridRef}>{visibleRows.map((row) => <RiskLevelCard key={row.product_id} row={row} source={data.source} iconUrl={icons.get(row.symbol)} />)}</div></div>
          {dust.length > 0 && <button type="button" className="mw-button mw-button--ghost prb-dust" aria-expanded={showDust}
            onClick={toggleDust}>{showDust ? "Hide" : "Show"} dust ({dust.length})</button>}
        </>
          : <section className="mw-panel prb-empty"><h2>{data.source === "portfolio" ? "No crypto positions to show" : "No watchlist coins yet"}</h2><p>{data.source === "portfolio" ? "Cash balances do not need crypto risk levels." : "Add coins to your watchlist or connect your Coinbase portfolio."}</p><a href={data.source === "portfolio" ? "/app/portfolio" : "/"} className="mw-button mw-button--ghost">{data.source === "portfolio" ? "Open portfolio" : "Open live board"}</a></section>}
      </>}
    </main>
  );
}
