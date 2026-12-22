import { useEffect, useMemo, useState } from "react";
import { CoinOpen } from "./CoinDetail.jsx";
import { fetchCoinIntel, fetchPortfolioChart } from "./portfolioApi.js";
import { chartCandles, computeDeepDiveLevels, relativeStrengthContext, supportTouchCount } from "./portfolioDeepDive.js";
import { useCoinIconMap } from "../utils/coinIcons.js";
import { CoinMark } from "./Desk.jsx";
import PaperPlanBuilder from "./PaperPlanBuilder.jsx";
import { AddZoneReadout } from "./PortfolioCockpitExtensions.jsx";

const price = (value) => {
  const parsed = Number(value);
  if (value == null || !Number.isFinite(parsed)) return "Unavailable";
  if (parsed >= 1) return `$${parsed.toLocaleString("en-US", { maximumFractionDigits: 2 })}`;
  return `$${parsed.toLocaleString("en-US", { maximumFractionDigits: 12 })}`;
};

function LevelChart({ chart, levels, symbol }) {
  const candles = chartCandles(chart);
  if (candles.length < 2) return <div className="mw-deep-dive__chart-empty">Price history is warming; chart overlays will appear when candles are available.</div>;
  const values = candles.flatMap((candle) => [candle[1], candle[2]]).concat([levels.stop, levels.trim, levels.entry, levels.current, levels.support?.low, levels.support?.high]).filter(Number.isFinite);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const x = (index) => 12 + (index / Math.max(candles.length - 1, 1)) * 576;
  const y = (value) => 16 + ((high - value) / Math.max(high - low, 1e-12)) * 230;
  const line = (value, color, label) => value === null ? null : <g key={label}><line x1="12" x2="588" y1={y(value)} y2={y(value)} stroke={color} strokeDasharray="6 4" /><text x="596" y={y(value) + 4} fill={color} fontSize="10">{label} {price(value)}</text></g>;
  const supportHeight = levels.support ? Math.max(1, y(levels.support.low) - y(levels.support.high)) : 0;
  return (
    <svg className="mw-deep-dive__svg" viewBox="0 0 760 280" role="img" aria-label={`${symbol} price chart with portfolio levels`}>
      {levels.support ? <rect x="12" y={y(levels.support.high)} width="576" height={supportHeight} fill="#5fdbad" opacity=".16" aria-label="Support zone" /> : null}
      {candles.map((candle, index) => { const rising = candle[4] >= candle[3]; const color = rising ? "#5fdbad" : "#ff829a"; return <g key={`${candle[0]}-${index}`}><title>{`${new Date(candle[0] * 1000).toISOString()} · O ${price(candle[3])} H ${price(candle[2])} L ${price(candle[1])} C ${price(candle[4])}`}</title><line x1={x(index)} x2={x(index)} y1={y(candle[2])} y2={y(candle[1])} stroke={color} /><rect x={x(index) - 3} y={y(Math.max(candle[3], candle[4]))} width="6" height={Math.max(1, Math.abs(y(candle[3]) - y(candle[4])))} fill={color} /></g>; })}
      {line(levels.stop, "#ff829a", "Stop")}
      {line(levels.entry, "#e6edf5", "Avg Entry")}
      {line(levels.current, "#b9a0ff", "Live")}
      {line(levels.trim, "#ffbc66", "Trim")}
    </svg>
  );
}

