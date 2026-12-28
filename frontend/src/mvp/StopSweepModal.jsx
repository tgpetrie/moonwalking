import { useCallback, useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Picker, cash, note, price, useDialogKeys, useSecondsLeft } from "./orderDialog.jsx";
import { dateTime } from "./portfolioFormat.js";
import { haltStops, planStops, startStops, stopsStatus } from "./stopSweepClient.js";
import { TIERS, TIER_OPTIONS, saveTier, savedTier, tierInfo, tierLabel } from "./stopTiers.js";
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

function Notice({ tone = "caution", title, children, ...rest }) {
  return (
    <section className="order-preview__notice" data-tone={tone} role={tone === "danger" ? "alert" : undefined} {...rest}>
      {title ? <strong>{title}</strong> : null}
      {children}
    </section>
  );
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

/** One coin: whether it gets a stop, at which tier, and exactly where. */
function PlanRow({ row, disabled, onTick, onTier }) {
  const { coin, tier, level, on } = row;
  const { symbol, tiers } = coin;
  // The saved stop is already near the price, so Normal leaves less room than it usually does.
  const near = level && ["normal", "aggressive"].includes(tier) && level.stop_price === tiers.very_aggressive?.stop_price;
  const roomier = near && tiers.conservative && tiers.conservative.stop_price !== level.stop_price;
  return (
    <li data-off={!on || undefined}>
      <label className="stop-sweep__pick">
        <input type="checkbox" aria-label={`Set a stop on ${symbol}`} checked={on} disabled={disabled || !level} onChange={(event) => onTick(event.target.checked)} />
      </label>
      <p className="stop-sweep__coin"><b>{symbol}</b> {cash(coin.value_usd)}</p>
      <select aria-label={`${symbol} tier`} value={tier} disabled={disabled} onChange={(event) => onTier(event.target.value)}>
        {TIERS.map(({ key, label }) => (
          <option key={key} value={key} disabled={!tiers[key]}>{label}{tiers[key] ? ` ${tiers[key].distance_pct.toFixed(1)}%` : ""}</option>
        ))}
      </select>
      <div className="stop-sweep__level">
        {level ? <>
          <p><b>Stop {price(level.stop_price)}</b> · limit {price(level.limit_price)}</p>
          <p>{[
            `${level.distance_pct.toFixed(2)}% under ${price(coin.price)}`, `${cash(level.risk_usd)} at risk`,
            coin.protects_pct < 99.5 && `covers ${coin.protects_pct}% of your ${symbol}, the rest is in other Coinbase orders`,
          ].filter(Boolean).join(" · ")}</p>
          {level.too_close ? <p data-tone="caution">This close to the price it could sell right away. Tick it only if you want that, or pick a wider tier.</p>
            : near ? <p data-tone="caution">As close as Very aggressive on this coin, so an ordinary dip could hit it.{roomier ? " Conservative gives it more room." : ""}</p> : null}
        </> : <p>No {tierLabel(tier)} stop fits under this price. Pick another tier.</p>}
      </div>
    </li>
  );
}

const QUIET = new Set(["already_covered", "size_too_small", "stablecoin"]);

/** The coins that get no stop. Those that may need the owner come first. */
function LeftOut({ coins }) {
  if (!coins.length) return null;
  const by = (code) => coins.filter((coin) => coin.skip.code === code);
  const names = (list) => list.map((coin) => coin.symbol).join(", ");
  const covered = by("already_covered");
  const small = by("size_too_small");
  const stable = by("stablecoin");
  return (
    <section className="stop-sweep__left" aria-label="Left out">
      <h3>Left out</h3>
      <ul>
        {coins.filter((coin) => !QUIET.has(coin.skip.code)).map((coin) => (
          <li key={coin.symbol}><b>{coin.symbol}</b>{coin.value_usd === null ? "" : ` ${cash(coin.value_usd)}`}: {coin.skip.error}</li>
        ))}
        {covered.length ? <li>Already protected, and left as they are: {covered.map((coin) => `${coin.symbol} (stop ${price(coin.resting_stop)})`).join(", ")}</li> : null}
        {stable.length ? <li>Stablecoins need no stop: {names(stable)}</li> : null}
        {small.length ? <li>Too small for a Coinbase order: {small.length > 6 ? `${small.length} coins` : names(small)}</li> : null}
      </ul>
    </section>
  );
}

function Plan({ view, coins, rows, tier, onTier, onOwnTier, onTicks }) {
  const { plan, why, last } = view;
  const busy = view.kind === "starting";
  const info = tierInfo(tier);
  const chosen = rows.filter((row) => row.on);
  return <>
    {why ? <Notice role="status"><p>{why}</p></Notice> : null}
    {plan.placing.allowed ? null : (
      <Notice title="You can look, but not place yet" role="status">
        <p>{plan.placing.error} These are the stops it would set.</p>
      </Notice>
    )}
    {plan.levels_stale ? <Notice><p>BHABIT&apos;s levels are overdue for an update, so these stops may be off.</p></Notice> : null}
    <LastRun run={last} />
    <section className="stop-sweep__tier" aria-label="How close to the price">
      <Picker label="Stop tier" options={TIER_OPTIONS} value={tier} disabled={busy} onChange={onTier} />
      <p className="order-preview__message">{info.note} In past prices, about {info.hit} of these stops were hit within 8 hours. Your pick is remembered.</p>
    </section>
    {rows.length ? (
      <section aria-label="Stops to set">
        <header className="stop-sweep__sum">
          <p role="status">{chosen.length
            ? <><b>{chosen.length} of {rows.length} coin{rows.length === 1 ? "" : "s"}</b> · about {cash(chosen.reduce((sum, row) => sum + row.level.risk_usd, 0))} less than now if every stop is hit</>
            : "No coins ticked"}</p>
          <button type="button" className="mw-button mw-button--ghost mw-button--sm" disabled={busy}
            onClick={() => onTicks(chosen.length ? Object.fromEntries(rows.map((row) => [row.coin.symbol, false])) : {})}>{chosen.length ? "Untick all" : "Tick all"}</button>
        </header>
        <ul className="stop-sweep__list">
          {rows.map((row) => (
            <PlanRow key={row.coin.symbol} row={row} disabled={busy}
              onTick={(on) => onTicks((all) => ({ ...all, [row.coin.symbol]: on }))} onTier={(key) => onOwnTier(row.coin.symbol, key)} />
          ))}
        </ul>
        <p className="order-preview__message">A stop stays where it is put. It does not follow the price up.</p>
      </section>
    ) : <p className="order-preview__message" role="status">None of these coins needs or can take a stop right now.</p>}
    <LeftOut coins={coins.filter((coin) => coin.skip)} />
  </>;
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
          <p className="stop-sweep__coin"><b>{coin.symbol}</b> {tierLabel(coin.tier)}</p>
          <span className="stop-sweep__status" data-tone={TONE[coin.status]}>{STATUS[coin.status]}</span>
          <div className="stop-sweep__level">
            <p><b>Stop {price(coin.stop_price)}</b> · limit {price(coin.limit_price)}</p>
            {coin.error ? <p>{coin.error}</p> : null}
            {(coin.warnings || []).map((code) => <p key={code}>{note(code)}</p>)}
          </div>
        </li>
      ))}
    </ul>
  </>;
}

