const finite = (value) => {
  const parsed = Number(value);
  return value === null || value === undefined || value === "" || !Number.isFinite(parsed) ? null : parsed;
};

export function chartCandles(payload) {
  return (Array.isArray(payload?.candles) ? payload.candles : []).map((bar) => Array.isArray(bar) ? bar : [bar?.timestamp, bar?.low, bar?.high, bar?.open, bar?.close, bar?.volume]).filter((candle) => Array.isArray(candle) && candle.length >= 6 && candle.slice(0, 6).every(Number.isFinite));
}

export function averageTrueRange(candles, period = 14) {
  const rows = chartCandles({ candles });
  if (!rows.length) return null;
  const ranges = rows.map((bar, index) => {
    const previous = rows[index - 1]?.[4] ?? bar[3];
    return Math.max(bar[2], previous) - Math.min(bar[1], previous);
  }).slice(-period);
  return ranges.reduce((sum, range) => sum + range, 0) / ranges.length;
}

function zone(payload, key) {
  const values = payload?.[key]?.zone;
  return Array.isArray(values) && values.length >= 2 ? { low: finite(values[0]), high: finite(values[1]) } : null;
}

export function computeDeepDiveLevels({ holding, chart, mode = "intraday" }) {
  const candles = chartCandles(chart);
  const current = finite(holding?.price_usd ?? holding?.current_price) ?? finite(candles.at(-1)?.[4]);
  const support = zone(chart, "lower_area");
  const resistance = zone(chart, "upper_area");
  const source = holding?.risk_levels || holding?.levels || {};
  const atr = averageTrueRange(candles);
  const stopSource = mode === "intraday" ? source.stop ?? source.stop_price : null;
  const trimSource = mode === "intraday" ? source.trim ?? source.trim_price : null;
  const stop = finite(stopSource) ?? (support && atr !== null ? support.low - atr : null);
  const trim = finite(trimSource) ?? resistance?.high ?? null;
  const entry = finite(holding?.average_entry_price ?? holding?.cost_basis?.average_price);
  const risk = current !== null && stop !== null ? current - stop : null;
  const reward = current !== null && trim !== null ? trim - current : null;
  return { current, stop, trim, entry, atr, support, resistance, rewardRisk: risk > 0 && reward !== null ? reward / risk : null };
}

export function supportTouchCount(chart) {
  const support = zone(chart, "lower_area");
  const zones = chart?.multi_year_context?.major_historical_zones || [];
  const match = zones.find((candidate) => candidate?.kind === "support" && support && Number(candidate.high) >= support.low && Number(candidate.low) <= support.high);
  return finite(match?.touches);
}

function correlation(left, right) {
  const count = Math.min(left.length, right.length);
  if (count < 3) return null;
  const a = left.slice(-count);
  const b = right.slice(-count);
  const meanA = a.reduce((sum, value) => sum + value, 0) / count;
  const meanB = b.reduce((sum, value) => sum + value, 0) / count;
  const numerator = a.reduce((sum, value, index) => sum + (value - meanA) * (b[index] - meanB), 0);
  const denominator = Math.sqrt(a.reduce((sum, value) => sum + (value - meanA) ** 2, 0) * b.reduce((sum, value) => sum + (value - meanB) ** 2, 0));
  return denominator ? numerator / denominator : null;
}

export function relativeStrengthContext(asset, btc, eth) {
  const bars = chartCandles(asset);
  const benchmark = (chart, symbol) => {
    const closes = new Map(chartCandles(chart).map(bar => [bar[0], bar[4]]));
    const matched = bars.filter(bar => bar[4] > 0 && closes.get(bar[0]) > 0);
    if (matched.length < 2) return { symbol, move: null, relative: null, correlation: null };
    const first = matched[0], last = matched.at(-1);
    const move = closes.get(last[0]) / closes.get(first[0]) - 1;
    const assetMove = last[4] / first[4] - 1;
    const left = [], right = [];
    for (let i = 1; i < matched.length; i++) {
      const prev = matched[i - 1], next = matched[i];
      left.push(next[4] / prev[4] - 1);
      right.push(closes.get(next[0]) / closes.get(prev[0]) - 1);
    }
    return { symbol, move, relative: assetMove - move, correlation: correlation(left, right) };
  };
  return { BTC: benchmark(btc, "BTC"), ETH: benchmark(eth, "ETH") };
}
