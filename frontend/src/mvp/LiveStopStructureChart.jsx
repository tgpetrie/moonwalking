import { useEffect, useMemo, useRef, useState } from "react";
import { CandlestickSeries, ColorType, LineStyle, createChart } from "lightweight-charts";
import { fetchMarketCandles } from "./portfolioApi.js";
import "../styles/live-stop-structure-chart.css";

export const CHART_TIMEFRAMES = [
  { key: "15m", label: "15m" },
  { key: "1h", label: "1H" },
  { key: "4h", label: "4H" },
  { key: "1d", label: "1D" },
];

const MINT = "#5fdbad";
const GOLD = "#ffbc66";
const PURPLE = "#c084fc";
const MUTED = "#aab2bd";

const number = (value) => {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
};

const candleValues = (row) => {
  if (Array.isArray(row)) {
    return { time: row[0], low: row[1], high: row[2], open: row[3], close: row[4] };
  }
  return {
    time: row?.start ?? row?.timestamp ?? row?.time,
    open: row?.open,
    high: row?.high,
    low: row?.low,
    close: row?.close,
  };
};

/** Coinbase returns newest-first rows; lightweight-charts requires UTC seconds ascending and unique. */
export function normalizeCandlePayload(payload) {
  const rows = Array.isArray(payload) ? payload : payload?.candles;
  const unique = new Map();
  for (const row of rows || []) {
    const raw = candleValues(row);
    const rawTime = number(raw.time);
    const time = rawTime === null ? null : Math.floor(rawTime);
    const open = number(raw.open);
    const high = number(raw.high);
    const low = number(raw.low);
    const close = number(raw.close);
    if (!Number.isFinite(time) || ![open, high, low, close].every((value) => value !== null && value > 0)) continue;
    if (high < Math.max(open, close) || low > Math.min(open, close)) continue;
    unique.set(time, { time, open, high, low, close });
  }
  return [...unique.values()].sort((a, b) => a.time - b.time);
}

const money = (value) => {
  const parsed = number(value);
  if (parsed === null) return "—";
  return `$${parsed.toLocaleString("en-US", { maximumSignificantDigits: 8 })}`;
};

const pctFromSpot = (spot, level) => spot > 0 && level > 0 ? `${Math.abs((level / spot - 1) * 100).toFixed(2)}% from spot` : null;

function levelLine(series, lines, key, price, options) {
  const value = number(price);
  if (!(value > 0)) {
    if (lines.current[key]) {
      series.removePriceLine(lines.current[key]);
      delete lines.current[key];
    }
    return;
  }
  const next = { price: value, ...options };
  if (!lines.current[key]) lines.current[key] = series.createPriceLine(next);
  else lines.current[key].applyOptions(next);
}

function lineLabel({ label, price, spot, atr, detail }) {
  const parts = [label, money(price), pctFromSpot(spot, price)];
  if (atr > 0 && price > 0 && spot > 0) parts.push(`${Math.abs(spot - price) / atr < 10 ? (Math.abs(spot - price) / atr).toFixed(1) : "10+"}x ATR`);
  if (detail) parts.push(detail);
  return parts.filter(Boolean).join(" · ");
}

