/*
 * Shared spacing rules for BHABIT's own charts: empty "future" room between the
 * latest candle and the price axis, how far a reader may pan into it, and how
 * level labels are kept apart. Slots are candle positions; a view's `hi` may
 * run past the last candle.
 */

export const FUTURE_SHARE = 0.15;      // of the plot, on load / reset / fit
export const MAX_FUTURE_SHARE = 0.45;  // furthest pan past the latest candle
export const LABEL_GAP = 16;

/** Empty slots that make up FUTURE_SHARE of a plot showing `n` candles. */
export const futureSlots = (n) => (n > 0 ? Math.max(1, Math.round((n * FUTURE_SHARE) / (1 - FUTURE_SHARE))) : 0);

/** Every candle plus the default future room. */
export const restView = (n) => ({ lo: 0, hi: Math.max(0, n - 1 + futureSlots(n)) });

/** Last slot a view of `span` slots may end on. */
export const maxHi = (span, n) => n - 1 + Math.max(futureSlots(n) * (span >= n ? 1 : 0), Math.floor(span * MAX_FUTURE_SHARE));

export function clampView(lo, hi, n, minBars = 12) {
  const span = Math.min(n + futureSlots(n), Math.max(Math.min(minBars, n), Math.round(hi - lo + 1)));
  const start = Math.max(0, Math.min(Math.round(lo), maxHi(span, n) - span + 1));
  return { lo: start, hi: start + span - 1 };
}

const overlaps = (a, b) => a.x < b.x + b.w + 2 && b.x < a.x + a.w + 2 && a.y < b.y + b.h + 2 && b.y < a.y + a.h + 2;

/**
 * Places small boxes (pivot badges) one after another at their wished spot, or
 * at the nearest free one: up, down, then to either side. Returns {x, y} each.
 */
export function placeBoxes(boxes, { xMin, xMax, yMin, yMax }) {
  const placed = [];
  for (const box of boxes) {
    const fit = ({ x, y }) => ({
      ...box, x: Math.min(Math.max(x, xMin), xMax - box.w), y: Math.min(Math.max(y, yMin), yMax - box.h),
    });
    const tries = [[0, 0]];
    const up = box.h + 3;
    const side = box.w + 6;
    for (let step = 1; step <= 3; step += 1) {
      const dir = box.high ? -1 : 1;
      tries.push([0, dir * step * up], [side * step, 0], [-side * step, 0], [0, -dir * step * up]);
    }
    const spots = tries.map(([dx, dy]) => fit({ x: box.x + dx, y: box.y + dy }));
    placed.push(spots.find((spot) => !placed.some((other) => overlaps(spot, other))) || spots[0]);
  }
  return placed;
}

/**
 * Spreads label baselines at least `gap` apart, in price order, inside
 * [min, max]. Lines never move; only their labels do. Returns { key: y }.
 */
export function spreadLabels(labels, { gap = LABEL_GAP, min = -Infinity, max = Infinity } = {}) {
  const sorted = labels.filter((label) => Number.isFinite(label.y)).sort((a, b) => a.y - b.y).map((label) => ({ ...label }));
  sorted.forEach((label, i) => { label.y = Math.max(label.y, i ? sorted[i - 1].y + gap : min); });
  for (let i = sorted.length - 1, limit = max; i >= 0; i -= 1) {
    sorted[i].y = Math.min(sorted[i].y, limit);
    limit = sorted[i].y - gap;
  }
  return Object.fromEntries(sorted.map((label) => [label.key, label.y]));
}
