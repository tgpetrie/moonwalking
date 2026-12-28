import { useMemo } from "react";
import { cash, exact, price } from "./orderDialog.jsx";
import { levelPrice } from "./postureResolver.js";
import { HitCurve, PastWeek, StopSlider, percentOf } from "./StopScale.jsx";
import { backShare, evenFrom, hitShare, placeOf, riskLine, roundTrip, tooClose } from "./stopScale.js";
import { tierNear } from "./stopTiers.js";

// What the order window (OrderPreviewModal.jsx) and the list of stops
// (StopPlan.jsx) have in common: the slider under the name it goes by, what the
// stop there comes to, and past prices folded away under it.

export const feeText = (fee) => `${Number((fee.rate * 100).toFixed(3))}%`;
const signed = (value) => `${value < 0 ? "-" : "+"}${cash(Math.abs(value))}`;

/** The slider under its name of the moment. `children` go in between: what that means in numbers. */
export function StopPicker({ place, children, ...slider }) {
  const { label, note } = tierNear(place);
  return (
    <div className="stop-picker">
      <p className="stop-picker__name">{label}</p>
      {children}
      <StopSlider place={place} {...slider} />
      <p className="stop-picker__note">{note}</p>
    </div>
  );
}

/** Where a coin's stop is. `under` is how many percent under the price, or null while that is not known. */
export function StopLine({ coin, step, place, stop = step.stop, under = step.under }) {
  // A tier with nowhere of its own to go rests where Normal does.
  const same = tierNear(place).key !== "normal" && step.stop === coin.steps[coin.tiers.normal?.rung]?.stop;
  return (
    <p className="stop-picker__line">
      Stop at <b>{price(stop)}</b>{under === null ? "" : `, ${under.toFixed(2)}% under the price now`}.{same ? " For this coin that is the same as Normal." : ""}
    </p>
  );
}

/** One number with its name over it, and under it what it means. */
export const Fact = ({ name, value, children }) => <div><dt>{name}</dt><dd><b>{value}</b> {children}</dd></div>;
/** Two numbers next to each other. `big` is for the ones that matter most. */
export const Facts = ({ big = false, children }) => <dl className="stop-facts" data-big={big || undefined}>{children}</dl>;
/** One stop of many, in columns: where it is, what its sale leaves, and what the same coins may cost after that. */
export const StopColumns = ({ stop, under, keeps, now, again }) => (
  <dl className="stop-columns">
    <Fact name="Stop at" value={price(stop)}>{under > 0 ? `${under.toFixed(2)}% under` : ""}</Fact>
    <Fact name="You keep at least" value={keeps === null ? "Unknown" : cash(keeps)}>{now === null ? "" : `of ${cash(now)}`}</Fact>
    <Fact name="Buy back at" value={again ? price(again) : "Unknown"}>{again ? "or lower" : ""}</Fact>
  </dl>
);
/** Those names once, over the whole list, where the screen is wide enough for columns. */
export const ColumnNames = (props) => (
  <p className="stop-sweep__names" aria-hidden="true" {...props}><span>Coin</span><span className="stop-columns"><span>Stop at</span><span>You keep at least</span><span>Buy back at</span></span></p>
);
/** What only some want to see. */
export const More = ({ name, children }) => <details className="order-more"><summary>{name}</summary><div>{children}</div></details>;

/** What selling `size` of a coin comes to: the two numbers that matter, what the order does, and what to know about it. */
export const Outcome = ({ symbol, keeps, now, again, fee = null, feeKnown = true, what, odds = null, warnings = [], busy, children }) => (
  <section className="order-outcome" aria-label="What this does" aria-busy={busy}>
    <Facts big>
      <Fact name="You keep at least" value={cash(keeps)}>after the {feeKnown ? "" : "estimated "}fee.{now === null ? "" : ` Worth ${cash(now)} now.`}</Fact>
      <Fact name="Buy the same back at" value={again ? price(again) : "Unknown"}>{again ? `or lower for one ${symbol}, both fees counted.` : ""}</Fact>
    </Facts>
    {fee === null ? null : <FeeLine fee={fee} />}
    <p>{what}</p>
    {odds ? <p>{odds}</p> : null}
    {warnings.filter(Boolean).map((text) => <p key={text} data-tone="caution">{text}</p>)}
    {children}
  </section>
);

/** What Coinbase charges for the sale, in dollars, where it can be seen without opening anything. */
export const FeeLine = ({ fee, many = false }) => (
  <p className="order-outcome__fee">Coinbase {many ? "fees if they sell" : "fee if it sells"}: <b>about {cash(fee)}</b>, already taken off what you keep.</p>
);