export default function LiveStopStructureChart({
  symbol,
  levels = {},
  livePrice = null,
  entryPrice = null,
  stopTrigger = null,
  stopLimit = null,
  supportLow = null,
  supportHigh = null,
  deepFloor = null,
  trim = null,
  resistance = null,
  hourlyAtr = null,
  dollarsKeep = null,
  dollarsAtRisk = null,
  restingOrder = null,
  compact = false,
}) {
  const [timeframe, setTimeframe] = useState("1h");
  const [bars, setBars] = useState([]);
  const [state, setState] = useState({ loading: true, error: null });
  const containerRef = useRef(null);
  const chartRef = useRef(null);
  const seriesRef = useRef(null);
  const lines = useRef({});
  const lastBar = useRef(null);
  const zoneRef = useRef(null);
  const resistanceBandRef = useRef(null);

  const product = useMemo(() => {
    const raw = String(levels.product_id || symbol || "").toUpperCase();
    return raw.includes("-") ? raw : `${raw}-USD`;
  }, [levels.product_id, symbol]);
  const spot = number(livePrice) ?? number(levels.price) ?? null;
  const stop = number(stopTrigger) ?? number(levels.stop) ?? null;
  const limit = number(stopLimit) ?? number(levels.stop_limit) ?? null;
  const support = number(supportLow) ?? number(levels.support_low);
  const supportTop = number(supportHigh) ?? number(levels.support_high);
  const floor = number(deepFloor) ?? number(levels.deep_structure_floor);
  const firstTrim = number(trim) ?? number(levels.trim);
  const top = number(resistance) ?? number(levels.resistance) ?? firstTrim;
  const atr = number(hourlyAtr) ?? number(levels.hourly_atr) ?? number(levels.atr);

  useEffect(() => {
    if (!product || product === "-USD") return undefined;
    const controller = new AbortController();
    let active = true;
    const load = async () => {
      setState((current) => ({ ...current, loading: true, error: null }));
      try {
        const payload = await fetchMarketCandles(product, timeframe, { signal: controller.signal });
        if (!active) return;
        const next = normalizeCandlePayload(payload);
        setBars(next);
        setState({ loading: false, error: next.length ? null : "No candle data returned." });
      } catch (error) {
        if (!active || error?.name === "AbortError") return;
        setState({ loading: false, error: error.message || "Candles are unavailable." });
      }
    };
    load();
    const timer = window.setInterval(load, 30000);
    return () => { active = false; controller.abort(); window.clearInterval(timer); };
  }, [product, timeframe]);

  useEffect(() => {
    // Lightweight Charts needs browser canvas/media-query primitives. The
    // surrounding UI remains testable in jsdom and still shows the level
    // legend when those primitives are unavailable.
    if (!containerRef.current || chartRef.current || typeof ResizeObserver === "undefined" || typeof window.matchMedia !== "function") return undefined;
    const chart = createChart(containerRef.current, {
      autoSize: false,
      width: containerRef.current.clientWidth || 640,
      height: compact ? 260 : 360,
      attributionLogo: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: MUTED },
      grid: { vertLines: { color: "rgba(255,255,255,.05)" }, horzLines: { color: "rgba(255,255,255,.05)" } },
      rightPriceScale: { borderColor: "rgba(255,255,255,.14)" },
      timeScale: { borderColor: "rgba(255,255,255,.14)", timeVisible: true, secondsVisible: false },
    });
    const series = chart.addSeries(CandlestickSeries, {
      upColor: MINT, downColor: PURPLE, borderUpColor: MINT, borderDownColor: PURPLE,
      wickUpColor: MINT, wickDownColor: PURPLE,
    });
    chartRef.current = chart;
    seriesRef.current = series;
    const resize = new ResizeObserver(() => {
      if (containerRef.current) chart.applyOptions({ width: containerRef.current.clientWidth, height: compact ? 260 : 360 });
    });
    resize.observe(containerRef.current);
    return () => {
      resize.disconnect();
      Object.values(lines.current).forEach(() => {});
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
    };
  }, [compact]);

  useEffect(() => {
    const series = seriesRef.current;
    if (!series || !bars.length) return;
    series.setData(bars);
    lastBar.current = bars.at(-1);
    chartRef.current?.timeScale().fitContent();
  }, [bars]);

  // Keep the last candle live without remounting the chart or recomputing levels.
  useEffect(() => {
    const series = seriesRef.current;
    const current = lastBar.current;
    if (!series || !current || !(spot > 0)) return;
    const next = { ...current, close: spot, high: Math.max(current.high, spot), low: Math.min(current.low, spot) };
    lastBar.current = next;
    series.update(next);
  }, [spot]);

  useEffect(() => {
    const series = seriesRef.current;
    if (!series) return;
    const labels = lines;
    levelLine(series, labels, "trim", firstTrim, { color: GOLD, lineWidth: 2, axisLabelVisible: true, title: lineLabel({ label: "First trim / resistance", price: firstTrim, spot, atr }) });
    levelLine(series, labels, "spot", spot, { color: MINT, lineWidth: 2, axisLabelVisible: true, title: "Live spot" });
    levelLine(series, labels, "entry", entryPrice, { color: MUTED, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: "Coinbase average cost / entry" });
    levelLine(series, labels, "stop", stop, { color: PURPLE, lineWidth: 2, lineStyle: LineStyle.Solid, axisLabelVisible: true, title: lineLabel({ label: "Protect stop trigger", price: stop, spot, atr, detail: dollarsAtRisk != null ? `${money(dollarsAtRisk)} at risk` : null }) });
    levelLine(series, labels, "limit", limit, { color: PURPLE, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: lineLabel({ label: "Stop-limit cushion", price: limit, spot, atr, detail: dollarsKeep != null ? `${money(dollarsKeep)} kept` : null }) });
    levelLine(series, labels, "support", support, { color: MINT, lineWidth: 1, lineStyle: LineStyle.Dotted, axisLabelVisible: true, title: "Dip / add support" });
    levelLine(series, labels, "supportTop", supportTop, { color: MINT, lineWidth: 1, lineStyle: LineStyle.Dotted, axisLabelVisible: false, title: "Support zone" });
    levelLine(series, labels, "floor", floor, { color: PURPLE, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: "Deep structure floor" });
  }, [firstTrim, spot, entryPrice, stop, limit, support, supportTop, floor, atr, dollarsAtRisk, dollarsKeep]);

  useEffect(() => {
    const series = seriesRef.current;
    if (!series) return;
    const setBand = (element, low, high, label) => {
      const y1 = series.priceToCoordinate(low);
      const y2 = series.priceToCoordinate(high);
      if (!element || y1 === null || y2 === null || !(high > 0) || !(low > 0)) return;
      element.style.display = "block";
      element.style.top = `${Math.min(y1, y2)}px`;
      element.style.height = `${Math.max(2, Math.abs(y2 - y1))}px`;
      element.textContent = label;
    };
    setBand(zoneRef.current, support, supportTop, "Dip / add support");
    const band = atr > 0 && top > 0 ? Math.max(top - atr * 0.25, 0) : null;
    setBand(resistanceBandRef.current, band, top, "Recent swing-high rejection · resistance");
  }, [support, supportTop, top, atr, bars]);

  const warning = stop && spot && atr && spot - stop < atr ? "Stop is inside 1× hourly ATR normal noise." : null;
  return (
    <section className={`mw-live-stop-chart${compact ? " is-compact" : ""}`} aria-label={`${symbol} live structure, resistance and stop-limit chart`}>
      <header className="mw-live-stop-chart__header">
        <div><p className="mw-eyebrow">Live structure &amp; protection</p><h3>{product} · {timeframe.toUpperCase()} candles</h3></div>
        {restingOrder ? <span className="mw-live-stop-chart__badge is-resting">Resting on Coinbase</span> : <span className="mw-live-stop-chart__badge">Proposed levels</span>}
      </header>
      <div className="mw-live-stop-chart__controls" role="group" aria-label="Candle timeframe">
        {CHART_TIMEFRAMES.map(({ key, label }) => <button key={key} type="button" className={key === timeframe ? "is-selected" : ""} aria-pressed={key === timeframe} onClick={() => setTimeframe(key)}>{label}</button>)}
      </div>
      <div className="mw-live-stop-chart__canvas-wrap">
        <div ref={containerRef} className="mw-live-stop-chart__canvas" data-testid="live-stop-chart-canvas" />
        <div ref={resistanceBandRef} className="mw-live-stop-chart__band is-resistance" />
        <div ref={zoneRef} className="mw-live-stop-chart__band is-support" />
      </div>
      {state.loading ? <p className="mw-live-stop-chart__status" role="status">Loading live {timeframe} candles…</p> : null}
      {state.error ? <p className="mw-live-stop-chart__status" role="status">{state.error}</p> : null}
      <div className="mw-live-stop-chart__legend" aria-label="Chart level legend">
        <span className="is-mint">Spot {money(spot)}</span>
        <span className="is-gold">Trim / resistance {money(firstTrim || top)}</span>
        <span className="is-purple">Stop {money(stop)} · limit {money(limit)}</span>
        <span>Support {money(support)} · floor {money(floor)}</span>
      </div>
      {warning ? <p className="mw-live-stop-chart__warning" role="alert">{warning}</p> : null}
      <p className="mw-live-stop-chart__metrics">
        {stop && spot ? `${pctFromSpot(spot, stop) || ""}${atr > 0 ? ` · ${(Math.abs(spot - stop) / atr).toFixed(1)}× hourly ATR` : ""}` : "Stop distance unavailable"}
        {dollarsKeep != null ? ` · ${money(dollarsKeep)} you keep` : ""}{dollarsAtRisk != null ? ` · ${money(dollarsAtRisk)} at risk` : ""}
      </p>
    </section>
  );
}
