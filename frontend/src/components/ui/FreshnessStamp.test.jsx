import { act, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import FreshnessStamp, {
  FRESHNESS_THRESHOLDS,
  OFFLINE_AFTER_S,
  deriveFreshness,
  formatAge,
  toEpochMs,
} from "./FreshnessStamp.jsx";

const NOW = 1_800_000_000_000;
const at = (secondsAgo) => NOW - secondsAgo * 1000;

describe("deriveFreshness", () => {
  it("uses limits tuned to the measured collector cadence", () => {
    expect(FRESHNESS_THRESHOLDS["1m"]).toEqual({ delayedAfterS: 30, staleAfterS: 45 });
    expect(FRESHNESS_THRESHOLDS["3m"]).toEqual({ delayedAfterS: 30, staleAfterS: 45 });
    expect(OFFLINE_AFTER_S).toBe(60);
  });

  it.each([
    ["1m", 20, "live"],
    ["1m", 30, "live"],
    ["1m", 31, "delayed"],
    ["1m", 45, "delayed"],
    ["1m", 46, "stale"],
    ["3m", 30, "live"],
    ["3m", 31, "delayed"],
    ["3m", 45, "delayed"],
    ["3m", 46, "stale"],
  ])("%s at %ss reads %s", (cadence, age, status) => {
    expect(
      deriveFreshness({ cadence, hasData: true, lastSuccessMs: at(age), nowMs: NOW }).status
    ).toBe(status);
  });

  it("adds the backend source age to the fetch age", () => {
    const r = deriveFreshness({ cadence: "1m", hasData: true, lastSuccessMs: at(5), sourceAgeSeconds: 41, nowMs: NOW });
    expect(r).toEqual({ status: "stale", ageSeconds: 46 });
  });

  it("goes offline from fetch age only, not source age", () => {
    expect(
      deriveFreshness({ cadence: "3m", hasData: true, lastSuccessMs: at(2), sourceAgeSeconds: 120, nowMs: NOW }).status
    ).toBe("stale");
    expect(
      deriveFreshness({ cadence: "3m", hasData: true, lastSuccessMs: at(60), nowMs: NOW }).status
    ).toBe("offline");
    expect(
      deriveFreshness({ cadence: "1m", hasData: true, lastSuccessMs: at(60), nowMs: NOW }).status
    ).toBe("offline");
  });

  it("reports warming and connecting before any data", () => {
    expect(deriveFreshness({ warming: true, hasData: true, lastSuccessMs: at(1), nowMs: NOW }).status).toBe("warming");
    expect(deriveFreshness({ loading: true, nowMs: NOW }).status).toBe("connecting");
    expect(deriveFreshness({ hasData: false, nowMs: NOW }).status).toBe("connecting");
    expect(deriveFreshness({ hasData: true, nowMs: NOW }).status).toBe("stale");
  });
});

describe("formatAge", () => {
  it("formats seconds, minutes and hours", () => {
    expect(formatAge(3)).toBe("3s");
    expect(formatAge(74)).toBe("1m 14s");
    expect(formatAge(62)).toBe("1m 02s");
    expect(formatAge(3725)).toBe("1h 02m");
  });
});

describe("FreshnessStamp", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW);
  });
  afterEach(() => vi.useRealTimers());

  it("renders copy per state", () => {
    const { container, rerender } = render(
      <FreshnessStamp cadence="1m" hasData lastSuccessMs={at(3)} />
    );
    expect(container.textContent).toBe("Live · 3s ago");
    rerender(<FreshnessStamp cadence="1m" hasData lastSuccessMs={at(38)} />);
    expect(container.textContent).toBe("Delayed · 38s ago");
    rerender(<FreshnessStamp cadence="1m" hasData lastSuccessMs={at(5)} sourceAgeSeconds={69} />);
    expect(container.textContent).toBe("Stale · 1m 14s old · prices may have moved");
    rerender(<FreshnessStamp cadence="3m" hasData lastSuccessMs={at(62)} />);
    expect(container.textContent).toBe("Offline · last data 1m 02s ago · retrying");
    rerender(<FreshnessStamp cadence="3m" warming />);
    expect(container.textContent).toBe("Warming baseline");
    rerender(<FreshnessStamp cadence="3m" loading />);
    expect(container.textContent).toBe("Connecting");
  });

  it("announces only the state word, never the ticking age", () => {
    render(<FreshnessStamp cadence="1m" hasData lastSuccessMs={at(3)} />);
    expect(screen.getByRole("status")).toHaveTextContent(/^Live$/);
    expect(document.querySelector(".ui-freshness__age")).toHaveAttribute("aria-hidden", "true");
  });

  it("fires onStatusChange only when the state word changes", () => {
    const onStatusChange = vi.fn();
    render(<FreshnessStamp cadence="1m" hasData lastSuccessMs={NOW} onStatusChange={onStatusChange} />);
    expect(onStatusChange).toHaveBeenCalledTimes(1);
    expect(onStatusChange).toHaveBeenLastCalledWith("live");
    act(() => vi.advanceTimersByTime(25_000));
    expect(onStatusChange).toHaveBeenCalledTimes(1);
    act(() => vi.advanceTimersByTime(6_000));
    expect(onStatusChange).toHaveBeenCalledTimes(2);
    expect(onStatusChange).toHaveBeenLastCalledWith("delayed");
  });

  it("does not re-render its parent on every tick", () => {
    let parentRenders = 0;
    function Parent() {
      parentRenders += 1;
      const [, setStatus] = useState(null);
      return <FreshnessStamp cadence="1m" hasData lastSuccessMs={NOW} onStatusChange={setStatus} />;
    }
    render(<Parent />);
    const afterMount = parentRenders;
    act(() => vi.advanceTimersByTime(10_000));
    expect(parentRenders).toBe(afterMount);
  });
});

