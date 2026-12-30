import { useCallback, useEffect, useMemo, useState } from "react";
import { fetchScorecardAlerts } from "./portfolioApi.js";
import { KINDS, ENOUGH_ALERTS, ENOUGH_DAYS, scoreKinds } from "./scorecardTally.js";
import { formatMove, moveTone } from "../utils/outcomeFormat.js";
import "../styles/alert-scorecard.css";

// What each kind of alert on the owner's coins was followed by. Past hours,
// not a forecast: a kind gets a lean only when it stands apart from an
// ordinary hour for the same coins.

const DAYS = 14;
const WAIT_MS = 5_000;
const REFRESH_MS = 300_000;

const percent = (share) => `${Math.round(share * 100)}%`;
const size = (pct) => `${pct.toFixed(2)}%`;

function verdictOf(row) {
  if (row.lean === "waiting") return "Comparing…";
  if (row.lean === "none") return "No lean either way";
  return KINDS[row.kind][row.lean];
}

function Row({ row }) {
  return (
    <li className="mw-score__row" data-lean={row.lean}>
      <div className="mw-score__kind">
        <h2>{KINDS[row.kind].name}</h2>
        <p>{row.count === 1 ? "1 alert" : `${row.count} alerts`}</p>
      </div>
      <p className="mw-score__verdict">
        {verdictOf(row)}
        {row.bigger ? <small>Swings {row.bigger.toFixed(1)}× an ordinary hour</small> : null}
      </p>
      <dl className="mw-score__numbers">
        <div>
          <dt>Higher an hour later</dt>
          <dd>
            {row.share === null ? "—" : percent(row.share)}
            <small>{row.usualShare === null ? "" : `ordinary hour ${percent(row.usualShare)}`}</small>
          </dd>
        </div>
        <div>
          <dt>Typical move</dt>
          <dd>
            <b data-tone={moveTone(row.move)}>{formatMove(row.move)}</b>
            <small>{row.usualSize === null ? "" : `ordinary swing ${size(row.usualSize)}`}</small>
          </dd>
        </div>
      </dl>
    </li>
  );
}

export default function ScorecardPage() {
  const [state, setState] = useState({ status: "loading", alerts: [], usual: {}, waiting: 0 });

  const load = useCallback(async () => {
    try {
      const answer = await fetchScorecardAlerts(DAYS);
      setState({ status: "ready", alerts: answer.alerts || [], usual: answer.usual || {}, waiting: answer.waiting || 0 });
    } catch (error) {
      const locked = error?.status === 401 || error?.status === 403;
      // A failed refresh keeps the figures already on screen.
      setState((held) => (held.status === "ready" && !locked ? { ...held } : { status: locked ? "locked" : "failed", alerts: [], usual: {}, waiting: 0 }));
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  // Look again soon while ordinary hours are still being fetched, else rarely.
  useEffect(() => {
    if (state.status !== "ready") return undefined;
    const timer = window.setTimeout(() => { if (!document.hidden) load(); else setState((held) => ({ ...held })); }, state.waiting ? WAIT_MS : REFRESH_MS);
    return () => window.clearTimeout(timer);
  }, [state, load]);

  const rows = useMemo(() => scoreKinds(state.alerts, state.usual), [state.alerts, state.usual]);
  // Kinds with too little to judge are named in one line, not given a row each.
  const judged = rows.filter((row) => row.lean !== "few");
  const few = rows.filter((row) => row.lean === "few");

  return (
    <div className="mw-score">
      <header className="mw-score__head">
        <p className="mw-eyebrow">Scorecard</p>
        <h1>What tends to happen after each alert</h1>
        <p>Your coins, the last {DAYS} days: where the price was an hour after each alert, beside an ordinary hour for the same coins.</p>
      </header>

      {state.status === "loading" ? <p className="mw-score__note" role="status">Loading your alerts…</p> : null}
      {state.status === "locked" ? <p className="mw-score__note">The scorecard is built from alerts on the portfolio owner's coins, so only the owner sees it.</p> : null}
      {state.status === "failed" ? (
        <p className="mw-score__note" role="alert">
          Could not load the scorecard. <button type="button" className="mw-button mw-button--ghost" onClick={load}>Try again</button>
        </p>
      ) : null}

      {state.status === "ready" ? (
        <>
          {judged.length ? (
            <ul className="mw-score__list">{judged.map((row) => <Row key={row.kind} row={row} />)}</ul>
          ) : null}
          {!rows.length ? <p className="mw-score__note">No alerts with a price an hour later in the last {DAYS} days.</p> : null}
          {few.length ? (
            <p className="mw-score__few">
              <strong>Too few to say yet:</strong>{" "}
              {few.map((row) => `${KINDS[row.kind].name} (${row.count} on ${row.days} ${row.days === 1 ? "day" : "days"})`).join(", ")}.
            </p>
          ) : null}
          {state.waiting ? <p className="mw-score__note" role="status">Still getting ordinary hours for {state.waiting} {state.waiting === 1 ? "coin" : "coins"}…</p> : null}
          <p className="mw-score__note">
            A lean needs {ENOUGH_ALERTS} alerts over {ENOUGH_DAYS} days, and a gap from an ordinary hour wider than chance would likely give. It is what happened, not a promise. Repeats are counted once and very small positions are left out, as on <a href="/app/alerts">Alerts</a>.
          </p>
        </>
      ) : null}
    </div>
  );
}
