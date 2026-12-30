import React, { useEffect, useState } from 'react';
import { fetchData } from '../api';
import '../styles/coin-outcome-history.css';

/*
 * CoinOutcomeHistory
 * ------------------
 * "Track Record" in the Coin Dossier: one coin's recent signals, newest first,
 * and what the price did in the hour after each. It shows `recent_signals`
 * from GET /api/coin-history/<symbol> as sent. The moves are the price's own,
 * so a fall is negative even after a signal that pointed down.
 *
 * Nothing here says whether a signal was right: no rate, no tally, no tick or
 * cross. The server withholds success rates until there are matched control
 * coins to compare with, and a grade on each line could be counted into one.
 */

const REFRESH_MS = 60000;
const LINES_AT_ONCE = 20;

const CLOCK = new Intl.DateTimeFormat('en-US', { hour: 'numeric', minute: '2-digit' });

// "9:10 PM". Some browsers put a narrow no-break space before the PM.
const clockTime = (ts) => CLOCK.format(ts * 1000).replace(/\s/g, ' ');

const repeatTimes = ({ count, first_ts: firstTs, last_ts: lastTs }) => {
  const from = clockTime(firstTs);
  const to = clockTime(lastTs);
  if (from === to) return `${count} times at ${to}`;
  const sameHalf = from.slice(-2) === to.slice(-2);
  return `${count} times, ${sameHalf ? from.slice(0, -3) : from} to ${to}`;
};

const dayName = (ts) => {
  const day = new Date(ts * 1000);
  const today = new Date();
  const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
  if (day.toDateString() === today.toDateString()) return 'Today';
  if (day.toDateString() === yesterday.toDateString()) return 'Yesterday';
  return day.toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    ...(day.getFullYear() !== today.getFullYear() && { year: 'numeric' }),
  });
};

// The lines arrive in order: the running ones, then the rest, newest first.
const groupLines = (lines) => {
  const groups = [];
  for (const line of lines) {
    const name = line.running ? 'Still running' : dayName(line.first_ts);
    if (groups.at(-1)?.name !== name) groups.push({ name, running: line.running, lines: [] });
    groups.at(-1).lines.push(line);
  }
  return groups;
};

// Rounded before the sign is read, so a hair under zero isn't "-0.00%".
const roundMove = (pct) => Math.round(pct * 100) / 100;

const formatMove = (pct) => {
  const move = roundMove(pct);
  return `${move > 0 ? '+' : ''}${move.toFixed(2)}%`;
};

const moveTone = (pct) => {
  const move = roundMove(pct);
  if (move === 0) return 'flat';
  return move > 0 ? 'up' : 'down';
};

function Fact({ kind, label, tone, children }) {
  return (
    <span className={`coh-fact coh-fact--${kind}`} data-tone={tone}>
      <span className="coh-fact__label">{label}</span>{' '}
      <span className="coh-fact__value">{children}</span>
    </span>
  );
}

function SignalLine({ line, formatPlanPrice }) {
  const { running, words, count, first_ts: firstTs, price, move_pct: move } = line;
  const label = running ? 'So far' : 'Next hour';
  return (
    <li className="coh-line">
      <time className="coh-line__time" dateTime={new Date(firstTs * 1000).toISOString()}>
        {clockTime(firstTs)}
      </time>
      <div className="coh-line__signal">
        <span className="coh-line__words">{words}</span>
        {count > 1 && <span className="coh-line__repeats">{repeatTimes(line)}</span>}
      </div>
      <Fact kind="price" label="Price then">{formatPlanPrice(price)}</Fact>
      {move === null ? (
        <Fact kind="move" label={label} tone="none">{running ? 'no later price yet' : 'not recorded'}</Fact>
      ) : (
        <Fact kind="move" label={label} tone={moveTone(move)}>{formatMove(move)}</Fact>
      )}
      {!running && line.high_pct !== null && (
        <>
          <Fact kind="edge" label="Highest">{formatMove(line.high_pct)}</Fact>
          <Fact kind="edge" label="Lowest">{formatMove(line.low_pct)}</Fact>
        </>
      )}
    </li>
  );
}

