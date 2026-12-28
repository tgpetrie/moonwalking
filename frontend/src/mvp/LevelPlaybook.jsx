import { useEffect, useMemo, useState } from "react";
import { assumptionsFor, buildPlaybook, loadProductRules, paperPlanFrom } from "./levelPlaybook.js";
import { price } from "./orderDialog.jsx";
import { orderLines } from "./orderProtection.js";
import { coins as count, money, percent, unitPrice } from "./portfolioFormat.js";
import { noPairText, passedNote } from "./stopGuard.js";
import { stopLimitText } from "./stopLimit.js";
import { savePaperPlan } from "./portfolioPlan.js";
import "../styles/level-playbook.css";

const SLICES = [25, 50, 100];
const AMOUNTS = [100, 250, 500];

const coins = (value, symbol) => `${count(value)} ${symbol}`;
const buyBackRow = (at) => (at ? [["Buy the same back at", `${price(at)} or lower`]] : []);
const away = (value) => (value === null || value === undefined ? "" : `${percent(value, { signed: true })} from price`);

function Picker({ label, options, value, onChange, format }) {
  return (
    <div className="playbook-picker" role="group" aria-label={label}>
      {options.map((option) => (
        <button key={option} type="button" aria-pressed={option === value} onClick={() => onChange(option)}>{format(option)}</button>
      ))}
    </div>
  );
}

