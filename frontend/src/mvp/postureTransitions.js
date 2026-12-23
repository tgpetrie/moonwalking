const trackedPostures = new Set([
  "SET_STOP", "STOP_ARMED", "TRIM", "REVIEW_RESISTANCE", "ACCUMULATE", "HOLD",
]);

/**
 * Fold a chronological observation ({ symbol, posture }, epoch milliseconds)
 * into a symbol-keyed record. The first observation establishes a baseline.
 * Repeated and untracked postures preserve the last meaningful transition.
 */
export function trackPostureTransition(state = {}, observation, observedAt) {
  const symbol = observation?.symbol?.trim().toUpperCase();
  const posture = observation?.posture;
  if (!symbol || !trackedPostures.has(posture) || !Number.isFinite(observedAt)) return state;

  const previous = state[symbol];
  if (previous && (previous.posture === posture || observedAt < previous.changedAt)) return state;
  return {
    ...state,
    [symbol]: { previousPosture: previous?.posture ?? null, posture, changedAt: observedAt },
  };
}