/** What a stop-limit does, in plain words. */
export const stopText = ({ symbol, size, stop, limit }) => (
  `If one ${symbol} falls to ${price(stop)}, this sells ${exact(size)} ${symbol} for ${price(limit)} or more each. If the price drops right past that, it may not sell.`
);

/** How often a stop this far under the price was hit, or null while that is not known. */
export function oddsText(history, step) {
  const hit = hitShare(history, step.under);
  return hit === null ? null : `A stop at this distance was hit within 8 hours ${percentOf(hit)} of the time, going by the last ${history.days} days.`;
}

/** The one thing to know before a stop goes this close to the price, or null. With a `fee`, that counts too. */
export function closeText(coin, step, fee = null) {
  const { symbol, hour_swing_pct: swing } = coin;
  if (tooClose(step)) return "This close to the price it could sell right away.";
  if (swing !== null && step.under < swing) return `Closer than ${symbol} moves in a normal hour (${swing.toFixed(2)}%), so an ordinary dip can hit it.`;
  return fee && step.under < roundTrip(coin, fee) ? `Closer than the ${roundTrip(coin, fee).toFixed(2)}% that selling and buying back costs in fees.` : null;
}

/** What stands where a number from past prices would, and why it is not there. */
export const missing = (history, reading) => (history ? ["Unknown", history.reason] : reading ? ["Reading…", "past prices"] : ["Unknown", "no past prices loaded"]);

/** What the dashed lines on the curve stand for. */
export const Marks = ({ marks }) => (
  <ul className="stop-marks">{marks.map(({ key, name, text }) => <li key={key}><b>{name}</b> {text}</li>)}</ul>
);

/**
 * Past prices of one coin, folded away: how often a stop was hit at every place
 * of the slider, next to an ordinary hour, the fees and what the owner paid, and
 * the last week with this stop in it. `gain` is what the sale leaves over what
 * its coins cost, or null.
 */
export function PriceHistory({ coin, step, place, history, reading, fee, paid, gain, disabled, onChange }) {
  const { symbol, hour_swing_pct: swing, spread_pct: spread } = coin;
  const line = useMemo(() => riskLine([{ coin, history }]), [coin, history]);
  const cost = roundTrip(coin, fee);
  const even = paid === null ? null : evenFrom(coin, paid, fee);
  const marks = [
    swing !== null && { key: "swing", label: `Normal hour ${swing.toFixed(2)}%`, place: placeOf(coin, swing) },
    { key: "cost", label: `Fees ${cost.toFixed(2)}%`, place: placeOf(coin, cost) },
    even !== null && { key: "paid", label: `You paid ${levelPrice(paid)}`, place: even },
  ].filter((mark) => mark && Number.isFinite(mark.place));
  const back = backShare(history, step.under);
  const [none, why] = missing(history, reading);
  return (
    <More name="Show price history">
      <HitCurve place={place} risk={line} marks={marks} disabled={disabled} onChange={onChange}
        waiting={history?.reason ?? (reading ? "Reading past prices…" : "No past prices to show")} />
      <Marks marks={[
        swing !== null && { key: "swing", name: `Normal hour ${swing.toFixed(2)}%:`, text: `how far ${symbol} moves in one. An ordinary dip can hit a closer stop.` },
        { key: "cost", name: `Fees ${cost.toFixed(2)}%:`, text: `what selling and buying back costs (${feeText(fee)} each way${fee.known ? "" : ", an estimate"}${spread === null ? "" : ", plus the spread"}). If a closer stop is hit and the price comes right back, the fees cost more than the dip.` },
        even !== null && { key: "paid", name: `You paid ${levelPrice(paid)} for one:`, text: even === -Infinity ? "every stop here sells above that, after the fee."
          : even === Infinity ? "every stop here sells below that, after the fee." : "a stop closer than this mark sells above that, after the fee." },
      ].filter(Boolean)} />
      {history?.available ? <PastWeek symbol={symbol} chart={history.chart} price={Number(coin.price)} stop={Number(step.stop)} lowest={Number(coin.steps[0].stop)}
        level={paid === null ? null : { price: paid, label: `You paid ${levelPrice(paid)}` }} /> : null}
      <Facts>
        <Fact name="Back up within a day" value={!history?.available ? none : back === null ? "Unknown" : percentOf(back)}>
          {!history?.available ? why : back === null ? "too few hits to say" : "of the times it was hit"}
        </Fact>
        <Fact name="Against what you paid" value={gain === null ? "Unknown" : signed(gain)}>{gain === null ? "cost not known" : `at ${gain < 0 ? "worst" : "least"}, after the fee`}</Fact>
      </Facts>
    </More>
  );
}
