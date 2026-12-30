import { useCallback, useEffect, useRef, useState } from "react";
import { ALERT_STATUS, alertTone, classifyAlerts } from "./alertStatus.js";
import { fetchHoldingsBrief, PortfolioApiError, sendHoldingsBriefTest } from "./portfolioApi.js";
import { BRIEF_OFFLINE_AFTER_MS, BRIEF_REFRESH_MS } from "./heldPosition.js";
import { stopForRow } from "./stopGuard.js";
import { coinbaseBookUrl } from "../utils/coinbaseUrl.js";
import "./HoldingsBriefPanel.css";

const HISTORY_ROWS = 30;

const TEST_RESULT = {
  sent: "Test message sent. Check Telegram.",
  not_configured: "Telegram is not set up on the server yet.",
  daily_cap: "Today's limit for minor messages is used up.",
};

const TIER_LABEL = { large: "Large", medium: "Medium", small: "Small" };

function price(value) {
  const n = Number(value);
  if (value === null || value === undefined || !Number.isFinite(n)) return "—";
  if (n >= 1000) return n.toLocaleString("en-US", { maximumFractionDigits: 0 });
  if (n >= 1) return n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (n >= 0.01) return n.toFixed(4);
  return n.toPrecision(4);
}

/** Limit text with enough digits that it never reads the same as its stop. */
function limitPrice(limit, stop) {
  const text = price(limit);
  return text === price(stop) && Number(limit) !== Number(stop) ? String(Number(Number(limit).toPrecision(8))) : text;
}

/** The stop cells. Once price has passed the level on file, they show the stop that would be set now. */
function StopCells({ entry, feedLive }) {
  const { pair, state } = stopForRow(entry, feedLive);
  const passed = state === "passed";
  const placed = (value) => (value ? value.toLocaleString("en-US", { maximumSignificantDigits: 8 }) : "—");
  const gap = passed ? pair && (pair.trigger / entry.price - 1) * 100 : entry.stop_distance_pct;
  return <>
    <td>{passed ? placed(pair?.trigger) : price(entry.stop_trigger)}
      {entry.deep_structure_floor < (passed ? pair?.trigger : entry.stop_trigger) && <small style={{display:"block"}}>
        Deep structure floor {price(entry.deep_structure_floor)}</small>}
      {entry.v2_ratchet_stop != null && !entry.deep_structure_floor && <small style={{display:"block"}}>
        Active {entry.active_mode === "v2" ? "v2" : "v1"} · v1 {price(entry.v1_calc_stop)} · v2 {price(entry.v2_ratchet_stop)}
      </small>}
    </td>
    <td>{passed ? placed(pair?.limit) : state === "clear" ? limitPrice(entry.stop_limit, entry.stop_trigger) : "—"}</td>
    <td className="mw-holdings-brief__dist mw-holdings-brief__dist--stop">{distance(gap)}</td>
  </>;
}

const symbolOf = (alert) => String(alert.symbol || "").trim().toUpperCase();

const TONE_MARK = { up: "▲", down: "▼", danger: "■", flat: "●" };

/** Alert text with its ticker picked out, in the color of the way it points. */
function AlertText({ alert }) {
  const symbol = symbolOf(alert);
  const text = String(alert.text || "");
  const tone = alertTone(alert);
  const at = symbol ? text.toUpperCase().search(new RegExp(`\\b${symbol.replace(/[^A-Z0-9]/g, "")}\\b`)) : -1;
  const ticker = (name) => <b className="mw-holdings-brief__ticker">{name}</b>;
  return (
    <span className="mw-holdings-brief__text" data-tone={tone}>
      <i aria-hidden="true">{TONE_MARK[tone]}</i>
      {!symbol ? text : at < 0 ? <>{ticker(symbol)} {text}</>
        : <>{text.slice(0, at)}{ticker(text.slice(at, at + symbol.length))}{text.slice(at + symbol.length)}</>}
    </span>
  );
}

function distance(value) {
  const n = Number(value);
  if (value === null || value === undefined || !Number.isFinite(n)) return "—";
  return `${n > 0 ? "+" : ""}${n.toFixed(1)}%`;
}

