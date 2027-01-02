import { createContext, useContext, useEffect, useMemo, useState } from "react";
import { liveLabelWords } from "../utils/signalWords.js";
import "../styles/desk.css";

// One honest vocabulary for every feed on the member pages. The strongest
// claim the data can back wins: nothing loaded is UNAVAILABLE; a refresh that
// is failing while older data stays on screen is DEGRADED; data past its
// freshness window is STALE; the server's saved copy is CACHED; only a fresh,
// successful answer is LIVE.
export const FEED_STATUSES = ["LIVE", "CACHED", "STALE", "DEGRADED", "UNAVAILABLE"];
export const STALE_AFTER_SECONDS = 15 * 60;
// The server's own rule: a price over a minute old is not live.
const PRICE_STALE_AFTER_SECONDS = 60;

export function feedStatus({
  hasData,
  ageSeconds = null,
  cached = false,
  stale = false,
  failing = false,
  staleAfter = STALE_AFTER_SECONDS,
}) {
  if (!hasData) return "UNAVAILABLE";
  if (failing) return "DEGRADED";
  if (stale || (Number.isFinite(ageSeconds) && ageSeconds > staleAfter)) return "STALE";
  if (cached) return "CACHED";
  return "LIVE";
}

export function formatAge(seconds) {
  if (!Number.isFinite(seconds)) return "";
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
  return `${Math.floor(seconds / 3600)}h`;
}

export function StatusChip({ status, age, title }) {
  return <span className="cp-status" data-status={status.toLowerCase()} title={title}>
    {status}{Number.isFinite(age) && status !== "UNAVAILABLE" ? ` ${formatAge(age)}` : ""}
  </span>;
}

const UNAVAILABLE_SNAPSHOT_STATES = new Set(["unavailable", "not_connected", "disconnected", "error"]);

export function CoinMark({ symbol, src }) {
  const [failed, setFailed] = useState(null);
  return <span className="desk-coin" aria-hidden="true">
    {src && src !== failed
      ? <img src={src} alt="" onError={() => setFailed(src)} />
      : symbol?.slice(0, 2)}
  </span>;
}

function Regime({ market, symbol }) {
  const row = market?.quotes?.[symbol] ?? market?.quotes?.[symbol + "-USD"]
    ?? market?.latest_by_symbol?.[symbol] ?? market?.latest_by_symbol?.[symbol + "-USD"];
  const change = row?.pct_24h ?? row?.change_24h_pct;
  const label = row?.regime?.label ?? row?.regime ?? liveLabelWords(row?.live_label);
  const direction = change > 0 ? "Up" : change < 0 ? "Down" : "Flat";
  return <span className="desk-regime" data-up={change > 0}>
    {symbol} {typeof label === "string" ? label : change == null ? "—" : direction}
    {change != null && ` (${Number(change).toFixed(1)}%)`}
  </span>;
}

export function Telemetry({ market, snapshot, brief, controls, onChange, failing = false }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => { setNow(Date.now()); }, [snapshot]);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const data = market?.data ?? market;
  const collectors = data?.collectors ?? snapshot?.collectors;
  // Anchor the server's cache age to receipt, independent of the brief poll.
  const asOf = useMemo(() => {
    if (Number.isFinite(snapshot?.age_seconds)) return Date.now() - snapshot.age_seconds * 1000;
    return snapshot?.generated_ts * 1000 || Date.parse(snapshot?.updated_at);
  }, [snapshot]);
  const ts = asOf || brief?.snapshot?.created_ts * 1000;
  const age = ts ? Math.max(0, Math.floor((now - ts) / 1000)) : null;
  // Every /api/portfolio/intel answer carries age_seconds (0 when just
  // built); "background" is the server saying it answered from a saved copy.
  const status = feedStatus({
    hasData: age != null && !UNAVAILABLE_SNAPSHOT_STATES.has(String(snapshot?.status || "").toLowerCase()),
    ageSeconds: age,
    cached: snapshot?.cache === "background",
    stale: snapshot?.status === "stale",
    failing,
  });
  // Held prices come with the brief every few seconds, balances only with a
  // Coinbase sync. One chip for both used to show the balances' age as "STALE".
  const freshness = brief?.freshness;
  const received = useMemo(() => Date.now(), [freshness]);
  const agedSince = (seconds) => (Number.isFinite(seconds)
    ? seconds + Math.max(0, Math.floor((now - received) / 1000)) : null);
  const priceAge = agedSince(freshness?.price_feed_age_seconds);
  const paused = controls?.until > now;
  return <div className="desk-strip" aria-label="Market telemetry">
    <Regime market={data} symbol="BTC" /><Regime market={data} symbol="ETH" />
    <span title="Collector status">Mac {collectors?.mac?.status ?? "—"} · PC {collectors?.pc?.status ?? "—"}</span>
    {freshness && <span className="desk-clock">Prices <StatusChip age={priceAge}
      status={feedStatus({
        hasData: priceAge !== null, ageSeconds: priceAge, staleAfter: PRICE_STALE_AFTER_SECONDS,
        stale: freshness.price_feed_stale === true, failing: brief.offline === true,
      })} title="Your coins' newest live price" /></span>}
    <span className="desk-clock">{freshness && "Balances "}<StatusChip status={status} age={age}
      title={status === "DEGRADED" ? "The latest refresh failed; showing the last good answer" : undefined} /></span>
    {freshness?.brief_stale && <span className="desk-clock">Levels <StatusChip status="STALE" age={agedSince(freshness.brief_age_seconds)}
      title="The half-hourly stop and trim levels are late" /></span>}
    {controls && <><button aria-pressed={controls.quiet} title="Portfolio summary only. Telegram delivery is unchanged."
      onClick={() => onChange({ ...controls, quiet: !controls.quiet })}>Alert mode · {controls.quiet ? "Urgent" : "Standard"}</button>
    <button aria-pressed={paused} title="Snooze the Portfolio summary only"
      onClick={() => onChange({ ...controls, until: paused ? 0 : Date.now() + 14400000 })}>{paused ? "Resume" : "Snooze 4h"}</button></>}
  </div>;
}

const DeskContext = createContext(null);
const initialControls = { quiet: false, until: 0 };

export function DeskProvider({ children }) {
  const state = useState(initialControls);
  return <DeskContext.Provider value={state}>{children}</DeskContext.Provider>;
}

export function useDeskControls() {
  const local = useState(initialControls);
  return useContext(DeskContext) ?? local;
}
