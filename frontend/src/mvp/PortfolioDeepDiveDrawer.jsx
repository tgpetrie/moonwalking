import { useEffect, useMemo, useState } from "react";
import { CoinOpen, useOpenCoin } from "./CoinDetail.jsx";
import { fetchCoinIntel, fetchPortfolioChart } from "./portfolioApi.js";
import { chartCandles, computeDeepDiveLevels, relativeStrengthContext, supportTouchCount } from "./portfolioDeepDive.js";
import { money, percent, unitPrice } from "./portfolioFormat.js";
import { useCoinIconMap } from "../utils/coinIcons.js";
import { CoinMark } from "./Desk.jsx";
import LevelPlaybook from "./LevelPlaybook.jsx";
import { levelPrice, postureFacts } from "./postureResolver.js";

const CHART_FAILED = "The price chart could not load. The levels above come from your portfolio and still apply.";

const compact = (value) => Number(value).toLocaleString("en-US", { notation: "compact", maximumFractionDigits: 2 });

// The server sends the summary as an object of counts, not a sentence.
function catalystText(catalyst) {
  const summary = catalyst?.status === "live" ? catalyst.summary : null;
  if (typeof summary === "string" && summary) return summary;
  if (!summary || typeof summary !== "object") return "No verified catalyst summary is available for this symbol.";
  const mentions = Number(summary.mentions_24h) || 0;
  const mood = summary.fear_greed;
  return [
    mentions ? `${mentions} news or social mention${mentions === 1 ? "" : "s"} in 24h.` : "No news or social mentions in 24h.",
    ["positive", "negative", "mixed"].includes(summary.catalyst_tone) ? `Catalyst tone: ${summary.catalyst_tone}.` : null,
    Number.isFinite(mood?.value) ? `Market mood: ${mood.value}/100${typeof mood.label === "string" ? ` (${mood.label})` : ""}.` : null,
  ].filter(Boolean).join(" ");
}

function LevelChart({ chart, levels, symbol }) {
  const candles = chartCandles(chart);
  if (candles.length < 2) return <div className="mw-deep-dive__chart-empty">Price history is warming; chart overlays will appear when candles are available.</div>;
  const values = candles.flatMap((candle) => [candle[1], candle[2]]).concat([levels.stop, levels.trim, levels.entry, levels.current, levels.support?.low, levels.support?.high]).filter(Number.isFinite);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const x = (index) => 12 + (index / Math.max(candles.length - 1, 1)) * 576;
  const y = (value) => 16 + ((high - value) / Math.max(high - low, 1e-12)) * 230;
  // Labels keep their price order but never sit on top of each other.
  let lastLabel = -Infinity;
  const lines = [[levels.stop, "#ff829a", "Stop"], [levels.entry, "#e6edf5", "Avg Entry"], [levels.current, "#b9a0ff", "Live"], [levels.trim, "#ffbc66", "Trim"]]
    .filter(([value]) => value !== null)
    .sort((a, b) => b[0] - a[0])
    .map(([value, color, label]) => {
      lastLabel = Math.max(y(value) + 4, lastLabel + 15);
      return <g key={label}><line x1="12" x2="588" y1={y(value)} y2={y(value)} stroke={color} strokeDasharray="6 4" /><text x="596" y={lastLabel} fill={color} fontSize="13">{label} {levelPrice(value)}</text></g>;
    });
  const supportHeight = levels.support ? Math.max(1, y(levels.support.low) - y(levels.support.high)) : 0;
  return (
    <svg className="mw-deep-dive__svg" viewBox="0 0 780 280" role="img" aria-label={`${symbol} price chart with portfolio levels`}>
      {levels.support ? <rect x="12" y={y(levels.support.high)} width="576" height={supportHeight} fill="#5fdbad" opacity=".16" aria-label="Support zone" /> : null}
      {candles.map((candle, index) => { const rising = candle[4] >= candle[3]; const color = rising ? "#5fdbad" : "#ff829a"; return <g key={`${candle[0]}-${index}`}><title>{`${new Date(candle[0] * 1000).toISOString()} · O ${unitPrice(candle[3])} H ${unitPrice(candle[2])} L ${unitPrice(candle[1])} C ${unitPrice(candle[4])}`}</title><line x1={x(index)} x2={x(index)} y1={y(candle[2])} y2={y(candle[1])} stroke={color} /><rect x={x(index) - 3} y={y(Math.max(candle[3], candle[4]))} width="6" height={Math.max(1, Math.abs(y(candle[3]) - y(candle[4])))} fill={color} /></g>; })}
      {lines}
    </svg>
  );
}

