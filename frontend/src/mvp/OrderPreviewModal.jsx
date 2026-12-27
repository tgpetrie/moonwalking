import { useEffect, useId, useReducer, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { buildOrderTicket, freeSize, loadOrderRules, previewOrder, rowBalance, snapSize, submitOrder } from "./coinbaseOrdersClient.js";
import { decimal } from "./portfolioPlan.js";
import { postureFacts } from "./postureResolver.js";
import { LIMIT_BUFFER_PCT, MID_LIMIT_BUFFER_PCT } from "./stopLimit.js";
import "../styles/order-preview.css";

const INTENTS = [["protect", "Protect / Stop-Limit"], ["trim", "Trim / Limit Sell"]];
const PRESETS = [["swing", "Swing 2.5x ATR"], ["tight", "Tight Lock-Gains"]];
const SHARES = [25, 50, 100].map((share) => [share, `${share}%`]);

const NOTES = {
  WIDE_SPREAD: "The gap between buyers and sellers is wide right now, over 1%.",
  WIDE_LIMIT_BUFFER: "This coin's price steps are coarse, so the limit sits more than 5% under the stop.",
  LIMIT_LOWERED_TO_KEEP_GAP: "The limit was lowered to stay 2 price steps under the stop.",
};
const note = (code) => NOTES[code] || `Coinbase says: ${String(code).replace(/_/g, " ").toLowerCase()}`;

/** Every digit that will be sent, grouped for reading. Rounding here could hide a wrong price. */
function exact(value, minPlaces = 0) {
  const number = decimal(value);
  if (!number) return "Unavailable";
  const [whole, part] = number.toFixed(Math.max(minPlaces, number.decimalPlaces())).split(".");
  return whole.replace(/\B(?=(\d{3})+$)/g, ",") + (part ? `.${part}` : "");
}
const price = (value) => (decimal(value) ? `$${exact(value, 2)}` : "Unavailable");
function cash(value) {
  const number = decimal(value);
  if (!number) return "Unavailable";
  return number.gt(0) && number.lt(0.01) ? "Under $0.01" : `$${exact(number.toFixed(2), 2)}`;
}
const share = (value) => `${Number(value).toFixed(2)}%`;

// One reducer, so a preview can never be shown next to a ticket it was not for.
// Phases: loading, idle (no order to preview), ready, readonly, blocked,
// sending, unknown, placed. The last three hold one order and lock the choices.
const LOCKED = new Set(["sending", "unknown", "placed"]);
// A stop usually covers the whole position; a trim usually takes a slice.
const USUAL_SHARE = { protect: 100, trim: 25 };

const blocked = (error) => ({ kind: "blocked", error, deadline: Date.now() + 30_000 });
/** The live bid in the last answer, preview or refusal, until it is too old to price an order from. */
const freshBid = ({ error, preview, deadline }) => (Date.now() < deadline ? (error?.payload ?? preview)?.best_bid : null);

function draw(state) {
  if (state.rules === undefined) return state;
  const { shares, ...choice } = state.choice;
  const ticket = buildOrderTicket({ ...choice, slicePct: shares[choice.intent], holding: state.holding, rules: state.rules, bid: state.bid });
  return { ...state, ticket, phase: { kind: ticket.unavailable ? "idle" : "loading" } };
}

function reducer(state, action) {
  switch (action.type) {
    case "rules":
      return draw({ ...state, rules: action.rules });
    case "choose": // also "refresh", with nothing changed
      return LOCKED.has(state.phase.kind) ? state
        : draw({ ...state, holding: action.holding, bid: action.bid, choice: { ...state.choice, ...action.choice } });
    case "phase": // answers for a ticket that is no longer shown are dropped
      return action.ticket !== state.ticket ? state
        : { ...state, phase: action.phase, readOnly: action.readOnly ?? state.readOnly };
    default:
      return state;
  }
}

/** Whole seconds until `deadline`, or null without one. Read from the clock, so a throttled tab is never wrong. */
function useSecondsLeft(deadline) {
  const [, tick] = useState(0);
  useEffect(() => {
    if (!deadline) return undefined;
    const timer = setInterval(() => tick((n) => n + 1), 250);
    return () => clearInterval(timer);
  }, [deadline]);
  return deadline ? Math.max(0, Math.ceil((deadline - Date.now()) / 1000)) : null;
}

/** Focus starts in the dialog, stays there, and goes back where it was. */
function useDialogKeys(panel, close) {
  const closing = useRef(close);
  closing.current = close;
  useEffect(() => {
    const before = document.activeElement;
    panel.current?.focus();
    const onKey = (event) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        closing.current();
      } else if (event.key === "Tab") {
        const stops = [...(panel.current?.querySelectorAll("button:not(:disabled)") ?? [])];
        const [from, to] = event.shiftKey ? [stops[0], stops.at(-1)] : [stops.at(-1), stops[0]];
        const active = document.activeElement;
        // A button that was just disabled drops focus to the page behind.
        if (!panel.current?.contains(active) || active === from || (active === panel.current && event.shiftKey)) {
          event.preventDefault();
          to?.focus();
        }
      }
    };
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("keydown", onKey, true);
      before?.focus?.();
    };
  }, [panel]);
}

