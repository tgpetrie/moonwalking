import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Notice, note, price, useDialogKeys, useSecondsLeft } from "./orderDialog.jsx";
import { dateTime } from "./portfolioFormat.js";
import { useMovingStops } from "./RestingStops.jsx";
import StopPlan, { STATUS, TONE, Total } from "./StopPlan.jsx";
import { backShare, buyBack, feeOf, hitShare, kept, sentStep, stepAt, tooClose, withSteps } from "./stopScale.js";
import { HISTORY_COINS, haltStops, planStops, startStops, stopHistories, stopsStatus } from "./stopSweepClient.js";
import { savePlace, savedPlace, tierLabel } from "./stopTiers.js";
import "../styles/order-preview.css";
import "../styles/stop-sweep.css";

const POLL_MS = 1500;
const DOUBLE_CLICK_MS = 500;
const NONE = {};
const DAY_MS = 24 * 60 * 60 * 1000;
const RESTARTED = "The server restarted while it was placing stops. This list is read fresh from Coinbase, so coins that got their stop are left out.";
// The plan was gone, not refused. The new one only needs another look.
const PLAN_GONE = new Set(["plan_expired", "plan_not_found", "unreachable"]);
const UNSURE = "The server did not answer, so this may have been placed. Check prices again to see.";
const LOOKING = "Coinbase did not answer, so this order is being looked up. That takes about a minute.";

const stops = (n) => `${n} stop${n === 1 ? "" : "s"}`;
const running = (run) => run.state !== "done";
const placedIn = (run) => run.coins.filter((coin) => coin.status === "placed").length;
/** Whether `run` has every coin that was asked for: { planId, symbols }. */
const began = (run, asked) => Boolean(run && asked && run.plan_id === asked.planId && asked.symbols.every((symbol) => run.coins.some((coin) => coin.symbol === symbol)));
/** How far a run is. It never goes back, so an answer that is less far is an older one that came in late. */
const STEPS = { waiting: 1, placing: 2, unknown: 3 };
const far = (run) => run.coins.reduce((sum, { status }) => sum + (STEPS[status] ?? 4), 0);
const newer = (now, run) => (now?.run_id === run.run_id && far(now) > far(run) ? now : run);
const without = (all, name) => Object.fromEntries(Object.entries(all).filter(([key]) => key !== name));

/**
 * What the window shows: `loading`, `failed`, a `plan`, `starting` or a `run`.
 * A plan also has the `run` of the coins that were confirmed one by one, which
 * ones were only just `asked` for, and which the server `refused`.
 * The server owns the run and this only asks how it goes, so closing the window
 * or losing the connection changes nothing about it.
 */
