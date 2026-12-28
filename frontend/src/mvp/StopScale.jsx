import { useState } from "react";
import { dateTime } from "./portfolioFormat.js";
import { levelPrice } from "./postureResolver.js";
import { CLOSEST, TIERS, tierNear } from "./stopTiers.js";
import "../styles/stop-scale.css";

const share = (place) => `${(place / CLOSEST) * 100}%`;
/** Labels sit on the side of their line that has more room. */
const side = (place) => (place > CLOSEST / 2 ? "left" : "right");
export const percentOf = (value) => (value > 0 && value < 1 ? "under 1%" : `${Math.round(value)}%`);

/** How close to the price a stop goes. The names mark the track, and the one it goes by now is lit. */
export function StopSlider({ label, said, place, disabled, onChange }) {
  const here = tierNear(place);
  return (
    <div className="stop-slider" style={{ "--at": share(place) }}>
      <input type="range" min={0} max={CLOSEST} step={1} value={place} disabled={disabled}
        aria-label={label} aria-valuetext={said} onChange={(event) => onChange(Number(event.target.value))} />
      <div className="stop-slider__names" role="group" aria-label={`${label}, by name`}>
        {TIERS.map((tier) => (
          <button key={tier.key} type="button" aria-pressed={tier === here} disabled={disabled} style={{ left: share(tier.place) }} onClick={() => onChange(tier.place)}>{tier.label}</button>
        ))}
      </div>
    </div>
  );
}

/**
 * The chance of a hit at every place of the slider it is under, which it lines
 * up with. `risk` has how many percent were hit at each place, or is null.
 * `marks` are [{ key, label, place }] to compare it with.
 */
export function HitCurve({ place, risk, waiting, marks, disabled, onChange }) {
  const pick = ({ currentTarget, clientX }) => {
    const { left, width } = currentTarget.getBoundingClientRect();
    if (width && !disabled) onChange(Math.round(Math.min(1, Math.max(0, (clientX - left) / width)) * CLOSEST));
  };
  const line = risk?.map((hit, at) => `${at} ${100 - hit}`).join(" L");
  return (
    <div className="stop-scale" style={{ "--rows": marks.length }}>
      <p className="stop-scale__title">How often a stop here was hit within 8 hours</p>
      {/* The slider does the same for the keyboard and for screen readers. */}
      <div className="stop-scale__plot" aria-hidden="true" onClick={pick}
        onPointerMove={(event) => { if (event.pointerType === "mouse" && event.buttons & 1) pick(event); }}>
        <div className="stop-scale__curve">
          <i className="stop-scale__grid" style={{ bottom: "100%" }}>100%</i>
          <i className="stop-scale__grid" style={{ bottom: "50%" }}>50%</i>
          {line ? (
            <svg viewBox={`0 0 ${CLOSEST} 100`} preserveAspectRatio="none">
              <path className="stop-scale__area" d={`M0 100 L${line} L${CLOSEST} 100 Z`} />
              <path className="stop-scale__line" d={`M${line}`} />
            </svg>
          ) : <p><span>{waiting}</span></p>}
          <i className="stop-scale__here" style={{ left: share(place) }} />
          {risk ? <i className="stop-scale__dot" style={{ left: share(place), bottom: `${risk[place]}%` }} /> : null}
        </div>
        {marks.map((mark, row) => (
          <span key={mark.key} className="stop-scale__mark" data-side={side(mark.place)} style={{ left: share(mark.place), "--row": row }}><b>{mark.label}</b></span>
        ))}
      </div>
    </div>
  );
}

/** What one coin cost in the last week, with the stop under it. `level` marks a price worth comparing. */
export function PastWeek({ symbol, chart, price, stop, lowest, level }) {
  const [hour, setHour] = useState(null);
  const hours = chart.close.length;
  const closes = [...chart.close, price];
  const top = Math.max(price, ...chart.high);
  const bottom = Math.min(lowest, ...chart.low);
  const y = (value) => ((top - value) / (top - bottom || 1)) * 100;
  const path = (values, from = 0) => values.map((value, i) => `${Math.abs(from - i)} ${y(value)}`).join(" L");
  const band = `M${path(chart.high)} L${path([...chart.low].reverse(), hours - 1)} Z`;
  const look = ({ currentTarget, clientX }) => {
    const { left, width } = currentTarget.getBoundingClientRect();
    if (width) setHour(Math.min(hours - 1, Math.max(0, Math.floor(((clientX - left) / width) * hours))));
  };
  // A finger is gone as soon as it lifts, but its hour is still being read.
  const leave = ({ pointerType }) => { if (pointerType !== "touch") setHour(null); };
  // Its label goes on the side of its line that is away from the stop.
  const title = `Price of one ${symbol}, last 7 days`;
  const shown = level && level.price > bottom && level.price < top && (level.price < stop ? "under" : "over");
  return (
    <figure className="past-week">
      <figcaption>{hour === null ? <>{title} <b>Now {levelPrice(price)}</b></>
        : `${dateTime((chart.start + hour * 3600) * 1000)}: between ${levelPrice(chart.low[hour])} and ${levelPrice(chart.high[hour])}`}</figcaption>
      <div className="past-week__plot" role="img" onPointerDown={look} onPointerMove={look} onPointerLeave={leave}
        aria-label={`${title}, between ${levelPrice(Math.min(...chart.low))} and ${levelPrice(Math.max(...chart.high))}. It is ${levelPrice(price)} now, the stop ${levelPrice(stop)}.`}>
        <svg viewBox={`0 0 ${hours} 100`} preserveAspectRatio="none">
          <path className="past-week__band" d={band} />
          <path className="past-week__line" d={`M${path(closes)}`} />
        </svg>
        {hour === null ? null : <i className="past-week__hour" style={{ left: `${(hour / hours) * 100}%` }} />}
        {shown ? <span className="past-week__level" data-label={shown} style={{ top: `${y(level.price)}%` }}><b>{level.label}</b></span> : null}
        <span className="past-week__now" style={{ top: `${y(price)}%` }} />
        <span className="past-week__stop" style={{ top: `${y(stop)}%` }}><b>Stop {levelPrice(stop)}</b></span>
      </div>
    </figure>
  );
}
