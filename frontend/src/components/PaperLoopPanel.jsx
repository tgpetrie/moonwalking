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

const REASON_LABEL = {
  "setup:wave_read_unavailable": "no 1h wave read",
  "setup:bias_not_bullish": "1h bias is not bullish",
  "setup:no_abc_pattern": "no A-B-C pattern in progress",
  "setup:not_in_c_zone": "price is not in the C zone",
  "setup:higher_timeframe_opposed": "higher timeframe points down",
  "setup:candles_unavailable": "latest candles missing",
  "setup:c_low_unavailable": "C low missing",
  "setup:target_unavailable": "target missing",
  "setup:close_not_above_open": "candle closed below its open",
  "setup:close_not_above_previous_close": "candle closed below the previous close",
  "setup:no_reclaim_signal": "no reclaim signal",
  "setup:entry_not_above_stop": "entry is not above the stop",
  "setup:target_not_above_entry": "target is not above entry",
  "circuit_breaker:sentiment_posture_unavailable": "sentiment check unavailable",
  "circuit_breaker:sentiment_posture_blocked": "blocked by the sentiment reading",
  symbol_cooldown_active: "coin is in its cooldown",
  max_open_positions_reached: "open position limit reached",
  daily_loss_cap_r_exceeded: "daily loss cap reached",
  minimum_reward_risk_not_met: "reward is too small for the risk",
  round_trip_cost_r_exceeded: "fees are too large for this stop",
  round_trip_cost_unavailable: "trading cost could not be worked out",
  kill_switch_engaged: "kill switch engaged",
  sentiment_cache_unavailable: "no cached sentiment",
  no_required_sources: "no sentiment sources loaded",
  chart_structure_not_fresh: "chart structure is out of date",
  freshness_bound_missing: "source expiry unknown",
  expired_before_decision: "reading expired before the decision",
  not_supplied: "not supplied",
  reading_unusable: "reading could not be used",
};

// "source:news:outlet:stale" reads as "news:outlet stale". Unknown codes show as they are.
const reasonText = (code) => {
  const text = String(code);
  if (REASON_LABEL[text]) return REASON_LABEL[text];
  const source = text.match(/^source:(.+):([^:]+)$/);
  if (source) return `${source[1]} ${source[2].replaceAll("_", " ")}`;
  const missing = text.match(/^chart_structure_missing:(.+)$/);
  return missing ? `no ${missing[1]} chart structure` : text;
};

const listReasons = (codes = []) => {
  const shown = codes.filter((code, _, all) =>
    code !== "setup_conditions_not_met" || !all.some((other) => String(other).startsWith("setup:")));
  return shown.map(reasonText).join(", ") || "—";
};

const webLink = (url) => (/^https?:\/\//i.test(String(url || "")) ? url : null);

function SentimentCell({ sentiment }) {
  if (!sentiment) return "Not recorded";
  if (!sentiment.posture_used) return `Unavailable: ${listReasons(sentiment.withheld_because)}`;
  const headline = sentiment.severe_headlines?.[0];
  const href = webLink(headline?.url);
  return (
    <>
      {String(sentiment.posture_used).replaceAll("_", " ")}
      {headline ? <>: {href ? <a href={href} target="_blank" rel="noreferrer" style={{ color: "inherit" }}>{headline.title}</a> : headline.title}</> : null}
    </>
  );
}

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
  const withheld = summary?.enabled
    ? Object.entries(summary.last_tick?.inputs?.sentiment_withheld || {})
    : [];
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
          {withheld.length ? (
            <p role="alert">
              Sentiment check is failing, so autonomous paper trades are blocked.{" "}
              {withheld.map(([product, codes]) => `${coin(product)}: ${listReasons(codes)}`).join(". ")}
            </p>
          ) : null}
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
              <thead><tr><th>Time</th><th>Coin</th><th>Decision</th><th>Why</th><th>Sentiment</th></tr></thead>
              <tbody>
                {decisions.map((item, index) => (
                  <tr key={item.id || item.idempotency_key || index}>
                    <td>{when(item.evaluated_ts)}</td>
                    <td>{coin(item.product_id || item.envelope?.product_id)}</td>
                    <td>{VERDICT_LABEL[item.verdict] || item.verdict}</td>
                    <td>{listReasons(item.reasons)}</td>
                    <td><SentimentCell sentiment={item.sentiment} /></td>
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
