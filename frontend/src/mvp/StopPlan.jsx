import { useEffect, useMemo, useRef } from "react";
import { Notice, Step, cash, price } from "./orderDialog.jsx";
import RestingStops from "./RestingStops.jsx";
import { HitCurve, percentOf } from "./StopScale.jsx";
import {
  ColumnNames, Fact, Facts, Marks, More, Outcome, PriceHistory, StopColumns, StopLine, StopPicker, closeText, feeText, missing, oddsText, stopText,
} from "./StopPicker.jsx";
import { mostFrom, riskLine, roundTrip, tooClose, worth } from "./stopScale.js";
import { tierNear } from "./stopTiers.js";
import LiveStopStructureChart from "./LiveStopStructureChart.jsx";

// The list to look over: every coin with its stop and a button that places it.
// One slider over the list sets all of them. Each coin has a slider and a week
// of prices of its own folded away, where it can also be left out of "Confirm all".

/** What became of a coin, as the run says it (backend/stop_sweep.py). */
export const STATUS = { waiting: "Waiting", placing: "Placing…", placed: "Placed", failed: "Not placed", unknown: "Not confirmed", not_sent: "Not sent" };
export const TONE = { placed: "ok", failed: "danger", unknown: "danger", not_sent: "caution" };

const sum = (rows, of) => rows.reduce((total, row) => total + of(row), 0);
/** What Coinbase charges if this stop sells: the sale at its limit, less what is kept. */
const feeOn = ({ coin, step, kept }) => Number(coin.base_size) * step.limit - kept;
/** Said where the rest of a coin is spoken for already. */
const partText = ({ symbol, protects_pct: covers }) => (covers < 99.5 ? `Covers ${covers}% of your ${symbol}. The rest is in other Coinbase orders.` : null);

/** What these stops come to if they all sell, for next to the button that places all of them. */
export function Total({ rows, fee }) {
  if (!rows.length) return <p className="stop-sweep__total">“Confirm all” has no coins left in it. You can still confirm each one on its own.</p>;
  return (
    <p className="stop-sweep__total">
      If {rows.length === 1 ? "it sells" : `these ${rows.length} sell`}, you keep at least <b>{cash(sum(rows, (row) => row.kept))}</b> of {cash(sum(rows, (row) => worth(row.coin)))}, after
      about <b>{cash(sum(rows, feeOn))}</b> in {fee.known ? "" : "estimated "}Coinbase fees.
    </p>
  );
}

/** How far under the price these stops are, and which distance is in the middle: one coin that jumped can be far off. */
function Range({ rows }) {
  const all = rows.map(({ step }) => step.under).sort((a, b) => a - b);
  const [near, middle, far] = [all[0], all[Math.floor(all.length / 2)], all.at(-1)].map((pct) => `${pct.toFixed(1)}%`);
  if (near === far) return `${near} under the price`;
  if (rows.length < 3) return `${near} to ${far} under the price`;
  return <>Typically {middle} under the price<span className="stop-picker__range">, from {near} to {far}</span></>;
}

