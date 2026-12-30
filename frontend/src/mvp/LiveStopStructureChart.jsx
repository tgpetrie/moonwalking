import { useEffect, useRef, useState } from "react";
import { CandlestickSeries, ColorType, LineStyle, createChart } from "lightweight-charts";
import { orderProtection } from "./orderProtection.js";
import { fetchMarketCandles } from "./portfolioApi.js";
import "../styles/live-stop-structure-chart.css";

// Candles for one coin with the levels the coin window names, drawn where the
// price can be compared with them. The numbers themselves stay in the window.

export const CHART_TIMEFRAMES = [
  { key: "15m", label: "15m" },
  { key: "1h", label: "1H" },
  { key: "4h", label: "4H" },
  { key: "1d", label: "1D" },
];

// A level further from the price than this would flatten the candles.
const REACH = 0.2;
const REFRESH_MS = 30_000;
const LABEL_ROOM = 100; // px the line names take at the right edge
const CANDLE_PX = 3; // narrower than this and candles run together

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

/** The library only speaks UTC, so move each bar by this device's offset to read in local time. */
export function localTime(seconds) {
  return seconds - new Date(seconds * 1000).getTimezoneOffset() * 60;
}

/** The newest candles that stay readable, with clear space beside them for the line names. */
export function showRecent(scale, count) {
  const room = (scale?.width() || 0) - LABEL_ROOM;
  if (room <= 0) {
    scale?.fitContent();
    return;
  }
  const visible = Math.min(count, Math.floor(room / CANDLE_PX));
  scale.setVisibleLogicalRange({ from: count - visible - 0.5, to: count - 0.5 + (visible * LABEL_ROOM) / room });
}

const same = (a, b) => Math.abs(a / b - 1) < 1e-9;

/**
 * The levels worth a line, in the coin window's own words. A sell stop at or
 * over the price cannot be placed and holds nothing, so it is never drawn.
 */
export function chartLines({ price, resting = [], stop, estimated, trim, resistance, supportLow, supportHigh, paid }) {
  const under = (level) => price > 0 && level > 0 && level < price;
  const lines = [];
  const add = (key, level, title, tone) => {
    if (number(level) > 0) lines.push({ key, price: Number(level), title, tone });
  };
  resting.filter(under).forEach((level, index) => add(`resting-${index}`, level, "Your stop", "resting"));
  // Only "Your stop" is set on Coinbase. The page's own level is a suggestion and says so.
  if (under(stop) && !resting.some((level) => same(level, stop))) add("stop", stop, estimated ? "Estimated stop" : "Suggested stop", "stop");
  add("trim", trim, "Trim target", "trim");
  if (!(number(trim) > 0 && number(resistance) > 0 && same(resistance, trim))) add("resistance", resistance, "Resistance", "resistance");
  add("support-high", supportHigh, "Support", "support");
  if (!(number(supportHigh) > 0 && number(supportLow) > 0 && same(supportLow, supportHigh))) add("support-low", supportLow, "", "support");
  add("paid", paid, "Avg entry", "paid");
  return lines;
}

/** Stretch the price scale to hold the nearby levels, so a stop is never off screen. */
export function reachLevels(range, lines, price) {
  const near = lines
    .filter((line) => line.tone !== "paid" && price > 0 && Math.abs(line.price / price - 1) <= REACH)
    .map((line) => line.price);
  if (!range || !near.length) return range;
  return { minValue: Math.min(range.minValue, ...near), maxValue: Math.max(range.maxValue, ...near) };
}

/** Enough decimals to tell one level from another, down to the cheapest coins. */
export function priceFormat(price) {
  const precision = price > 0 ? Math.min(10, Math.max(2, 4 - Math.floor(Math.log10(price)))) : 2;
  return { type: "price", precision, minMove: Number((10 ** -precision).toFixed(precision)) };
}

// The board's own colors (styles/design-tokens.css): mint is price, amber up, violet down.
const token = (name, fallback) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
const palette = () => ({
  price: token("--color-mint", "#10ae9b"),
  up: token("--color-amber", "#ffb347"),
  down: token("--color-violet", "#c084fc"),
  ink: token("--color-ink", "#ece7df"),
  muted: token("--white-58", "rgba(255,255,255,.58)"),
});

const lineStyle = (tone, colors) => ({
  resting: { color: colors.ink, lineWidth: 2, lineStyle: LineStyle.Solid },
  stop: { color: colors.down, lineWidth: 2, lineStyle: LineStyle.Dashed },
  trim: { color: colors.up, lineWidth: 1, lineStyle: LineStyle.Dashed },
  resistance: { color: colors.up, lineWidth: 1, lineStyle: LineStyle.Dotted },
  support: { color: colors.price, lineWidth: 1, lineStyle: LineStyle.Dotted },
  paid: { color: colors.muted, lineWidth: 1, lineStyle: LineStyle.SparseDotted },
}[tone]);

