import { useEffect, useState } from "react";
import LevelPlaybook from "./LevelPlaybook.jsx";
import { fetchPortfolioChart } from "./portfolioApi.js";
import { relativeStrengthContext } from "./portfolioDeepDive.js";
import { money, percent, unitPrice } from "./portfolioFormat.js";
import { hasOwnLevels, positionWithPlan } from "./positionLevels.js";
import { levelPrice, orderAction, postureFacts, resolvePosture } from "./postureResolver.js";
import { noPairText, stopFor } from "./stopGuard.js";
import LiveStopStructureChart from "./LiveStopStructureChart.jsx";
import "../styles/position-playbook.css";

function BenchmarkCompare({ symbol }) {
  const [open, setOpen] = useState(false);
  const [relative, setRelative] = useState(null);
  useEffect(() => {
    if (!open || relative) return undefined;
    let active = true;
    Promise.allSettled([symbol, "BTC", "ETH"].map((coin) => fetchPortfolioChart(coin, "swing"))).then((charts) => {
      if (active) setRelative(relativeStrengthContext(...charts.map((chart) => chart.value || {})));
    });
    return () => { active = false; };
  }, [open, relative, symbol]);
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Compared with BTC and ETH</summary>
      {relative ? ["BTC", "ETH"].map((coin) => {
        const { relative: gap, correlation } = relative[coin];
        return <p key={coin}>{gap === null ? `${coin}: not enough shared daily history.`
          : `${coin}: ${percent(gap * 100, { signed: true })} over the same days${correlation === null ? "" : `, correlation ${correlation.toFixed(2)}`}.`}</p>;
      }) : <p>Loading daily prices…</p>}
    </details>
  );
}

/** The held side of the coin sheet: where price stands, then exact slice numbers. */
export default function PositionPlaybook({ position, plan }) {
  const borrowed = !hasOwnLevels(position);
  const holding = positionWithPlan(position, plan);
  const facts = postureFacts(holding);
  const read = resolvePosture(holding);
  const action = position.onPreviewOrder ? orderAction(read) : null;
  const entry = position.briefEntry;
  const guard = stopFor(holding);
  const { shown: stop, estimated } = guard;
  const gap = facts.priceTrusted && stop > 0 ? (facts.price / stop - 1) * 100 : null;
  const restingOrder = (position.open_orders || position.briefEntry?.open_orders || [])
    .find((order) => String(order.side || "").toUpperCase() === "SELL" && !order.stranded);
  const strip = [
    ["Price", unitPrice(facts.price)],
    [estimated ? "Estimated stop" : "Stop", guard.state === "passed" && stop === null ? noPairText(guard) : unitPrice(stop)],
    ["Support zone", facts.supportLow === null ? "Unavailable" : `${unitPrice(facts.supportLow)} – ${unitPrice(facts.supportHigh)}`],
    ["Trim target", unitPrice(facts.trim)],
    ["Typical swing (ATR)", unitPrice(facts.atr)],
    ["Dollars at risk", read.dollarAtRisk === null ? "Unavailable" : money(read.dollarAtRisk)],
    [facts.basisStatus === "partial" ? "Avg entry (partial)" : "Avg entry", facts.entry === null ? "Unavailable" : levelPrice(facts.entry)],
  ];
  return (
    <section className="position-playbook" aria-label={`${position.symbol} position playbook`}>
      <div className="position-playbook__lead">
        <strong>{gap === null ? "Stop distance unavailable"
          : `Price ${gap.toFixed(1)}% above ${estimated ? "estimated stop" : "stop"}`}</strong>
        <span>Position {position.market_value_usd == null ? "unpriced" : money(position.market_value_usd)}
          {position.allocation_pct != null ? ` · ${percent(position.allocation_pct)} of portfolio` : ""}</span>
        {facts.price !== null && !facts.priceTrusted ? <span>The price needs a check, so distances are hidden until it refreshes.</span> : null}
        {borrowed && holding !== position ? <span>Your portfolio row has no levels for this coin yet. These come from its own recent candles.</span> : null}
        {action ? (
          <div className="position-playbook__action">
            <span><b>{action.label}</b> {action.reason}</span>
            <button type="button" className="mw-button mw-button--ghost" aria-haspopup="dialog" onClick={() => position.onPreviewOrder(action.intent, plan)}>
              Preview on Coinbase
            </button>
          </div>
        ) : null}
      </div>
      <dl className="position-playbook__levels">{strip.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
      <LiveStopStructureChart
        symbol={position.symbol}
        levels={holding.risk_levels || {}}
        livePrice={facts.price}
        entryPrice={facts.entry}
        stopTrigger={stop}
        stopLimit={guard.pair?.limit ?? entry?.stop_limit}
        supportLow={facts.supportLow}
        supportHigh={facts.supportHigh}
        deepFloor={entry?.deep_structure_floor}
        trim={facts.trim}
        resistance={facts.resistance}
        hourlyAtr={facts.atr}
        dollarsAtRisk={read.dollarAtRisk}
        restingOrder={restingOrder}
      />
      <LevelPlaybook holding={holding} owner={position.owner} />
      {entry?.v2_ratchet_stop != null && !entry.deep_structure_floor ? (
        <details>
          <summary>Active {entry.active_mode === "v2" ? "v2" : "v1"} · Compare stops</summary>
          <p>v1 {unitPrice(entry.v1_calc_stop)} · v2 {unitPrice(entry.v2_ratchet_stop)}</p>
          {entry.active_mode === "shadow" ? <p>Shadow trim {unitPrice(entry.v2_breakout_trim)}</p> : null}
        </details>
      ) : null}
      <BenchmarkCompare key={position.symbol} symbol={position.symbol} />
    </section>
  );
}
