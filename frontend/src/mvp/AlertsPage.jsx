import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { useOpenCoin } from "./CoinDetail.jsx";
import { PAGE_STATUS, judgeAlerts, lastFired, needAction } from "./alertStatus.js";
import { BRIEF_OFFLINE_AFTER_MS, heldFromBrief } from "./heldPosition.js";
import { fetchHoldingsBrief, fetchPastAlerts } from "./portfolioApi.js";
import PhoneLimits from "./PhoneLimits.jsx";
import { unitPrice } from "./portfolioFormat.js";
import { clockTime, dayName, formatMove, moveTone } from "../utils/outcomeFormat.js";
import "../styles/alerts-page.css";

// Alerts on held coins: the one that needs action first, then what is still
// true, then the last 7 days with the price when each fired and an hour later.

const REFRESH_MS = 30_000;
// Prices usually arrive with the alerts. Past this, the alerts show without them.
const PRICES_WAIT_MS = 3_000;
const LINES_AT_ONCE = 40;
const CHOICE_KEY = "mw_alerts_choice";

const only = (...kinds) => (kind) => kinds.includes(kind);
// Heavy volume on its own was followed by nothing unusual, so it waits until asked for.
const VIEWS = [
  { key: "main", label: "All but heavy volume", has: (kind) => kind !== "volume_spike" },
  { key: "stops", label: "Stops and support", has: only("stop_hit", "near_stop", "support_broken", "support_held") },
  { key: "profit", label: "Take-profit levels", has: only("trim_hit", "near_trim") },
  { key: "moves", label: "Fast moves", has: only("sharp_rise", "sharp_drop") },
  { key: "halted", label: "Coins that can't be sold", has: only("pair_halted") },
  { key: "volume", label: "Heavy volume", has: only("volume_spike") },
  { key: "all", label: "Everything", has: () => true },
];

const FILTERS = [
  { key: "all", label: "All", empty: "No alerts in the last 7 days." },
  { key: "act", label: "Needs attention" },
  { key: "watch", label: "Watch", empty: "Nothing to watch right now." },
  { key: "resolved", label: "Resolved", empty: "Nothing resolved in the last 7 days." },
];

// Every order rests on what fired and when, never on a live price, so a refresh
// moves a row only when its status changes.
const OPEN = { act: 0, watch: 1 };
const SIZE = { large: 0, medium: 1, small: 2 };
const isOpen = (line) => line.status in OPEN;
const newest = (a, b) => b.ts - a.ts || a.symbol.localeCompare(b.symbol) || a.kind.localeCompare(b.kind);
const urgency = (line) => OPEN[line.status] ?? 2;
const size = (line) => (isOpen(line) ? SIZE[line.tier] ?? 3 : 0);
const moved = (line) => (line.move_pct === null ? -1 : Math.abs(line.move_pct));
const SORTS = {
  urgent: { label: "Most urgent", by: (a, b) => urgency(a) - urgency(b) || size(a) - size(b) || newest(a, b) },
  newest: { label: "Newest", by: newest },
  biggest: { label: "Biggest move in the hour after", by: (a, b) => moved(b) - moved(a) || newest(a, b) },
  coin: { label: "Coin", by: (a, b) => a.symbol.localeCompare(b.symbol) || newest(a, b) },
};

// A coin sitting at its stop or take-profit level fires again every hour. That
// is one story, so it shows once a day: counted, with the first time and price.
// `last_ts` keeps the latest time, which decides what the newest alert is.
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
      first.last_ts = lastFired(alert);
      first.small = first.small && alert.small;
    } else {
      const line = { ...alert };
      if (key) seen.set(key, line);
      lines.push(line);
    }
  }
  return lines.reverse();
}

export function linesFor(alerts, { status = "all", view = "main", small = false, sort = "urgent" } = {}) {
  const { has } = VIEWS.find((item) => item.key === view);
  return alerts
    .filter((line) => (small || !line.small) && has(line.kind) && (status === "all" || line.status === status))
    .sort(SORTS[sort].by);
}

const FIRST_CHOICE = { status: "all", sort: "urgent", view: "main", small: false };

/** What was last chosen in this tab, so a reload opens on the same list. */
function savedChoice() {
  let saved = {};
  try { saved = JSON.parse(window.sessionStorage.getItem(CHOICE_KEY)) ?? {}; } catch { /* Start fresh. */ }
  return {
    status: FILTERS.some((item) => item.key === saved.status) ? saved.status : FIRST_CHOICE.status,
    sort: Object.hasOwn(SORTS, saved.sort) ? saved.sort : FIRST_CHOICE.sort,
    view: VIEWS.some((item) => item.key === saved.view) ? saved.view : FIRST_CHOICE.view,
    small: saved.small === true,
  };
}

