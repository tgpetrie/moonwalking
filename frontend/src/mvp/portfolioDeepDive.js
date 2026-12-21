const finite = (value) => {
  const parsed = Number(value);
  return value === null || value === undefined || value === "" || !Number.isFinite(parsed) ? null : parsed;
};

export function chartCandles(payload) {
  return (payload?.candles || []).filter((candle) => Array.isArray(candle) && candle.length >= 6 && candle.slice(0, 6).every(Number.isFinite));
}

export function averageTrueRange(candles, period = 14) {
  const rows = chartCandles({ candles }).slice(-period);
  if (!rows.length) return null;
  return rows.reduce((sum, candle) => sum + Math.max(0, candle[2] - candle[1]), 0) / rows.length;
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
