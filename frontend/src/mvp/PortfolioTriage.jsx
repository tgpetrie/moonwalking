import { Fragment, useEffect, useId, useMemo, useState } from "react";
import { CoinOpen } from "./CoinDetail.jsx";
import { CoinMark } from "./Desk.jsx";
import { useCoinIconMap } from "../utils/coinIcons.js";
import { dateTime, money, percent, signClass, signedMoney, unitPrice } from "./portfolioFormat.js";
import { deriveProximityState, normalizeRiskLevels, selectionTotal } from "./portfolioRisk.js";
import { orderLines } from "./orderProtection.js";
import { SORTS, levelPrice, postureFacts, resolvePosture, sortByPosture, sortRows } from "./postureResolver.js";
import { noPairText, stopFor } from "./stopGuard.js";
import { stopLimitText } from "./stopLimit.js";
import { trackPostureTransition } from "./postureTransitions.js";
import { needsStop, rowAction, rowStop } from "./triageRow.js";
import "../styles/portfolio-triage.css";

const BUCKETS = [
  { key: "all", label: "All", has: () => true },
  { key: "protect", label: "Protect / Set Stop", tone: "hot", has: needsStop },
  { key: "armed", label: "Stop Armed", tone: "armed", has: (read) => read.posture === "STOP_ARMED" },
  { key: "trim", label: "Trim Zone", tone: "warm", has: (read) => ["TRIM", "REVIEW_RESISTANCE"].includes(read.posture) },
  { key: "accumulate", label: "Accumulate", tone: "cool", has: (read) => read.posture === "ACCUMULATE" },
  { key: "hold", label: "Hold", tone: "neutral", has: (read) => read.posture === "HOLD" && !needsStop(read) },
  { key: "check", label: "Check Data", tone: "muted", has: (read) => read.posture === "CHECK_DATA" },
];

const COLUMNS = ["Coin", "Price", "Value", "Profit / loss", "Stop", "Do this", "Stop → Support → Price → Trim", "Details"];

const COLORS = [["price", "Price now"], ["positive", "Up, gain"], ["negative", "Down, loss"], ["danger", "Needs you"]];

const rowKey = (holding) => holding.account_id || holding.symbol;

/** Bucket or selection total. Unpriced coins are counted, never added as $0. */
function totalText({ count, total, unpriced }) {
  if (!count) return money(0);
  if (total === null) return `Total unavailable (${unpriced} unpriced)`;
  return `${money(total)}${unpriced ? ` · ${unpriced} unpriced excluded` : ""}`;
}

function RangeTrack({ holding }) {
  const { stop: saved, supportLow, supportHigh, price, trim } = normalizeRiskLevels(holding);
  const stop = saved === null ? null : stopFor(holding).shown;
  const values = [stop, supportLow, supportHigh, price, trim].filter((value) => value !== null);
  if (values.length < 2) return <span className="triage-track is-empty">Range levels unavailable</span>;
  const min = Math.min(...values);
  const span = Math.max(...values) - min;
  const at = (value) => (span ? 6 + ((value - min) / span) * 88 : 50);
  const label = [
    stop !== null && `stop ${unitPrice(stop)}`,
    supportLow !== null && `support ${unitPrice(supportLow)} to ${unitPrice(supportHigh)}`,
    price !== null && `price ${unitPrice(price)}`,
    trim !== null && `trim ${unitPrice(trim)}`,
  ].filter(Boolean).join(", ");
  return (
    <span className="triage-track" role="img" aria-label={`${holding.symbol} range: ${label}`}>
      {supportLow !== null && <i className="is-support" title={`Support ${unitPrice(supportLow)} – ${unitPrice(supportHigh)}`}
        style={{ left: `${at(supportLow)}%`, width: `${at(supportHigh) - at(supportLow)}%` }} />}
      {stop !== null && <i className="is-stop" title={`Stop ${unitPrice(stop)}`} style={{ left: `${at(stop)}%` }} />}
      {trim !== null && <i className="is-trim" title={`Trim ${unitPrice(trim)}`} style={{ left: `${at(trim)}%` }} />}
      {price !== null && <i className="is-price" title={`Live ${unitPrice(price)}`} style={{ left: `${at(price)}%` }} />}
    </span>
  );
}

