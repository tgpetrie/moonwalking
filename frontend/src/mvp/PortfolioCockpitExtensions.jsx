import { useEffect, useMemo, useState } from "react";
import PaperPlanBuilder from "./PaperPlanBuilder.jsx";
import { getBackendBase } from "../config/api.js";
import { deriveAddZone, fallbackAlerts, normalizeCleanZonePayload } from "./portfolioCockpit.js";
import { deriveProximityState } from "./portfolioRisk.js";

const STORAGE_KEY = "bhabit.portfolio-alert-controls";
const money = (value) => value != null && Number.isFinite(Number(value)) ? `$${Number(value).toFixed(2)}` : "Unavailable";
const price = (value) => value != null && Number.isFinite(Number(value)) ? Number(value).toLocaleString("en-US", { maximumSignificantDigits: 10 }) : "Unavailable";

async function getJson(path) {
  const response = await fetch(`${getBackendBase()}${path}`, { credentials: "include", headers: { Accept: "application/json" } });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

export function AddZoneReadout({ holding, compact = false }) {
  const zone = deriveAddZone(holding);
  return <span className={`mw-add-zone is-${zone.status}`} title={`Proximity: ${zone.state}`}>{compact ? zone.status === "clean" ? "Clean add zone" : zone.label : zone.label}</span>;
}

export function RecentAlertsControls({ holdings, briefAlerts }) {
  const [open, setOpen] = useState(false);
  const [alerts, setAlerts] = useState(() => fallbackAlerts(holdings));
  const [controls, setControls] = useState(() => { try { return JSON.parse(window.localStorage.getItem(STORAGE_KEY) || '{"cadence":"standard","snoozed":{}}'); } catch { return { cadence: "standard", snoozed: {} }; } });
  useEffect(() => {
    let active = true;
    getJson("/api/alerts/recent?limit=8").then((payload) => { if (active) setAlerts(Array.isArray(payload?.alerts ?? payload?.recent) && (payload.alerts ?? payload.recent).length ? (payload.alerts ?? payload.recent) : fallbackAlerts(holdings)); }).catch(() => { if (active) setAlerts(fallbackAlerts(holdings)); });
    return () => { active = false; };
  }, [holdings]);
  const save = (next) => { setControls(next); window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next)); };
  const stream = briefAlerts?.length ? briefAlerts.map(row => ({ ...row, title: row.text, created_at: row.ts })) : alerts;
  const visible = stream.filter((alert) => !controls.snoozed?.[String(alert.symbol || "").toUpperCase()] || Date.now() > controls.snoozed[String(alert.symbol).toUpperCase()]);
  return <section className="mw-panel mw-alert-strip" aria-label="Recent alerts and controls"><div className="mw-alert-strip__header"><div><p className="mw-eyebrow">One-peek cockpit</p><h2>Recent Alerts &amp; Controls</h2></div><div className="mw-alert-strip__actions"><select aria-label="Alert cadence" value={controls.cadence} onChange={(event) => save({ ...controls, cadence: event.target.value })}><option value="quiet">Quiet: Digest + Stops</option><option value="standard">Standard: State Changes</option></select><button type="button" className="mw-button mw-button--ghost" onClick={() => setOpen((value) => !value)}>{open ? "Hide" : "Peek"}</button></div></div>{open ? <div className="mw-alert-strip__body"><div className="mw-alert-strip__list">{visible.length ? visible.slice(0, 8).map((alert) => <div className="mw-alert-strip__item" key={alert.id || `${alert.symbol}-${alert.created_at}`}><div><strong>{alert.symbol || "Market"}</strong><span>{alert.title || alert.message || "Recent alert"}</span></div>{alert.symbol ? <button type="button" onClick={() => save({ ...controls, snoozed: { ...controls.snoozed, [String(alert.symbol).toUpperCase()]: Date.now() + 4 * 60 * 60 * 1000 } })}>Snooze 4h</button> : null}</div>) : <p>No recent alerts. Proximity fallback is quiet.</p>}</div><p className="mw-alert-strip__note">Controls are saved locally until backend alert preferences are wired.</p></div> : <p className="mw-alert-strip__summary">{visible.length} visible alert{visible.length === 1 ? "" : "s"} · {controls.cadence === "quiet" ? "Digest + Stops" : "State Changes"}</p>}</section>;
}

export function CleanZoneRadar() {
  const [selected, setSelected] = useState(null);
  const [state, setState] = useState({ loading: true, rows: [], unavailable: false });
  useEffect(() => { let active = true; getJson("/api/clean-zone-springs?limit=12").then((payload) => { if (active) setState({ loading: false, rows: normalizeCleanZonePayload(payload), unavailable: false }); }).catch(() => { if (active) setState({ loading: false, rows: [], unavailable: true }); }); return () => { active = false; }; }, []);
  return <section className="mw-panel mw-clean-zone" aria-label="Clean-Zone Springs radar"><div className="mw-clean-zone__header"><div><p className="mw-eyebrow">Regulated non-watchlist radar</p><h2>Clean-Zone Springs</h2></div><span className="mw-regulated-badge">Regulated Coinbase Spot</span></div>{state.loading ? <p className="mw-portfolio-empty-copy">Scanning regulated spot setups…</p> : state.rows.length ? <div className="mw-clean-zone__grid">{state.rows.map((row, index) => {
    const zone = row.buy_zone ?? row.suggested_buy_zone;
    const midpoint = zone?.low > 0 && Number(zone.high) >= Number(zone.low) ? (Number(zone.low) + Number(zone.high)) / 2 : null;
    return <article className="mw-clean-zone__card" key={row.symbol || row.product_id || index}><div className="mw-clean-zone__card-top"><strong>{row.symbol || row.product_id?.replace(/-USD$/, "")}</strong><span>{row.setup_type || (row.type === "retest" ? "Uptrend Retest" : "Support Spring")}</span></div><p>Suggested Buy Zone <strong>{row.buy_zone || row.suggested_buy_zone ? `${price(row.buy_zone?.low ?? row.suggested_buy_zone?.low)}–${price(row.buy_zone?.high ?? row.suggested_buy_zone?.high)}` : "Unavailable"}</strong></p><p>Invalidation Stop <strong>{price(row.invalidation_stop ?? row.stop)}</strong></p><p>Touches <strong>{row.touches ?? row.support_touches ?? "Unavailable"}</strong> · R:R <strong>{row.reward_risk ?? "Unavailable"}</strong></p><p>24h volume {money(row.volume_24h_usd)} · spread {row.spread_bps == null ? "Unavailable" : `${row.spread_bps} bps`}</p>{midpoint && <button className="mw-button mw-button--ghost" type="button" onClick={() => setSelected(selected === index ? null : index)}>{selected === index ? "Close preview" : "Preview buy at zone midpoint"}</button>}
      {selected === index && midpoint && <PaperPlanBuilder buyOnly holding={{ symbol: row.symbol ?? row.product_id, quantity: 0, base_increment: row.base_increment, price_increment: row.price_increment }} levels={{ current: midpoint }} />}
      </article>; })}</div> : <p className="mw-portfolio-empty-copy">{state.unavailable ? "Clean-Zone Springs is not available yet; the radar will appear when the backend scanner is deployed." : "No regulated clean-zone setups are available right now."}</p>}</section>;
}

export function HoldingAddZoneLine({ holding }) {
  const state = holding.proximity_state || deriveProximityState(holding);
  return <div className="mw-holding-add-zone"><AddZoneReadout holding={{ ...holding, proximity_state: state }} /></div>;
}
