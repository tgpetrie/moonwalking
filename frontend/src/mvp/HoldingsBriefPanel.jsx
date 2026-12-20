import { useCallback, useEffect, useState } from "react";
import { fetchHoldingsBrief, PortfolioApiError, sendHoldingsBriefTest } from "./portfolioApi.js";
import "./HoldingsBriefPanel.css";

const REFRESH_MS = 60 * 1000;

const TEST_RESULT = {
  sent: "Test message sent. Check WhatsApp.",
  not_configured: "WhatsApp is not set up on the server yet.",
  daily_cap: "Today's message limit is used up.",
};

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

function stopTone(entry, nearPct) {
  const d = Number(entry.stop_distance_pct);
  if (!entry.available || !Number.isFinite(d)) return "";
  if (d >= 0) return "is-breached";
  if (d >= -nearPct) return "is-near";
  return "";
}

function DeliveryChip({ delivery }) {
  if (!delivery) return null;
  if (delivery.configured) {
    return (
      <span className="mw-status-chip mw-status-chip--accent">
        WhatsApp on · …{delivery.recipient_last4} · {delivery.sent_last_24h}/{delivery.max_per_day} today
      </span>
    );
  }
  return <span className="mw-status-chip" title={`Missing: ${(delivery.missing || []).join(", ")}`}>WhatsApp not set up</span>;
}

export default function HoldingsBriefPanel() {
  const [brief, setBrief] = useState(null);
  const [hidden, setHidden] = useState(false);
  const [error, setError] = useState(null);
  const [testState, setTestState] = useState(null);

  const load = useCallback(async () => {
    try {
      setBrief(await fetchHoldingsBrief());
      setError(null);
    } catch (err) {
      if (err instanceof PortfolioApiError && (err.status === 401 || err.status === 403)) {
        setHidden(true);
        return;
      }
      setError(err?.message || "The holdings brief is unavailable.");
    }
  }, []);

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

  const entries = brief?.snapshot?.entries || [];
  const nearPct = Number(brief?.thresholds?.near_pct) || 2;
  const recent = (brief?.recent_changes || []).slice(0, 5);
  const freshness = brief?.freshness;
  const stale = Boolean(freshness?.stale);
  const staleNote = staleText(freshness, brief?.snapshot?.created_ts);

  return (
    <section className={`mw-panel mw-holdings-brief${stale ? " is-stale" : ""}`} aria-label="Holdings brief">
      <div className="mw-panel__header mw-holdings-brief__header">
        <div>
          <p className="mw-eyebrow">Holdings brief</p>
          <h2>Sell levels now</h2>
          <p className="mw-holdings-brief__lede">Watchlist coins you hold. Checked every 30 minutes; WhatsApp only when a level moves or price nears a stop or trim.</p>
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

      {!brief ? (
        <p className="mw-holdings-brief__empty">Loading the holdings brief…</p>
      ) : brief.status === "pending" ? (
        <p className="mw-holdings-brief__empty">The first brief runs at {clock(brief.next_run_ts)}.</p>
      ) : entries.length === 0 ? (
        <p className="mw-holdings-brief__empty">None of your watchlist coins are in your Coinbase holdings. Add a coin you hold to a watchlist to brief it.</p>
      ) : (
        <div className="mw-holdings-brief__table-wrap">
          <table className="mw-holdings-brief__table">
            <thead>
              <tr>
                <th scope="col">Coin</th>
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
                <tr key={entry.symbol} className={stopTone(entry, nearPct)}>
                  <th scope="row">
                    {entry.symbol}
                    {entry.stale ? <small className="mw-holdings-brief__stale">levels from {clock(entry.as_of)}</small> : null}
                  </th>
                  <td>{price(entry.price)}</td>
                  {entry.available ? (
                    <>
                      <td>{price(entry.stop_trigger)}</td>
                      <td>{price(entry.stop_limit)}</td>
                      <td className="mw-holdings-brief__dist mw-holdings-brief__dist--stop">{distance(entry.stop_distance_pct)}</td>
                      <td>{price(entry.first_trim)}</td>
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
        Levels come from BHABIT&apos;s sell-level formula (sell_levels_v1). They describe recent price structure, are not proven to predict anything, and are not orders.
      </p>
    </section>
  );
}