export default function LiveStopStructureChart({ holding, facts, stop = null, estimated = false }) {
  const [timeframe, setTimeframe] = useState("1h");
  const [candles, setCandles] = useState({ timeframe: null, bars: [], failed: false });
  const containerRef = useRef(null);
  const chartRef = useRef(null);
  const seriesRef = useRef(null);
  const linesRef = useRef([]);
  const priceRef = useRef(null);
  const drawnRef = useRef([]);
  const fittedRef = useRef(null);
  const lastBarRef = useRef(null);

  const symbol = String(holding?.symbol || "").toUpperCase();
  const price = number(facts?.price);
  const lines = chartLines({
    price,
    resting: orderProtection(holding, { price }).stops.map((order) => order.stop_price),
    stop: number(stop),
    estimated,
    trim: facts?.trim,
    resistance: facts?.resistance,
    supportLow: facts?.supportLow,
    supportHigh: facts?.supportHigh,
    paid: facts?.entry,
  });
  linesRef.current = lines;
  priceRef.current = price;
  const lineKey = lines.map((line) => `${line.key}:${line.price}`).join("|");
  const current = candles.timeframe === timeframe;
  const bars = current ? candles.bars : null;
  const failed = current && candles.failed;

  useEffect(() => {
    if (!symbol) return undefined;
    const controller = new AbortController();
    const load = async () => {
      try {
        const next = normalizeCandlePayload(await fetchMarketCandles(`${symbol}-USD`, timeframe, { signal: controller.signal }));
        if (!controller.signal.aborted) setCandles({ timeframe, bars: next, failed: !next.length });
      } catch {
        // A failed refresh keeps the candles already on screen.
        if (!controller.signal.aborted) {
          setCandles((held) => (held.timeframe === timeframe && held.bars.length ? held : { timeframe, bars: [], failed: true }));
        }
      }
    };
    load();
    const timer = window.setInterval(() => { if (!document.hidden) load(); }, REFRESH_MS);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [symbol, timeframe]);

  useEffect(() => {
    // The library draws on a canvas and watches its size; a test page has neither.
    if (!containerRef.current || typeof ResizeObserver === "undefined" || typeof window.matchMedia !== "function") return undefined;
    const colors = palette();
    const grid = { color: "rgba(255,255,255,.05)" };
    const chart = createChart(containerRef.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: colors.muted, attributionLogo: true },
      grid: { vertLines: grid, horzLines: grid },
      rightPriceScale: { borderColor: "rgba(255,255,255,.14)" },
      timeScale: { borderColor: "rgba(255,255,255,.14)", timeVisible: true, secondsVisible: false },
    });
    seriesRef.current = chart.addSeries(CandlestickSeries, {
      upColor: colors.up, downColor: colors.down, borderUpColor: colors.up, borderDownColor: colors.down,
      wickUpColor: colors.up, wickDownColor: colors.down, priceLineColor: colors.price,
      autoscaleInfoProvider: (original) => {
        const info = original();
        return info && { ...info, priceRange: reachLevels(info.priceRange, linesRef.current, priceRef.current) };
      },
    });
    chartRef.current = chart;
    return () => {
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
      drawnRef.current = [];
      fittedRef.current = null;
    };
  }, []);

  useEffect(() => {
    const series = seriesRef.current;
    if (!series) return;
    // Daily candles are Coinbase's UTC days and keep their own dates.
    const shown = (bars || []).map((bar) => (timeframe === "1d" ? bar : { ...bar, time: localTime(bar.time) }));
    series.setData(shown);
    lastBarRef.current = shown.at(-1) ?? null;
    if (!bars?.length) return;
    series.applyOptions({ priceFormat: priceFormat(bars.at(-1).close) });
    // Set the view once per candle size: a refresh must not undo the user's own zoom.
    if (fittedRef.current !== timeframe) {
      showRecent(chartRef.current?.timeScale(), shown.length);
      fittedRef.current = timeframe;
    }
  }, [bars, timeframe]);

  // Keep the last candle live between refreshes.
  useEffect(() => {
    const series = seriesRef.current;
    const last = lastBarRef.current;
    if (!series || !last || !(price > 0) || !facts?.priceTrusted) return;
    const next = { ...last, close: price, high: Math.max(last.high, price), low: Math.min(last.low, price) };
    lastBarRef.current = next;
    series.update(next);
  }, [price, facts?.priceTrusted, bars]);

  useEffect(() => {
    const series = seriesRef.current;
    if (!series) return;
    const colors = palette();
    drawnRef.current.forEach((line) => series.removePriceLine(line));
    drawnRef.current = linesRef.current.map(({ price: level, title, tone }) => series.createPriceLine({
      price: level, title, axisLabelVisible: Boolean(title), ...lineStyle(tone, colors),
    }));
  }, [lineKey]);

  return (
    <section className="mw-live-stop-chart" aria-label={`${symbol} price chart with its levels`}>
      <div className="mw-live-stop-chart__times" role="group" aria-label="Candle size">
        {CHART_TIMEFRAMES.map(({ key, label }) => (
          <button key={key} type="button" aria-pressed={key === timeframe} onClick={() => setTimeframe(key)}>{label}</button>
        ))}
      </div>
      <div ref={containerRef} className="mw-live-stop-chart__canvas" data-testid="live-stop-chart-canvas" />
      {!bars?.length ? (
        <p className="mw-live-stop-chart__status" role="status">
          {failed ? "Price history is unavailable right now." : "Loading price history…"}
        </p>
      ) : null}
    </section>
  );
}