/** How often stops like these were hit in the past, for those who want to see it. */
function PastPrices({ rows, place, fee, line, entries, reading, disabled, climbs, onPlace }) {
  const many = rows.length;
  if (!many) return null;
  const seen = rows.filter((row) => row.hit !== null);
  const hits = sum(seen, (row) => row.hit) / 100;
  const judged = seen.filter((row) => row.back !== null && row.hit > 0);
  const back = judged.length ? sum(judged, (row) => row.hit * row.back) / sum(judged, (row) => row.hit) : null;
  const [none, why] = missing(null, reading);
  const priced = rows.filter((row) => row.gain !== null);
  const swing = (coin) => coin.hour_swing_pct;
  const cost = (coin) => roundTrip(coin, fee);
  const at = { swing: mostFrom(entries, swing), cost: mostFrom(entries, cost) };
  const marks = [
    { key: "swing", label: "Normal hour", place: at.swing },
    { key: "cost", label: "Fees", place: at.cost },
  ].filter((mark) => mark.place !== null);
  const closer = (key, pctOf, than) => {
    const inside = rows.filter(({ coin, step }) => step.under < pctOf(coin)).length;
    const most = at[key] === null ? "" : ". Past the line, most are";
    return `${inside || "none"} of ${many} stop${many === 1 ? "" : "s"} ${inside === 1 ? "is" : "are"} closer than ${than}${most}.`;
  };
  return (
    <More name="How often are stops like these hit?">
      <Facts>
        <Fact name="Hit within 8 hours" value={seen.length ? `${hits < 0.5 ? "Under 1" : Math.round(hits)} of ${seen.length}` : none}>
          {seen.length ? [
            `on average, going by the last ${Math.max(...seen.map((row) => row.days))} days`,
            seen.length < many && (reading ? `${many - seen.length} still loading` : `${many - seen.length} without past prices`),
          ].filter(Boolean).join(" · ") : why}
        </Fact>
        <Fact name="Back up within a day" value={!seen.length ? none : back === null ? "Unknown" : percentOf(back)}>
          {!seen.length ? why : back === null ? "too few hits to say" : "of the times they were hit"}
        </Fact>
        <Fact name="Sold above what you paid" value={priced.length ? `${priced.filter((row) => row.gain >= 0).length} of ${priced.length}` : "Unknown"}>
          {priced.length < many ? `cost not known for ${many - priced.length}` : "after fees"}
        </Fact>
      </Facts>
      <HitCurve place={place} risk={line} marks={marks} disabled={disabled} onChange={onPlace} waiting={reading ? "Reading past prices…" : "No past prices to show"} />
      <Marks marks={[
        { key: "swing", name: "Normal hour:", text: `${closer("swing", swing, "its coin moves in a normal hour")} An ordinary dip can hit a stop that close.` },
        { key: "cost", name: "Fees:", text: closer("cost", cost, `it costs to sell and buy the same coins back (${feeText(fee)} each way${fee.known ? "" : ", an estimate"}, plus the spread)`) },
      ]} />
      {climbs ? <p>{CLIMBED}</p> : null}
    </More>
  );
}

/** The slider for one coin, and what its stop there comes to. */
function OneCoin({ row, place, fee, reading, disabled, onPlace }) {
  const { coin, step, history, paid, gain, again, kept } = row;
  const { symbol, base_size: size } = coin;
  const part = partText(coin);
  return <>
    <StopPicker label={`${symbol} stop, how close to the price`} place={place} disabled={disabled} onChange={onPlace}
      said={`${tierNear(place).label}: stop ${price(step.stop)}, ${step.under.toFixed(2)}% under the price, keeps at least ${cash(kept)}`}>
      <StopLine {...{ coin, step, place }} />
    </StopPicker>
    <Outcome {...{ symbol, again }} keeps={kept} fee={feeOn(row)} now={worth(coin)} feeKnown={fee.known} what={stopText({ symbol, size, stop: step.stop, limit: step.limit })}
      odds={oddsText(history, step)} warnings={[closeText(coin, step, fee)]}>{part ? <p>{part}</p> : null}</Outcome>
    <PriceHistory {...{ coin, step, place, history, reading, fee, paid, gain, disabled }} onChange={onPlace} />
    <LiveStopStructureChart
      symbol={symbol}
      levels={coin}
      livePrice={coin.price}
      entryPrice={coin.average_price ?? coin.entry_price ?? coin.cost_basis?.average_price}
      stopTrigger={step.stop}
      stopLimit={step.limit}
      supportLow={coin.support_low ?? coin.support_zone?.low}
      supportHigh={coin.support_high ?? coin.support_zone?.high}
      deepFloor={coin.deep_structure_floor}
      trim={coin.first_trim ?? coin.trim}
      resistance={coin.resistance ?? coin.first_trim ?? coin.trim}
      hourlyAtr={coin.hourly_atr ?? coin.atr}
      dollarsKeep={kept}
      dollarsAtRisk={worth(coin) - kept}
      restingOrder={coin.resting?.[0]}
      compact
    />
  </>;
}

