import { useEffect, useRef, useState } from "react";
import { Leaves, Notice, exact, holding, price } from "./orderDialog.jsx";
import { dateTime } from "./portfolioFormat.js";
import { buyBackPrice } from "./portfolioPlan.js";
import { levelPrice } from "./postureResolver.js";
import { movingStops, startMoving, stopMoving } from "./stopSweepClient.js";

// The stops that already rest on Coinbase, each with a switch that lets it move
// up (backend/moving_stops.py). The server does the moving, so this window can be
// closed. While live orders are off a switch starts practice instead.

const ALL = "all";

/** Which stops move, read again with every plan. `change` switches one, or ALL. */
export function useMovingStops(planId) {
  const [state, setState] = useState({ list: null, busy: null, failed: null });
  const life = useRef(null);

  useEffect(() => {
    if (!planId) return undefined;
    const controller = new AbortController();
    const { signal } = controller;
    life.current = signal;
    const show = (next) => { if (!signal.aborted) setState({ list: null, busy: null, failed: null, ...next }); };
    movingStops({ signal }).then((list) => show({ list }), (error) => show({ failed: { error } }));
    return () => controller.abort();
  }, [planId]);

  async function change(orderId, request) {
    const signal = life.current;
    setState((now) => ({ ...now, busy: orderId, failed: null }));
    let next;
    try {
      next = { list: await request() };
    } catch (error) {
      // It may have been done with the answer lost, so ask how things are.
      const list = await movingStops({ signal }).catch(() => null);
      next = { failed: { orderId, error }, ...(list ? { list } : {}) };
    }
    if (!signal.aborted) setState((now) => ({ ...now, ...next, busy: null }));
  }

  return { ...state, change };
}

/** What a stop that moves is doing now. */
function Follow({ follow, live }) {
  const { state, note, moves } = follow;
  if (state === "paused") return <p data-tone="caution">It no longer moves up. {note}</p>;
  if (state === "ended") return <p data-tone="caution">{note}</p>;
  const next = `${follow.live ? "Moves" : moves ? "Moves again" : "Would move"} when an hour closes above ${levelPrice(follow.moves_above)}`;
  const times = moves ? `moved ${moves === 1 ? "once" : `${moves} times`}, last ${dateTime(follow.moved_at * 1000)}` : null;
  return <>
    {!follow.live && moves ? <p>In practice it would be at <b>{price(follow.stop_price)}</b> now.</p> : null}
    <p>{[next, times].filter(Boolean).join(" · ")}</p>
    {follow.sent_stop ? <p data-tone="caution">Coinbase has not confirmed the move to {price(follow.sent_stop)} yet.</p> : null}
    {note ? <p data-tone="caution">{note}</p> : null}
    {live && !follow.live ? <p>This is practice. Switch it off and on again to move the real stop.</p> : null}
  </>;
}

const EVENTS = {
  on: (e) => `starts from ${price(e.stop)}`,
  moved: (e) => `moved from ${price(e.old_stop)} to ${price(e.new_stop)}`,
  off: () => "switched off",
  refused: (e) => `could not move. ${e.note}`,
  paused: (e) => `no longer moves. ${e.note}`,
  ended: (e) => e.note,
};

function Lately({ log }) {
  if (!log.length) return null;
  return (
    <details className="stop-sweep__log">
      <summary>What happened lately</summary>
      <ul>{log.map((event, i) => (
        <li key={`${event.order_id}-${event.at}-${i}`}>
          {dateTime(event.at * 1000)}, <b>{event.symbol}</b>{event.live ? "" : " (practice)"}: {EVENTS[event.event]?.(event)}
        </li>
      ))}</ul>
    </details>
  );
}