function TimeLeft({ seconds }) {
  return (
    <p className="order-preview__timer" data-urgent={seconds <= 20 ? "" : undefined}>
      {seconds ? <span role="timer">Prices are good for {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}</span>
        : <span role="status">These prices are too old now. Check them again.</span>}
    </p>
  );
}

/**
 * Puts a stop on many coins at once: a list to look over, then one button.
 * `symbols` limits the list to those coins. The server works out every price
 * and does the placing, so this can be closed as soon as it has begun.
 */
export default function StopSweepModal({ owner, symbols = null, onClose, onPlaced }) {
  const title = useId();
  const panel = useRef(null);
  const [tier, setTier] = useState(() => savedTier(owner));
  const [ownTiers, setOwnTiers] = useState({}); // coins with a tier of their own
  const [ticks, setTicks] = useState({}); // coins ticked or unticked by hand
  const { view, check, start, halt } = useSweep(onPlaced);
  const { kind, plan, run } = view;
  const secondsLeft = useSecondsLeft(kind === "plan" ? view.deadline : null);
  const going = kind === "starting" || (kind === "run" && running(run));

  const close = () => {
    if (going) onPlaced?.();
    onClose?.();
  };
  useDialogKeys(panel, close);

  const coins = plan ? plan.coins.filter((coin) => !symbols || symbols.has(coin.symbol)) : [];
  const rows = coins.filter((coin) => !coin.skip).map((coin) => {
    const key = ownTiers[coin.symbol] ?? tier;
    const level = coin.tiers[key] ?? null;
    return { coin, tier: key, level, on: Boolean(level) && (ticks[coin.symbol] ?? !level.too_close) };
  });
  const chosen = rows.filter((row) => row.on);
  const pickTier = (key) => { setTier(key); saveTier(owner, key); };
  const unplaced = kind === "run" && run.coins.some((coin) => coin.status !== "placed");

  return createPortal(
    <div className="order-preview stop-sweep" onMouseDown={(event) => { if (event.target === event.currentTarget) close(); }}>
      <div className="order-preview__panel" role="dialog" aria-modal="true" aria-labelledby={title} tabIndex={-1} ref={panel}>
        <header>
          <h2 id={title}>Set stops{symbols && kind !== "run" ? ` on ${symbols.size} coin${symbols.size === 1 ? "" : "s"}` : ""}</h2>
          <button type="button" className="order-preview__close" aria-label="Close" onClick={close}>×</button>
        </header>
        <div className="stop-sweep__body">
          {kind === "loading" ? <p className="order-preview__message" role="status">Reading your coins, open orders and live prices from Coinbase…</p> : null}
          {kind === "failed" ? (
            <Notice tone="danger" title={view.error.message}>
              {view.again.planId ? <p>It may already be placing your stops. Try again to see.</p> : null}
            </Notice>
          ) : null}
          {plan ? <Plan view={view} coins={coins} rows={rows} tier={tier} onTier={pickTier} onTicks={setTicks}
            onOwnTier={(symbol, key) => setOwnTiers((all) => ({ ...all, [symbol]: key }))} /> : null}
          {kind === "run" ? <Run run={run} offline={view.offline} /> : null}
        </div>
        <footer>
          {kind === "failed" ? <button type="button" className="mw-button mw-button--primary" onClick={() => check(view.again)}>Try again</button> : null}
          {plan ? <>
            {kind === "plan" ? <TimeLeft seconds={secondsLeft} /> : null}
            <button type="button" className="mw-button mw-button--ghost" disabled={kind === "starting"} onClick={() => check()}>Check prices again</button>
            <button type="button" className="mw-button mw-button--primary" disabled={kind === "starting" || !plan.placing.allowed || !chosen.length || secondsLeft === 0}
              onClick={() => start(chosen.map((row) => ({ symbol: row.coin.symbol, tier: row.tier })))}>
              {kind === "starting" ? "Starting…" : `Place ${stops(chosen.length)} on Coinbase`}
            </button>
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
