import { describe, expect, it } from "vitest";
import { leanOf, scoreKinds } from "./scorecardTally.js";

// Local clock times, so the day is the same wherever the test runs.
const at = (day, hour) => new Date(2027, 0, day, hour).getTime() / 1000;
const alert = (ts, symbol, kind, move, extra = {}) => ({
  ts, symbol, kind, count: 1, small: false, price: 100,
  price_after: move === null ? null : 100 + move, move_pct: move, ...extra,
});
const USUAL = { AAA: { up: 50, down: 50, size: 1 }, BBB: { up: 30, down: 70, size: 0.4 } };

// `rose` of `total` sharp rises on AAA were higher an hour later, across 5 days.
const rises = (rose, total, move = 1) =>
  Array.from({ length: total }, (_, i) => alert(at(1 + (i % 5), 1 + Math.floor(i / 5)), "AAA", "sharp_rise", i < rose ? move : -move)).reverse();

describe("scoreKinds", () => {
  it("counts what the price did after each kind, beside an ordinary hour", () => {
    const [row] = scoreKinds(rises(6, 30, 2), USUAL);

    expect(row).toMatchObject({ kind: "sharp_rise", count: 30, days: 5, up: 6, down: 24, share: 0.2, move: -2, size: 2 });
    expect(row.usualShare).toBeCloseTo(0.5);
    expect(row.usualSize).toBe(1);
    expect(row.bigger).toBe(2);
    expect(row.lean).toBe("down");
  });

  it("reads like the Alerts screen: repeats once, small positions and missing prices left out", () => {
    const alerts = [
      alert(at(1, 15), "AAA", "stop_hit", 1),
      alert(at(1, 9), "AAA", "stop_hit", -1),
      alert(at(1, 8), "BBB", "stop_hit", 1, { small: true }),
      alert(at(1, 7), "BBB", "volume_spike", null),
    ];

    expect(scoreKinds(alerts, USUAL).map((row) => [row.kind, row.count, row.down])).toEqual([["stop_hit", 1, 1]]);
  });

  it("compares each alert with its own coin", () => {
    const alerts = [alert(at(1, 9), "AAA", "sharp_drop", 1), alert(at(1, 8), "BBB", "sharp_drop", 1)];

    expect(scoreKinds(alerts, USUAL)[0].usualShare).toBeCloseTo(0.4);
  });

  it("puts kinds with a lean first", () => {
    const flat = rises(15, 30).map((row) => ({ ...row, kind: "sharp_drop", ts: row.ts + 60 }));
    const alerts = [alert(at(1, 3), "BBB", "support_held", 1), ...flat, ...rises(2, 30)];

    expect(scoreKinds(alerts, USUAL).map((row) => [row.kind, row.lean])).toEqual([
      ["sharp_rise", "down"],
      ["sharp_drop", "none"],
      ["support_held", "few"],
    ]);
  });
});

describe("leanOf", () => {
  // `rose` of 100 alerts, spread the same way over each of `days` days.
  const spread = (rose, days = 5, usualShare = 0.5) => ({
    count: 100,
    up: rose,
    down: 100 - rose,
    share: rose / 100,
    usualShare,
    perDay: Array.from({ length: days }, () => [rose / days, (100 - rose) / days]),
  });

  it("needs enough alerts over enough days", () => {
    expect(leanOf({ ...spread(90), count: 19 })).toBe("few");
    expect(leanOf(spread(90, 3))).toBe("few");
  });

  it("needs a gap wider than chance", () => {
    expect(leanOf(spread(60))).toBe("none");
    expect(leanOf(spread(65))).toBe("up");
    expect(leanOf(spread(35))).toBe("down");
    expect(leanOf(spread(65, 5, null))).toBe("waiting");
  });

  it("does not let one busy day make a tendency", () => {
    // 70 of 100 rose, but 60 of those rose together on one day.
    const oneDay = { ...spread(70), perDay: [[60, 0], [2, 8], [3, 7], [2, 8], [3, 7]] };

    expect(leanOf(spread(70))).toBe("up");
    expect(leanOf(oneDay)).toBe("none");
  });
});
