import { useCallback, useEffect, useRef, useState } from "react";
import { ALERT_STATUS, classifyAlerts } from "./alertStatus.js";
import { fetchHoldingsBrief, PortfolioApiError, sendHoldingsBriefTest } from "./portfolioApi.js";
import "./HoldingsBriefPanel.css";

const REFRESH_MS = 8 * 1000;
const OFFLINE_AFTER_MS = 60 * 1000;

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

export default function HoldingsBriefPanel({ onBrief, controls, holdings }) {
  const [brief, setBrief] = useState(null);
  const [hidden, setHidden] = useState(false);
  const [error, setError] = useState(null);
  const [testState, setTestState] = useState(null);
  const [scope, setScope] = useState("all");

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
      if (Date.now() - lastLoaded.current > OFFLINE_AFTER_MS) onBrief?.((last) => last && { ...last, offline: true });
      setError(err?.message || "The holdings brief is unavailable.");
    }
  }, [onBrief]);

  useEffect(() => {
    load();
    const timer = setInterval(load, REFRESH_MS);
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
          <h3>{holdings ? "Alert history" : "Live alerts"}</h3>
          <ul>
            {alerts.map((alert) => (
              <li key={`${alert.ts}-${alert.symbol}-${alert.kind}`} className={alert.urgent && (!alert.status || alert.status === "live") ? "is-urgent" : ""}>
                <time>{clock(alert.ts)}</time>
                <span>{alert.text}{alert.status ? <small className="mw-holdings-brief__status" data-status={alert.status}>
                  {" "}{ALERT_STATUS[alert.status]} · {ago(alert.age)}</small> : null}</span>
                {alert.delivery === "sent" ? <em>sent</em> : null}
              </li>
            ))}
          </ul>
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
                      <td>{price(entry.stop_trigger)}
                        {entry.deep_structure_floor < entry.stop_trigger && <small style={{display:"block"}}>
                          Deep structure floor {price(entry.deep_structure_floor)}</small>}
                        {entry.v2_ratchet_stop != null && !entry.deep_structure_floor && <small style={{display:"block"}}>
                          Active {entry.active_mode === "v2" ? "v2" : "v1"} · v1 {price(entry.v1_calc_stop)} · v2 {price(entry.v2_ratchet_stop)}
                        </small>}
                      </td>
                      <td>{price(entry.stop_limit)}</td>
                      <td className="mw-holdings-brief__dist mw-holdings-brief__dist--stop">{distance(entry.stop_distance_pct)}</td>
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
  const earlier = alerts.length - live.length;
  const idle = earlier ? `None active for your holdings · ${earlier} earlier in History` : "No recent alerts";
  const headline = visible[0] && `${visible[0].text}${visible[0].status ? ` · ${ago(visible[0].age)}` : ""}`;
  const paused = controls.until > Date.now();
  return <details className="desk-log">
    <summary><strong>Live alerts · {visible.length}</strong>
      <span>{error || (paused ? "Summary snoozed" : headline || (brief ? idle : "Loading…"))}</span>
      <b>History</b></summary>
    {panel}
  </details>;
}