function useSweep() {
  const [view, setView] = useState({ kind: "loading" });
  const life = useRef(null); // aborted when the window closes

  /** Shows the run that is going, or the one that has the coins `asked` for. Without one, a new plan. */
  const check = useCallback(async ({ asked = null, why = null } = {}) => {
    const { signal } = life.current;
    const show = (next) => { if (!signal.aborted) setView(next); };
    let unsure = asked; // whether those were started
    show({ kind: "loading" });
    try {
      const { run } = await stopsStatus({ signal });
      if (run && (running(run) || began(run, asked))) { show({ kind: "run", run, why: began(run, asked) ? null : why }); return; }
      unsure = null;
      const plan = await planStops({ signal });
      show({ kind: "plan", plan, last: run, why: why && `${why}${why === RESTARTED ? "" : " These prices are new."}`, run: null, asked: {}, refused: {}, deadline: Date.now() + plan.expires_in_seconds * 1000 });
    } catch (error) {
      show({ kind: "failed", error, again: { asked: unsure, why } });
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    life.current = controller;
    check();
    return () => controller.abort();
  }, [check]);

  const { run = null } = view;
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
        setView((now) => ({ ...now, run: newer(now.run, latest), halting: false, offline: false }));
      } catch {
        if (signal.aborted) return;
        setView((now) => ({ ...now, offline: true }));
      }
      timer = setTimeout(ask, POLL_MS);
    };
    timer = setTimeout(ask, POLL_MS);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [watching, check]);

  /** Places all of `coins` and shows how that goes. `total` is how many coins the list has. */
  async function start(coins, total) {
    const { plan } = view;
    setView((now) => ({ ...now, kind: "starting" }));
    try {
      const { run: begun } = await startStops(plan.plan_id, coins);
      setView({ kind: "run", run: begun, total });
    } catch (error) {
      // Refused, or begun with the answer lost. The server knows which.
      const why = PLAN_GONE.has(error.code) ? "That did not go through, so those were not placed." : `Those were not placed. ${error.message}`;
      check({ asked: { planId: plan.plan_id, symbols: coins.map((coin) => coin.symbol) }, why });
    }
  }

  /** Places one coin. The list stays as it is, so the next one can follow at once. */
  async function startOne(coin) {
    const { plan } = view;
    const { symbol } = coin;
    const wanted = { planId: plan.plan_id, symbols: [symbol] };
    const change = (to) => setView((now) => (now.plan === plan ? { ...now, ...to(now) } : now));
    change((now) => ({ asked: { ...now.asked, [symbol]: coin }, refused: without(now.refused, symbol) }));
    let begun;
    let error = null;
    try {
      ({ run: begun } = await startStops(plan.plan_id, [coin]));
    } catch (failure) {
      error = failure;
      // Refused, or begun with the answer lost. The server knows which.
      begun = await stopsStatus().then((now) => now.run, () => undefined);
      if (begun && running(begun) && begun.plan_id !== plan.plan_id) {
        // Begun on another screen. This list cannot place anything until that is done.
        check({ asked: wanted, why: `${symbol} was not placed. ${error.message}` });
        return;
      }
    }
    change((now) => {
      const asked = without(now.asked, symbol);
      if (began(begun, wanted)) return { asked, run: newer(now.run, begun) };
      if (begun === undefined) return { asked, refused: { ...now.refused, [symbol]: { unsure: true, text: UNSURE } } };
      const gone = error && error.code !== "unreachable" && PLAN_GONE.has(error.code);
      return { asked, refused: { ...now.refused, [symbol]: { text: `Not placed. ${error ? error.message : "Try again."}` } }, ...(gone ? { deadline: Date.now() } : {}) };
    });
  }

  async function halt() {
    setView((now) => ({ ...now, halting: true }));
    try {
      const { run: latest } = await haltStops();
      if (latest) setView((now) => ({ ...now, run: latest, halting: false, offline: false }));
    } catch {
      setView((now) => ({ ...now, halting: false, offline: true }));
    }
  }

  return { view, check, start, startOne, halt };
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

const Offline = () => <Notice role="status"><p>No answer from the server. It may still be placing stops, so this keeps asking.</p></Notice>;