function Picker({ label, options, value, onChange, disabled }) {
  return (
    <div className="order-preview__picker" role="group" aria-label={label}>
      {options.map(([key, text]) => (
        <button key={key} type="button" aria-pressed={key === value} disabled={disabled} onClick={() => onChange(key)}>{text}</button>
      ))}
    </div>
  );
}

const Rows = ({ rows }) => (
  <dl className="order-preview__rows">
    {rows.filter(Boolean).map(([name, value, strong]) => (
      <div key={name} data-strong={strong || undefined}><dt>{name}</dt><dd>{value}</dd></div>
    ))}
  </dl>
);

/** Free against locked, with the orders doing the locking. */
function LockedNotice({ balance, symbol, short }) {
  const free = decimal(balance.free);
  return (
    <section className="order-preview__notice" data-tone={short ? "danger" : "caution"} role={short ? "alert" : undefined} aria-label="Locked balance">
      <strong>{free?.gt(0) ? `${exact(free)} of ${exact(balance.total)} ${symbol} is free to sell` : `All ${exact(balance.total)} ${symbol} is locked`}</strong>
      <p>{exact(balance.locked)} {symbol} is locked on Coinbase{free?.gt(0) ? "." : ". Cancel an open order there to free it."}</p>
      {balance.open_sells?.length ? (
        <ul>
          {balance.open_sells.map((order, index) => (
            <li key={order.order_id || index}>
              {[
                order.size != null && `${exact(order.size)} ${symbol}`, order.product_id,
                order.stop_price && `stop ${price(order.stop_price)}`, order.limit_price && `limit ${price(order.limit_price)}`,
                order.stranded && "stop reached but not filled, so it no longer protects you",
              ].filter(Boolean).join(" · ")}
            </li>
          ))}
        </ul>
      ) : null}
      {balance.orders_known ? null : <p>Some of the orders behind this could not be read.</p>}
    </section>
  );
}

function PlacedOrder({ result }) {
  const { payload: order } = result;
  return (
    <section className="order-preview__notice" data-tone="ok" role="status">
      <strong>Order placed on Coinbase</strong>
      {order.reconciled ? <p>The first answer was lost, so the order was looked up on Coinbase and found.</p> : null}
      <Rows rows={[
        ["Sell", `${exact(order.base_size)} ${order.symbol} on ${order.product_id}`],
        order.stop_price && ["Stop", price(order.stop_price)],
        ["Limit", price(order.limit_price)],
        order.venue_status && ["Status", String(order.venue_status).toLowerCase()],
        ["Order ID", <code key="id">{order.order_id}</code>],
      ]} />
    </section>
  );
}