function basisNote(facts) {
  if (facts.basisStatus === "partial") return "Cost basis is partial: some coins have no verified purchase price, so profit is unknown.";
  if (!facts.basisVerified) return "No cost basis on record, so profit is unknown.";
  if (facts.basisStatus !== "complete") return "Cost basis includes a price you entered by hand.";
  return null;
}

/** Levels that could not be recalculated this cycle, with the time they are from. */
function OldLevels({ since }) {
  return (
    <span className="desk-stale-levels" title="These levels could not be recalculated this cycle and are carried over">
      Levels from {since ? dateTime(since * 1000) : "an earlier brief"}
    </span>
  );
}

function RowDetails({ holding, read, onOpen }) {
  const facts = postureFacts(holding);
  const { price, trim, supportLow, supportHigh, resistance } = facts;
  // Distances off a stale or contradicted price would be fiction.
  const trusted = read.posture !== "CHECK_DATA";
  const away = (level) => (trusted && price > 0 && level !== null
    ? ` · ${percent(((level - price) / price) * 100, { signed: true })}` : "");
  const level = (value) => (value === null ? "Unavailable" : `${unitPrice(value)}${away(value)}`);
  const state = holding.proximity_state || deriveProximityState(holding);
  const structure = state === "BROKE_SUPPORT" ? "Below support: do not add"
    : state.charAt(0) + state.slice(1).toLowerCase().replaceAll("_", " ");
  const note = basisNote(facts);
  const orders = orderLines(holding);
  const resting = [...orders.stops, ...orders.trims];
  const guard = stopFor(holding);
  const coverage = read.coverage;
  const profit = holding.unrealized_pnl_usd;
  const known = facts.basisVerified && profit != null;
  const stats = [
    ["You paid", known && facts.entry !== null ? `${levelPrice(facts.entry)} each on average · ${money(facts.value - profit)} in all` : "Unknown"],
    ["Profit / loss", known ? <span className={signClass(profit)}>{signedMoney(profit)} · {percent(holding.unrealized_pnl_pct, { signed: true })}</span> : "Unknown"],
    ["Share of portfolio", percent(holding.allocation_pct)],
    ["Price / 24h", <>{unitPrice(price)} <span className={signClass(holding.price_change_24h_pct)}>{percent(holding.price_change_24h_pct, { signed: true })}</span></>],
    ["Stop level", guard.state === "passed" && guard.shown === null ? noPairText(guard)
      : `${level(guard.shown)}${guard.estimated ? " · estimate: support minus 1 ATR" : ""}`],
    ...(guard.state === "none" ? [] : [["Suggested stop-limit", guard.pair
      ? [stopLimitText(guard.pair.trigger, guard.pair.limit), guard.pair.basis].filter(Boolean).join(" · ") : noPairText(guard)]]),
    ["Support zone", supportLow === null ? "Unavailable" : `${unitPrice(supportLow)} – ${unitPrice(supportHigh)}${away(supportHigh)}`],
    ["Trim target", level(trim)],
    ...(resistance !== null && resistance !== trim ? [["Resistance", level(resistance)]] : []),
    ["Reward vs risk", trusted && facts.rewardRisk !== null ? `${facts.rewardRisk.toFixed(1)}x` : "Unavailable"],
    ["Typical swing (ATR)", facts.atr === null ? "Unavailable" : `${unitPrice(facts.atr)}${facts.atrPct === null ? "" : ` · ${percent(facts.atrPct)}`}`],
    ["Dollars at risk", read.dollarAtRisk === null ? "Unavailable" : money(read.dollarAtRisk)],
    ...(coverage?.coveredUnits > 0 && coverage.riskUsd !== null
      ? [["Risk with Coinbase stops", money(coverage.riskUsd)]] : []),
    ...(orders.empty === null ? [] : [["Open Coinbase orders", resting.length
      ? <>{resting.map((line, index) => <span className="triage-order" key={index}>{line}</span>)}
        {orders.partial && <span className="triage-order">Some orders could not be checked</span>}</>
      : orders.empty]]),
    ["Structure", trusted ? structure : "Not judged until data is fresh"],
  ];
  return (
    <>
      <div className="triage-range"><RangeTrack holding={holding} /></div>
      <p className="triage-read">
        <b>{read.label}</b> {[read.brief, read.guard?.text, read.context, read.tripwire, facts.armed && "Paper armed"].filter(Boolean).join(" · ")}
      </p>
      <dl className="triage-stats">
        {stats.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}
      </dl>
      <p className="triage-note">
        {note ? `${note} ` : ""}{guard.state === "passed" && guard.shown !== null ? "The earlier level was passed, so this is a new stop under today's price. " : ""}
        {guard.shown !== null ? "Dollars at risk is the drop from today's price to the stop. " : ""}
        Levels describe recent prices. They are not proven to predict anything.
      </p>
      <button type="button" className="desk-focus" aria-label={`Open ${holding.symbol} deep dive`} aria-haspopup="dialog" onClick={() => onOpen(holding.symbol)}>
        Open deep dive
      </button>
    </>
  );
}

