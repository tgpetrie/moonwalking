import { useEffect, useState } from "react";
import { CoinOpen } from "./CoinDetail.jsx";
import LevelPlaybook from "./LevelPlaybook.jsx";
import { getBackendBase } from "../config/api.js";
import { deriveAddZone, normalizeCleanZonePayload } from "./portfolioCockpit.js";
import { deriveProximityState } from "./portfolioRisk.js";

import { CoinMark } from "./Desk.jsx";
import { useCoinIconMap } from "../utils/coinIcons.js";

const money = (value) => value != null && Number.isFinite(Number(value)) ? `$${Number(value).toLocaleString("en-US", { notation: "compact", maximumFractionDigits: 2 })}` : "Unavailable";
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

export function CleanZoneRadar() {
  const [selected, setSelected] = useState(null);
  const [state, setState] = useState({ loading: true, rows: [], unavailable: false });
  useEffect(() => { let active = true; getJson("/api/clean-zone-springs?limit=12").then((payload) => { if (active) setState({ loading: false, rows: normalizeCleanZonePayload(payload), unavailable: false }); }).catch(() => { if (active) setState({ loading: false, rows: [], unavailable: true }); }); return () => { active = false; }; }, []);
  const [expanded, setExpanded] = useState(false);
  const rows = expanded ? state.rows : state.rows.slice(0, 3);
  const icons = useCoinIconMap(rows.map(row => row.symbol).filter(Boolean));
  return <section className="desk-shelf" aria-label="Clean-Zone Springs radar">
    <header><h2>Clean-Zone Springs</h2><span>15m · Coinbase Spot</span>
      {state.rows.length > 3 && <button onClick={() => setExpanded(!expanded)}>{expanded ? "Show less" : "View all (" + state.rows.length + ")"}</button>}
    </header>
    {state.loading ? <p>Scanning regulated spot setups…</p> : rows.length ? <div className="desk-cards">{rows.map((row, index) => {
    const symbol = row.symbol || row.product_id?.split("-")[0];
    const zone = row.buy_zone ?? row.suggested_buy_zone;
    const midpoint = zone?.low > 0 && Number(zone.high) >= Number(zone.low) ? (Number(zone.low) + Number(zone.high)) / 2 : null;
    return <article key={row.product_id || symbol}>
      <div className="desk-asset"><CoinOpen symbol={symbol} source="clean_zone_springs" mark><CoinMark symbol={symbol} src={icons.get(symbol)} /></CoinOpen>
        <strong><CoinOpen symbol={symbol} source="clean_zone_springs">{symbol}</CoinOpen></strong> {row.setup_type || (row.type === "retest" ? "Uptrend Retest" : "Support Spring")}</div>
      <p>Buy zone <strong>{midpoint ? price(zone.low) + "–" + price(zone.high) : "—"}</strong></p>
      <p>Stop {price(row.invalidation_stop ?? row.stop)} · Target {price(row.trim_1 ?? row.target)}</p>
      <p>{row.touches ?? row.support_touches ?? "—"} touches · 24h {money(row.volume_24h_usd)}</p>
      {midpoint && <button type="button" onClick={() => setSelected(selected === index ? null : index)}>{selected === index ? "Close preview" : "Preview buy at zone midpoint"}</button>}
      {selected === index && midpoint && <LevelPlaybook addOnly holding={{ symbol, quantity: 0, price_usd: midpoint, base_increment: row.base_increment, price_increment: row.price_increment, risk_levels: { support_low: zone.low, support_high: zone.high } }} />}
      </article>; })}</div> : <p className="mw-portfolio-empty-copy">{state.unavailable ? "Clean-Zone Springs is not available yet; the radar will appear when the backend scanner is deployed." : "No regulated clean-zone setups are available right now."}</p>}</section>;
}

export function HoldingAddZoneLine({ holding }) {
  const state = holding.proximity_state || deriveProximityState(holding);
  return <div className="mw-holding-add-zone"><AddZoneReadout holding={{ ...holding, proximity_state: state }} /></div>;
}
