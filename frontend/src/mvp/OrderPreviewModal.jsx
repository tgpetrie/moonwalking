import { useEffect, useId, useReducer, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { buildOrderTicket, freeSize, loadOrderRules, previewOrder, rowBalance, snapSize, submitOrder } from "./coinbaseOrdersClient.js";
import { assumptionsFor } from "./levelPlaybook.js";
import { Picker, Step, cash, exact, note, price, useDialogKeys, useSecondsLeft } from "./orderDialog.jsx";
import { coins as count } from "./portfolioFormat.js";
import { buyBackPrice, decimal } from "./portfolioPlan.js";
import { knownCosts, levelPrice, postureFacts } from "./postureResolver.js";
import { LIMIT_BUFFER_PCT, MID_LIMIT_BUFFER_PCT } from "./stopLimit.js";
import { More, Outcome, PriceHistory, StopLine, StopPicker, closeText, oddsText, stopText } from "./StopPicker.jsx";
import { stopHistories } from "./stopSweepClient.js";
import { USUAL_PLACE, tierNear } from "./stopTiers.js";
import "../styles/order-preview.css";

const INTENTS = [
  { key: "protect", name: "Protect / Stop-Limit", what: "Sells only if the price falls to your stop." },
  { key: "trim", name: "Trim / Limit Sell", what: "Sells once the price rises to your target." },
];
const SHARES = [25, 50, 100].map((share) => [share, `${share}%`]);
// Coinbase is asked for its preview once the slider has been still for this long.
const SLIDE_WAIT_MS = 400;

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

/** The order for the choices as they are. Its preview is asked for after `wait` ms, or not at all with real orders off. */
function draw(state, wait = 0) {
  if (state.rules === undefined) return state;
  const { shares, ...choice } = state.choice;
  const ticket = buildOrderTicket({ ...choice, slicePct: shares[choice.intent], holding: state.holding, rules: state.rules, bid: state.bid });
  return { ...state, ticket, phase: { kind: ticket.unavailable ? "idle" : state.readOnly ? "readonly" : "loading", wait } };
}

function reducer(state, action) {
  switch (action.type) {
    case "rules":
      return draw({ ...state, rules: action.rules });
    case "choose": // also "refresh", with nothing changed
      return LOCKED.has(state.phase.kind) ? state
        : draw({ ...state, holding: action.holding, bid: action.bid, choice: { ...state.choice, ...action.choice } }, action.wait);
    case "phase": // answers for a ticket that is no longer shown are dropped
      return action.ticket !== state.ticket ? state
        : { ...state, phase: action.phase, readOnly: action.readOnly ?? state.readOnly };
    default:
      return state;
  }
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

function PlacedOrder({ result, again, fee }) {
  const { payload: order } = result;
  return (
    <section className="order-preview__notice" data-tone="ok" role="status">
      <strong>Order placed on Coinbase</strong>
      {order.reconciled ? <p>The first answer was lost, so the order was looked up on Coinbase and found.</p> : null}
      <Rows rows={[
        ["Sell", `${exact(order.base_size)} ${order.symbol} on ${order.product_id}`],
        order.stop_price && ["Stop", price(order.stop_price)],
        ["Limit", price(order.limit_price)],
        fee != null && ["Coinbase fee if it sells", `about ${cash(fee)}`],
        again && ["Buy the same back at", `${price(again)} or lower`],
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

/** The two ways to sell, each with what it does. */
function Ways({ value, disabled, onChange }) {
  const id = useId();
  return (
    <div className="order-ways" role="group" aria-label="Order type">
      {INTENTS.map(({ key, name, what }) => (
        <button key={key} type="button" aria-pressed={key === value} disabled={disabled}
          aria-labelledby={`${id}-${key}`} aria-describedby={`${id}-${key}-what`} onClick={() => onChange(key)}>
          <b id={`${id}-${key}`}>{name}</b>
          <span id={`${id}-${key}-what`}>{what}</span>
        </button>
      ))}
    </div>
  );
}

/** Every number of the order, for who wants to see them. */
function OrderDetails({ symbol, ticket, terms, preview, again }) {
  const { limit_buffer: buffer, stop_price: stop } = terms;
  const { bufferPct } = ticket;
  return (
    <section className="order-details" aria-label="Order details">
      <p><b>{preview ? "Coinbase preview" : "Estimate"}</b> {ticket.basis}</p>
      <Rows rows={[
        ["Sell", `${exact(terms.base_size)} ${symbol}${preview ? ` on ${preview.product_id}` : ""}`],
        stop && ["Stop", price(stop)],
        ["Limit", price(terms.limit_price)],
        preview && ["Live bid", price(preview.best_bid)],
        ["Slippage buffer", buffer ? `${share(buffer.pct)} · up to ${cash(buffer.value)}` : "None: it can't sell below the limit"],
        ["Before fee", cash(terms.gross_proceeds)],
        [preview ? "Coinbase fee" : "Estimated fee", `${cash(terms.estimated_fee)} (${share(terms.commission_rate_pct)})`],
      ]} />
      {again ? <p>Price has to drop {share((1 - again / terms.limit_price) * 100)} below your limit before that money buys the same {exact(terms.base_size)} {symbol} again. The fee is counted both times.</p> : null}
      {stop && bufferPct ? (
        <p>The limit sits about {bufferPct}% under the stop so a fast drop can still fill{bufferPct > LIMIT_BUFFER_PCT ? `. It is wider here because this coin trades under ${bufferPct > MID_LIMIT_BUFFER_PCT ? "$250K" : "$1M"} a day` : ""}.</p>
      ) : null}
    </section>
  );
}

/** What past prices say about the coin, asked for once a stop is on screen. Undefined while they load. */
function useHistory(symbol, wanted) {
  const [history, setHistory] = useState();
  const ask = wanted && !history;
  useEffect(() => {
    if (!ask) return undefined;
    const controller = new AbortController();
    const failed = { available: false, reason: "Past prices did not load." };
    stopHistories([symbol], { signal: controller.signal }).then(({ coins }) => coins?.[symbol] ?? failed, () => failed)
      .then((found) => { if (!controller.signal.aborted) setHistory(found); });
    return () => controller.abort();
  }, [symbol, ask]);
  return history;
}

function OrderDialog({ holding, initialIntent, initialPlace, onClose, onPlaced }) {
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
      intent: initialIntent, place: initialPlace, shares: USUAL_SHARE, size: freeSize(holding, USUAL_SHARE[initialIntent]),
    },
  }));
  const { choice, ticket, phase, readOnly, rules } = state;
  // Its bid outlives the phase it came in, so every step of the slider can go by it.
  const answered = useRef({});
  if (phase.deadline) answered.current = phase;
  const protect = choice.intent === "protect";
  const history = useHistory(symbol, protect);

  useEffect(() => {
    let active = true;
    loadOrderRules(latest.current).catch(() => null).then((loaded) => { if (active) dispatch({ type: "rules", rules: loaded }); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (phase.kind !== "loading" || !ticket) return undefined;
    const controller = new AbortController();
    const ask = () => previewOrder(ticket.body, { signal: controller.signal }).then(
      (preview) => ({ readOnly: false, phase: { kind: "ready", preview, deadline: Date.now() + preview.expires_in_seconds * 1000 } }),
      (error) => (error.code === "live_orders_disabled"
        ? { readOnly: true, phase: { kind: "readonly" } } : { phase: blocked(error) }),
    ).then((answer) => { if (!controller.signal.aborted) dispatch({ type: "phase", ticket, ...answer }); });
    if (!phase.wait) ask();
    const timer = phase.wait ? setTimeout(ask, phase.wait) : null;
    return () => { clearTimeout(timer); controller.abort(); };
  }, [phase, ticket]);

  // With real orders off there is nothing to confirm, so the numbers follow the price.
  useEffect(() => { if (readOnly) dispatch({ type: "choose", holding, bid: null }); }, [readOnly, holding]);

  // The order stays as previewed while prices move, but a stop that the price
  // has reached would be refused, or would sell at once.
  const now = postureFacts(holding);
  const live = now.priceTrusted ? now.price : null;
  const stopPrice = (phase.preview ?? ticket?.estimate)?.stop_price;
  const reached = !readOnly && Boolean(stopPrice && live !== null && decimal(stopPrice).gte(live));

  const secondsLeft = useSecondsLeft(phase.kind === "ready" ? phase.deadline : null);
  const expired = secondsLeft === 0;
  const locked = LOCKED.has(phase.kind);
  // Closing mid-send would hide the answer to a live order.
  const close = () => { if (phase.kind !== "sending") onClose?.(); };
  useDialogKeys(panel, close);

  const choose = (change = {}, wait = 0) => dispatch({ type: "choose", choice: change, wait, holding: latest.current, bid: freshBid(answered.current) });
  const slide = (place) => choose({ place }, SLIDE_WAIT_MS);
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
  // A resting sale can cost less than the fee for buying at once, so the higher one counts.
  const buyFee = terms && Math.max(terms.commission_rate_pct / 100, holding.fee_rate ?? 0);
  const again = terms && buyBackPrice(terms.net_proceeds, terms.base_size, buyFee, terms.limit_price, terms.stop_price, rules?.price_increment);
  const notes = preview ? [...(preview.warnings || []), ...(preview.adjustments || [])] : [];

  const { coin, step } = ticket ?? {};
  const size = terms && `${exact(terms.base_size)} ${symbol}`;
  const worth = terms && live !== null ? decimal(terms.base_size).times(live).toNumber() : null;
  const away = terms && live !== null && !reached ? Math.abs(1 - (terms.stop_price ?? terms.limit_price) / live) * 100 : null;
  const fee = { rate: assumptionsFor(holding).feePct / 100, known: holding.fee_rate != null };
  const paid = knownCosts([holding])[symbol];
  const message = ticket?.unavailable ? <p className="order-preview__message" role="status">{ticket.unavailable}</p> : null;
  const details = terms ? <OrderDetails {...{ symbol, ticket, terms, preview, again }} /> : null;
  const { label } = tierNear(choice.place);

  const steps = <>
    <Step number={1} title="What do you want to do?">
      <Ways value={choice.intent} disabled={locked} onChange={(intent) => choose({ intent, size: freeSize(latest.current, choice.shares[intent]) })} />
    </Step>
    <Step number={2} title={`How much of your ${symbol}?`} aside={terms ? [size, worth !== null && cash(worth), choice.size && "all that is free"].filter(Boolean).join(" · ") : null}>
      <Picker label="Share of position" options={SHARES} value={choice.size ? null : choice.shares[choice.intent]} disabled={locked} onChange={setShare} />
      {hasLock ? <LockedNotice balance={balance} symbol={symbol} short={short} /> : null}
      {instead ? <button type="button" className="mw-button mw-button--ghost mw-button--sm" onClick={() => choose({ size: instead.toFixed() })}>Use the free {exact(instead)} {symbol}</button> : null}
    </Step>
    <Step number={3} title={protect ? `How far can ${symbol} fall before it sells?` : "At what price?"}>
      {message && !coin ? message : protect ? <>
        <StopPicker label={`${symbol} stop, how close to the price`} place={choice.place} disabled={locked || !coin} onChange={slide}
          said={terms ? `${label}: stop ${price(terms.stop_price)}, keeps at least ${cash(terms.net_proceeds)}` : label}>
          {terms ? <StopLine {...{ coin, step }} place={choice.place} stop={terms.stop_price} under={away} /> : null}
        </StopPicker>
        {coin ? <PriceHistory {...{ coin, step, history, fee, paid }} place={choice.place} reading={!history} disabled={locked} onChange={slide}
          gain={paid === null || !terms ? null : terms.net_proceeds - paid * terms.base_size} /> : null}
      </> : terms ? (
        <div className="stop-picker">
          <p className="stop-picker__name">{price(terms.limit_price)}</p>
          <p className="stop-picker__line">{ticket.basis}{away === null ? "" : `, ${away.toFixed(2)}% above the price now`}.</p>
        </div>
      ) : null}
    </Step>
    {terms ? (
      <Outcome {...{ symbol, again }} keeps={terms.net_proceeds} fee={terms.estimated_fee} now={worth} feeKnown={Boolean(preview) || fee.known} busy={phase.kind === "loading"}
        what={protect ? stopText({ symbol, size: terms.base_size, stop: terms.stop_price, limit: terms.limit_price })
          : `Once one ${symbol} rises to ${price(terms.limit_price)}, this sells ${size}, never for less than that.`}
        odds={coin ? oddsText(history, step) : null} warnings={[coin && closeText(coin, step, fee), ...notes.map(note)]}>
        <More name="Order details">{details}</More>
      </Outcome>
    ) : coin ? message : null}
  </>;

  return createPortal(
    <div className="order-preview" onMouseDown={(event) => { if (event.target === event.currentTarget && !locked) close(); }}>
      <div className="order-preview__panel" role="dialog" aria-modal="true" aria-labelledby={title} tabIndex={-1} ref={panel}>
        <header>
          <div>
            <h2 id={title}>Sell {symbol} on Coinbase</h2>
            <p>{now.units === null ? "" : `You have ${count(now.units)} ${symbol}${live === null ? "" : `, worth ${cash(now.units * live)}`}. `}
              {live === null ? "There is no live price right now." : `One ${symbol} is ${levelPrice(live)} now.`}</p>
          </div>
          <button type="button" className="order-preview__close" aria-label="Close order preview" disabled={phase.kind === "sending"} onClick={close}>×</button>
        </header>

        <div className="order-preview__body">
          {phase.kind === "placed" ? <PlacedOrder result={phase.result} again={again} fee={preview?.estimated_fee} />
            : phase.kind === "unknown" ? <><UnknownOrder phase={phase} />{details}</> : steps}
        </div>

        <footer>
          {reached && !locked ? (
            <section className="order-preview__notice" data-tone="danger" role="alert">
              <strong>Price has reached this stop</strong>
              <p>{symbol} is at {price(now.price)}, at or below the {price(stopPrice)} stop. Refresh the preview for a level under the price.</p>
            </section>
          ) : phase.kind === "blocked" && !(hasLock && phase.error.code === "balance_locked") ? <BlockedOrder error={phase.error} /> : null}
          {phase.kind === "placed" ? <button type="button" className="mw-button mw-button--primary" onClick={close}>Done</button>
            : phase.kind === "unknown" ? <>
              <button type="button" className="mw-button mw-button--ghost" onClick={close}>Close</button>
              {phase.result.code === "preview_not_found" ? null
                : <button type="button" className="mw-button mw-button--primary" onClick={() => send({ retry: true })}>Check again</button>}
            </> : <>
              <p className="order-preview__timer" data-urgent={secondsLeft !== null && secondsLeft <= 10 ? "" : undefined}>
                {readOnly ? <span role="status">Real orders are off, so nothing can be placed yet. These numbers are estimates.</span>
                  : phase.kind === "loading" ? "Getting Coinbase's preview…"
                    : secondsLeft === null ? null
                      : expired ? <span role="status">Preview expired. Refresh it to continue.</span>
                        : <span role="timer">Preview expires in {secondsLeft}s</span>}
              </p>
              {readOnly ? null : <button type="button" className="mw-button mw-button--ghost" disabled={locked || phase.kind === "loading"} onClick={() => choose()}>Refresh Preview</button>}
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
export default function OrderPreviewModal({ holding, initialIntent = "protect", initialPlace = USUAL_PLACE, onClose, onPlaced }) {
  // A coin that sells out leaves the page's list. The answer about its order
  // must not leave the screen with it, so the last row stays until it is closed.
  const last = useRef(null);
  if (holding) last.current = holding;
  if (!last.current) return null;
  const close = () => { last.current = null; onClose?.(); };
  return <OrderDialog key={last.current.symbol} holding={last.current} onClose={close} {...{ initialIntent, initialPlace, onPlaced }} />;
}