export default function PortfolioDeepDiveDrawer({ holding, onClose, owner }) {
  const icons = useCoinIconMap([holding.symbol]);
  const entry = holding.briefEntry;
  useEffect(() => {
    const close = event => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [onClose]);
  const [mode, setMode] = useState("intraday");
  const [chart, setChart] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [context, setContext] = useState(null);

  useEffect(() => {
    let disposed = false;
    setLoading(true);
    setChart(null);
    setContext(null);
    setError("");
    Promise.allSettled([
      fetchPortfolioChart(holding.symbol, mode),
      fetchPortfolioChart("BTC", mode),
      fetchPortfolioChart("ETH", mode),
      fetchCoinIntel(holding.symbol),
    ])
      .then(([asset, btc, eth, intel]) => {
        if (disposed) return;
        if (asset.status === "fulfilled") setChart(asset.value);
        setContext({
          relative: relativeStrengthContext(asset.status === "fulfilled" ? asset.value : {}, btc.status === "fulfilled" ? btc.value : {}, eth.status === "fulfilled" ? eth.value : {}),
          intel: intel.status === "fulfilled" ? intel.value : null,
        });
        if (asset.status === "rejected") setError(asset.reason?.message || "Chart context is unavailable.");
      })
      .catch((cause) => { if (!disposed) setError(cause?.message || "Chart context is unavailable."); })
      .finally(() => { if (!disposed) setLoading(false); });
    return () => { disposed = true; };
  }, [holding.symbol, mode]);

  const levels = useMemo(() => computeDeepDiveLevels({ holding, chart, mode }), [holding, chart, mode]);
  const touches = supportTouchCount(chart);
  const social = context?.intel?.social;
  const catalyst = chart?.catalyst_sentiment;
  const trend = chart?.direction?.label || chart?.wave_analysis?.higher_tf_trend || "Unavailable";
  const hourly = holding.risk_levels?.hourly_atr ?? (mode === "intraday" ? levels.atr : null);
  const volume = holding.volume_24h_usd ?? context?.intel?.volume_24h_usd;
  const gap = levels.current > 0 && levels.stop > 0 ? (levels.current / levels.stop - 1) * 100 : null;
  const weak = ["down", "downtrend", "bearish"].includes(String(holding.trend_state ?? chart?.wave_analysis?.higher_tf_trend ?? trend).toLowerCase());
  const suggestion = holding.allocation_pct >= 15 && weak ? 50 : 25;
  const why = levels.atr === null
    ? "ATR buffer math is unavailable until the selected candle history warms."
    : `${touches === null ? "Support touch count is unavailable" : `The support zone has ${touches} observed touch${touches === 1 ? "" : "es"}`} and the ${mode === "intraday" ? "1-hour" : "daily"} ATR buffer is ${price(levels.atr)}. ${levels.support && levels.stop != null ? `The stop is ${price(levels.support.low - levels.stop)} below the support floor.` : "The stop distance is unavailable."}`;

  return (
    <aside className="mw-deep-dive" aria-label={`${holding.symbol} coin deep dive`}>
      <div className="mw-deep-dive__header">
        <div className="desk-asset"><CoinOpen symbol={holding.symbol} source="portfolio_deep_dive" mark><CoinMark symbol={holding.symbol} src={icons.get(holding.symbol)} /></CoinOpen><h2><CoinOpen symbol={holding.symbol} source="portfolio_deep_dive">{holding.symbol}</CoinOpen> · Deep Dive</h2></div>
        <button type="button" onClick={onClose} aria-label="Close coin deep dive">×</button>
      </div>
      <div className="desk-ticket">
        <span>Price<strong>{price(levels.current)}</strong></span>
        <span>24h volume<strong>{volume != null ? price(volume) : holding.volume_24h != null ? Number(holding.volume_24h).toLocaleString("en-US", { notation: "compact" }) + " " + holding.symbol : "—"}</strong></span>
        <span>Hourly ATR<strong>{price(hourly)}</strong></span>
      </div>
      <div className="desk-callout">
        <strong>{gap == null ? "Stop distance unavailable" : `Price ${Math.abs(gap).toFixed(1)}% ${gap < 0 ? "below" : "above"} stop`}</strong>
        <div>Position {price(holding.market_value_usd)} {holding.allocation_pct != null && `· ${holding.allocation_pct}%`}</div>
      </div>
      <div className="mw-deep-dive__level-strip"><span>Stop <strong>{price(levels.stop)}</strong></span><span>Avg Entry <strong>{price(levels.entry)}</strong></span><span>Trim target <strong>{price(levels.trim)}</strong></span><span>Add / Dip-Buy <strong><AddZoneReadout holding={{ ...holding, trend_state: chart?.wave_analysis?.higher_tf_trend ?? holding.trend_state, risk_levels: { ...(holding.risk_levels || holding.levels), support_zone: levels.support && { ...levels.support, touches } } }} /></strong></span></div>
      <PaperPlanBuilder holding={holding} levels={levels} owner={owner} suggestion={suggestion} />
      {entry?.v2_ratchet_stop != null && <details>
        <summary>Active {entry.active_mode === "v2" ? "v2" : "v1"} · Compare stops</summary>
        <p>v1 {price(entry.v1_calc_stop)} · v2 {price(entry.v2_ratchet_stop)}</p>
        {entry.active_mode === "shadow" && <p>Shadow trim {price(entry.v2_breakout_trim)}</p>}
      </details>}
      <details><summary>Chart, ATR timeframe &amp; evidence</summary>
      <div className="mw-deep-dive__toggle" role="group" aria-label="ATR timeframe mode"><button type="button" className={mode === "intraday" ? "is-active" : ""} onClick={() => setMode("intraday")}>Intraday (1H ATR)</button><button type="button" className={mode === "swing" ? "is-active" : ""} onClick={() => setMode("swing")}>Swing (Daily ATR)</button></div>
      {loading ? <p className="mw-deep-dive__status">Loading {mode === "intraday" ? "1-hour" : "daily"} chart context…</p> : null}
      {error ? <p className="mw-deep-dive__status is-muted">{error}</p> : null}
      <LevelChart chart={chart} levels={levels} symbol={holding.symbol} />
      <section className="mw-deep-dive__why"><p className="mw-eyebrow">Why these levels?</p><p>{why}</p><p>{levels.rewardRisk === null ? "Reward-to-risk is unavailable until both stop and trim are present." : `The current plan offers approximately ${levels.rewardRisk.toFixed(2)}× reward-to-risk from the live price to trim versus the stop buffer.`}</p></section>
      <section className="mw-deep-dive__context"><p className="mw-eyebrow">Trend &amp; market context</p><div className="mw-deep-dive__context-grid"><div><span>Selected trend</span><strong>{trend}</strong></div>{["BTC", "ETH"].map((symbol) => { const item = context?.relative?.[symbol]; return <div key={symbol}><span>Relative vs {symbol}</span><strong>{item?.relative === null || item?.relative === undefined ? "Unavailable" : `${(item.relative * 100).toFixed(2)}% · corr ${item.correlation === null ? "n/a" : item.correlation.toFixed(2)}`}</strong></div>; })}</div></section>
      <section className="mw-deep-dive__context"><p className="mw-eyebrow">Social, news &amp; catalysts</p><p>{social?.status === "live" && social?.metrics ? `Social heat ${social.metrics.social_heat ?? "unavailable"}; ${social.metrics.posts_24h ?? "unavailable"} posts in 24h.` : "Coin-specific social context is unavailable or warming."}</p><p>{catalyst?.status === "live" && catalyst.summary ? catalyst.summary : "No verified catalyst summary is available for this symbol."}</p></section>
      </details>
    </aside>
  );
}