// The row's levels are the ones the table shows, so they always win. The chart
// only fills in support for a coin that has none of its own.
function withSharedLevels(holding, chart) {
  const facts = postureFacts(holding);
  const zone = chart?.lower_area?.zone;
  if (facts.supportLow !== null || !Array.isArray(zone) || !(zone[0] > 0 && zone[1] >= zone[0])) return holding;
  return {
    ...holding,
    risk_levels: {
      ...(holding.risk_levels || holding.levels), support_low: zone[0], support_high: zone[1],
      atr: facts.atr ?? computeDeepDiveLevels({ holding, chart }).atr,
    },
  };
}

function chartLevels(holding, chart, mode) {
  const computed = computeDeepDiveLevels({ holding, chart, mode });
  if (mode !== "intraday") return computed;
  const facts = postureFacts(holding);
  const { current } = computed;
  const stop = facts.stop ?? facts.derivedStop ?? computed.stop;
  const trim = facts.trim ?? computed.trim;
  return {
    ...computed, stop, trim,
    atr: facts.atr ?? computed.atr,
    support: facts.supportLow === null ? computed.support : { low: facts.supportLow, high: facts.supportHigh },
    rewardRisk: current !== null && stop !== null && trim !== null && current > stop ? (trim - current) / (current - stop) : null,
  };
}