const sentence = (words) => words.charAt(0).toUpperCase() + words.slice(1);
const stamp = (line) => `${dayName(line.ts)}, ${clockTime(line.ts)}`;
const Move = ({ pct }) => <b className="mw-alerts__move" data-tone={moveTone(pct)}>{formatMove(pct)}</b>;

/** The price when it fired, then the price now (`live`) or an hour later. */
function Prices({ line, live, now }) {
  const later = live ? line.price_now : line.price_after;
  const pct = !live ? line.move_pct : later !== null && line.price > 0 ? (later / line.price - 1) * 100 : null;
  // The later price is taken a few seconds after the hour: wait for it before calling it missing.
  const due = !live && now < line.ts + 3690;
  const missing = live ? "no fresh price" : due ? `in ${Math.max(1, Math.ceil((line.ts + 3600 - now) / 60))} min` : "not recorded";
  return (
    <span className="mw-alerts__prices">
      <span className="mw-alerts__then"><span className="mw-alerts__label">Then </span>{line.price === null ? "no price" : unitPrice(line.price)}</span>
      <span className="mw-alerts__arrow" aria-hidden="true">→</span>
      <span className="mw-alerts__later">
        <span className="mw-alerts__label">{live ? "Now " : "1h later "}</span>
        {later === null ? <span className="is-none">{missing}</span> : unitPrice(later)}
      </span>
      {later !== null && pct !== null ? <Move pct={pct} /> : <span className="mw-alerts__move" />}
    </span>
  );
}

function Line({ line, live, dated, now, onOpen }) {
  const old = !isOpen(line) && dayName(line.ts) !== "Today";
  return (
    <li>
      <button type="button" className="mw-alerts__line" data-status={line.status} data-old={old || undefined}
        aria-haspopup="dialog" onClick={() => onOpen(line.symbol)}>
        <span className="mw-alerts__status">{PAGE_STATUS[line.status]}</span>
        <strong>{line.symbol}</strong>
        <span className="mw-alerts__words">
          {sentence(line.words)}
          {line.count > 1 ? <small>{line.count} times</small> : null}
          {line.note ? <small>{line.note}</small> : null}
        </span>
        <time dateTime={new Date(line.ts * 1000).toISOString()}>{dated ? stamp(line) : clockTime(line.ts)}</time>
        <Prices line={line} live={live} now={now} />
      </button>
    </li>
  );
}

const listed = (names) => new Intl.ListFormat("en-US").format(names.length > 4 ? [...names.slice(0, 3), `${names.length - 3} more`] : names);

/** The loudest thing on the page: the alert that needs action, or `calm` when none does. */
function Top({ line, calm, doubt, now, onOpen }) {
  if (!line) {
    return (
      <div className="mw-alerts__top">
        <p className="mw-alerts__calm">{calm}</p>
        {doubt ? <p className="mw-alerts__quiet">{doubt}</p> : null}
      </div>
    );
  }
  return (
    <button type="button" className="mw-alerts__top" data-status="act" aria-haspopup="dialog" onClick={() => onOpen(line.symbol)}>
      <span className="mw-alerts__status">{PAGE_STATUS.act}</span>
      <span className="mw-alerts__headline"><strong>{line.symbol}</strong> {sentence(line.words)}</span>
      <span className="mw-alerts__facts">
        <time dateTime={new Date(line.ts * 1000).toISOString()}>{stamp(line)}</time>
        <Prices line={line} live now={now} />
      </span>
    </button>
  );
}

/** Lines under their headings. `live` headings compare with the price now. */
function groupsFor(lines, { sort, status }, top) {
  const groups = [];
  for (const line of lines) {
    const active = sort === "urgent" && isOpen(line);
    const live = active || (sort !== "biggest" && status in OPEN);
    const name = active ? (top ? "Also active" : "Active now") : sort === "coin" ? line.symbol : sort === "biggest" ? SORTS.biggest.label : dayName(line.ts);
    const dated = active || sort === "coin" || sort === "biggest";
    if (groups.at(-1)?.name !== name) groups.push({ name, live, dated, lines: [], first: groups.at(-1)?.live !== live });
    groups.at(-1).lines.push(line);
  }
  return groups;
}

