import { useMemo } from "react";
import { Leaves, Notice, cash, holding, price } from "./orderDialog.jsx";
import { coins as count } from "./portfolioFormat.js";
import { levelPrice } from "./postureResolver.js";
import RestingStops from "./RestingStops.jsx";
import { PastWeek, StopScale, percentOf } from "./StopScale.jsx";
import { evenFrom, mostFrom, placeOf, riskLine, roundTrip, tooClose, worth } from "./stopScale.js";
import { CLOSEST, TIERS } from "./stopTiers.js";

// The list to look over before any stop is placed: the slider for all coins, and
// for each coin its stop, with a slider and a week of prices of its own.

const NAMES = [...TIERS, { label: "Closest", place: CLOSEST, note: "As close to the price as a stop may start. Many of these are hit within hours." }];
const sum = (rows, of) => rows.reduce((total, row) => total + of(row), 0);
const signed = (value) => `${value < 0 ? "-" : "+"}${cash(Math.abs(value))}`;
const feeText = (fee) => `${Number((fee.rate * 100).toFixed(3))}%`;

function nameOf(place) {
  const next = NAMES.findIndex((name) => name.place >= place);
  return NAMES[next].place === place ? NAMES[next].label : `Between ${NAMES[next - 1].label} and ${NAMES[next].label}`;
}

/** One number: its name over it, and under it what it means. */
const Tile = ({ name, value, lead, children }) => (
  <div className="stop-sweep__tile" data-lead={lead || undefined}><dt>{name}</dt><dd><b>{value}</b> {children}</dd></div>
);

const MAY_NOT_SELL = "if price falls right past its limit.";

/** What stands where a number from past prices would, and why it is not there. */
const missing = (history, reading) => (history ? ["Unknown", history.reason] : reading ? ["Reading…", "past prices"] : ["Unknown", "no past prices loaded"]);

/** What the dashed lines over the slider stand for. */
const Marks = ({ marks }) => (
  <ul className="stop-sweep__marks">{marks.map(({ key, name, text }) => <li key={key}><b>{name}</b> {text}</li>)}</ul>
);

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
  return (
    <section className="stop-sweep__scale" aria-label="How close to the price">
      <dl><Tile lead name="You keep at least" value={many ? keeps : "—"}>
        {many ? <>of the {cash(sum(chosen, (row) => worth(row.coin)))} {many === 1 ? "it is" : "they are"} worth now, if {many === 1 ? "that stop sells" : many === 2 ? "both stops sell" : `all ${many} stops sell`}, after {fee.known ? "" : "estimated "}fees. A stop may not sell {MAY_NOT_SELL}</>
          : "Tick a coin to see what its stop would leave you."}
      </Tile></dl>
      <StopScale label="How close to the price" said={many ? `${nameOf(place)}, keeps at least ${keeps}` : nameOf(place)} place={place} risk={line} marks={marks} disabled={disabled} onChange={onPlace}
        waiting={reading ? "Reading past prices…" : "No past prices to show"} />
      <p className="order-preview__message">{NAMES.find((name) => name.place === place)?.note ?? `${nameOf(place)}.`} Your pick is remembered.</p>
      {many ? <>
        <dl className="stop-sweep__tiles">
          <Tile name="Hit within 8 hours" value={seen.length ? `${hits < 0.5 ? "Under 1" : Math.round(hits)} of ${seen.length}` : none}>
            {seen.length ? [
              `on average, last ${Math.max(...seen.map((row) => row.days))} days`,
              seen.length < many && (reading ? `${many - seen.length} still loading` : `${many - seen.length} without past prices`),
            ].filter(Boolean).join(" · ") : why}
          </Tile>
          <Tile name="Back up within a day" value={!seen.length ? none : back === null ? "Unknown" : percentOf(back)}>
            {!seen.length ? why : back === null ? "too few hits to say" : "of the times they were hit"}
          </Tile>
          <Tile name="Sold above what you paid" value={priced.length ? `${priced.filter((row) => row.gain >= 0).length} of ${priced.length}` : "Unknown"}>
            {priced.length < many ? `cost not known for ${many - priced.length}` : "after fees"}
          </Tile>
        </dl>
        <Marks marks={[
          { key: "swing", name: "Normal hour:", text: `${closer("swing", swing, "its coin moves in a normal hour")} An ordinary dip can hit a stop that close.` },
          { key: "cost", name: "Fees:", text: `${closer("cost", cost, `it costs to sell and buy the same coins back (${feeText(fee)} each way${fee.known ? "" : ", an estimate"}, plus the spread)`)}` },
        ]} />
      </> : null}
    </section>
  );
}

