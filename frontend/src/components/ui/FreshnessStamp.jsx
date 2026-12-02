import React, { useEffect, useRef, useState } from "react";
import "../../styles/freshness.css";

// Tuned to the measured collector cadence (snapshots ~every 16s, source age 3-20s
// in normal running) so normal cycles never read Delayed. 3M publishes every ~12s.
// Offline is measured from the last successful fetch only.
export const FRESHNESS_THRESHOLDS = {
  "1m": { delayedAfterS: 30, staleAfterS: 45 },
  "3m": { delayedAfterS: 30, staleAfterS: 45 },
};
export const OFFLINE_AFTER_S = 60;

export const FRESHNESS_SEVERITY = {
  live: 0,
  connecting: 1,
  warming: 1,
  delayed: 2,
  stale: 3,
  offline: 4,
};

/** Accepts ms epoch, seconds epoch or an ISO string; returns ms or null. */
export function toEpochMs(value) {
  if (value == null || value === "") return null;
  const n = typeof value === "number" ? value : Number(value);
  if (Number.isFinite(n)) return n > 0 && n < 1e12 ? n * 1000 : n;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}

/**
 * lastSuccessMs  when this board's rows were last refreshed with real data
 *                (1M: last fetch; 3M: last publish that carried 3M rows).
 * lastFetchMs    when /data last answered successfully. Offline is judged on this
 *                alone, and it is checked before warming so an outage can't hide
 *                behind a warming flag. Defaults to lastSuccessMs.
 * sourceAgeSeconds  backend snapshot age reported with the latest fetch.
 * The age shown is the larger of "since the board refreshed" and
 * "since the fetch + snapshot age", so neither interval is counted twice.
 */
export function deriveFreshness({
  cadence = "1m",
  hasData = false,
  loading = false,
  warming = false,
  sourceAgeSeconds = 0,
  lastSuccessMs = undefined,
  lastFetchMs = undefined,
  nowMs = Date.now(),
} = {}) {
  const fetchMs = toEpochMs(lastFetchMs === undefined ? lastSuccessMs : lastFetchMs);
  // A board with no refresh time of its own (null) stays unconfirmed; only an
  // omitted lastSuccessMs falls back to the fetch time.
  const boardMs = lastSuccessMs === undefined ? (hasData ? fetchMs : null) : toEpochMs(lastSuccessMs);
  const fetchAge = Number.isFinite(fetchMs) ? Math.max(0, (nowMs - fetchMs) / 1000) : null;

  if (fetchAge !== null && fetchAge >= OFFLINE_AFTER_S) {
    const boardAge = Number.isFinite(boardMs) ? Math.max(0, (nowMs - boardMs) / 1000) : fetchAge;
    // Keep the snapshot age so the shown age never jumps backwards at the cutoff.
    const sourceAge = fetchAge + Math.max(0, Number(sourceAgeSeconds) || 0);
    return { status: "offline", ageSeconds: Math.round(Math.max(boardAge, sourceAge)) };
  }
  if (warming) return { status: "warming", ageSeconds: null };
  if (!hasData && loading) return { status: "connecting", ageSeconds: null };
  if (!Number.isFinite(boardMs) || fetchAge === null) {
    return { status: hasData ? "stale" : "connecting", ageSeconds: null };
  }
  const boardAge = Math.max(0, (nowMs - boardMs) / 1000);
  const sourceAge = fetchAge + Math.max(0, Number(sourceAgeSeconds) || 0);
  const ageSeconds = Math.round(Math.max(boardAge, sourceAge));
  const limits = FRESHNESS_THRESHOLDS[cadence] || FRESHNESS_THRESHOLDS["1m"];
  if (ageSeconds > limits.staleAfterS) return { status: "stale", ageSeconds };
  if (ageSeconds > limits.delayedAfterS) return { status: "delayed", ageSeconds };
  return { status: "live", ageSeconds };
}

export function formatAge(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  if (s < 60) return `${s}s`;
  if (s < 3600) {
    const m = Math.floor(s / 60);
    return `${m}m ${String(s % 60).padStart(2, "0")}s`;
  }
  const h = Math.floor(s / 3600);
  return `${h}h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}m`;
}

const STATE_WORD = {
  connecting: "Connecting",
  warming: "Warming baseline",
  live: "Live",
  delayed: "Delayed",
  stale: "Stale",
  offline: "Offline",
};

export function freshnessDetail(status, ageSeconds) {
  if (!Number.isFinite(ageSeconds)) return "";
  const age = formatAge(ageSeconds);
  switch (status) {
    case "live":
    case "delayed":
      return `${age} ago`;
    case "stale":
      return `${age} old · prices may have moved`;
    case "offline":
      return `last data ${age} ago · retrying`;
    default:
      return "";
  }
}

/**
 * Board freshness indicator. Owns its own 1s tick so parents (and rows) don't
 * re-render every second; the parent only hears about state-word changes.
 */
export default function FreshnessStamp({
  cadence = "1m",
  hasData = false,
  loading = false,
  warming = false,
  sourceAgeSeconds = 0,
  lastSuccessMs = undefined,
  lastFetchMs = undefined,
  onStatusChange,
  className = "",
}) {
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);

  const { status, ageSeconds } = deriveFreshness({
    cadence,
    hasData,
    loading,
    warming,
    sourceAgeSeconds,
    lastSuccessMs,
    lastFetchMs,
    nowMs,
  });

  const lastReported = useRef(null);
  const cbRef = useRef(onStatusChange);
  cbRef.current = onStatusChange;
  useEffect(() => {
    if (lastReported.current === status) return;
    lastReported.current = status;
    if (typeof cbRef.current === "function") cbRef.current(status);
  }, [status]);

  const detail = freshnessDetail(status, ageSeconds);

  return (
    <span
      className={`ui-freshness ui-freshness--${status}${className ? ` ${className}` : ""}`}
      data-freshness={status}
    >
      <span className="ui-freshness__dot" aria-hidden="true" />
      {/* Only the state word is announced; the ticking age is not in a live region. */}
      <span className="ui-freshness__state" role="status" aria-live="polite">
        {STATE_WORD[status]}
      </span>
      {detail ? (
        <span className="ui-freshness__age" aria-hidden="true">
          {" · "}
          {detail}
        </span>
      ) : null}
    </span>
  );
}
