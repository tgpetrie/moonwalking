export function chartCandles(payload) {
  return (Array.isArray(payload?.candles) ? payload.candles : []).map((bar) => Array.isArray(bar) ? bar : [bar?.timestamp, bar?.low, bar?.high, bar?.open, bar?.close, bar?.volume]).filter((candle) => Array.isArray(candle) && candle.length >= 6 && candle.slice(0, 6).every(Number.isFinite));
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
