import { useMemo } from "react";
import { Notice, Step, cash, price, sells } from "./orderDialog.jsx";
import RestingStops from "./RestingStops.jsx";
import { HitCurve, percentOf } from "./StopScale.jsx";
import {
  ColumnNames, Fact, Facts, FeeLine, Marks, More, Outcome, PriceHistory, StopColumns, StopLine, StopPicker, closeText, feeText, missing, oddsText, stopText,
} from "./StopPicker.jsx";
import { mostFrom, riskLine, roundTrip, tooClose, worth } from "./stopScale.js";
import { tierNear } from "./stopTiers.js";
import LiveStopStructureChart from "./LiveStopStructureChart.jsx";

// The list to look over before any stop is placed: the slider for all coins, and
// for each coin its stop, with a slider and a week of prices of its own.

const sum = (rows, of) => rows.reduce((total, row) => total + of(row), 0);

/** How far under the price these stops are, and which distance is in the middle: one coin that jumped can be far off. */
function rangeText(rows) {
  const all = rows.map(({ step }) => step.under).sort((a, b) => a - b);
  const [near, middle, far] = [all[0], all[Math.floor(all.length / 2)], all.at(-1)].map((pct) => `${pct.toFixed(1)}%`);
  const range = near === far ? near : `${near} to ${far}`;
  return `${rows.length === 1 ? "The stop is" : "The stops are"} ${range} under the price now${near === far || rows.length < 3 ? "" : `, typically ${middle}`}.`;
}

/** What Coinbase charges if this stop sells: the sale at its limit, less what is kept. */
const feeOn = ({ coin, step, kept }) => Number(coin.base_size) * step.limit - kept;

/** The slider for every coin at once, and what it means for the ticked ones. */
function AllCoins({ rows, place, fee, line, entries, reading, disabled, onPlace }) {
  const chosen = rows.filter((row) => row.on);
  const many = chosen.length;
  const seen = chosen.filter((row) => row.hit !== null);
  const hits = sum(seen, (row) => row.hit) / 100;
  const judged = seen.filter((row) => row.back !== null && row.hit > 0);
  const back = judged.length ? sum(judged, (row) => row.hit * row.back) / sum(judged, (row) => row.hit) : null;
  const [none, why] = missing(null, reading);
  const priced = chosen.filter((row) => row.gain !== null);
  const keeps = cash(sum(chosen, (row) => row.kept));
  const swing = (coin) => coin.hour_swing_pct;
  const cost = (coin) => roundTrip(coin, fee);
  const at = { swing: mostFrom(entries, swing), cost: mostFrom(entries, cost) };
  const marks = [
    { key: "swing", label: "Normal hour", place: at.swing },
    { key: "cost", label: "Fees", place: at.cost },
  ].filter((mark) => mark.place !== null);
  const closer = (key, pctOf, than) => {
    const inside = chosen.filter(({ coin, step }) => step.under < pctOf(coin)).length;
    const most = at[key] === null ? "" : ". Past the line, most are";
    return `${inside || "none"} of ${many} stop${many === 1 ? "" : "s"} ${inside === 1 ? "is" : "are"} closer than ${than}${most}.`;
  };
  const { label } = tierNear(place);
  return (
    <Step number={1} title="How far can your coins fall before they sell?">
      <StopPicker label="How close to the price" place={place} disabled={disabled} onChange={onPlace} said={many ? `${label}, keeps at least ${keeps}` : label}>
        <p className="stop-picker__line">{many ? rangeText(chosen) : "Tick a coin to see what its stop would leave you."}</p>
      </StopPicker>
      {many ? <>
        <section className="order-outcome" aria-label="What these stops do">
          <Facts big>
            <Fact name="You keep at least" value={keeps}>
              of the {cash(sum(chosen, (row) => worth(row.coin)))} {many === 1 ? "it is" : "they are"} worth now, if {many === 1 ? "that stop sells" : many === 2 ? "both stops sell" : `all ${many} stops sell`}, after {fee.known ? "" : "estimated "}fees.
            </Fact>
            <Fact name="Hit within 8 hours" value={seen.length ? `${hits < 0.5 ? "Under 1" : Math.round(hits)} of ${seen.length}` : none}>
              {seen.length ? [
                `on average, going by the last ${Math.max(...seen.map((row) => row.days))} days`,
                seen.length < many && (reading ? `${many - seen.length} still loading` : `${many - seen.length} without past prices`),
              ].filter(Boolean).join(" · ") : why}
            </Fact>
          </Facts>
          <FeeLine fee={sum(chosen, feeOn)} many={many > 1} />
          <p>A stop may not sell if the price drops right past its limit.</p>
        </section>
        <More name="Show price history">
          <HitCurve place={place} risk={line} marks={marks} disabled={disabled} onChange={onPlace} waiting={reading ? "Reading past prices…" : "No past prices to show"} />
          <Marks marks={[
            { key: "swing", name: "Normal hour:", text: `${closer("swing", swing, "its coin moves in a normal hour")} An ordinary dip can hit a stop that close.` },
            { key: "cost", name: "Fees:", text: closer("cost", cost, `it costs to sell and buy the same coins back (${feeText(fee)} each way${fee.known ? "" : ", an estimate"}, plus the spread)`) },
          ]} />
          <Facts>
            <Fact name="Back up within a day" value={!seen.length ? none : back === null ? "Unknown" : percentOf(back)}>
              {!seen.length ? why : back === null ? "too few hits to say" : "of the times they were hit"}
            </Fact>
            <Fact name="Sold above what you paid" value={priced.length ? `${priced.filter((row) => row.gain >= 0).length} of ${priced.length}` : "Unknown"}>
              {priced.length < many ? `cost not known for ${many - priced.length}` : "after fees"}
            </Fact>
          </Facts>
        </More>
      </> : null}
    </Step>
  );
}