const LOADING = { status: "loading", alerts: [], brief: null, asked: 0, briefAt: 0, ahead: 0, now: 0, offline: true };
// Kept apart from loading, so a request that hangs still lets the prices grow old.
const aged = (kept, at) => ({ ...kept, now: at / 1000 + kept.ahead, offline: at - kept.briefAt > BRIEF_OFFLINE_AFTER_MS });

export default function AlertsPage() {
  const openCoin = useOpenCoin();
  const [state, setState] = useState(LOADING);
  const [choice, setChoice] = useState(savedChoice);
  const [shown, setShown] = useState(LINES_AT_ONCE);

  const load = useCallback(async () => {
    const asked = Date.now();
    // Each answer counts by itself: prices that never come must not hold up the alerts.
    const prices = fetchHoldingsBrief().then((brief) => setState((kept) => (
      asked < kept.briefAt ? kept : aged({ ...kept, brief, briefAt: asked }, Date.now())
    )), () => { /* The old prices stay, and grow old. */ });
    const past = await fetchPastAlerts().then(
      (answer) => ({ alerts: answer.alerts || [], ahead: answer.server_now ? answer.server_now - Date.now() / 1000 : 0 }),
      (error) => ({ error }),
    );
    if (!past.error) await Promise.race([prices, new Promise((done) => { window.setTimeout(done, PRICES_WAIT_MS); })]);
    setState((kept) => {
      if (asked < kept.asked) return kept;
      if ([401, 403].includes(past.error?.status)) return { ...LOADING, status: "locked" };
      // A failed refresh keeps the lines already on screen.
      if (past.error) return kept.status === "ready" ? aged({ ...kept, asked }, Date.now()) : { ...LOADING, status: "failed" };
      return aged({ ...kept, status: "ready", asked, ...past }, Date.now());
    });
  }, []);

  useEffect(() => {
    load();
    const age = () => setState((kept) => (kept.status === "ready" ? aged(kept, Date.now()) : kept));
    // Back on this tab: a quick answer shows no flicker, a slow one must not leave old prices up.
    const look = () => { if (!document.hidden) { load(); window.setTimeout(age, 3000); } };
    const timer = window.setInterval(() => { if (!document.hidden) { age(); load(); } }, REFRESH_MS);
    document.addEventListener("visibilitychange", look);
    return () => { window.clearInterval(timer); document.removeEventListener("visibilitychange", look); };
  }, [load]);

  useEffect(() => {
    try { window.sessionStorage.setItem(CHOICE_KEY, JSON.stringify(choice)); } catch { /* It holds until the page closes. */ }
  }, [choice]);
  const choose = (change) => {
    setChoice((kept) => ({ ...kept, ...change }));
    setShown(LINES_AT_ONCE);
  };

  const { alerts, brief, offline, now } = state;
  const folded = useMemo(() => foldByDay(alerts), [alerts]);
  const held = useMemo(() => heldFromBrief(brief && { ...brief, offline }), [brief, offline]);
  const judged = useMemo(() => judgeAlerts(folded, held, now), [folded, held, now]);
  const onOpen = (symbol) => openCoin?.(symbol, { source: "alerts", symbol });

  const { status, sort, view, small } = choice;
  const count = (change) => linesFor(judged, { ...choice, ...change }).length;
  const coins = (lines) => [...new Set(lines.map((line) => line.symbol))].sort();

  // The top of the page looks at every kind of alert, whatever is filtered below.
  const act = linesFor(judged, { status: "act", view: "all", small: true });
  const top = act.find((line) => small || !line.small) ?? null;
  const atStop = needAction(held);
  const smallAtStop = small ? 0 : atStop.filter((coin) => coin.tier === "small").length;
  const older = coins(atStop.filter((coin) => (small || coin.tier !== "small") && !act.some((line) => line.symbol === coin.symbol)));
  // A stop nobody can check is not the same as nothing to do.
  const unchecked = coins(linesFor(judged, { status: "unknown", view: "stops", small }));
  const doubt = !held || offline ? "There is no fresh price to check your alerts against. This page keeps trying."
    : unchecked.length ? `The stop on ${listed(unchecked)} can't be checked right now.` : null;
  const calm = doubt ? "Can't tell right now" : older.length ? "No new alert needs you" : "Nothing needs you right now";

  const matching = linesFor(judged, choice);
  // The top alert is already on screen, right above this list.
  const lines = sort === "urgent" ? matching.filter((line) => line !== top) : matching;
  const groups = groupsFor(lines.slice(0, shown), choice, top);
  const smallCount = count({ small: true }) - count({ small: false });
  const heavyCount = view === "main" ? count({ view: "volume" }) : 0;
  const hidden = [view === "main" && "heavy volume", !small && "small positions"].filter(Boolean);
  const kind = ["main", "all"].includes(view) ? "" : `Only ${VIEWS.find((item) => item.key === view).label.toLowerCase()}. `;
  const waysBack = [
    (status !== "all" || view !== "main") && ["Show all alerts", { status: "all", view: "main" }],
    smallCount > 0 && [`Show ${smallCount} on small positions`, { small: true }],
    heavyCount > 0 && [`Show ${heavyCount} for heavy volume`, { view: "volume" }],
  ].filter(Boolean);

  return (
    <div className="mw-alerts">
      <header className="mw-alerts__head">
        <p className="mw-eyebrow">Your coins</p>
        <h1>Alerts</h1>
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
          <Top line={top} calm={calm} doubt={doubt} now={now} onOpen={onOpen} />
          {older.length ? (
            <p className="mw-alerts__quiet">
              At a suggested stop, with no alert in the last 7 days:{" "}
              {older.map((symbol, at) => (
                <Fragment key={symbol}>
                  {at ? ", " : ""}
                  <button type="button" className="mw-alerts__link" aria-haspopup="dialog" onClick={() => onOpen(symbol)}>{symbol}</button>
                </Fragment>
              ))}
            </p>
          ) : null}
          {smallAtStop ? (
            <p className="mw-alerts__quiet">
              {smallAtStop === 1 ? "1 small position is" : `${smallAtStop} small positions are`} at a suggested stop{top ? " too" : ""}.{" "}
              <button type="button" className="mw-alerts__link" onClick={() => choose({ small: true })}>Show small positions</button>
            </p>
          ) : null}
          {top && doubt ? <p className="mw-alerts__quiet">{doubt}</p> : null}

          <div className="mw-alerts__bar">
            <div className="bh-utabs mw-alerts__filters" role="group" aria-label="Show alerts">
              {FILTERS.map((item) => (
                <button key={item.key} type="button" aria-pressed={status === item.key} onClick={() => choose({ status: item.key })}>
                  {item.label} <span>{count({ status: item.key })}</span>
                </button>
              ))}
            </div>
            <label className="mw-alerts__sort">
              Sort
              <select value={sort} onChange={(event) => choose({ sort: event.target.value })}>
                {Object.entries(SORTS).map(([key, item]) => <option key={key} value={key}>{item.label}</option>)}
              </select>
            </label>
          </div>

          <details className="mw-alerts__more">
            <summary>More filters <small>{kind}{hidden.length ? `Hidden: ${hidden.join(", ")}` : ""}</small></summary>
            <div>
              <label>
                Kind of alert
                <select value={view} onChange={(event) => choose({ view: event.target.value })}>
                  {VIEWS.map((item) => <option key={item.key} value={item.key}>{item.label} ({count({ view: item.key })})</option>)}
                </select>
              </label>
              <label>
                <input type="checkbox" checked={small} onChange={(event) => choose({ small: event.target.checked })} />
                Small positions ({smallCount})
              </label>
            </div>
          </details>

          <PhoneLimits />

          {lines.length ? (
            <div className="mw-alerts__list">
              {groups.map((group) => (
                <section key={group.name} aria-label={group.name}>
                  <div className="mw-alerts__heading">
                    <h2>{group.name}</h2>
                    {group.first ? <span aria-hidden="true">Price then</span> : null}
                    {group.first ? <span aria-hidden="true">{group.live ? "Price now" : "An hour later"}</span> : null}
                  </div>
                  <ul>
                    {group.lines.map((line) => (
                      <Line key={`${line.symbol}-${line.kind}-${line.ts}`} line={line} live={group.live} dated={group.dated} now={now} onOpen={onOpen} />
                    ))}
                  </ul>
                </section>
              ))}
              {lines.length > shown ? (
                <button type="button" className="mw-button mw-button--ghost" onClick={() => setShown(shown + LINES_AT_ONCE)}>
                  Show more ({lines.length - shown} left)
                </button>
              ) : null}
            </div>
          ) : matching.length ? <p className="mw-alerts__note">That is the only one.</p> : (
            <div className="mw-alerts__note">
              <p>{FILTERS.find((item) => item.key === status).empty ?? `${calm}.`}{kind ? ` ${kind}` : ""}</p>
              {waysBack.map(([label, change]) => (
                <button key={label} type="button" className="mw-alerts__link" onClick={() => choose(change)}>{label}</button>
              ))}
            </div>
          )}
        </>
      ) : null}
    </div>
  );
}
