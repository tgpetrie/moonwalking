import { useCallback, useEffect, useMemo, useState } from "react";
import { useOpenCoin } from "./CoinDetail.jsx";
import { fetchPastAlerts } from "./portfolioApi.js";
import { unitPrice } from "./portfolioFormat.js";
import { clockTime, dayName, formatMove, moveTone } from "../utils/outcomeFormat.js";
import "../styles/alerts-page.css";

// Past alerts on held coins, newest first: what fired, the price then and the
// price an hour later. No rate or tally: the reader sees each one as it went.

const REFRESH_MS = 60_000;
const LINES_AT_ONCE = 40;

// Heavy volume on its own was followed by nothing unusual, so it waits behind
// its own button and the page opens on jumps, drops and coins near a stop.
export const VIEWS = [
  { key: "moves", label: "Moves & near stop", kinds: ["sharp_rise", "sharp_drop", "near_stop", "support_broken", "support_held", "pair_halted"] },
  { key: "stops", label: "At suggested stop", kinds: ["stop_hit"] },
  { key: "profit", label: "Take profit", kinds: ["trim_hit", "near_trim"] },
  { key: "volume", label: "Heavy volume", kinds: ["volume_spike"] },
  { key: "all", label: "All", kinds: null },
];

// A coin sitting at its stop or take-profit level fires again every hour. That
// is one story, so it shows once a day: counted, with the first time and price.
const STATES = ["near_stop", "stop_hit", "trim_hit", "near_trim", "pair_halted"];

export function foldByDay(alerts) {
  const seen = new Map();
  const lines = [];
  // They arrive newest first; walk oldest first so the first firing leads.
  for (const alert of [...alerts].reverse()) {
    const key = STATES.includes(alert.kind) ? `${alert.symbol} ${alert.kind} ${new Date(alert.ts * 1000).toDateString()}` : null;
    const first = seen.get(key);
    if (first) {
      first.count += alert.count;
      first.small = first.small && alert.small;
    } else {
      const line = { ...alert };
      if (key) seen.set(key, line);
      lines.push(line);
    }
  }
  return lines.reverse();
}

export function linesFor(alerts, { view = "moves", small = false, sort = "newest" } = {}) {
  const kinds = VIEWS.find((item) => item.key === view)?.kinds;
  const lines = alerts.filter((line) => (small || !line.small) && (!kinds || kinds.includes(line.kind)));
  if (sort !== "biggest") return lines;
  const size = (line) => (line.move_pct === null ? -1 : Math.abs(line.move_pct));
  return [...lines].sort((a, b) => size(b) - size(a) || b.ts - a.ts);
}

const sentence = (words) => words.charAt(0).toUpperCase() + words.slice(1);

function Later({ line, now }) {
  if (line.price_after === null || line.move_pct === null) {
    // The later price is taken a few seconds after the hour: wait for it before calling it missing.
    const due = now < line.ts + 3690;
    return <span className="mw-alerts__later is-none">{due ? `in ${Math.max(1, Math.ceil((line.ts + 3600 - now) / 60))} min` : "not recorded"}</span>;
  }
  return (
    <span className="mw-alerts__later">
      <span>{unitPrice(line.price_after)}</span>
      <b data-tone={moveTone(line.move_pct)}>{formatMove(line.move_pct)}</b>
    </span>
  );
}

function Line({ line, now, dated, onOpen }) {
  const when = dated ? `${dayName(line.ts)}, ${clockTime(line.ts)}` : clockTime(line.ts);
  return (
    <li>
      <button type="button" className="mw-alerts__line" data-kind={line.kind} aria-haspopup="dialog" onClick={() => onOpen?.(line.symbol)}>
        <time dateTime={new Date(line.ts * 1000).toISOString()}>{when}</time>
        <strong>{line.symbol}</strong>
        <span className="mw-alerts__words">
          {sentence(line.words)}
          {line.count > 1 ? <small>{line.count} times</small> : null}
        </span>
        {/* Two columns on a wide screen, one "then → later" line on a phone. */}
        <span className="mw-alerts__prices">
          <span className="mw-alerts__then"><span className="mw-alerts__label">Price then </span>{unitPrice(line.price)}</span>
          <span className="mw-alerts__arrow" aria-hidden="true">→</span>
          <span className="mw-alerts__after"><span className="mw-alerts__label">An hour later </span><Later line={line} now={now} /></span>
        </span>
      </button>
    </li>
  );
}

