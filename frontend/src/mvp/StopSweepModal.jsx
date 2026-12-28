import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Notice, note, price, useDialogKeys, useSecondsLeft } from "./orderDialog.jsx";
import { dateTime } from "./portfolioFormat.js";
import { useMovingStops } from "./RestingStops.jsx";
import StopPlan from "./StopPlan.jsx";
import { backShare, buyBack, feeOf, hitShare, kept, stepAt, tooClose, withSteps } from "./stopScale.js";
import { HISTORY_COINS, haltStops, planStops, startStops, stopHistories, stopsStatus } from "./stopSweepClient.js";
import { savePlace, savedPlace, tierLabel } from "./stopTiers.js";
import "../styles/order-preview.css";
import "../styles/stop-sweep.css";

const POLL_MS = 1500;
const DAY_MS = 24 * 60 * 60 * 1000;
const RESTARTED = "The server restarted while it was placing stops. This list is read fresh from Coinbase, so coins that got their stop are left out.";
// The plan was gone, not refused. The new one only needs another look.
const PLAN_GONE = new Set(["plan_expired", "plan_not_found", "unreachable"]);

const stops = (n) => `${n} stop${n === 1 ? "" : "s"}`;
const running = (run) => run.state !== "done";
const placedIn = (run) => run.coins.filter((coin) => coin.status === "placed").length;

/**
 * What the window shows: `loading`, `failed`, a `plan`, `starting` or a `run`.
 * The server owns the run and this only asks how it goes, so closing the window
 * or losing the connection changes nothing about it.
 */