function SignalGroup({ name, running, lines, formatPlanPrice }) {
  return (
    <>
      <div className="coh-group">
        <h4>{name}{running && <small>Less than an hour old</small>}</h4>
        {/* Column names for the wide layout. Each line carries its own too. */}
        <div className="coh-group__columns" aria-hidden="true">
          <span>Price then</span>
          <span>{running ? 'So far' : 'Next hour'}</span>
          {!running && <><span>Highest</span><span>Lowest</span></>}
        </div>
      </div>
      <ol className="coh-lines">
        {lines.map((line) => (
          <SignalLine key={`${line.first_ts}-${line.words}`} line={line} formatPlanPrice={formatPlanPrice} />
        ))}
      </ol>
    </>
  );
}

function HowItWorks({ data }) {
  return (
    <details className="coh-how">
      <summary>How this list works</summary>
      <p>
        {`A signal that repeats within the same ${data.market_period_minutes / 60} hours shares one line. The line follows the price from the first one.`}
      </p>
      <p>“Not recorded” means no price was read an hour later, for example while the server was off.</p>
      {data.measurement_status !== 'measured' && (
        <p>
          There are no success rates. A fair one needs similar coins without a signal to compare with,
          and {data.matched_controls_active ? 'those are still being collected' : 'none are being collected yet'}.
        </p>
      )}
    </details>
  );
}

function RecentSignals({ data, formatPlanPrice }) {
  const [shown, setShown] = useState(LINES_AT_ONCE);
  const lines = data.recent_signals;
  return (
    <>
      {groupLines(lines.slice(0, shown)).map((group) => (
        <SignalGroup key={group.name} {...group} formatPlanPrice={formatPlanPrice} />
      ))}
      {lines.length > shown ? (
        <button type="button" className="coh-more" onClick={() => setShown(shown + LINES_AT_ONCE)}>
          Show more
        </button>
      ) : data.older_signals_left_out && (
        <p className="coh-note">Older signals are not listed.</p>
      )}
      <HowItWorks data={data} />
    </>
  );
}

/**
 * Give it the coin as its `key`, so one coin's signals never show under
 * another. A new `refreshCount` reloads the list at once.
 */
export default function CoinOutcomeHistory({ symbol, refreshCount, formatPlanPrice }) {
  const [data, setData] = useState(null);
  const [loadedTs, setLoadedTs] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const answer = await fetchData(`/api/coin-history/${encodeURIComponent(symbol)}`);
        // A degraded answer has no list, and neither does an older server.
        if (!Array.isArray(answer?.recent_signals)) throw new Error('No list of recent signals');
        if (cancelled) return;
        setData(answer);
        setLoadedTs(Date.now() / 1000);
        setFailed(false);
      } catch {
        if (!cancelled) setFailed(true);
      }
    };
    load();
    const id = setInterval(load, REFRESH_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [symbol, refreshCount]);

  let note = null;
  if (!data) note = failed ? 'Track record temporarily unavailable.' : 'Loading track record…';
  else if (failed) note = `Not updating right now. Last updated ${clockTime(loadedTs)}.`;
  else if (!data.recent_signals.length) note = `No signals on ${symbol} yet.`;

  return (
    <section className="coh-section" aria-label="Track Record">
      <h3>Track Record</h3>
      {data?.recent_signals.length > 0 && (
        <p className="coh-intro">
          This is what the price did in the hour after each signal, not proof that the signals work.
        </p>
      )}
      {note && <p className="coh-note">{note}</p>}
      {data?.recent_signals.length > 0 && <RecentSignals data={data} formatPlanPrice={formatPlanPrice} />}
    </section>
  );
}