export default function AlertsPage() {
  const openCoin = useOpenCoin();
  const [state, setState] = useState({ status: "loading", alerts: [], now: 0 });
  const [view, setView] = useState("moves");
  const [small, setSmall] = useState(false);
  const [sort, setSort] = useState("newest");
  const [shown, setShown] = useState(LINES_AT_ONCE);

  const load = useCallback(async () => {
    try {
      const answer = await fetchPastAlerts();
      setState({ status: "ready", alerts: answer.alerts || [], now: answer.server_now || Date.now() / 1000 });
    } catch (error) {
      const locked = error?.status === 401 || error?.status === 403;
      // A failed refresh keeps the lines already on screen.
      setState((held) => (held.status === "ready" && !locked ? held : { status: locked ? "locked" : "failed", alerts: [], now: 0 }));
    }
  }, []);

  useEffect(() => {
    load();
    const timer = window.setInterval(() => { if (!document.hidden) load(); }, REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  const choose = (setter) => (value) => { setter(value); setShown(LINES_AT_ONCE); };
  const chooseView = choose(setView);
  const folded = useMemo(() => foldByDay(state.alerts), [state.alerts]);
  const lines = linesFor(folded, { view, small, sort });
  // How many lines the small-positions button adds to the view that is open.
  const hidden = linesFor(folded, { view, small: true }).length - linesFor(folded, { view }).length;
  const dated = sort === "biggest";
  const groups = [];
  for (const line of lines.slice(0, shown)) {
    const name = dated ? "Biggest move in the hour after" : dayName(line.ts);
    if (groups.at(-1)?.name !== name) groups.push({ name, lines: [] });
    groups.at(-1).lines.push(line);
  }

  return (
    <div className="mw-alerts">
      <header className="mw-alerts__head">
        <p className="mw-eyebrow">Alerts on your coins</p>
        <h1>What happened after each alert</h1>
        <p>The last 7 days: the price when each one fired, and an hour later. Repeats are counted, not listed again.</p>
      </header>

      {state.status === "loading" ? <p className="mw-alerts__note" role="status">Loading alerts…</p> : null}
      {state.status === "locked" ? <p className="mw-alerts__note">Alerts on your coins are shown only to the portfolio owner.</p> : null}
      {state.status === "failed" ? (
        <p className="mw-alerts__note" role="alert">
          Could not load the alerts. <button type="button" className="mw-button mw-button--ghost" onClick={load}>Try again</button>
        </p>
      ) : null}

      {state.status === "ready" ? (
        <>
          <div className="mw-alerts__bar">
            <div className="mw-alerts__views" role="group" aria-label="Kind of alert">
              {VIEWS.map((item) => (
                <button key={item.key} type="button" aria-pressed={view === item.key} onClick={() => chooseView(item.key)}>
                  {item.label} <span>{linesFor(folded, { view: item.key, small }).length}</span>
                </button>
              ))}
            </div>
            <div className="mw-alerts__options">
              {hidden || small ? (
                <button type="button" aria-pressed={small} onClick={() => choose(setSmall)(!small)}>
                  Small positions <span>{hidden}</span>
                </button>
              ) : null}
              <label>
                Sort by
                <select value={sort} onChange={(event) => choose(setSort)(event.target.value)}>
                  <option value="newest">Newest</option>
                  <option value="biggest">Biggest move after</option>
                </select>
              </label>
            </div>
          </div>

          {lines.length ? (
            <div className="mw-alerts__list">
              <div className="mw-alerts__columns" aria-hidden="true">
                <span>Time</span><span>Coin</span><span>What happened</span><span>Price then</span><span>An hour later</span>
              </div>
              {groups.map((group) => (
                <section key={group.name} aria-label={group.name}>
                  <h2>{group.name}</h2>
                  <ul>
                    {group.lines.map((line) => (
                      <Line key={`${line.symbol}-${line.kind}-${line.ts}`} line={line} now={state.now} dated={dated}
                        onOpen={(symbol) => openCoin?.(symbol, { source: "alerts", symbol })} />
                    ))}
                  </ul>
                </section>
              ))}
              {lines.length > shown ? (
                <button type="button" className="mw-button mw-button--ghost" onClick={() => setShown(shown + LINES_AT_ONCE)}>
                  Show more ({lines.length - shown} older)
                </button>
              ) : null}
            </div>
          ) : (
            <p className="mw-alerts__note">Nothing of this kind in the last 7 days.</p>
          )}
        </>
      ) : null}
    </div>
  );
}