export default function RestingStops({ coins, moving, live, fee }) {
  const { list, busy, failed, change } = moving;
  const follows = new Map((list?.stops ?? []).map((follow) => [follow.order_id, follow]));
  const stops = coins.flatMap((coin) => coin.resting.map((stop) => ({ coin, stop, follow: follows.get(stop.order_id) })));
  if (!stops.length) return null;
  const going = [...follows.values()].filter((follow) => follow.state === "on");
  // Not where some of them are out of sight.
  const allOff = going.length > 1 && stops.filter(({ follow }) => follow?.state === "on").length === going.length;
  const switches = Boolean(list?.enabled);
  return (
    <section className="stop-sweep__resting" aria-label="Stops on Coinbase">
      <header className="stop-sweep__sum">
        <h3>Stops on Coinbase</h3>
        {allOff ? <button type="button" className="mw-button mw-button--ghost mw-button--sm" disabled={busy !== null} onClick={() => change(ALL, () => stopMoving())}>Switch all off</button> : null}
        {switches ? <p className="order-preview__message">{live
          ? "Switch on the ones that should move up. When an hour closes far enough above its last high, the stop goes up to keep its distance. It never moves down. If Coinbase refuses a move, the old stop stays."
          : "Live orders are off, so this is practice: nothing is sent to Coinbase. Switch one on to see where its stop would go as the price rises."}</p>
          : list ? <p className="order-preview__message">They stay where they are. Moving stops is switched off on this server.</p> : null}
      </header>
      {failed && !failed.orderId ? <Notice><p>Which of these move up could not be read. {failed.error.message}</p></Notice> : null}
      {failed?.orderId === ALL ? <Notice tone="danger"><p>{failed.error.message}</p></Notice> : null}
      {switches && !list.awake && going.length ? <Notice title="No stop is moving right now"><p>The part of the server that moves them has not run for a few minutes. They stay where they are.</p></Notice> : null}
      <ul className="stop-sweep__list">
        {stops.map(({ coin, stop, follow }) => {
          const { order_id: id, movable } = stop;
          const on = follow?.state === "on";
          // The server may have moved it since the list was made. Once it no longer
          // does, only Coinbase's own list is right.
          const moved = on && follow.live ? follow : null;
          const at = moved ? moved.resting_stop : stop.stop_price;
          const limit = moved ? moved.limit_price : stop.limit_price;
          const under = coin.price ? (1 - Number(at) / Number(coin.price)) * 100 : null;
          const left = Number(stop.size) * Number(limit) * (1 - fee.rate);
          const facts = [
            under > 0 && `${under.toFixed(2)}% under ${price(coin.price)}, the price of one ${coin.symbol} now`,
            coin.covered_pct < 99.5 && `sells ${exact(stop.size)} of your ${exact(coin.total)} ${coin.symbol}`,
          ].filter(Boolean);
          return (
            <li key={id} data-resting="">
              <p className="stop-sweep__coin"><b>{coin.symbol}</b> {holding(coin)}</p>
              {switches && movable ? (
                <label className="stop-sweep__switch">
                  <input type="checkbox" role="switch" checked={on} disabled={busy !== null}
                    aria-label={`${live ? "Move" : "Practice moving"} the ${coin.symbol} stop at ${price(at)} up`}
                    onChange={() => change(id, () => (on ? stopMoving(id) : startMoving(id, live)))} />
                  {busy === id ? "One moment…" : !(on ? follow.live : live) ? "Practice" : on ? "Moves up" : "Stays put"}
                </label>
              ) : null}
              <div className="stop-sweep__level">
                <p><b>Stop {price(at)}</b>{limit ? ` · limit ${price(limit)}` : ""}</p>
                {facts.length ? <p>{facts.join(" · ")}</p> : null}
                {limit ? <Leaves money={left} size={stop.size} symbol={coin.symbol} again={buyBackPrice(left, stop.size, fee.rate, coin.price, at, limit)} /> : null}
                {follow ? <Follow follow={follow} live={live} /> : null}
                {switches && !movable ? <p>It cannot move up: only a plain stop-limit order can.</p> : null}
                {failed?.orderId === id ? <p data-tone="caution" role="alert">{failed.error.message}</p> : null}
              </div>
            </li>
          );
        })}
      </ul>
      {list ? <Lately log={list.log} /> : null}
    </section>
  );
}