function clock(ts) {
  if (!ts) return "—";
  return new Date(ts * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function ago(seconds) {
  const s = Number(seconds);
  if (seconds === null || seconds === undefined || !Number.isFinite(s)) return "";
  if (s < 90) return "just now";
  const minutes = Math.round(s / 60);
  if (minutes < 90) return `${minutes} min ago`;
  if (minutes >= 48 * 60) return `${Math.round(minutes / 1440)} days ago`;
  return `${Math.round(minutes / 60)} h ago`;
}

function staleText(freshness, snapshotTs) {
  if (!freshness?.stale) return null;
  const parts = [];
  if (freshness.brief_stale) parts.push(`the last brief ran at ${clock(snapshotTs)} (${ago(freshness.brief_age_seconds)}) and later runs were missed`);
  if (freshness.price_feed_stale) {
    parts.push(freshness.price_feed_age_seconds === null || freshness.price_feed_age_seconds === undefined
      ? "the live price feed has no data"
      : `the live price feed last updated ${ago(freshness.price_feed_age_seconds)}`);
  }
  return `Data is stale: ${parts.join(", and ")}. Values are dimmed until it recovers.`;
}

function usd(value) {
  const n = Number(value);
  if (value === null || value === undefined || !Number.isFinite(n)) return "—";
  return `$${n.toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
}

function stopTone(entry, nearByTier) {
  if (entry.feed_state && entry.feed_state !== "LIVE") return "";
  if (entry.near_stop != null) return entry.near_stop ? "is-near" : entry.stop_distance_pct != null && entry.stop_distance_pct >= 0 ? "is-breached" : "";
  const d = Number(entry.stop_distance_pct);
  if (!entry.available || !Number.isFinite(d)) return "";
  if (d >= 0) return "is-breached";
  const near = Number(nearByTier?.[entry.tier]);
  if (Number.isFinite(near) && d >= -near) return "is-near";
  return "";
}

function DeliveryChip({ delivery }) {
  if (!delivery) return null;
  if (delivery.configured) {
    return (
      <span className="mw-status-chip mw-status-chip--accent" title="Urgent alerts are not limited by the daily count.">
        Telegram on · …{delivery.chat_last4} · {delivery.minor_sent_last_24h}/{delivery.max_minor_per_day} minor today
      </span>
    );
  }
  return <span className="mw-status-chip" title={`Missing: ${(delivery.missing || []).join(", ")}`}>Telegram not set up</span>;
}

export default function HoldingsBriefPanel({ onBrief, controls, holdings, onOpenCoin }) {
  const [brief, setBrief] = useState(null);
  const [hidden, setHidden] = useState(false);
  const [error, setError] = useState(null);
  const [testState, setTestState] = useState(null);
  const [scope, setScope] = useState("all");
  const [hideDust, setHideDust] = useState(true);

  const lastLoaded = useRef(0);
  const load = useCallback(async () => {
    try {
      const payload = await fetchHoldingsBrief();
      lastLoaded.current = Date.now();
      setBrief(payload);
      onBrief?.(payload);
      setError(null);
    } catch (err) {
      if (err instanceof PortfolioApiError && (err.status === 401 || err.status === 403)) {
        onBrief?.(null);
        setHidden(true);
        return;
      }
      // A failed refresh must not wipe levels already loaded. One missed poll
      // changes nothing; after a minute its prices can no longer be called live.
      if (Date.now() - lastLoaded.current > BRIEF_OFFLINE_AFTER_MS) onBrief?.((last) => last && { ...last, offline: true });
      setError(err?.message || "The holdings brief is unavailable.");
    }
  }, [onBrief]);

  useEffect(() => {
    load();
    const timer = setInterval(load, BRIEF_REFRESH_MS);
    return () => clearInterval(timer);
  }, [load]);

  const onTest = useCallback(async () => {
    setTestState({ busy: true });
    const result = await sendHoldingsBriefTest();
    setTestState({ busy: false, ok: result.ok, text: TEST_RESULT[result.detail] || `Not sent (${result.detail}).` });
    load();
  }, [load]);

  if (hidden) return null;

  const allEntries = brief?.snapshot?.entries || [];
  const entries = scope === "watchlist" ? allEntries.filter((entry) => entry.on_watchlist) : allEntries;
  const nearByTier = brief?.thresholds?.near_stop_pct;
  const recent = (brief?.recent_changes || []).slice(0, 5);
  const freshness = brief?.freshness;
  // With the page's holdings at hand, each alert is checked against them, so
  // one that has passed never reads as a live call.
  const alerts = holdings ? classifyAlerts(brief?.recent_alerts, holdings, freshness?.server_now)
    : (brief?.recent_alerts || []).slice(0, 8);
  const dustCount = alerts.filter((alert) => alert.status === "dust").length;
  const history = alerts.filter((alert) => !hideDust || alert.status !== "dust").slice(0, HISTORY_ROWS);
  const ordersFor = (symbol) => holdings?.find((row) => String(row.symbol || "").toUpperCase() === symbol)?.open_orders;
  const stale = Boolean(freshness?.stale);
  const staleNote = staleText(freshness, brief?.snapshot?.created_ts);

  const panel = (
    <section className={`mw-panel mw-holdings-brief${stale ? " is-stale" : ""}`} aria-label="Holdings brief">
      <div className="mw-panel__header mw-holdings-brief__header">
        <div>
          <p className="mw-eyebrow">Holdings brief</p>
          <h2>Sell levels now</h2>
          <p className="mw-holdings-brief__lede">Every coin you hold, biggest first. Levels refresh every 30 minutes; live prices are checked every few seconds, and Telegram alerts you at once when a big position nears or hits its stop or trim, moves sharply, or trades on unusual volume.</p>
        </div>
        <div className="mw-holdings-brief__meta">
          <span className="mw-holdings-brief__asof">
            Brief as of {clock(brief?.snapshot?.created_ts)}
            {brief?.snapshot ? ` · ${ago(freshness?.brief_age_seconds)}` : ""}
            {" · "}next {clock(brief?.next_run_ts)}
          </span>
          {stale ? <span className="mw-status-chip mw-holdings-brief__stale-chip">Stale</span> : null}
          <DeliveryChip delivery={brief?.delivery} />
          {brief?.delivery?.configured ? (
            <button type="button" className="mw-button mw-button--ghost" disabled={testState?.busy} onClick={onTest}>
              {testState?.busy ? "Sending" : "Send test message"}
            </button>
          ) : null}
        </div>
      </div>

      {testState?.text ? (
        <p className={testState.ok ? "mw-auth-feedback" : "mw-auth-feedback mw-auth-feedback--error"}>{testState.text}</p>
      ) : null}
      {error ? <p className="mw-auth-feedback mw-auth-feedback--error">{error}</p> : null}
      {staleNote ? <p className="mw-holdings-brief__stale-note" role="status">{staleNote}</p> : null}

      {!controls && allEntries.length ? (
        <div className="mw-holdings-brief__scope" role="group" aria-label="Which coins to show">
          <button type="button" className="mw-button mw-button--ghost" aria-pressed={scope === "all"} onClick={() => setScope("all")}>
            All holdings ({allEntries.length})
          </button>
          <button type="button" className="mw-button mw-button--ghost" aria-pressed={scope === "watchlist"} onClick={() => setScope("watchlist")}>
            On my watchlist ({allEntries.filter((entry) => entry.on_watchlist).length})
          </button>
        </div>
      ) : null}

      {brief?.observations?.length > 0 && (
        <details className="mw-holdings-brief__changes">
          <summary>Live alerts · evidence and outcomes</summary>
          <ul>{brief.observations.map(o => (
            <li key={o.alert_id + (o.symbol || "")}>
              <time>{clock(o.created_at_ms / 1000)}</time>
              <span>{o.verification_status || o.formula_tag} · {o.title_text} {o.suppressed_reason}
                {o.urls.map((url,i) => <a key={url} href={url} target="_blank" rel="noopener noreferrer"> Source {i+1}</a>)}
                {o.why_context && <small>{o.why_context}</small>}
                {o.p_t0 != null && <small> {o.symbol} · Start {price(o.p_t0)}
                  {[1,5,15,60].map(m => <span key={m}> · +{m}m {price(o["p_"+m+"m"])}</span>)}</small>}
              </span>
            </li>
          ))}</ul>
        </details>
      )}
      {alerts.length ? (
        <div className="mw-holdings-brief__changes mw-holdings-brief__alerts">
          <header>
            <h3>{holdings ? "Alert history" : "Live alerts"}</h3>
            {dustCount > 0 && (
              <button type="button" className="mw-button mw-button--ghost" aria-pressed={hideDust} onClick={() => setHideDust(!hideDust)}>
                Hide dust ({dustCount})
              </button>
            )}
          </header>
          {history.length ? <ul>
            {history.map((alert) => {
              const symbol = symbolOf(alert);
              const url = coinbaseBookUrl(symbol, ordersFor(symbol));
              const row = <>
                <time>{clock(alert.ts)}</time>
                <span><AlertText alert={alert} />{alert.status ? <small className="mw-holdings-brief__status" data-status={alert.status}>
                  {" "}{ALERT_STATUS[alert.status]} · {ago(alert.age)}</small> : null}</span>
                {alert.delivery === "sent" ? <em>sent</em> : null}
              </>;
              return (
                <li key={`${alert.ts}-${alert.symbol}-${alert.kind}`} className={alert.urgent && (!alert.status || alert.status === "live") ? "is-urgent" : ""}>
                  {onOpenCoin && symbol
                    ? <button type="button" className="mw-holdings-brief__open" aria-haspopup="dialog" onClick={() => onOpenCoin(symbol)}>{row}</button>
                    : <div className="mw-holdings-brief__open">{row}</div>}
                  {url && <a className="mw-holdings-brief__cb" href={url} target="_blank" rel="noopener noreferrer"
                    aria-label={`Open ${symbol} on Coinbase`}>CB ↗</a>}
                </li>
              );
            })}
          </ul> : <p className="mw-holdings-brief__empty">Only dust alerts right now.</p>}
        </div>
      ) : null}

      {controls && brief ? null : !brief ? (
        <p className="mw-holdings-brief__empty">Loading the holdings brief…</p>
      ) : brief.status === "pending" ? (
        <p className="mw-holdings-brief__empty">The first brief runs at {clock(brief.next_run_ts)}.</p>
      ) : entries.length === 0 ? (
        <p className="mw-holdings-brief__empty">
          {scope === "watchlist" ? "None of the coins you hold are on a watchlist." : "No coin holdings found in Coinbase."}
        </p>
      ) : (
        <div className="mw-holdings-brief__table-wrap">
          <table className="mw-holdings-brief__table">
            <thead>
              <tr>
                <th scope="col">Coin</th>
                <th scope="col">Position</th>
                <th scope="col">Price</th>
                <th scope="col">Stop trigger</th>
                <th scope="col">Stop limit</th>
                <th scope="col">To stop</th>
                <th scope="col">First trim</th>
                <th scope="col">To trim</th>
                <th scope="col">Support zone</th>
              </tr>
            </thead>
            <tbody>
              {entries.map((entry) => (
                <tr key={entry.symbol} className={stopTone(entry, nearByTier)}>
                  <th scope="row">
                    {entry.symbol}
                    {entry.stop_state === "BREACHED" && (
                      <small className="mw-holdings-brief__stale">
                        {entry.active_mode === "shadow" ? "Shadow v2" : "Active v2"} · BREACHED
                      </small>
                    )}
                    {entry.feed_state && entry.feed_state !== "LIVE" && <small>{entry.feed_state.replace("_", " ")}</small>}
                    {entry.stale ? <small className="mw-holdings-brief__stale">levels from {clock(entry.as_of)}</small> : null}
                  </th>
                  <td className="mw-holdings-brief__size">
                    {usd(entry.value_usd)}
                    {entry.share_pct !== null && entry.share_pct !== undefined ? ` · ${Number(entry.share_pct).toFixed(0)}%` : ""}
                    {entry.tier ? <small className={`mw-holdings-brief__tier mw-holdings-brief__tier--${entry.tier}`}>{TIER_LABEL[entry.tier] || entry.tier}</small> : null}
                  </td>
                  <td>{price(entry.price)}</td>
                  {entry.available ? (
                    <>
                      <StopCells entry={entry} feedLive={!brief.freshness?.price_feed_stale} />
                      <td>{price(entry.first_trim)}{entry.active_mode === "shadow" && entry.v2_breakout_trim != null && <small> · Shadow {price(entry.v2_breakout_trim)}</small>}</td>
                      <td className="mw-holdings-brief__dist">{distance(entry.trim_distance_pct)}</td>
                      <td>{price(entry.support_low)}–{price(entry.support_high)}</td>
                    </>
                  ) : (
                    <td colSpan={6} className="mw-holdings-brief__unavailable">{entry.reason || "Levels unavailable this cycle."}</td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {recent.length ? (
        <div className="mw-holdings-brief__changes">
          <h3>Recent changes</h3>
          <ul>
            {recent.map((row) => (
              <li key={row.created_ts}>
                <time>{clock(row.created_ts)}</time>
                <span>{row.items.map((item) => item.text).join("; ")}</span>
                {row.delivery === "sent" ? <em>sent</em> : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <p className="mw-holdings-brief__note">
        Levels come from BHABIT&apos;s sell-level formula. They describe recent price structure, are not proven to predict anything, and are not orders. Alerts are messages only; nothing is ever placed for you. Small positions only alert when the stop is hit.
      </p>
    </section>
  );
  if (!controls) return panel;
  const live = holdings ? alerts.filter((alert) => alert.status === "live") : alerts;
  const visible = controls.quiet ? live.filter(alert => alert.urgent) : live;
  const earlier = history.filter((alert) => !live.includes(alert)).length;
  const idle = earlier ? `None active for your holdings · ${earlier} earlier in History` : "No recent alerts";
  const paused = controls.until > Date.now();
  const top = !error && !paused ? visible[0] : null;
  const headline = top && <><AlertText alert={top} />{top.status ? ` · ${ago(top.age)}` : ""}</>;
  // The banner is a <summary>: opening the coin must not also unfold the history.
  const openTop = (event) => { event.preventDefault(); event.stopPropagation(); onOpenCoin(symbolOf(top)); };
  return <details className="desk-log">
    <summary><strong>Live alerts · {visible.length}</strong>
      <span>{headline && onOpenCoin && symbolOf(top)
        ? <button type="button" className="mw-holdings-brief__headline" aria-haspopup="dialog" onClick={openTop}>{headline}</button>
        : error || (paused ? "Summary snoozed" : headline || (brief ? idle : "Loading…"))}</span>
      <b>History</b></summary>
    {panel}
  </details>;
}
