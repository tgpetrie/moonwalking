import { useEffect, useState } from "react";
import { fetchPaperLoopSummary } from "../api.js";

const POLL_MS = 60000;
const VERDICT_LABEL = {
  previewed: "Previewed",
  staged_for_approval: "Staged for approval",
  auto_approved_paper: "Auto-approved (paper)",
  no_setup: "No setup",
  duplicate: "Duplicate",
  rejected: "Skipped",
  blocked: "Blocked",
};

const when = (ts) => (ts ? new Date(Number(ts) * 1000).toLocaleString() : "—");
const usd = (value) => (Number.isFinite(value) ? `${value < 0 ? "-" : ""}$${Math.abs(value).toFixed(2)}` : "—");
const rValue = (value) => (Number.isFinite(value) ? `${value > 0 ? "+" : ""}${value.toFixed(2)}R` : "—");
const percent = (value) => (Number.isFinite(value) ? `${Math.round(value * 100)}%` : "—");

const coin = (productId) => (productId ? String(productId).split("-")[0] : "—");

export default function PaperLoopPanel() {
  const [summary, setSummary] = useState(null);
  const [restricted, setRestricted] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    const load = () =>
      fetchPaperLoopSummary()
        .then((data) => {
          if (!live) return;
          setRestricted(false);
          setSummary(data?.performance ? data : null);
          setError("");
        })
        .catch((cause) => {
          if (!live) return;
          if ([401, 403].includes(cause.status)) setRestricted(true);
          else setError(cause.message);
        });
    load();
    const timer = setInterval(load, POLL_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, []);

  if (restricted || (!summary && !error)) return null;
  const performance = summary?.performance;
  const decisions = summary?.decisions || [];
  const positions = summary?.positions || [];
  return (
    <section className="mw-panel" aria-label="Paper decision loop">
      <h3>Paper decision loop</h3>
      <p>Paper simulation only. Fills and exits use closed 15m candles with fees and slippage. No Coinbase orders are submitted.</p>
      {error ? <p role="alert">{error}</p> : null}
      {summary ? (
        <>
          <p role="status">
            {summary.enabled ? "On" : "Off"} · mode {summary.mode}
            {summary.kill_switch ? " · kill switch engaged" : ""}
            {summary.enabled && !summary.feed_running ? " · candle feed not running" : ""}
            {summary.last_tick ? ` · last pass ${when(summary.last_tick.at)}` : ""}
          </p>
          <dl aria-label="Paper results">
            <div><dt>Closed trades</dt><dd>{performance.closed_trades}</dd></div>
            <div><dt>Open positions</dt><dd>{performance.open_positions}</dd></div>
            <div><dt>Win rate</dt><dd>{percent(performance.win_rate)}</dd></div>
            <div><dt>Net R (after fees)</dt><dd>{rValue(performance.net_r)}</dd></div>
            <div><dt>Net P&amp;L (after fees)</dt><dd>{usd(performance.net_usd_after_fees)}</dd></div>
            <div><dt>Fees paid</dt><dd>{usd(performance.fees_usd)}</dd></div>
          </dl>
          <h4>Decisions</h4>
          {decisions.length ? (
            <table aria-label="Paper loop decisions">
              <thead><tr><th>Time</th><th>Coin</th><th>Decision</th><th>Why</th></tr></thead>
              <tbody>
                {decisions.map((item, index) => (
                  <tr key={item.id || item.idempotency_key || index}>
                    <td>{when(item.evaluated_ts)}</td>
                    <td>{coin(item.product_id || item.envelope?.product_id)}</td>
                    <td>{VERDICT_LABEL[item.verdict] || item.verdict}</td>
                    <td>{(item.reasons || []).join(", ") || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <p>No decisions yet.</p>}
          <h4>Positions</h4>
          {positions.length ? (
            <table aria-label="Paper loop positions">
              <thead><tr><th>Opened</th><th>Coin</th><th>Entry</th><th>Exit</th><th>Net R</th></tr></thead>
              <tbody>
                {positions.map((item) => (
                  <tr key={item.ticket_id}>
                    <td>{when(item.opened_ts)}</td>
                    <td>{coin(item.product_id)}</td>
                    <td>{item.entry_price}</td>
                    <td>{item.closed_ts ? item.exit_price : "open"}</td>
                    <td>{item.closed_ts ? rValue(item.realized_r) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <p>No paper positions yet.</p>}
        </>
      ) : null}
    </section>
  );
}