function Run({ run, why, offline }) {
  const going = running(run);
  const unconfirmed = !going && run.coins.some((coin) => coin.status === "unknown");
  return <>
    {why ? <Notice><p>{why}</p></Notice> : null}
    <section className="stop-sweep__sum" role="status">
      <p><b>{going ? `Placing stops: ${placedIn(run)} of ${run.coins.length} done` : `${placedIn(run)} of ${stops(run.coins.length)} placed`}</b></p>
      {going ? <p className="order-preview__message">{run.state === "checking" ? "An answer from Coinbase got lost. Looking that order up, which takes about a minute. "
        : run.halted ? "Stopping. The order on its way still finishes. " : ""}You can close this window or lock your phone. The server keeps going.</p> : null}
      {!going && run.halted ? <p className="order-preview__message">You stopped the rest.</p> : null}
    </section>
    {run.reason ? <Notice tone="danger" title="It ended early"><p>{run.reason.error}</p></Notice> : null}
    {unconfirmed ? <Notice tone="danger" title="Coinbase has not confirmed every order"><p>Look for those in your open orders on Coinbase before placing another.</p></Notice> : null}
    {offline ? <Offline /> : null}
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

/** What the button that places all of them says. `left` of all `total` coins are not placed yet, and `count` of those go along. */
function confirmText(count, left, total) {
  if (total === 1) return "Confirm this stop";
  if (!count) return "Confirm all";
  if (count < left) return `Confirm ${count} of ${left}`;
  if (left === total) return `Confirm all ${total}`;
  return left === 1 ? "Confirm the last one" : `Confirm the other ${left}`;
}

/** What to show for a coin that was confirmed, or null for one that was not. */
function sentAs(item, asked, refused, going) {
  if (item) {
    const { status, error, following } = item;
    if (status === "unknown") return { status, following, problem: going ? LOOKING : error, label: going ? "Looking it up…" : undefined };
    // Alone in its row it only ever waits for a moment.
    return { status: status === "waiting" ? "placing" : status, following, problem: status === "failed" ? error : null };
  }
  if (asked) return { status: "placing", problem: null };
  return refused?.unsure ? { status: "unknown", problem: refused.text } : null;
}

/**
 * Puts a stop on many coins: a list to look over, with a button on each coin and
 * one for all of them. `costs` has what the owner paid for one of each, where
 * that is known. The server works out every price and does the placing, so this
 * can be closed as soon as it has begun.
 */
export default function StopSweepModal({ owner, costs = NO_COSTS, onClose, onPlaced }) {
  const title = useId();
  const panel = useRef(null);
  const body = useRef(null);
  const [place, setPlace] = useState(() => savedPlace(owner)); // of the slider for all coins
  const [own, setOwn] = useState({}); // places of the coins with a setting of their own
  const [skips, setSkips] = useState({}); // coins left out of "Confirm all" by hand
  const [opened, setOpened] = useState(null); // the coin whose own slider shows
  const [moveUp, setMoveUp] = useState(false);
  const { view, check, start, startOne, halt } = useSweep();
  const { kind, plan, run = null, asked = NONE, refused = NONE } = view;
  const secondsLeft = useSecondsLeft(kind === "plan" ? view.deadline : null);
  const sending = Object.keys(asked).length > 0;
  const going = kind === "starting" || sending || Boolean(run && running(run));

  const coins = useMemo(() => plan?.coins ?? [], [plan]);
  const open = useMemo(() => coins.filter((coin) => !coin.skip).map(withSteps), [coins]);
  const items = useMemo(() => new Map((plan && run ? run.coins : []).map((item) => [item.symbol, item])), [plan, run]);
  const histories = useHistories(plan, open.map((coin) => coin.symbol));
  const resting = useMovingStops(plan?.plan_id);
  // What the drawing under the list is about: the coins that are still to be placed.
  const entries = useMemo(() => {
    const all = open.map((coin) => ({ coin, own: own[coin.symbol], history: histories[coin.symbol] }));
    const wanted = all.filter(({ coin: { symbol } }) => !skips[symbol] && !items.has(symbol) && !asked[symbol]);
    return wanted.length ? wanted : all;
  }, [open, own, histories, skips, items, asked]);
  const fee = plan ? feeOf(plan) : null;
  const rows = open.map((coin) => {
    const { symbol } = coin;
    const item = items.get(symbol);
    // What was sent stays as it was, wherever the slider goes next.
    const step = item ? sentStep(coin, item) : asked[symbol] ? { ...coin.steps[asked[symbol].rung], ...asked[symbol] } : stepAt(coin, own[symbol] ?? place);
    const history = histories[symbol];
    const paid = costs[symbol] ?? null;
    const keeps = kept(coin, step, fee);
    return {
      coin, step, history, paid, own: own[symbol], kept: keeps, again: buyBack(coin, step, fee),
      // One that could sell right away takes a press of its own.
      skipped: Boolean(skips[symbol]), on: open.length === 1 || !(skips[symbol] || tooClose(step)),
      sent: sentAs(item, asked[symbol], refused[symbol], run && running(run)), refused: refused[symbol]?.unsure ? null : refused[symbol]?.text,
      gain: paid === null ? null : keeps - paid * Number(coin.base_size),
      hit: hitShare(history, step.under), back: backShare(history, step.under), days: history?.days ?? 0,
    };
  });
  const left = rows.filter((row) => !row.sent);
  const chosen = left.filter((row) => row.on);
  const pick = ({ coin: { symbol }, step: { rung, tier } }) => (
    { symbol, rung, ...(tier ? { tier } : {}), ...(moveUp && plan.can_move ? { moving: true } : {}) }
  );
  const confirmed = useRef(0); // when a coin was last confirmed
  const choose = {
    place: (at) => { setPlace(at); savePlace(owner, at); },
    own: (symbol, at) => setOwn((all) => ({ ...all, [symbol]: at })),
    skip: (symbol, skip) => setSkips((all) => ({ ...all, [symbol]: skip })),
    open: setOpened, moveUp: setMoveUp,
    confirm: (row) => {
      // The list may have moved another coin under the second click of a double click.
      if (Date.now() - confirmed.current < DOUBLE_CLICK_MS) return;
      confirmed.current = Date.now();
      startOne(pick(row));
    },
  };
  // With every coin confirmed, or the run ended early, there is nothing left to choose from.
  const over = kind === "plan" && run !== null && (run.halted || Boolean(run.reason) || rows.every((row) => items.has(row.coin.symbol)));
  const choosing = plan && !over;
  const showsRun = kind === "run" || over;
  const canConfirm = kind === "plan" && plan.placing.allowed && secondsLeft !== 0;
  // Whether another look may still find a coin without its stop. How many there were is not known of a run that was already going.
  const total = over ? rows.length : view.total ?? Infinity;
  const more = showsRun && (run.coins.length < total || run.coins.some((coin) => coin.status !== "placed"));

  // How it goes is told from the top, however far down the list was.
  useLayoutEffect(() => { if (showsRun) body.current.scrollTop = 0; }, [showsRun]);

  // The page behind reads the account again once nothing more is coming.
  const unseen = useRef(false);
  const refresh = () => {
    if (!unseen.current) return;
    unseen.current = false;
    onPlaced?.();
  };
  const refreshing = useRef(refresh);
  refreshing.current = refresh;
  const settled = showsRun && !going;
  useEffect(() => { if (going) unseen.current = true; }, [going]);
  useEffect(() => { if (settled) refreshing.current(); }, [settled]);
  const close = () => { refresh(); onClose?.(); };
  useDialogKeys(panel, close);

  return createPortal(
    <div className="order-preview stop-sweep" onMouseDown={(event) => { if (event.target === event.currentTarget) close(); }}>
      <div className="order-preview__panel" role="dialog" aria-modal="true" aria-labelledby={title} tabIndex={-1} ref={panel}>
        <header>
          <div>
            <h2 id={title}>Set stops</h2>
            {choosing && rows.length ? <p>{rows.length === 1 ? "It sells only if the price falls that far. " : ""}Confirm a stop, and the order goes to Coinbase.</p> : null}
          </div>
          <button type="button" className="order-preview__close" aria-label="Close" onClick={close}>×</button>
        </header>
        <div className="order-preview__body" ref={body}>
          {kind === "loading" ? <p className="order-preview__message" role="status">Reading your coins, open orders and live prices from Coinbase…</p> : null}
          {kind === "failed" ? (
            <Notice tone="danger" title={view.error.message}>
              {view.again.asked ? <p>It may already be placing your stops. Try again to see.</p> : null}
            </Notice>
          ) : null}
          {choosing ? <>
            {view.why ? <Notice role="status"><p>{view.why}</p></Notice> : null}
            {view.offline ? <Offline /> : null}
            <LastRun run={view.last} />
            <StopPlan disabled={kind === "starting"} reading={open.some((coin) => !histories[coin.symbol])}
              {...{ plan, coins, rows, entries, place, fee, canConfirm, opened, moveUp, resting, choose }} />
          </> : null}
          {showsRun ? <Run run={run} why={over ? null : view.why} offline={view.offline} /> : null}
        </div>
        <footer>
          {kind === "failed" ? <button type="button" className="mw-button mw-button--primary" onClick={() => check(view.again)}>Try again</button> : null}
          {choosing ? <>
            {rows.length > 1 && left.length ? <Total rows={chosen} fee={fee} /> : null}
            {kind === "plan" ? <TimeLeft seconds={secondsLeft} off={plan.placing.allowed ? null : plan.placing} /> : null}
            <button type="button" className="mw-button mw-button--ghost" disabled={kind === "starting" || sending || run?.state === "running"} onClick={() => check()}>Check prices again</button>
            {left.length ? (
              <button type="button" className="mw-button mw-button--primary" disabled={!canConfirm || !chosen.length} onClick={() => start(chosen.map(pick), rows.length)}>
                {kind === "starting" ? "Starting…" : confirmText(chosen.length, left.length, rows.length)}
              </button>
            ) : null}
          </> : null}
          {showsRun && going ? <>
            <button type="button" className="mw-button mw-button--ghost" disabled={run.halted || view.halting || run.state !== "running"} onClick={halt}>Stop the rest</button>
            <button type="button" className="mw-button mw-button--primary" onClick={close}>Close, keep placing</button>
          </> : null}
          {showsRun && !going ? <>
            {more ? <button type="button" className="mw-button mw-button--ghost" onClick={() => check()}>Check the rest</button> : null}
            <button type="button" className="mw-button mw-button--primary" onClick={close}>Done</button>
          </> : null}
        </footer>
      </div>
    </div>,
    document.body,
  );
}
