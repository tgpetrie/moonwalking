import { createContext, useContext, useEffect, useMemo, useState } from "react";
import "../styles/desk.css";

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
  const label = row?.regime?.label ?? row?.regime ?? row?.live_label;
  const direction = change > 0 ? "Up" : change < 0 ? "Down" : "Flat";
  return <span className="desk-regime" data-up={change > 0}>
    {symbol} {typeof label === "string" ? label : change == null ? "—" : direction}
    {change != null && ` (${Number(change).toFixed(1)}%)`}
  </span>;
}

export function Telemetry({ market, snapshot, brief, controls, onChange }) {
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
  const cached = snapshot?.cache === "background" || snapshot?.status === "stale" || brief?.freshness?.stale;
  const live = !cached && age != null && (snapshot?.status === "live" || brief?.freshness?.stale === false);
  const paused = controls?.until > now;
  return <div className="desk-strip" aria-label="Market telemetry">
    <Regime market={data} symbol="BTC" /><Regime market={data} symbol="ETH" />
    <span title="Collector status">Mac {collectors?.mac?.status ?? "—"} · PC {collectors?.pc?.status ?? "—"}</span>
    <span>{live ? "LIVE" : age == null ? "Snapshot —" : "Cached"} {age != null && (age < 60 ? age + "s" : Math.floor(age / 60) + "m")}</span>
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