/** The slider for one coin, with its last week of prices. */
function OneCoin({ row, place, fee, reading, disabled, onPlace }) {
  const { coin, step, history, paid, gain, again } = row;
  const { symbol } = coin;
  const size = `${count(coin.base_size)} ${symbol}`;
  const line = useMemo(() => riskLine([{ coin, history }]), [coin, history]);
  const swing = coin.hour_swing_pct;
  const cost = roundTrip(coin, fee);
  const even = paid === null ? null : evenFrom(coin, paid, fee);
  const marks = [
    swing !== null && { key: "swing", label: `Normal hour ${swing.toFixed(2)}%`, place: placeOf(coin, swing) },
    { key: "cost", label: `Fees ${cost.toFixed(2)}%`, place: placeOf(coin, cost) },
    even !== null && { key: "paid", label: `You paid ${levelPrice(paid)}`, place: even },
  ].filter((mark) => mark && Number.isFinite(mark.place));
  const known = history?.available;
  const [none, why] = missing(history, reading);
  return (
    <section className="stop-sweep__scale" aria-label={`${symbol} stop`}>
      <dl><Tile lead name="You keep at least" value={cash(row.kept)}>of the {cash(worth(coin))} your {size} is worth now, if it sells, after the {fee.known ? "" : "estimated "}fee. It may not {MAY_NOT_SELL}</Tile></dl>
      {known ? <PastWeek symbol={symbol} chart={history.chart} price={Number(coin.price)} stop={Number(step.stop)} lowest={Number(coin.steps[0].stop)}
        level={paid === null ? null : { price: paid, label: `You paid ${levelPrice(paid)}` }} /> : null}
      <StopScale label={`${symbol} stop, how close to the price`} said={`${nameOf(place)}: stop ${price(step.stop)}, ${step.under.toFixed(2)}% under the price, keeps at least ${cash(row.kept)}`}
        place={place} risk={line} marks={marks} disabled={disabled} onChange={onPlace}
        waiting={history?.reason ?? (reading ? "Reading past prices…" : "No past prices to show")} />
      <p className="order-preview__message">Stop {price(step.stop)} · limit {price(step.limit)} for one {symbol} · {step.under.toFixed(2)}% under its price now</p>
      <dl className="stop-sweep__tiles">
        <Tile name="Buy the same back at" value={again ? `${price(again)} or lower` : "Unknown"}>for one {symbol}. Then that money buys {size} again, after both fees</Tile>
        <Tile name="Against what you paid" value={gain === null ? "Unknown" : signed(gain)}>{gain === null ? "cost not known" : `at ${gain < 0 ? "worst" : "least"}, after the fee`}</Tile>
        <Tile name="Hit within 8 hours" value={known ? percentOf(row.hit) : none}>{known ? `of the time, last ${history.days} days` : why}</Tile>
        <Tile name="Back up within a day" value={!known ? none : row.back === null ? "Unknown" : percentOf(row.back)}>
          {!known ? why : row.back === null ? "too few hits to say" : "of the times it was hit"}
        </Tile>
      </dl>
      <Marks marks={[
        swing !== null && { key: "swing", name: `Normal hour ${swing.toFixed(2)}%:`, text: `how far ${symbol} moves in one. An ordinary dip can hit a closer stop.` },
        { key: "cost", name: `Fees ${cost.toFixed(2)}%:`, text: `what selling and buying the same ${size} back costs (${feeText(fee)} each way${fee.known ? "" : ", an estimate"}, plus the spread). If a closer stop is hit and price comes right back, the fees cost more than the dip.` },
        even !== null && { key: "paid", name: `You paid ${levelPrice(paid)} for one:`, text: even === -Infinity ? "every stop here sells above that, after the fee."
          : even === Infinity ? "every stop here sells below that, after the fee." : "a stop closer than this mark sells above that, after the fee." },
      ].filter(Boolean)} />
    </section>
  );
}

/** One coin: whether it gets a stop, exactly where, and its own slider. */
function PlanRow({ row, alone, open, disabled, onTick, onOpen, onFollow, children }) {
  const { coin, step, own, on, kept, hit, again } = row;
  const { symbol, hour_swing_pct: swing } = coin;
  return (
    <li data-off={!on || undefined}>
      <label className="stop-sweep__pick">
        <input type="checkbox" aria-label={`Set a stop on ${symbol}`} checked={on} disabled={disabled} onChange={(event) => onTick(event.target.checked)} />
      </label>
      <p className="stop-sweep__coin"><b>{symbol}</b> {holding(coin)}{own === undefined || alone ? "" : " · set on its own"}</p>
      {alone ? null : <button type="button" className="stop-sweep__adjust" aria-expanded={open} aria-label={`Adjust the ${symbol} stop`} onClick={onOpen}>Adjust</button>}
      <div className="stop-sweep__level">
        <p><b>Stop {price(step.stop)}</b> · limit {price(step.limit)}</p>
        <p>{[
          `${step.under.toFixed(2)}% under ${price(coin.price)}, the price of one ${symbol} now`,
          hit !== null && `hit within 8 hours ${percentOf(hit)} of the time`,
          coin.protects_pct < 99.5 && `covers ${coin.protects_pct}% of your ${symbol}, the rest is in other Coinbase orders`,
        ].filter(Boolean).join(" · ")}</p>
        <Leaves money={kept} size={coin.base_size} symbol={symbol} again={again} />
        {tooClose(step) ? <p data-tone="caution">This close to the price it could sell right away. Tick it only if you want that, or move it further away.</p>
          : swing !== null && step.under < swing ? <p data-tone="caution">Closer than {symbol} moves in a normal hour ({swing.toFixed(2)}%), so an ordinary dip can hit it.</p> : null}
      </div>
      {open ? <div className="stop-sweep__own">
        {children}
        {own === undefined ? null : <button type="button" className="mw-button mw-button--ghost mw-button--sm" disabled={disabled} onClick={onFollow}>Use the slider for all coins</button>}
      </div> : null}
    </li>
  );
}