function Card({ tone, title, level, note, rows = [], message }) {
  return (
    <section className="playbook-card" data-tone={tone} aria-label={title}>
      <h4>{title}</h4>
      <p className="playbook-level"><strong>{level}</strong>{note ? <span>{note}</span> : null}</p>
      {message ? <p className="playbook-message">{message}</p> : null}
      {rows.length ? <dl>{rows.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl> : null}
    </section>
  );
}

/** Orders already resting on Coinbase, or that there are none, or that we could not tell. */
function orderRows(lines, { empty, partial }) {
  if (!lines.length) return empty === null ? [] : [["Open on Coinbase", partial ? "Could not be checked" : empty]];
  return lines.map((line, index) => [index ? `Open on Coinbase (${index + 1})` : "Open on Coinbase", line]);
}

/**
 * Exact numbers for trimming, protecting or adding a slice, worked out from the
 * levels the table shows. `addOnly` is the buy card alone, for coins not held.
 */
export default function LevelPlaybook({ holding, owner, addOnly = false }) {
  const { symbol } = holding;
  const [slicePct, setSlicePct] = useState(25);
  const [addUsd, setAddUsd] = useState(100);
  const [typed, setTyped] = useState({});
  const [fetched, setFetched] = useState(null);
  const [saved, setSaved] = useState(null);
  const known = holding.price_increment ?? holding.quote_increment;
  const haveRules = Boolean(known && holding.base_increment);
  const assumptions = useMemo(() => ({ ...assumptionsFor({ fee_rate: holding.fee_rate }), ...typed }), [holding.fee_rate, typed]);

  useEffect(() => {
    let active = true;
    setFetched(null);
    if (!haveRules) loadProductRules(symbol).then((rules) => { if (active) setFetched(rules); });
    return () => { active = false; };
  }, [symbol, haveRules]);

  const playbook = useMemo(() => buildPlaybook({
    holding, slicePct, addUsd, assumptions,
    rules: haveRules ? { price_increment: known, base_increment: holding.base_increment } : fetched || {},
  }), [holding, slicePct, addUsd, assumptions, haveRules, known, fetched]);
  const { trim, protect, lock, add } = playbook;
  const orders = orderLines(holding);
  // Past the saved stop, only a new level under the price may be offered.
  const shown = protect.breached ? protect.fallback : protect;
  const plan = addOnly ? null : paperPlanFrom(playbook, { slicePct, assumptions });
  const planKey = JSON.stringify(plan);
  const assume = (key) => (event) => setTyped((current) => ({ ...current, [key]: event.target.value }));

  return (
    <section className="playbook" aria-label="Level and slice playbook">
      {addOnly ? null : <>
        <header><h3>Sell or protect</h3><Picker label="Share of position" options={SLICES} value={slicePct} onChange={setSlicePct} format={(v) => `${v}%`} /></header>
        <div className="playbook-cards">
          <Card tone="warm" title="Trim at" level={unitPrice(trim.target)}
            note={trim.reached ? "Target reached. Using the live price." : away(trim.distancePct)} message={trim.unavailable}
            rows={[...orderRows(orders.trims, orders), ...(trim.unavailable ? [] : [
              ["Sell", coins(trim.quantity, symbol)],
              ["Before fee", money(trim.gross)],
              ["Fee", money(trim.fee)],
              ["You keep", money(trim.net)],
              ...buyBackRow(trim.buyBack),
              ["Portfolio weight", trim.weightAfter === null ? "Unavailable" : `${percent(trim.weightBefore)} → ${percent(trim.weightAfter)}`],
            ])]} />
          <Card tone="hot" title="Protect / stop at" level={unitPrice(shown?.trigger)}
            note={(protect.breached ? [away(shown?.distancePct), shown && `New level: ${shown.basis}`]
              : [away(protect.distancePct), protect.defended && "Swing stop · 48h, 2.5x hourly ATR",
                protect.capped && "Loss cap is tighter than 2 hourly ATR",
                protect.estimated && "Estimate: support minus 1 ATR"]).filter(Boolean).join(" · ")}
            message={[protect.breached && passedNote(protect.guard), protect.unavailable].filter(Boolean).join(" ") || null}
            rows={[...(protect.structural ? [["Deep structure floor", unitPrice(protect.structural)]] : []),
              ...orderRows(orders.stops, orders), ...(protect.unavailable ? [] : [
              ["Protect", coins(protect.quantity, symbol)],
              [`Suggested stop-limit (${protect.bufferPct}% cushion)`, shown?.limit ? stopLimitText(shown.trigger, shown.limit) : noPairText(protect.guard)],
              ["Value at risk", protect.atRisk === null ? "Unavailable" : money(protect.atRisk)],
              ...(protect.fallback ? [["At risk to the new level", money(protect.fallback.atRisk)]] : []),
              ...(shown?.net == null ? [] : [["You keep if stopped", money(shown.net)], ...buyBackRow(shown.buyBack)]),
            ])]} />
          <Card tone="cool" title="Lock gains" level={unitPrice(lock.trigger)}
            note={lock.trigger ? `${away(lock.distancePct)} · Tight stop: ${lock.basis}. Follows the live price until you place it.` : ""}
            message={lock.unavailable}
            rows={lock.unavailable ? [] : [
              ["Protect", coins(lock.quantity, symbol)],
              [`Suggested stop-limit (${lock.bufferPct}% cushion)`, stopLimitText(lock.trigger, lock.limit)],
              ["Given up from here", money(lock.atRisk)],
              ["You keep if stopped", money(lock.net)],
              ...buyBackRow(lock.buyBack),
            ]} />
        </div>
      </>}
      <header><h3>{addOnly ? "Buy in the zone" : "Add on a dip"}</h3><Picker label="Amount to add" options={AMOUNTS} value={addUsd} onChange={setAddUsd} format={(v) => `$${v}`} /></header>
      <Card tone="cool" title="Dip / add zone" level={add.low == null ? "Unavailable" : `${unitPrice(add.low)} – ${unitPrice(add.high)}`}
        note={add.unavailable ? "" : add.inside ? "Price is in the zone now" : `Top of zone is ${away(add.distancePct)}`} message={add.unavailable}
        rows={add.unavailable ? [] : [
          ["Buy at", unitPrice(add.buyAt)],
          ["You get", coins(add.quantity, symbol)],
          ["Cost with fee", money(add.cost)],
          ...(addOnly || add.weightAfter === null ? [] : [["Portfolio weight after", percent(add.weightAfter)]]),
          ...(add.averageAfter === null ? [] : [["New average cost", unitPrice(add.averageAfter)]]),
          ...(add.shortOfCash ? [["Cash", "More than your available cash"]] : []),
        ]} />
      <footer>
        {addOnly ? null : <button type="button" className="mw-button mw-button--ghost" disabled={!plan}
          onClick={() => { savePaperPlan(symbol, plan, owner); setSaved(planKey); }}>
          {plan && saved === planKey ? "Paper plan saved" : "Save trim + stop as paper plan"}
        </button>}
        <span>{!addOnly && playbook.price === null ? "Waiting for a live price before a plan can be saved. " : ""}Estimates only. No order is placed.{playbook.rounded ? " Rounded to Coinbase's price steps." : " Not rounded to Coinbase's price steps."}</span>
      </footer>
      <details className="playbook-assumptions">
        <summary>Adjust fee assumptions</summary>
        <div>
          <label>Coinbase fee %<input type="number" min="0" step="0.05" value={assumptions.feePct} onChange={assume("feePct")} /></label>
          <label>Slippage %<input type="number" min="0" step="0.05" value={assumptions.slippagePct} onChange={assume("slippagePct")} /></label>
        </div>
        <p>{holding.fee_rate == null ? "The fee is a guess" : "The fee is what Coinbase charges your account now"} and applies to every fill. Slippage applies to stops and buys, not to a trim resting at its target. “Buy the same back at” is the price of one coin at which that sale pays for the same coins again, with both fees. For a stop it counts from the limit, the least it can sell at.</p>
      </details>
    </section>
  );
}