/** The slider for one coin, and what its stop there comes to. */
function OneCoin({ row, place, fee, reading, disabled, onPlace }) {
  const { coin, step, history, paid, gain, again, kept } = row;
  const { symbol, base_size: size } = coin;
  return <>
    <StopPicker label={`${symbol} stop, how close to the price`} place={place} disabled={disabled} onChange={onPlace}
      said={`${tierNear(place).label}: stop ${price(step.stop)}, ${step.under.toFixed(2)}% under the price, keeps at least ${cash(kept)}`}>
      <StopLine {...{ coin, step, place }} />
    </StopPicker>
    <Outcome {...{ symbol, again }} keeps={kept} fee={feeOn(row)} now={worth(coin)} feeKnown={fee.known} what={stopText({ symbol, size, stop: step.stop, limit: step.limit })}
      odds={oddsText(history, step)} warnings={[closeText(coin, step, fee)]} />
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

/** One coin: whether it gets a stop and exactly where. `children` is its own slider, which says all of that itself. */
function PlanRow({ row, alone, open, disabled, onTick, onOpen, onFollow, children }) {
  const { coin, step, own, on, kept, again } = row;
  const { symbol, protects_pct: covers } = coin;
  const brief = !alone && !open;
  const close = tooClose(step) ? "This close to the price it could sell right away. Tick it only if you want that, or move it further away." : brief ? closeText(coin, step) : null;
  return (
    <li data-off={!on || undefined}>
      <label className="stop-sweep__pick">
        <input type="checkbox" aria-label={`Set a stop on ${symbol}`} checked={on} disabled={disabled} onChange={(event) => onTick(event.target.checked)} />
      </label>
      <p className="stop-sweep__coin"><b>{symbol}</b> {sells(coin.base_size, coin.total)}</p>
      {brief ? <StopColumns stop={step.stop} under={step.under} keeps={kept} now={worth(coin)} again={again} /> : null}
      {alone ? null : <button type="button" className="stop-sweep__adjust" aria-expanded={open} aria-label={`Adjust the ${symbol} stop`} onClick={onOpen}>Adjust</button>}
      <div className="stop-sweep__notes">
        {brief && own !== undefined ? <p>Set on its own. The slider for all coins leaves it alone.</p> : null}
        {covers < 99.5 ? <p>Covers {covers}% of your {symbol}. The rest is in other Coinbase orders.</p> : null}
        {close ? <p data-tone="caution">{close}</p> : null}
      </div>
      {open ? <div className="stop-sweep__own" role="group" aria-label={`${symbol} stop`}>
        {children}
        {own === undefined ? null : <button type="button" className="mw-button mw-button--ghost mw-button--sm" disabled={disabled} onClick={onFollow}>Use the slider for all coins</button>}
      </div> : null}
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

/** Whether the new stops move up. What it says about that is measured in scripts/calibration/moving_tiers.py. */
function MoveUp({ many, checked, disabled, onChange }) {
  return (
    <label className="stop-sweep__move">
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(event) => onChange(event.target.checked)} />
      <span><b>Move {many ? "these stops up as prices rise" : "this stop up as the price rises"}</b>
        <span>When a coin climbs, its stop climbs with it, and never goes back down. Over a year of past prices that did about as well as leaving stops alone, or slightly better.</span></span>
    </label>
  );
}

/**
 * `rows` are the coins that can get a stop, worked out for where the sliders are.
 * `choose` holds what every control does.
 */
export default function StopPlan({ plan, coins, rows, entries, place, fee, reading, disabled, opened, moveUp, resting, choose }) {
  const chosen = rows.filter((row) => row.on);
  const line = useMemo(() => riskLine(entries), [entries]);
  const alone = rows.length === 1;
  const shared = { fee, reading, disabled };
  // What suits one coin is not kept as the pick for all of them.
  const slider = (row) => <OneCoin row={row} place={row.own ?? place} onPlace={(at) => choose.own(row.coin.symbol, at)} {...shared} />;
  const list = <>
    {alone ? null : <ColumnNames />}
    <ul className="stop-sweep__list" aria-label="Stops to set">
      {rows.map((row) => {
        const { symbol } = row.coin;
        const open = !alone && opened === symbol;
        return (
          <PlanRow key={symbol} {...{ row, alone, open, disabled }} onTick={(on) => choose.ticks((all) => ({ ...all, [symbol]: on }))}
            onOpen={() => choose.open(open ? null : symbol)} onFollow={() => choose.own(symbol, undefined)}>
            {open ? slider(row) : null}
          </PlanRow>
        );
      })}
    </ul>
  </>;
  return <>
    {plan.levels_stale ? <Notice><p>BHABIT&apos;s levels are overdue for an update, so these stops may be off.</p></Notice> : null}
    {rows.length ? <>
      {alone ? <Step number={1} title={`How far can ${rows[0].coin.symbol} fall before it sells?`}>{slider(rows[0])}{list}</Step>
        : <AllCoins rows={rows} place={place} line={line} entries={entries} onPlace={choose.place} {...shared} />}
      {plan.can_move ? <Step number={2} title={`Should the stop${alone ? "" : "s"} climb with the price?`}><MoveUp many={!alone} checked={moveUp} disabled={disabled} onChange={choose.moveUp} /></Step>
        : <p className="order-preview__message">A stop stays where it is put. It does not follow the price up.</p>}
      {alone ? null : (
        <Step number={plan.can_move ? 3 : 2} title="Which coins get a stop?" aside={<>
          <span>{chosen.length ? `${chosen.length} of ${rows.length} coins` : "No coins ticked"}</span>
          <button type="button" className="mw-button mw-button--ghost mw-button--sm" disabled={disabled}
            onClick={() => choose.ticks(chosen.length ? Object.fromEntries(rows.map((row) => [row.coin.symbol, false])) : {})}>{chosen.length ? "Untick all" : "Tick all"}</button>
        </>}><div>{list}</div></Step>
      )}
    </> : <p className="order-preview__message" role="status">None of these coins needs or can take a stop right now.</p>}
    <RestingStops coins={coins} moving={resting} live={plan.placing.allowed} fee={fee} />
    <LeftOut coins={coins.filter((coin) => coin.skip)} />
  </>;
}