export default function PortfolioDeepDiveDrawer({ holding, onClose, owner }) {
  const icons = useCoinIconMap([holding.symbol]);
  const openCoin = useOpenCoin();
  const entry = holding.briefEntry;
  useEffect(() => {
    // With the full coin view open on top, Escape belongs to that one first.
    const close = event => { if (event.key === "Escape" && !document.querySelector('[role="dialog"]')) onClose(); };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [onClose]);
  const [mode, setMode] = useState("intraday");
  const [chart, setChart] = useState(null);
  const [hourlyChart, setHourlyChart] = useState(null);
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
        if (asset.status === "fulfilled") {
          setChart(asset.value);
          if (mode === "intraday") setHourlyChart(asset.value);
        }
        setContext({
          relative: relativeStrengthContext(asset.status === "fulfilled" ? asset.value : {}, btc.status === "fulfilled" ? btc.value : {}, eth.status === "fulfilled" ? eth.value : {}),
          intel: intel.status === "fulfilled" ? intel.value : null,
        });
        if (asset.status === "rejected") setError(CHART_FAILED);
      })
      .catch(() => { if (!disposed) setError(CHART_FAILED); })
      .finally(() => { if (!disposed) setLoading(false); });
    return () => { disposed = true; };
  }, [holding.symbol, mode]);

  const shared = useMemo(() => withSharedLevels(holding, hourlyChart), [holding, hourlyChart]);
  const facts = postureFacts(shared);
  const stop = facts.stop ?? facts.derivedStop;
  const estimated = facts.stop === null && stop !== null;
  const gap = facts.priceTrusted && stop > 0 ? (facts.price / stop - 1) * 100 : null;
  const levels = useMemo(() => chartLevels(shared, chart, mode), [shared, chart, mode]);
  const touches = supportTouchCount(chart);
  const social = context?.intel?.social;
  const catalyst = chart?.catalyst_sentiment;
  const trend = chart?.direction?.label || chart?.wave_analysis?.higher_tf_trend || "Unavailable";
  const volume = holding.volume_24h_usd ?? context?.intel?.volume_24h_usd;
  const why = levels.atr === null
    ? "ATR buffer math is unavailable until the selected candle history warms."
    : `${touches === null ? "Support touch count is unavailable" : `The support zone has ${touches} observed touch${touches === 1 ? "" : "es"}`} and the ${mode === "intraday" ? "1-hour" : "daily"} ATR buffer is ${unitPrice(levels.atr)}. ${levels.support && levels.stop != null ? `The stop is ${unitPrice(levels.support.low - levels.stop)} below the support floor.` : "The stop distance is unavailable."}`;
  const strip = [
    ["Price", unitPrice(facts.price)],
    [estimated ? "Estimated stop" : "Stop", unitPrice(stop)],
    ["Support zone", facts.supportLow === null ? "Unavailable" : `${unitPrice(facts.supportLow)} – ${unitPrice(facts.supportHigh)}`],
    ["Trim target", unitPrice(facts.trim)],
    [facts.basisStatus === "partial" ? "Avg Entry (partial)" : "Avg Entry", facts.entry === null ? "Unavailable" : levelPrice(facts.entry)],
    ["Typical swing (ATR)", unitPrice(facts.atr)],
    ...(volume != null ? [["24h volume", `$${compact(volume)}`]]
      : holding.volume_24h != null ? [["24h volume", `${compact(holding.volume_24h)} ${holding.symbol}`]] : []),
  ];

  return (
    <aside className="mw-deep-dive" aria-label={`${holding.symbol} coin deep dive`}>
      <div className="mw-deep-dive__header">
        <div className="desk-asset"><CoinOpen symbol={holding.symbol} source="portfolio_deep_dive" mark><CoinMark symbol={holding.symbol} src={icons.get(holding.symbol)} /></CoinOpen><h2><CoinOpen symbol={holding.symbol} source="portfolio_deep_dive">{holding.symbol}</CoinOpen> · Deep Dive</h2></div>
        <div className="mw-deep-dive__header-actions">
          {openCoin ? <button type="button" aria-haspopup="dialog" onClick={() => openCoin(holding.symbol, { source: "portfolio_deep_dive", symbol: holding.symbol })}>Full coin view</button> : null}
          <button type="button" onClick={onClose} aria-label="Close coin deep dive">×</button>
        </div>
      </div>
      <div className="desk-callout">
        <strong>{gap == null ? "Stop distance unavailable" : `Price ${Math.abs(gap).toFixed(1)}% ${gap < 0 ? "below" : "above"} ${estimated ? "estimated stop" : "stop"}`}</strong>
        <div>Position {money(holding.market_value_usd)}{holding.allocation_pct != null ? ` · ${percent(holding.allocation_pct)} of portfolio` : ""}</div>
        {facts.price !== null && !facts.priceTrusted ? <div>The price needs a check, so distances are hidden until it refreshes.</div> : null}
      </div>
      <div className="mw-deep-dive__level-strip">{strip.map(([name, value]) => <span key={name}>{name} <strong>{value}</strong></span>)}</div>
      <LevelPlaybook holding={shared} owner={owner} />
      {entry?.v2_ratchet_stop != null && <details>
        <summary>Active {entry.active_mode === "v2" ? "v2" : "v1"} · Compare stops</summary>
        <p>v1 {unitPrice(entry.v1_calc_stop)} · v2 {unitPrice(entry.v2_ratchet_stop)}</p>
        {entry.active_mode === "shadow" && <p>Shadow trim {unitPrice(entry.v2_breakout_trim)}</p>}
      </details>}
      <details open><summary>Chart, ATR timeframe &amp; evidence</summary>
      <div className="mw-deep-dive__toggle" role="group" aria-label="ATR timeframe mode"><button type="button" className={mode === "intraday" ? "is-active" : ""} onClick={() => setMode("intraday")}>Intraday (1H ATR)</button><button type="button" className={mode === "swing" ? "is-active" : ""} onClick={() => setMode("swing")}>Swing (Daily ATR)</button></div>
      {mode === "swing" ? <p className="mw-deep-dive__status">Swing levels come from daily candles. The playbook above keeps using your portfolio levels.</p> : null}
      {loading ? <p className="mw-deep-dive__status">Loading {mode === "intraday" ? "1-hour" : "daily"} chart context…</p> : null}
      {error ? <p className="mw-deep-dive__status is-muted">{error}</p> : <LevelChart chart={chart} levels={levels} symbol={holding.symbol} />}
      <section className="mw-deep-dive__why"><p className="mw-eyebrow">Why these levels?</p><p>{why}</p><p>{levels.rewardRisk === null ? "Reward-to-risk is unavailable until both stop and trim are present." : `The current plan offers approximately ${levels.rewardRisk.toFixed(2)}× reward-to-risk from the live price to trim versus the stop buffer.`}</p></section>
      <section className="mw-deep-dive__context"><p className="mw-eyebrow">Trend &amp; market context</p><div className="mw-deep-dive__context-grid"><div><span>Selected trend</span><strong>{trend}</strong></div>{["BTC", "ETH"].map((symbol) => { const item = context?.relative?.[symbol]; return <div key={symbol}><span>Relative vs {symbol}</span><strong>{item?.relative === null || item?.relative === undefined ? "Unavailable" : `${(item.relative * 100).toFixed(2)}% · corr ${item.correlation === null ? "n/a" : item.correlation.toFixed(2)}`}</strong></div>; })}</div></section>
      <section className="mw-deep-dive__context"><p className="mw-eyebrow">Social, news &amp; catalysts</p><p>{social?.status === "live" && social?.metrics ? `Social heat ${social.metrics.social_heat ?? "unavailable"}; ${social.metrics.posts_24h ?? "unavailable"} posts in 24h.` : "Coin-specific social context is unavailable or warming."}</p><p>{catalystText(catalyst)}</p></section>
      </details>
    </aside>
  );
}
