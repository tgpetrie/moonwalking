import { useMemo, useState } from "react";
import { buildPaperPlan, savePaperPlan } from "./portfolioPlan.js";

export default function PaperPlanBuilder({ holding, levels, buyOnly = false }) {
  const [stopMode, setStopMode] = useState("suggested");
  const [customStop, setCustomStop] = useState("");
  const [slicePct, setSlicePct] = useState(25);
  const [orderType, setOrderType] = useState("stop_market");
  const [slippageCapPct, setSlippageCapPct] = useState(0.35);
  const [trimMode, setTrimMode] = useState("single");
  const [trimRungs, setTrimRungs] = useState([25, 25, 50]);
  const [moveStopToBreakeven, setMoveStopToBreakeven] = useState(false);
  const [feeRole, setFeeRole] = useState("taker");
  const [takerFeePct, setTakerFee] = useState(0.6);
  const [makerFeePct, setMakerFee] = useState(0.4);
  const feePct = feeRole === "maker" ? makerFeePct : takerFeePct;
  const [tickSize, setTickSize] = useState(holding.price_increment ?? holding.quote_increment ?? "");
  const [lotSize, setLotSize] = useState(holding.base_increment ?? "");
  const [productStatus, setProductStatus] = useState("");
  async function loadProductRules() {
    setProductStatus("Loading Coinbase increments…");
    try {
      const product = String(holding.symbol).toUpperCase().replace(/-USD$/, "") + "-USD";
      const response = await fetch("https://api.exchange.coinbase.com/products/" + encodeURIComponent(product), { credentials: "omit" });
      if (!response.ok) throw new Error();
      const rules = await response.json();
      if (!(Number(rules.quote_increment) > 0 && Number(rules.base_increment) > 0)) throw new Error();
      setTickSize(rules.quote_increment);
      setLotSize(rules.base_increment);
      setProductStatus("Loaded Coinbase USD spot increments.");
    } catch {
      setProductStatus("Product rules unavailable. Enter the USD product increments manually.");
    }
  }
  const [rungPrices, setRungPrices] = useState([]);
  const [spreadPct, setSpreadPct] = useState(0.1);
  const [action, setAction] = useState(buyOnly ? "buy" : "exit");
  const [buySpendUsd, setBuySpendUsd] = useState(100);
  const [portfolioTotalUsd, setPortfolioTotalUsd] = useState(holding?.portfolio_total_usd || "");
  const [saved, setSaved] = useState(false);
  const plan = useMemo(() => buildPaperPlan({ holding, levels, stopMode, customStop, slicePct, orderType, slippageCapPct, trimMode, trimRungs, rungPrices, feeRole, takerFeePct, tickSize, lotSize, moveStopToBreakeven, feePct, spreadPct, action, buySpendUsd, portfolioTotalUsd }), [holding, levels, stopMode, customStop, slicePct, orderType, slippageCapPct, trimMode, trimRungs, rungPrices, feeRole, takerFeePct, tickSize, lotSize, moveStopToBreakeven, feePct, spreadPct, action, buySpendUsd, portfolioTotalUsd]);
  const save = () => { savePaperPlan(holding.symbol, plan); setSaved(JSON.stringify(plan)); };
  return (
    <section className="mw-deep-dive__plan" aria-label="Agree size and arm paper plan">
      <div className="mw-deep-dive__plan-header"><div><p className="mw-eyebrow">Slice 7 · Preview/Paper</p><h3>{buyOnly ? "Buy preview at zone midpoint" : "Agree, size & arm"}</h3></div><span>No live exchange orders</span></div>
      {!buyOnly && <div className="mw-deep-dive__action-toggle" role="group" aria-label="Plan action"><button type="button" className={action === "exit" ? "is-active" : ""} onClick={() => setAction("exit")}>Exit · Stop / Trim</button><button type="button" className={action === "buy" ? "is-active" : ""} onClick={() => setAction("buy")}>Add / Buy Preview</button></div>}
      {action === "buy" ? <div className="mw-deep-dive__buy-inputs"><label>Buy spend USD<input value={buySpendUsd} type="number" min="0" step="1" onChange={(event) => setBuySpendUsd(event.target.value)} /></label><label>Portfolio USD including funding cash<input value={portfolioTotalUsd} type="number" min="0" step="1" placeholder="Optional for weight" onChange={(event) => setPortfolioTotalUsd(event.target.value)} /></label></div> : null}
      <div className="mw-deep-dive__form-grid">
        {action === "exit" && <><label>Stop builder<select value={stopMode} onChange={(event) => setStopMode(event.target.value)}><option value="suggested">BHABIT Suggested</option><option value="tight">Tight</option><option value="swing">Swing</option><option value="custom">Custom</option></select></label>
        {stopMode === "custom" ? <label>Custom stop<input value={customStop} inputMode="decimal" onChange={(event) => setCustomStop(event.target.value)} placeholder="0.0004" /></label> : null}
        <label>Protection slice<select value={slicePct} onChange={(event) => setSlicePct(Number(event.target.value))}><option value="25">25%</option><option value="50">50%</option><option value="75">75%</option><option value="100">100%</option></select></label>
        <label>Stop order<select value={orderType} onChange={(event) => setOrderType(event.target.value)}><option value="stop_market">Stop-Market</option><option value="stop_limit">Stop-Limit</option></select></label>
        {orderType === "stop_limit" ? <label>Slippage cap %<input value={slippageCapPct} type="number" min="0" step="0.05" onChange={(event) => setSlippageCapPct(event.target.value)} /></label> : null}
        <label>Trim plan<select value={trimMode} onChange={(event) => setTrimMode(event.target.value)}><option value="single">Single trim slice</option><option value="ladder">2–3 rung ladder</option></select></label>
        </>}
        <button type="button" className="mw-button mw-button--ghost" onClick={loadProductRules}>Load Coinbase increments</button>
        {productStatus && <span role="status">{productStatus}</span>}
        <label>Preview price increment<input value={tickSize} onChange={event => setTickSize(event.target.value)} /></label>
        <label>Preview base increment<input value={lotSize} onChange={event => setLotSize(event.target.value)} /></label>
        <label>Estimated fill<select value={feeRole} onChange={event => setFeeRole(event.target.value)}><option value="taker">Taker</option><option value="maker">Maker</option></select></label>
        <label>{feeRole === "maker" ? "Maker" : "Taker"} fee tier %<input value={feePct} type="number" min="0" step="0.05" onChange={(event) => (feeRole === "maker" ? setMakerFee : setTakerFee)(event.target.value)} /></label>
        <label>Spread / slippage cost %<input value={spreadPct} type="number" min="0" step="0.05" onChange={(event) => setSpreadPct(event.target.value)} /></label>
      </div>
      {action === "exit" && trimMode === "ladder" ? <div className="mw-deep-dive__rungs"><button type="button" onClick={() => setTrimRungs(current => current.length === 3 ? current.slice(0, 2) : [...current, 25])}>{trimRungs.length === 3 ? "Use two rungs" : "Use three rungs"}</button>{trimRungs.map((rung, index) => <label key={index}>Rung {index + 1} %<input value={rung} type="number" min="0" max="100" onChange={(event) => setTrimRungs((current) => current.map((value, item) => item === index ? Number(event.target.value) : value))} />Target price<input aria-label={`Rung ${index + 1} price`} value={rungPrices[index] ?? (levels.trim == null ? "" : levels.trim + index * (levels.trim - levels.current))} onChange={event => setRungPrices(current => Object.assign([...current], { [index]: event.target.value }))} /></label>)}</div> : null}
      {action === "exit" && <label className="mw-deep-dive__checkbox"><input type="checkbox" checked={moveStopToBreakeven} onChange={(event) => setMoveStopToBreakeven(event.target.checked)} /> Move stop to breakeven after trim</label>}
      <div className="mw-deep-dive__true-cost"><p className="mw-eyebrow">True cost &amp; net outcome</p>{action === "buy" ? <><div><span>Maker/taker fee</span><strong>{Number(feePct).toFixed(2)}%</strong></div><div><span>Estimated spend with fees</span><strong>{plan.buy_spend_usd == null ? "Unavailable" : `$${plan.buy_spend_usd.toFixed(2)}`}</strong></div><div><span>Tokens added</span><strong>{plan.buy_tokens ?? "Unavailable"}</strong></div><div><span>New average entry</span><strong>{plan.new_average_entry ?? "Unavailable"}</strong></div><div><span>Updated portfolio weight</span><strong>{plan.updated_portfolio_weight === null ? "Add total USD" : `${(plan.updated_portfolio_weight * 100).toFixed(2)}%`}</strong></div></> : <><div><span>Rounded stop</span><strong>{plan.stop_trigger_price ?? "Unavailable"}</strong></div><div><span>Net cash unlocked</span><strong>{plan.net_cash_unlocked === null ? "Unavailable" : `$${plan.net_cash_unlocked.toFixed(2)}`}</strong></div><div><span>Realized P&amp;L</span><strong>{plan.realized_pnl === null ? "Unavailable" : `$${plan.realized_pnl.toFixed(2)}`}</strong></div><div><span>Remaining quantity</span><strong>{plan.remaining_quantity ?? "Unavailable"}</strong></div></>}</div>
      {plan.errors.map(error => <p key={error} role="status">{error}</p>)}
      {action === "exit" && plan.stop_net_cash != null && <p>If stop fills · net cash ${plan.stop_net_cash.toFixed(2)} · realized P&amp;L {levels.entry == null ? "Unavailable" : `$${(plan.stop_net_cash - levels.entry * plan.stop_quantity).toFixed(2)}`}</p>}
      {action === "exit" && plan.updated_portfolio_weight != null && <p>After trims · remaining weight {(plan.updated_portfolio_weight * 100).toFixed(2)}%</p>}
      {action === "exit" && <button disabled={Boolean(plan.errors.length)} type="button" className="mw-button mw-button--primary" onClick={save}>{saved === JSON.stringify(plan) ? "Protected / Armed · Paper" : "Save Protected / Armed Plan"}</button>}
      {saved === JSON.stringify(plan) ? <p className="mw-deep-dive__saved">Saved locally for this browser. This is a Preview/Paper plan; no Coinbase order was created.</p> : null}
    </section>
  );
}
