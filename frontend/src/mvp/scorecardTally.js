import { foldByDay, linesFor } from "./AlertsPage.jsx";

// What the price did in the hour after each kind of alert, beside an ordinary
// hour for the same coins. A kind only gets a lean when the gap is wider than
// chance would likely give, on enough alerts over enough days.

export const ENOUGH_ALERTS = 20;
export const ENOUGH_DAYS = 4;
const BIGGER = 1.5;

export const KINDS = {
  sharp_rise: { name: "Sharp rise", up: "Tends to keep rising", down: "Tends to give it back" },
  sharp_drop: { name: "Sharp drop", up: "Tends to bounce", down: "Tends to keep falling" },
  volume_spike: { name: "Heavy volume", up: "Tends to rise after", down: "Tends to fall after" },
  near_stop: { name: "Near the suggested stop", up: "Tends to bounce", down: "Tends to keep falling" },
  stop_hit: { name: "At the suggested stop", up: "Tends to bounce", down: "Tends to keep falling" },
  support_broken: { name: "Slipped below support", up: "Tends to bounce", down: "Tends to keep falling" },
  support_held: { name: "Reclaimed support", up: "Tends to keep rising", down: "Tends to fall back" },
  near_trim: { name: "Near take-profit", up: "Tends to keep rising", down: "Tends to fall back" },
  trim_hit: { name: "At take-profit", up: "Tends to keep rising", down: "Tends to fall back" },
};

const round = (pct) => Math.round(pct * 100) / 100;
const median = (values) => {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const middle = sorted.length >> 1;
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
};
const mean = (values) => values.reduce((sum, value) => sum + value, 0) / values.length;

// Each day's [rises, falls]. Alerts on the same day tend to move together.
function byDay(lines) {
  const days = new Map();
  lines.forEach((line) => {
    const key = new Date(line.ts * 1000).toDateString();
    const counts = days.get(key) || [0, 0];
    const move = round(line.move_pct);
    if (move > 0) counts[0] += 1;
    if (move < 0) counts[1] += 1;
    days.set(key, counts);
  });
  return [...days.values()];
}

function tally(kind, lines, usual) {
  const moves = lines.map((line) => round(line.move_pct));
  const perDay = byDay(lines);
  const up = perDay.reduce((sum, [rose]) => sum + rose, 0);
  const down = perDay.reduce((sum, [, fell]) => sum + fell, 0);
  // Each alert is set against its own coin, so the mix of coins matches.
  const compared = lines.map((line) => usual[line.symbol]).filter((coin) => coin && coin.up + coin.down > 0);
  const enoughCompared = compared.length >= lines.length * 0.8;
  const row = {
    kind,
    count: lines.length,
    days: perDay.length,
    perDay,
    up,
    down,
    share: up + down ? up / (up + down) : null,
    move: median(moves),
    size: median(moves.map(Math.abs)),
    usualShare: enoughCompared ? mean(compared.map((coin) => coin.up / (coin.up + coin.down))) : null,
    usualSize: enoughCompared ? median(compared.map((coin) => coin.size)) : null,
  };
  row.bigger = row.usualSize > 0 && row.size >= row.usualSize * BIGGER ? row.size / row.usualSize : null;
  row.lean = leanOf(row);
  return row;
}

// How far from an ordinary hour chance alone could put the share: the wider of
// counting every alert on its own, and counting how much the days disagree.
function chanceMargin({ up, down, share, usualShare, perDay }) {
  const total = up + down;
  const alone = Math.sqrt((usualShare * (1 - usualShare)) / total);
  const spread = perDay.reduce((sum, [rose, fell]) => sum + (rose - share * (rose + fell)) ** 2, 0);
  const together = Math.sqrt((spread * perDay.length) / (perDay.length - 1)) / total;
  return 2 * Math.max(alone, together);
}

// "few" | "waiting" | "up" | "down" | "none"
export function leanOf(row) {
  const { count, share, usualShare, perDay } = row;
  if (count < ENOUGH_ALERTS || perDay.length < ENOUGH_DAYS || share === null) return "few";
  if (usualShare === null) return "waiting";
  if (Math.abs(share - usualShare) <= chanceMargin(row)) return "none";
  return share > usualShare ? "up" : "down";
}

const ORDER = { up: 0, down: 0, waiting: 1, none: 1, few: 2 };

// The same lines the Alerts screen lists: repeats counted once, and very small
// positions left out. An alert with no price an hour later cannot be scored.
export function scoreKinds(alerts, usual = {}) {
  const lines = linesFor(foldByDay(alerts), { view: "all" })
    .filter((line) => line.move_pct !== null && line.kind in KINDS);
  return Object.keys(KINDS)
    .map((kind) => [kind, lines.filter((line) => line.kind === kind)])
    .filter(([, found]) => found.length)
    .map(([kind, found]) => tally(kind, found, usual))
    .sort((a, b) => ORDER[a.lean] - ORDER[b.lean] || b.count - a.count);
}