function useSweep(onPlaced) {
  const [view, setView] = useState({ kind: "loading" });
  const life = useRef(null); // aborted when the window closes
  const placed = useRef(onPlaced);
  placed.current = onPlaced;

  /** Shows the run that is going, or the one of `planId`. Without one, a new plan. */
  const check = useCallback(async ({ planId = null, why = null } = {}) => {
    const { signal } = life.current;
    const show = (next) => { if (!signal.aborted) setView(next); };
    let unsure = planId; // whether that plan was started
    show({ kind: "loading" });
    try {
      const { run } = await stopsStatus({ signal });
      if (run && (running(run) || run.plan_id === planId)) { show({ kind: "run", run }); return; }
      unsure = null;
      const plan = await planStops({ signal });
      show({ kind: "plan", plan, last: run, why, deadline: Date.now() + plan.expires_in_seconds * 1000 });
    } catch (error) {
      show({ kind: "failed", error, again: { planId: unsure, why } });
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    life.current = controller;
    check();
    return () => controller.abort();
  }, [check]);

  const run = view.kind === "run" ? view.run : null;
  const watching = run && running(run) ? run.run_id : null;
  useEffect(() => {
    if (!watching) return undefined;
    const controller = new AbortController();
    const { signal } = controller;
    let timer;
    const ask = async () => {
      try {
        const { run: latest } = await stopsStatus({ signal });
        if (signal.aborted) return;
        if (latest?.run_id !== watching) { check({ why: RESTARTED }); return; }
        setView({ kind: "run", run: latest });
      } catch {
        if (signal.aborted) return;
        setView((now) => ({ ...now, offline: true }));
      }
      timer = setTimeout(ask, POLL_MS);
    };
    timer = setTimeout(ask, POLL_MS);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [watching, check]);

  const finished = run && !running(run) ? run.run_id : null;
  useEffect(() => { if (finished) placed.current?.(); }, [finished]);

  async function start(coins) {
    const { plan } = view;
    setView({ ...view, kind: "starting" });
    try {
      const { run: begun } = await startStops(plan.plan_id, coins);
      setView({ kind: "run", run: begun });
    } catch (error) {
      // Refused, or begun with the answer lost. The server knows which.
      const why = PLAN_GONE.has(error.code) ? "That did not go through, so nothing was placed. These prices are new." : `Nothing was placed. ${error.message}`;
      check({ planId: plan.plan_id, why });
    }
  }

  async function halt() {
    setView({ ...view, halting: true });
    try {
      const { run: latest } = await haltStops();
      if (latest) setView({ kind: "run", run: latest });
    } catch {
      setView((now) => ({ ...now, halting: false, offline: true }));
    }
  }

  return { view, check, start, halt };
}

/**
 * What past prices say about each coin: { symbol: history }. A few coins at a
 * time, the biggest first, because the server has to fetch them.
 */
function useHistories(plan, symbols) {
  const [histories, setHistories] = useState({});
  const now = useRef({});
  now.current = { histories, symbols };
  const planId = plan?.plan_id;
  useEffect(() => {
    if (!planId) return undefined;
    const controller = new AbortController();
    const { signal } = controller;
    const add = (more) => { if (!signal.aborted) setHistories((all) => ({ ...all, ...more })); };
    (async () => {
      const missing = now.current.symbols.filter((symbol) => !now.current.histories[symbol]?.available);
      // One that failed for an earlier plan is being read again.
      add(Object.fromEntries(missing.map((symbol) => [symbol, undefined])));
      while (missing.length && !signal.aborted) {
        const next = missing.splice(0, HISTORY_COINS);
        try {
          add((await stopHistories(next, { signal })).coins);
        } catch {
          const reason = "Past prices did not load.";
          add(Object.fromEntries([...next, ...missing.splice(0)].map((symbol) => [symbol, { available: false, reason }])));
        }
      }
    })();
    return () => controller.abort();
  }, [planId]);
  return histories;
}

function LastRun({ run }) {
  if (!run?.finished_at || Date.now() - run.finished_at * 1000 > DAY_MS) return null;
  const left = run.coins.filter((coin) => coin.status !== "placed");
  return (
    <Notice tone={left.length ? "caution" : "ok"} aria-label="Last run"
      title={`Last run, ${dateTime(run.finished_at * 1000)}: ${placedIn(run)} of ${stops(run.coins.length)} placed`}>
      {left.length ? <ul>{left.map((coin) => <li key={coin.symbol}>{coin.symbol}: {coin.error || STATUS[coin.status]}</li>)}</ul> : null}
    </Notice>
  );
}

const STATUS = { waiting: "Waiting", placing: "Placing…", placed: "Placed", failed: "Not placed", unknown: "Not confirmed", not_sent: "Not sent" };
const TONE = { placed: "ok", failed: "danger", unknown: "danger", not_sent: "caution" };

function Run({ run, offline }) {
  const going = running(run);
  const unconfirmed = !going && run.coins.some((coin) => coin.status === "unknown");
  return <>
    <section className="stop-sweep__sum" role="status">
      <p><b>{going ? `Placing stops: ${placedIn(run)} of ${run.coins.length} done` : `${placedIn(run)} of ${stops(run.coins.length)} placed`}</b></p>
      {going ? <p className="order-preview__message">{run.state === "checking" ? "An answer from Coinbase got lost. Looking that order up, which takes about a minute. "
        : run.halted ? "Stopping. The order on its way still finishes. " : ""}You can close this window or lock your phone. The server keeps going.</p> : null}
      {!going && run.halted ? <p className="order-preview__message">You stopped the rest.</p> : null}
    </section>
    {run.reason ? <Notice tone="danger" title="It ended early"><p>{run.reason.error}</p></Notice> : null}
    {unconfirmed ? <Notice tone="danger" title="Coinbase has not confirmed every order"><p>Look for those in your open orders on Coinbase before placing another.</p></Notice> : null}
    {offline ? <Notice role="status"><p>No answer from the server. It may still be placing stops, so this keeps asking.</p></Notice> : null}
    <ul className="stop-sweep__list">
      {run.coins.map((coin) => (
        <li key={coin.symbol} data-status={coin.status}>
          <p className="stop-sweep__coin"><b>{coin.symbol}</b> {coin.tier ? tierLabel(coin.tier) : ""}</p>
          <span className="stop-sweep__status" data-tone={TONE[coin.status]}>{STATUS[coin.status]}</span>
          <div className="stop-sweep__notes">
            <p><b>Stop {price(coin.stop_price)}</b> · limit {price(coin.limit_price)}</p>
            {coin.error ? <p>{coin.error}</p> : null}
            {coin.following ? <p>Moves up as {coin.symbol} rises.</p> : null}
            {coin.following === false ? <p data-tone="caution">It rests on Coinbase, but does not move up. Open this window again to switch that on.</p> : null}
            {(coin.warnings || []).map((code) => <p key={code}>{note(code)}</p>)}
          </div>
        </li>
      ))}
    </ul>
  </>;
}

/** How long the prices are good for, or why nothing can be placed (`off`). */
function TimeLeft({ seconds, off }) {
  if (off && seconds) {
    const why = off.code === "live_orders_disabled" ? "Real orders are off, so nothing can be placed yet." : `You can look, but not place yet. ${off.error}`;
    return <p className="order-preview__timer"><span role="status">{why}</span></p>;
  }
  return (
    <p className="order-preview__timer" data-urgent={seconds <= 20 ? "" : undefined}>
      {seconds ? <span role="timer">Prices are good for {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}</span>
        : <span role="status">These prices are too old now. Check them again.</span>}
    </p>
  );
}

const NO_COSTS = {};

/**
 * Puts a stop on many coins at once: a list to look over, then one button.
 * `symbols` limits the list to those coins, and `costs` has what the owner paid
 * for one of each, where that is known. The server works out every price and does
 * the placing, so this can be closed as soon as it has begun.
 */
export default function StopSweepModal({ owner, symbols = null, costs = NO_COSTS, onClose, onPlaced }) {
  const title = useId();
  const panel = useRef(null);
  const [place, setPlace] = useState(() => savedPlace(owner)); // of the slider for all coins
  const [own, setOwn] = useState({}); // places of the coins with a setting of their own
  const [ticks, setTicks] = useState({}); // coins ticked or unticked by hand
  const [opened, setOpened] = useState(null); // the coin whose own slider shows
  const [moveUp, setMoveUp] = useState(false);
  const { view, check, start, halt } = useSweep(onPlaced);
  const { kind, plan, run } = view;
  const secondsLeft = useSecondsLeft(kind === "plan" ? view.deadline : null);
  const going = kind === "starting" || (kind === "run" && running(run));

  const close = () => {
    if (going) onPlaced?.();
    onClose?.();
  };
  useDialogKeys(panel, close);

  const coins = useMemo(() => (plan ? plan.coins.filter((coin) => !symbols || symbols.has(coin.symbol)) : []), [plan, symbols]);
  const open = useMemo(() => coins.filter((coin) => !coin.skip).map(withSteps), [coins]);
  const histories = useHistories(plan, open.map((coin) => coin.symbol));
  const resting = useMovingStops(plan?.plan_id);
  // What the drawing over the slider is about. A coin left out by hand is not in it.
  const entries = useMemo(() => {
    const all = open.map((coin) => ({ coin, own: own[coin.symbol], history: histories[coin.symbol] }));
    const wanted = all.filter(({ coin }) => ticks[coin.symbol] !== false);
    return wanted.length ? wanted : all;
  }, [open, own, histories, ticks]);
  const fee = plan ? feeOf(plan) : null;
  const rows = open.map((coin) => {
    const { symbol } = coin;
    const step = stepAt(coin, own[symbol] ?? place);
    const history = histories[symbol];
    const paid = costs[symbol] ?? null;
    const keeps = kept(coin, step, fee);
    return {
      coin, step, history, paid, own: own[symbol], on: ticks[symbol] ?? !tooClose(step), kept: keeps, again: buyBack(coin, step, fee),
      gain: paid === null ? null : keeps - paid * Number(coin.base_size),
      hit: hitShare(history, step.under), back: backShare(history, step.under), days: history?.days ?? 0,
    };
  });
  const chosen = rows.filter((row) => row.on);
  const picks = chosen.map(({ coin: { symbol }, step: { rung, tier } }) => (
    { symbol, rung, ...(tier ? { tier } : {}), ...(moveUp && plan.can_move ? { moving: true } : {}) }
  ));
  const choose = {
    place: (at) => { setPlace(at); savePlace(owner, at); },
    own: (symbol, at) => setOwn((all) => ({ ...all, [symbol]: at })),
    ticks: setTicks, open: setOpened, moveUp: setMoveUp,
  };
  const unplaced = kind === "run" && run.coins.some((coin) => coin.status !== "placed");

  return createPortal(
    <div className="order-preview stop-sweep" onMouseDown={(event) => { if (event.target === event.currentTarget) close(); }}>
      <div className="order-preview__panel" role="dialog" aria-modal="true" aria-labelledby={title} tabIndex={-1} ref={panel}>
        <header>
          <div>
            <h2 id={title}>Set stops{symbols && kind !== "run" ? ` on ${symbols.size} coin${symbols.size === 1 ? "" : "s"}` : ""}</h2>
            {plan && rows.length ? <p>{rows.length === 1 ? "It sells only if the price falls" : "Each coin gets its own stop, and sells only if its price falls"} that far.</p> : null}
          </div>
          <button type="button" className="order-preview__close" aria-label="Close" onClick={close}>×</button>
        </header>
        <div className="order-preview__body">
          {kind === "loading" ? <p className="order-preview__message" role="status">Reading your coins, open orders and live prices from Coinbase…</p> : null}
          {kind === "failed" ? (
            <Notice tone="danger" title={view.error.message}>
              {view.again.planId ? <p>It may already be placing your stops. Try again to see.</p> : null}
            </Notice>
          ) : null}
          {plan ? <>
            {view.why ? <Notice role="status"><p>{view.why}</p></Notice> : null}
            <LastRun run={view.last} />
            <StopPlan disabled={kind === "starting"} reading={open.some((coin) => !histories[coin.symbol])}
              {...{ plan, coins, rows, entries, place, fee, opened, moveUp, resting, choose }} />
          </> : null}
          {kind === "run" ? <Run run={run} offline={view.offline} /> : null}
        </div>
        <footer>
          {kind === "failed" ? <button type="button" className="mw-button mw-button--primary" onClick={() => check(view.again)}>Try again</button> : null}
          {plan ? <>
            {kind === "plan" ? <TimeLeft seconds={secondsLeft} off={plan.placing.allowed ? null : plan.placing} /> : null}
            <button type="button" className="mw-button mw-button--ghost" disabled={kind === "starting"} onClick={() => check()}>Check prices again</button>
            {rows.length ? (
              <button type="button" className="mw-button mw-button--primary" disabled={kind === "starting" || !plan.placing.allowed || !chosen.length || secondsLeft === 0}
                onClick={() => start(picks)}>
                {kind === "starting" ? "Starting…" : `Place ${stops(chosen.length)} on Coinbase`}
              </button>
            ) : null}
          </> : null}
          {kind === "run" && going ? <>
            <button type="button" className="mw-button mw-button--ghost" disabled={run.halted || view.halting || run.state !== "running"} onClick={halt}>Stop the rest</button>
            <button type="button" className="mw-button mw-button--primary" onClick={close}>Close, keep placing</button>
          </> : null}
          {kind === "run" && !going ? <>
            {unplaced ? <button type="button" className="mw-button mw-button--ghost" onClick={() => check()}>Check the rest</button> : null}
            <button type="button" className="mw-button mw-button--primary" onClick={close}>Done</button>
          </> : null}
        </footer>
      </div>
    </div>,
    document.body,
  );
}