describe("deriveFreshness review fixes", () => {
  it("checks the fetch outage before warming", () => {
    expect(
      deriveFreshness({ cadence: "3m", hasData: true, warming: true, lastSuccessMs: at(70), nowMs: NOW }).status
    ).toBe("offline");
  });

  it("judges offline on the last fetch, not the last 3M publish", () => {
    const r = deriveFreshness({ cadence: "3m", hasData: true, lastSuccessMs: at(70), lastFetchMs: at(3), nowMs: NOW });
    expect(r.status).toBe("stale");
    expect(r.ageSeconds).toBe(70);
  });

  it("does not count the snapshot age twice on 3M", () => {
    // Published 20s ago; the current fetch (2s ago) reports a 15s-old snapshot.
    const r = deriveFreshness({ cadence: "3m", hasData: true, lastSuccessMs: at(20), lastFetchMs: at(2), sourceAgeSeconds: 15, nowMs: NOW });
    expect(r).toEqual({ status: "live", ageSeconds: 20 });
  });

  it("keeps a board with no refresh of its own unconfirmed, but still lets it go offline", () => {
    expect(deriveFreshness({ cadence: "3m", hasData: true, lastSuccessMs: null, lastFetchMs: at(3), nowMs: NOW }).status).toBe("stale");
    expect(deriveFreshness({ cadence: "3m", hasData: true, lastSuccessMs: null, lastFetchMs: at(61), nowMs: NOW }).status).toBe("offline");
  });

  it("parses ms, seconds and ISO timestamps", () => {
    expect(toEpochMs(NOW)).toBe(NOW);
    expect(toEpochMs(NOW / 1000)).toBe(NOW);
    expect(toEpochMs(new Date(NOW).toISOString())).toBe(NOW);
    expect(toEpochMs(null)).toBeNull();
  });

  it("keeps the snapshot age when crossing into offline, so the age never jumps back", () => {
    const before = deriveFreshness({ cadence: "3m", hasData: true, lastSuccessMs: at(59), lastFetchMs: at(59), sourceAgeSeconds: 120, nowMs: NOW });
    const after = deriveFreshness({ cadence: "3m", hasData: true, lastSuccessMs: at(60), lastFetchMs: at(60), sourceAgeSeconds: 120, nowMs: NOW });
    expect(before).toEqual({ status: "stale", ageSeconds: 179 });
    expect(after).toEqual({ status: "offline", ageSeconds: 180 });
  });
});