/** The buttons of a coin, or what became of it once one was pressed. */
function Act({ row, open, disabled, canConfirm, onOpen, onConfirm }) {
  const { coin: { symbol }, step, sent } = row;
  const said = useRef(null);
  const pressed = useRef(false);
  const status = sent?.status;
  useEffect(() => {
    if (!status || !pressed.current) return;
    // The button is gone, so the keyboard goes on from what stands in its place.
    pressed.current = false;
    said.current?.focus({ preventScroll: true });
  }, [status]);
  if (sent) return <p className="stop-sweep__status" data-tone={TONE[status]} role="status" tabIndex={-1} ref={said}>{sent.label ?? STATUS[status]}</p>;
  return (
    <div className="stop-sweep__act">
      <button type="button" className="stop-sweep__adjust" aria-expanded={open} aria-label={`Adjust the ${symbol} stop`} disabled={disabled} onClick={onOpen}>Adjust</button>
      <button type="button" className="stop-sweep__confirm" aria-label={`Confirm ${symbol}, stop at ${price(step.stop)}`} disabled={disabled || !canConfirm}
        onClick={() => { pressed.current = true; onConfirm(); }}>Confirm</button>
    </div>
  );
}

/** One coin: exactly where its stop goes, and the button that places it. `children` is its own slider, which says all of that itself. */
function PlanRow({ row, open, disabled, onSkip, onFollow, children, ...act }) {
  const { coin, step, own, on, skipped, kept, again, sent, refused } = row;
  const { symbol } = coin;
  const part = partText(coin);
  const close = closeText(coin, step);
  return (
    <li data-off={(!on && !sent) || undefined}>
      <p className="stop-sweep__coin"><b>{symbol}</b> <span className="stop-sweep__now">{price(coin.price)}</span></p>
      {/* Why it has no stop takes the place of the numbers, so the coins below it stay where they are. */}
      {sent?.problem ? <p className="stop-sweep__problem">{sent.problem}</p>
        : open ? null : <StopColumns stop={step.stop} under={step.under} keeps={kept} now={worth(coin)} again={again} moves={sent?.following === true} />}
      <Act {...{ row, open, disabled }} {...act} />
      {open ? <div className="stop-sweep__own" role="group" aria-label={`${symbol} stop`}>
        {children}
        <div className="stop-sweep__choices">
          {own === undefined ? null : <button type="button" className="mw-button mw-button--ghost mw-button--sm" disabled={disabled} onClick={onFollow}>Use the slider for all coins</button>}
          {tooClose(step) ? null : (
            <button type="button" className="mw-button mw-button--ghost mw-button--sm" disabled={disabled} onClick={() => onSkip(!skipped)}>
              {skipped ? "Put it back in “Confirm all”" : "Leave it out of “Confirm all”"}
            </button>
          )}
        </div>
      </div> : null}
      <div className="stop-sweep__notes">
        {refused ? <p data-tone="danger" role="alert">{refused}</p> : null}
        {sent ? <>
          {sent.following === false ? <p data-tone="caution">It rests on Coinbase, but does not move up. Check prices again to switch that on.</p> : null}
          {sent.status === "failed" ? <p>To try it once more, check prices again.</p> : null}
        </> : <>
          {open ? null : <>
            {own === undefined ? null : <p>Set on its own. The slider for all coins leaves it alone.</p>}
            {part ? <p>{part}</p> : null}
            {close ? <p data-tone="caution">{close}</p> : null}
          </>}
          {on ? null : <p>“Confirm all” leaves it out.</p>}
        </>}
      </div>
    </li>
  );
}

const QUIET = new Set(["already_covered", "not_listed", "size_too_small", "stablecoin"]);

/** The coins that get no stop and have none. Those that may need the owner come first. */
function LeftOut({ coins }) {
  const by = (code) => coins.filter((coin) => coin.skip.code === code);
  const names = (list) => list.map((coin) => coin.symbol).join(", ");
  const small = by("size_too_small");
  const stable = by("stablecoin");
  const unlisted = by("not_listed");
  const others = coins.filter((coin) => !QUIET.has(coin.skip.code));
  if (![others, unlisted, stable, small].some((list) => list.length)) return null;
  return (
    <section className="stop-sweep__left" aria-label="Left out">
      <h3>Left out</h3>
      <ul>
        {others.map((coin) => (
          <li key={coin.symbol}><b>{coin.symbol}</b>{coin.value_usd === null ? "" : `, worth ${cash(coin.value_usd)}`}: {coin.skip.error}</li>
        ))}
        {unlisted.length ? <li>Coinbase has no market for: {names(unlisted)}</li> : null}
        {stable.length ? <li>Stablecoins need no stop: {names(stable)}</li> : null}
        {small.length ? <li>Too small for a Coinbase order: {small.length > 6 ? `${small.length} coins` : names(small)}</li> : null}
      </ul>
    </section>
  );
}