const transitionLabels = {
  SET_STOP: "Entered Set Stop", STOP_ARMED: "Stop armed", TRIM: "Entered Trim Zone",
  REVIEW_RESISTANCE: "Entered Resistance Review", ACCUMULATE: "Entered Accumulate", HOLD: "Entered Hold",
};

function loadTransitions(key) {
  if (!key) return {};
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    return Object.fromEntries(Object.entries(saved).filter(([, entry]) =>
      entry && Object.hasOwn(transitionLabels, entry.posture)
      && (entry.previousPosture === null || Object.hasOwn(transitionLabels, entry.previousPosture))
      && Number.isSafeInteger(entry.changedAt) && entry.changedAt >= 0 && entry.changedAt <= Date.now()));
  } catch {
    return {};
  }
}

function transitionAge(changedAt, now) {
  const minutes = Math.max(0, Math.floor((now - changedAt) / 60000));
  if (!minutes) return "just now";
  if (minutes < 60) return `${minutes}m ago`;
  if (minutes < 1440) return `${Math.floor(minutes / 60)}h ago`;
  return `${Math.floor(minutes / 1440)}d ago`;
}

function TriageRow({ holding, read, transition, now, icon, checked, onSelect, open, onToggle, onOpen, onPreviewOrder, focused }) {
  const detailsId = useId();
  const { price } = normalizeRiskLevels(holding);
  const profit = holding.unrealized_pnl_usd;
  const move = signClass(profit);
  const stop = rowStop(holding, read);
  const { order, status, why } = rowAction(holding, read);
  return (
    <Fragment>
      <tr role="row" className={`triage-row ${move}`} data-posture={read.posture} data-checked={checked}
        aria-current={focused || undefined} onClick={() => onOpen(holding.symbol)}>
        <td role="cell" className="triage-pick" onClick={(event) => event.stopPropagation()}>
          <label><input type="checkbox" aria-label={`Select ${holding.symbol}`} checked={checked}
            onChange={(event) => onSelect(event.target.checked)} /></label>
        </td>
        <th role="rowheader" scope="row" className="triage-asset">
          <div>
            <CoinOpen symbol={holding.symbol} source="portfolio" mark><CoinMark symbol={holding.symbol} src={icon} /></CoinOpen>
            <CoinOpen symbol={holding.symbol} source="portfolio">{holding.symbol}</CoinOpen>
          </div>
        </th>
        <td role="cell" className="triage-price" data-old={holding.price_feed_stale || undefined}>{price === null ? "No price" : unitPrice(price)}</td>
        <td role="cell" className="triage-value">{holding.market_value_usd == null ? "Unpriced" : money(holding.market_value_usd)}</td>
        <td role="cell" className={`triage-pnl ${move}`}>
          {profit == null ? <span title={holding.market_value_usd == null ? "No price right now" : "What this coin cost is not known"}>—</span>
            : <>{signedMoney(profit)}<small>{percent(holding.unrealized_pnl_pct, { signed: true })}</small></>}
        </td>
        <td role="cell" className="triage-stop" data-stop={stop.state}>{stop.price === null ? "—" : unitPrice(stop.price)}<small>{stop.note}</small></td>
        <td role="cell" className="triage-do">
          {order && onPreviewOrder && (
            <button type="button" className="triage-order-button" data-tone={order.tone} aria-haspopup="dialog" aria-label={`${order.text}: ${holding.symbol}`}
              title="Shows the order first. Nothing is placed until you confirm it."
              onClick={(event) => { event.stopPropagation(); onPreviewOrder(holding, order.intent); }}>
              {order.text}
            </button>
          )}
          {status && <span className="triage-posture" data-tone={status.tone}>{status.text}</span>}
          {why && <small>{why}</small>}
          {holding.levels_stale_as_of !== undefined && <small><OldLevels since={holding.levels_stale_as_of} /></small>}
          {transition?.previousPosture && transition.posture === read.posture && (
            <time className="triage-transition" dateTime={new Date(transition.changedAt).toISOString()} title={dateTime(transition.changedAt)}>
              {transitionLabels[read.posture]} {transitionAge(transition.changedAt, now)}
            </time>
          )}
        </td>
        <td role="cell" className="triage-range"><RangeTrack holding={holding} /></td>
        <td role="cell" className="triage-more" onClick={(event) => event.stopPropagation()}>
          <button type="button" className="triage-chevron" aria-expanded={open} aria-controls={detailsId}
            aria-label={`${holding.symbol} details`} onClick={onToggle}>
            <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="m4 6 4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.8" /></svg>
          </button>
        </td>
      </tr>
      <tr role="row" id={detailsId} className={`triage-details ${move}`} hidden={!open}>
        {open && <td role="cell" colSpan={COLUMNS.length + 1}><RowDetails holding={holding} read={read} onOpen={onOpen} /></td>}
      </tr>
    </Fragment>
  );
}

