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

export function deriveFreshness({
  cadence = "1m",
  hasData = false,
  loading = false,
  warming = false,
  sourceAgeSeconds = 0,
  lastSuccessMs = null,
  nowMs = Date.now(),
} = {}) {
  if (warming) return { status: "warming", ageSeconds: null };
  if (!hasData && loading) return { status: "connecting", ageSeconds: null };
  if (!Number.isFinite(lastSuccessMs)) {
    return { status: hasData ? "stale" : "connecting", ageSeconds: null };
  }
  const fetchAge = Math.max(0, (nowMs - lastSuccessMs) / 1000);
  const ageSeconds = Math.round(fetchAge + Math.max(0, Number(sourceAgeSeconds) || 0));
  const limits = FRESHNESS_THRESHOLDS[cadence] || FRESHNESS_THRESHOLDS["1m"];
  if (fetchAge >= OFFLINE_AFTER_S) return { status: "offline", ageSeconds };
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
  lastSuccessMs = null,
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
