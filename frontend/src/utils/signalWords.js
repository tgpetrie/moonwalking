/**
 * The words people see for two labels the server stores.
 *
 * The stored labels themselves never change. Graded signals are grouped by
 * them, so a new stored name would split the track record in two.
 */
export const TOP_BAND_WORDS = "Extended, unproven";

/** A signal's read, for example on an alert, the Scorecard or the Portfolio. */
export const readLabelWords = (label) =>
  label === "CONTINUATION FAVORED" ? TOP_BAND_WORDS : label;

/** A coin's place in the live ranking. */
export const liveLabelWords = (label) =>
  label === "Leading" ? TOP_BAND_WORDS : label;