const withKey = (keys, key, on) => {
  const next = new Set(keys);
  if (on) next.add(key); else next.delete(key);
  return next;
};

/** Every holding on one page: what it is worth, what it made or lost, its stop, and what to do. */
export default function PortfolioTriage({ owner, observationsReady, holdings, market, onOpen, onPreviewOrder, onSetStops, focusedSymbol }) {
  const [bucket, setBucket] = useState("all");
  const [showDust, setShowDust] = useState(false);
  const [sort, setSort] = useState("urgency");
  const [selected, setSelected] = useState(() => new Set());
  const [expanded, setExpanded] = useState(() => new Set());

  const sorted = useMemo(() => sortByPosture(holdings.map((holding) => ({
    holding, read: resolvePosture(holding, { market }),
  }))), [holdings, market]);
  const storageKey = owner ? `bhabit.posture-transitions.v1.${encodeURIComponent(owner)}` : null;
  const [transitions, setTransitions] = useState(() => loadTransitions(storageKey));
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const tick = window.setInterval(() => setNow(Date.now()), 60000);
    return () => window.clearInterval(tick);
  }, []);
  useEffect(() => {
    if (!observationsReady) return;
    const observedAt = Date.now();
    let next = transitions;
    // Multiple accounts can hold one asset. Track its most urgent actionable row.
    const seen = new Set();
    for (const { holding, read } of sorted) {
      const symbol = holding.symbol?.trim().toUpperCase();
      if (!symbol || seen.has(symbol) || !Object.hasOwn(transitionLabels, read.posture)) continue;
      seen.add(symbol);
      next = trackPostureTransition(next, { symbol, posture: read.posture }, observedAt);
    }
    if (next === transitions) return;
    setTransitions(next);
    if (storageKey) {
      try { localStorage.setItem(storageKey, JSON.stringify(next)); } catch { /* Keep tracking in memory. */ }
    }
  }, [sorted, observationsReady, storageKey, transitions]);
  const material = sorted.filter((row) => row.read.posture !== "DUST");
  const dust = sorted.filter((row) => row.read.posture === "DUST");
  const totals = (rows) => selectionTotal(rows.map((row) => row.holding), () => true);
  // Only what there is: every coin is in one of the others, so those always add up to All.
  const pills = BUCKETS.map((item) => ({ ...item, ...totals(material.filter((row) => item.has(row.read))) }))
    .filter((item) => item.key === "all" || item.count > 0);
  // The last coin can leave a group on the next price update while that group is shown.
  const active = pills.find((item) => item.key === bucket) || pills[0];
  const rows = [...sortRows(material.filter((row) => active.has(row.read)), sort), ...(showDust ? sortRows(dust, sort) : [])];
  const icons = useCoinIconMap(rows.map((row) => row.holding.symbol));

  const selection = selectionTotal(rows.map((row) => row.holding), (holding) => selected.has(rowKey(holding)));
  const { count } = selection;
  const selectVisible = (on) => setSelected((previous) => rows.reduce((keys, row) => withKey(keys, rowKey(row.holding), on), previous));

  return (
    <section className="triage" aria-label="Portfolio triage">
      <div className="triage-pills" role="group" aria-label="Filter holdings by posture">
        {pills.map((item) => (
          <button key={item.key} type="button" className="triage-pill" data-tone={item.tone} aria-pressed={active.key === item.key}
            onClick={() => setBucket(item.key)}>
            <span>{item.label} <b>{item.count}</b></span>
            <small>{totalText(item)}</small>
          </button>
        ))}
        {dust.length > 0 && (
          <button type="button" className="triage-pill" data-tone="muted" aria-pressed={showDust} onClick={() => setShowDust(!showDust)}>
            {showDust ? "Hide" : "Show"} dust ({dust.length})
            <small>{totalText(totals(dust))}</small>
          </button>
        )}
      </div>
      <div className="triage-bar">
        <ul className="triage-key" aria-label="What the colors mean">
          {COLORS.map(([tone, label]) => <li key={tone} data-color={tone}>{label}</li>)}
        </ul>
        <label className="triage-sort">Sort by
          <select value={sort} onChange={(event) => setSort(event.target.value)}>
            {Object.entries(SORTS).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </label>
      </div>
      <table role="table" aria-label="Holdings by urgency">
        <thead role="rowgroup"><tr role="row">
          <th role="columnheader" className="triage-pick">
            <label><input type="checkbox" aria-label="Select visible holdings" disabled={!rows.length}
              ref={(node) => { if (node) node.indeterminate = count > 0 && count < rows.length; }}
              checked={count > 0 && count === rows.length} onChange={(event) => selectVisible(event.target.checked)} />
              <span aria-hidden="true">Select all</span></label>
          </th>
          {COLUMNS.map((label) => <th role="columnheader" key={label}>{label}</th>)}
        </tr></thead>
        <tbody role="rowgroup">{rows.map(({ holding, read }) => {
          const key = rowKey(holding);
          return <TriageRow key={key} holding={holding} read={read} icon={icons.get(holding.symbol)}
            transition={transitions[holding.symbol?.trim().toUpperCase()]} now={now}
            checked={selected.has(key)} onSelect={(on) => setSelected((keys) => withKey(keys, key, on))}
            open={expanded.has(key)} onToggle={() => setExpanded((keys) => withKey(keys, key, !keys.has(key)))}
            onOpen={onOpen} onPreviewOrder={onPreviewOrder} focused={focusedSymbol === String(holding.symbol || "").toUpperCase()} />;
        })}</tbody>
      </table>
      {!rows.length && <p className="triage-empty">{material.length ? "No holdings in this group right now." : "No material holdings"}</p>}
      {count > 0 && <footer>
        <span>{count} selected · {totalText(selection)}</span>
        {onSetStops && <button type="button" className="desk-focus" aria-haspopup="dialog"
          onClick={() => onSetStops(new Set(rows.filter((row) => selected.has(rowKey(row.holding))).map((row) => row.holding.symbol)))}>
          Set stops on {count === 1 ? "this coin" : `these ${count}`}
        </button>}
      </footer>}
    </section>
  );
}