// Measured in scripts/calibration/moving_tiers.py.
const CLIMBED = "Over a year of past prices, stops that move up did about as well as stops left alone, or slightly better.";

/** Whether the new stops move up. */
function MoveUp({ many, checked, disabled, onChange }) {
  return (
    <label className="stop-sweep__move">
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(event) => onChange(event.target.checked)} />
      <span><b>Move {many ? "these stops up as prices rise" : "this stop up as the price rises"}</b>
        <span>{many ? "They never go back down." : `When the coin climbs, its stop climbs with it, and never goes back down. ${CLIMBED}`}</span></span>
    </label>
  );
}

const STAYS = <p className="order-preview__message">A stop stays where it is put. It does not follow the price up.</p>;

/**
 * `rows` are the coins that can get a stop, worked out for where the sliders are.
 * One that was confirmed has what became of it in `sent`. `choose` holds what
 * every control does.
 */
export default function StopPlan({ plan, coins, rows, entries, place, fee, reading, disabled, canConfirm, opened, moveUp, resting, choose }) {
  const chosen = rows.filter((row) => row.on && !row.sent);
  const line = useMemo(() => riskLine(entries), [entries]);
  const alone = rows.length === 1;
  const shared = { fee, reading, disabled };
  // What suits one coin is not kept as the pick for all of them.
  const slider = (row) => <OneCoin row={row} place={row.own ?? place} onPlace={(at) => choose.own(row.coin.symbol, at)} {...shared} />;
  const climb = plan.can_move ? <MoveUp many={!alone} checked={moveUp} disabled={disabled} onChange={choose.moveUp} /> : STAYS;
  const { label } = tierNear(place);
  return <>
    {plan.levels_stale ? <Notice><p>BHABIT&apos;s levels are overdue for an update, so these stops may be off.</p></Notice> : null}
    {!rows.length ? <p className="order-preview__message" role="status">None of these coins needs or can take a stop right now.</p> : alone ? <>
      <Step number={1} title={`How far can ${rows[0].coin.symbol} fall before it sells?`}>{slider(rows[0])}</Step>
      {plan.can_move ? <Step number={2} title="Should the stop climb with the price?">{climb}</Step> : climb}
    </> : <>
      <section className="stop-sweep__all" aria-label="For all coins">
        <StopPicker slim label="How close to the price" place={place} disabled={disabled} onChange={choose.place}
          said={chosen.length ? `${label}, keeps at least ${cash(sum(chosen, (row) => row.kept))}` : label}>
          <p className="stop-picker__line">{chosen.length ? <Range rows={chosen} /> : null}</p>
        </StopPicker>
        {climb}
      </section>
      <div>
        <ColumnNames coin="Coin, price now" />
        <ul className="stop-sweep__list" aria-label="Stops to set">
          {rows.map((row) => {
            const { symbol } = row.coin;
            const open = !row.sent && opened === symbol;
            return (
              <PlanRow key={symbol} {...{ row, open, disabled, canConfirm }} onSkip={(skip) => choose.skip(symbol, skip)} onFollow={() => choose.own(symbol, undefined)}
                onOpen={() => choose.open(open ? null : symbol)} onConfirm={() => choose.confirm(row)}>
                {open ? slider(row) : null}
              </PlanRow>
            );
          })}
        </ul>
        <p className="order-preview__message">A stop may not sell if the price drops right past its limit.</p>
      </div>
      <PastPrices rows={chosen} place={place} line={line} entries={entries} climbs={plan.can_move} onPlace={choose.place} {...shared} />
    </>}
    <RestingStops coins={coins} moving={resting} live={plan.placing.allowed} fee={fee} />
    <LeftOut coins={coins.filter((coin) => coin.skip)} />
  </>;
}