function UnknownOrder({ phase }) {
  const forgotten = phase.result.code === "preview_not_found";
  return (
    <section className="order-preview__notice" data-tone="danger" role="alert">
      <strong>Coinbase has not confirmed this order</strong>
      <p>{forgotten
        ? "It may or may not exist, and the server no longer remembers it. Look for it in your open orders on Coinbase before placing another."
        : "It may or may not exist. Checking again is safe: this order can only be placed once."}</p>
      {forgotten ? null : <p>{phase.result.message}</p>}
      <p>Client order ID: <code>{phase.preview.client_order_id}</code></p>
    </section>
  );
}

/** Why there is no order to confirm. */
function BlockedOrder({ error }) {
  const { errors, order } = error.payload || {};
  return (
    <section className="order-preview__notice" data-tone="danger" role="alert">
      <strong>{error.message}</strong>
      {errors?.length ? <p>Coinbase&apos;s reason: {errors.join(", ")}</p> : null}
      {order?.order_id ? <p>Order ID: <code>{order.order_id}</code></p> : null}
    </section>
  );
}

function OrderDialog({ holding, initialIntent, initialPreset, onClose, onPlaced }) {
  const { symbol } = holding;
  const title = useId();
  const panel = useRef(null);
  const sending = useRef(false);
  // The page keeps polling. A new price must not change an order being
  // confirmed, so the ticket reads the latest holding only on a user's action.
  const latest = useRef(holding);
  latest.current = holding;
  const [state, dispatch] = useReducer(reducer, null, () => ({
    holding, rules: undefined, ticket: null, readOnly: false, phase: { kind: "loading" },
    choice: {
      intent: initialIntent, preset: initialPreset, shares: USUAL_SHARE, size: freeSize(holding, USUAL_SHARE[initialIntent]),
    },
  }));
  const { choice, ticket, phase, readOnly, rules } = state;

  useEffect(() => {
    let active = true;
    loadOrderRules(latest.current).catch(() => null).then((loaded) => { if (active) dispatch({ type: "rules", rules: loaded }); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!ticket || ticket.unavailable) return undefined;
    const controller = new AbortController();
    previewOrder(ticket.body, { signal: controller.signal }).then(
      (preview) => ({ readOnly: false, phase: { kind: "ready", preview, deadline: Date.now() + preview.expires_in_seconds * 1000 } }),
      (error) => (error.code === "live_orders_disabled"
        ? { readOnly: true, phase: { kind: "readonly" } } : { phase: blocked(error) }),
    ).then((answer) => { if (!controller.signal.aborted) dispatch({ type: "phase", ticket, ...answer }); });
    return () => controller.abort();
  }, [ticket]);

  // The order stays as previewed while prices move, but a stop that the price
  // has reached would be refused, or would sell at once.
  const now = postureFacts(holding);
  const stopPrice = (phase.preview ?? ticket?.estimate)?.stop_price;
  const reached = Boolean(stopPrice && now.priceTrusted && decimal(stopPrice).gte(now.price));

  const secondsLeft = useSecondsLeft(phase.kind === "ready" ? phase.deadline : null);
  const expired = secondsLeft === 0;
  const locked = LOCKED.has(phase.kind);
  // Closing mid-send would hide the answer to a live order.
  const close = () => { if (phase.kind !== "sending") onClose?.(); };
  useDialogKeys(panel, close);

  const choose = (change = {}) => dispatch({ type: "choose", choice: change, holding: latest.current, bid: freshBid(phase) });
  const setShare = (value) => choose({ shares: { ...choice.shares, [choice.intent]: value }, size: null });

  async function send({ retry }) {
    // The ref also stops a second click that lands before the button is disabled.
    if (sending.current || (!retry && (reached || Date.now() >= phase.deadline))) return;
    sending.current = true;
    const { preview } = phase;
    dispatch({ type: "phase", ticket, phase: { kind: "sending", preview, retry } });
    const result = await submitOrder(preview, { retry });
    sending.current = false;
    if (result.outcome === "refused") {
      const off = result.code === "live_orders_disabled";
      dispatch({ type: "phase", ticket, readOnly: off || undefined, phase: off ? { kind: "readonly" } : blocked(result) });
    } else {
      dispatch({ type: "phase", ticket, phase: { kind: result.outcome, preview, result } });
      if (result.outcome === "placed") onPlaced?.(result.payload);
    }
  }

  const preview = phase.preview ?? null;
  const terms = preview ?? ticket?.estimate ?? null;
  const balance = preview?.balance ?? phase.error?.payload?.balance ?? rowBalance(state.holding);
  // Only an amount the order asks for and the balance can't give is a problem.
  const short = Boolean(ticket?.body && balance && decimal(ticket.body.base_size).gt(balance.free));
  const instead = short && !locked ? snapSize(balance.free, rules?.base_increment) : null;
  const hasLock = Boolean(decimal(balance?.locked)?.gt(0));
  const protect = choice.intent === "protect";
  const buffer = terms?.limit_buffer;
  const notes = preview ? [...(preview.warnings || []), ...(preview.adjustments || [])] : [];

  return createPortal(
    <div className="order-preview" onMouseDown={(event) => { if (event.target === event.currentTarget && !locked) close(); }}>
      <div className="order-preview__panel" role="dialog" aria-modal="true" aria-labelledby={title} tabIndex={-1} ref={panel}>
        <header>
          <h2 id={title}>Sell {symbol} on Coinbase</h2>
          <button type="button" className="order-preview__close" aria-label="Close order preview" disabled={phase.kind === "sending"} onClick={close}>×</button>
        </header>

        {phase.kind === "placed" ? <PlacedOrder result={phase.result} /> : <>
          <div className="order-preview__choices">
            <Picker label="Order type" options={INTENTS} value={choice.intent} disabled={locked}
              onChange={(intent) => choose({ intent, size: freeSize(latest.current, choice.shares[intent]) })} />
            {protect ? <Picker label="Stop preset" options={PRESETS} value={choice.preset} disabled={locked} onChange={(preset) => choose({ preset })} /> : null}
            <Picker label="Share of position" options={SHARES} value={choice.size ? null : choice.shares[choice.intent]} disabled={locked} onChange={setShare} />
          </div>

          {readOnly ? (
            <section className="order-preview__notice" data-tone="caution" role="status">
              <strong>Read-only preview</strong>
              <p>Live orders are off on this server (ENABLE_LIVE_COINBASE_ORDERS). These are BHABIT&apos;s estimates, not Coinbase&apos;s numbers, and nothing can be placed.</p>
            </section>
          ) : null}
          {reached && !locked ? (
            <section className="order-preview__notice" data-tone="danger" role="alert">
              <strong>Price has reached this stop</strong>
              <p>{symbol} is at {price(now.price)}, at or below the {price(stopPrice)} stop. Refresh the preview for a level under the price.</p>
            </section>
          ) : ticket?.warning ? (
            <section className="order-preview__notice" data-tone="danger" role="alert"><strong>{ticket.warning}</strong></section>
          ) : null}
          {phase.kind === "unknown" ? <UnknownOrder phase={phase} /> : hasLock ? <LockedNotice balance={balance} symbol={symbol} short={short} /> : null}
          {phase.kind === "blocked" && !(hasLock && phase.error.code === "balance_locked") ? <BlockedOrder error={phase.error} /> : null}
          {instead ? <button type="button" className="mw-button mw-button--ghost mw-button--sm" onClick={() => choose({ size: instead.toFixed() })}>Use the free {exact(instead)} {symbol}</button> : null}
          {ticket?.unavailable ? <p className="order-preview__message" role="status">{ticket.unavailable}</p> : null}

          {terms ? (
            <section aria-label="Order details" aria-busy={phase.kind === "loading"}>
              <p className="order-preview__source"><b>{preview ? "Coinbase preview" : "Estimate"}</b> {ticket.basis}</p>
              <Rows rows={[
                ["Sell", `${exact(terms.base_size)} ${symbol}${preview ? ` on ${preview.product_id}` : ""}`],
                protect && ["Stop", price(terms.stop_price)],
                ["Limit", price(terms.limit_price)],
                preview && ["Live bid", price(preview.best_bid)],
                ["Slippage buffer", buffer ? `${share(buffer.pct)} · up to ${cash(buffer.value)}` : "None: it can't sell below the limit"],
                ["Before fee", cash(terms.gross_proceeds)],
                [preview ? "Coinbase fee" : "Estimated fee", `${cash(terms.estimated_fee)} (${share(terms.commission_rate_pct)})`],
                ["You keep at the limit", cash(terms.net_proceeds), true],
              ]} />
              {protect && ticket.bufferPct ? (
                <p className="order-preview__message">
                  The limit sits about {ticket.bufferPct}% under the stop so a fast drop can still fill{ticket.bufferPct > LIMIT_BUFFER_PCT ? `. It is wider here because this coin trades under ${ticket.bufferPct > MID_LIMIT_BUFFER_PCT ? "$250K" : "$1M"} a day` : ""}. If price falls past the limit, the order may not fill.
                </p>
              ) : null}
              {notes.length ? <ul className="order-preview__notes">{notes.map((code) => <li key={code}>{note(code)}</li>)}</ul> : null}
            </section>
          ) : null}
        </>}

        <footer>
          {phase.kind === "placed" ? <button type="button" className="mw-button mw-button--primary" onClick={close}>Done</button>
            : phase.kind === "unknown" ? <>
              <button type="button" className="mw-button mw-button--ghost" onClick={close}>Close</button>
              {phase.result.code === "preview_not_found" ? null
                : <button type="button" className="mw-button mw-button--primary" onClick={() => send({ retry: true })}>Check again</button>}
            </> : <>
              <p className="order-preview__timer" data-urgent={secondsLeft !== null && secondsLeft <= 10 ? "" : undefined}>
                {phase.kind === "loading" ? "Getting Coinbase's preview…"
                  : secondsLeft === null ? null
                    : expired ? <span role="status">Preview expired. Refresh it to continue.</span>
                      : <span role="timer">Preview expires in {secondsLeft}s</span>}
              </p>
              <button type="button" className="mw-button mw-button--ghost" disabled={locked || phase.kind === "loading"} onClick={() => choose()}>Refresh Preview</button>
              <button type="button" className="mw-button mw-button--primary" disabled={phase.kind !== "ready" || expired || reached} onClick={() => send({ retry: false })}>
                {phase.kind === "sending" ? (phase.retry ? "Checking…" : "Placing…") : "Confirm & Place on Coinbase"}
              </button>
            </>}
        </footer>
      </div>
    </div>,
    document.body,
  );
}

/**
 * Previews one sell order with Coinbase and places it only on Confirm.
 *
 * Pass the page's live row, looked up on each render, not a copy saved on
 * click: Refresh Preview works out new levels from whatever row is here then.
 * Keep it mounted until `onClose`, even if the coin or its sheet goes away: it
 * may be holding the answer about a real order.
 */
export default function OrderPreviewModal({ holding, initialIntent = "protect", initialPreset = "swing", onClose, onPlaced }) {
  // A coin that sells out leaves the page's list. The answer about its order
  // must not leave the screen with it, so the last row stays until it is closed.
  const last = useRef(null);
  if (holding) last.current = holding;
  if (!last.current) return null;
  const close = () => { last.current = null; onClose?.(); };
  return <OrderDialog key={last.current.symbol} holding={last.current} onClose={close} {...{ initialIntent, initialPreset, onPlaced }} />;
}