const QUIET = new Set(["already_covered", "size_too_small", "stablecoin"]);

/** The coins that get no stop and have none. Those that may need the owner come first. */
function LeftOut({ coins }) {
  const by = (code) => coins.filter((coin) => coin.skip.code === code);
  const names = (list) => list.map((coin) => coin.symbol).join(", ");
  const small = by("size_too_small");
  const stable = by("stablecoin");
  const others = coins.filter((coin) => !QUIET.has(coin.skip.code));
  if (!others.length && !small.length && !stable.length) return null;
  return (
    <section className="stop-sweep__left" aria-label="Left out">
      <h3>Left out</h3>
      <ul>
        {others.map((coin) => (
          <li key={coin.symbol}><b>{coin.symbol}</b>{coin.value_usd === null ? "" : `, worth ${cash(coin.value_usd)}`}: {coin.skip.error}</li>
        ))}
        {stable.length ? <li>Stablecoins need no stop: {names(stable)}</li> : null}
        {small.length ? <li>Too small for a Coinbase order: {small.length > 6 ? `${small.length} coins` : names(small)}</li> : null}
      </ul>
    </section>
  );
}

/** Whether the new stops move up. What it says about that is measured in scripts/calibration/moving_tiers.py. */
function MoveUp({ checked, disabled, onChange }) {
  return (
    <label className="stop-sweep__move">
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(event) => onChange(event.target.checked)} />
      <span><b>Move these stops up as prices rise</b>
        <span>When an hour closes far enough above its last high, the stop goes up to keep its distance. It never moves down. In a year of past prices this did about as well as leaving stops alone, or slightly better. Nearly all of them sold within a week, more often just before price came back.</span></span>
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
  return <>
    {plan.levels_stale ? <Notice><p>BHABIT&apos;s levels are overdue for an update, so these stops may be off.</p></Notice> : null}
    {rows.length ? <>
      {/* What suits one coin is not kept as the pick for all of them. */}
      {alone ? <OneCoin row={rows[0]} place={rows[0].own ?? place} onPlace={(at) => choose.own(rows[0].coin.symbol, at)} {...shared} />
        : <AllCoins rows={rows} place={place} line={line} entries={entries} onPlace={choose.place} {...shared} />}
      {plan.can_move ? <MoveUp checked={moveUp} disabled={disabled} onChange={choose.moveUp} />
        : <p className="order-preview__message">A stop stays where it is put. It does not follow the price up.</p>}
      <section aria-label="Stops to set">
        <header className="stop-sweep__sum">
          <p><b>{chosen.length ? `${chosen.length} of ${rows.length} coin${rows.length === 1 ? "" : "s"}` : "No coins ticked"}</b></p>
          <button type="button" className="mw-button mw-button--ghost mw-button--sm" disabled={disabled}
            onClick={() => choose.ticks(chosen.length ? Object.fromEntries(rows.map((row) => [row.coin.symbol, false])) : {})}>{chosen.length ? "Untick all" : "Tick all"}</button>
        </header>
        <ul className="stop-sweep__list">
          {rows.map((row) => {
            const { symbol } = row.coin;
            const open = !alone && opened === symbol;
            return (
              <PlanRow key={symbol} row={row} alone={alone} open={open} disabled={disabled}
                onTick={(on) => choose.ticks((all) => ({ ...all, [symbol]: on }))}
                onOpen={() => choose.open(open ? null : symbol)} onFollow={() => choose.own(symbol, undefined)}>
                {open ? <OneCoin row={row} place={row.own ?? place} onPlace={(at) => choose.own(symbol, at)} {...shared} /> : null}
              </PlanRow>
            );
          })}
        </ul>
      </section>
    </> : <p className="order-preview__message" role="status">None of these coins needs or can take a stop right now.</p>}
    <RestingStops coins={coins} moving={resting} live={plan.placing.allowed} fee={fee} />
    <LeftOut coins={coins.filter((coin) => coin.skip)} />
  </>;
}
