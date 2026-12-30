const moneyFormatter = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 2,
});

export function money(value) {
  if (value === null || value === undefined || value === "") return "Unavailable";
  const parsed = Number(value);
  return Number.isFinite(parsed) ? moneyFormatter.format(parsed) : "Unavailable";
}

/** A result, with its sign: "+$12.00", "-$40.00". */
export const signedMoney = (value) => `${Number(value) > 0 ? "+" : ""}${money(value)}`;

/** For a sentence: cents only where they matter. */
export function roundMoney(value) {
  const parsed = Number(value);
  return Math.abs(parsed) >= 100 ? money(Math.round(parsed)).replace(/\.00$/, "") : money(value);
}

// Unit prices span orders of magnitude (AMP ~$0.0004, ETH ~$4,000). money() is
// fixed at 2dp, which collapses every sub-cent price to "$0.00" and makes the
// levels card unreadable, so per-unit prices use the shared significant-digit
// formatter. Aggregates (totals, position value, P&L) keep money() for grouped,
// cents-accurate reads.
export function unitPrice(value) {
  if (value === null || value === undefined || value === "") return "Unavailable";
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return "Unavailable";
  // At a dollar and above, money() already reads well and keeps thousands
  // separators ($4,281.55). Below that it rounds everything to "$0.00", so
  // hand off to the shared significant-digit formatter.
  if (Math.abs(parsed) >= 1) return money(parsed);
  return `$${parsed.toLocaleString("en-US", { maximumFractionDigits: 12 })}`;
}

/** How many coins, short enough to read. An order shows every digit instead. */
export const coins = (value) => Number(value).toLocaleString("en-US", value >= 1000 ? { maximumFractionDigits: 0 } : { maximumSignificantDigits: 6 });

export function percent(value, { signed = false } = {}) {
  if (value === null || value === undefined || value === "") return "Unavailable";
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return "Unavailable";
  return `${signed && parsed > 0 ? "+" : ""}${parsed.toFixed(2)}%`;
}

// Color class for a signed money/percent result: up amber, down violet,
// zero or unknown muted. Presentation only; never changes the value shown.
export function signClass(value) {
  if (value === null || value === undefined || value === "") return "is-neutral";
  const n = Number(value);
  if (!Number.isFinite(n) || n === 0) return "is-neutral";
  return n > 0 ? "is-positive" : "is-negative";
}

export function dateTime(value) {
  if (!value) return "Pending";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "Pending";
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  }).format(parsed);
}
