import { getBackendBase } from "../config/api.js";

function apiUrl(pathname) {
  const path = pathname.startsWith("/") ? pathname : `/${pathname}`;
  return `${getBackendBase()}${path}`;
}

export class PortfolioApiError extends Error {
  constructor(message, response, payload) {
    super(message);
    this.name = "PortfolioApiError";
    this.status = response?.status || 0;
    this.payload = payload || {};
  }
}

async function jsonRequest(pathname, { method, body } = {}) {
  const response = await fetch(apiUrl(pathname), {
    credentials: "include",
    headers: { Accept: "application/json", ...(method && { "Content-Type": "application/json" }) },
    ...(method && { method, body: JSON.stringify(body) }),
  });
  const contentType = response.headers.get("content-type") || "";
  const payload = contentType.includes("application/json") ? await response.json() : {};
  if (!response.ok) {
    throw new PortfolioApiError(
      payload?.error || `Request failed with status ${response.status}`,
      response,
      payload
    );
  }
  return payload;
}

// Half-hourly sell levels for watchlist coins the owner holds (owner only:
// 401/403 for everyone else, which the panel treats as "hide").
export function fetchHoldingsBrief() {
  return jsonRequest("/api/holdings-brief");
}

// Past alerts on held coins with the price an hour after each (owner only).
export function fetchPastAlerts(days = 7) {
  return jsonRequest(`/api/holdings-brief/alerts?days=${days}`);
}

// The same alerts, with each coin's ordinary hour to compare them against.
export function fetchScorecardAlerts(days = 14) {
  return jsonRequest(`/api/holdings-brief/alerts?days=${days}&usual=1`);
}

// The owner's two daily limits on sharp-move phone messages (owner only).
// A server without this address answers with the web page: that is no answer.
async function limitsRequest(options) {
  const payload = await jsonRequest("/api/holdings-brief/alert-limits", options);
  if (!payload.limits) throw new PortfolioApiError("No limits in the answer");
  return payload;
}

export const fetchAlertLimits = () => limitsRequest();
export const saveAlertLimits = (limits) => limitsRequest({ method: "PATCH", body: limits });

export async function sendHoldingsBriefTest() {
  const response = await fetch(apiUrl("/api/holdings-brief/test"), {
    method: "POST",
    credentials: "include",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: "{}",
  });
  const payload = await response.json().catch(() => ({}));
  return { ok: Boolean(payload?.ok), detail: payload?.detail || `http${response.status}` };
}

export function fetchPortfolio({ force = false } = {}) {
  return jsonRequest(`/api/portfolio${force ? "?refresh=1" : ""}`);
}

// Progressive enhancement: prefer the signal-enriched snapshot, but fall back
// to the plain one when intel is unavailable to this user (currently owner-only,
// returns 403 for OAuth users). The base snapshot has the same shape minus the
// `.intel` fields, so callers render intel only when present.
export async function fetchPortfolioIntel({ force = false } = {}) {
  try {
    const enriched = await jsonRequest(`/api/portfolio/intel${force ? "?refresh=1" : ""}`);
    return { ...enriched, intel_available: true };
  } catch (error) {
    if (error instanceof PortfolioApiError && (error.status === 403 || error.status === 503)) {
      const base = await fetchPortfolio({ force });
      return { ...base, intel_available: false };
    }
    throw error;
  }
}

// Save the owner's manual average cost for a holding, unlocking its P&L.
export async function saveManualCostBasis({ symbol, averagePrice, note = "" }) {
  const response = await fetch(apiUrl("/api/portfolio/cost-basis"), {
    method: "POST",
    credentials: "include",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify({ symbol, average_price: averagePrice, note }),
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new PortfolioApiError(
      payload?.error || "Failed to save cost basis.",
      response,
      payload
    );
  }
  return payload;
}

export async function deleteManualCostBasis(symbol) {
  const response = await fetch(apiUrl(`/api/portfolio/cost-basis/${encodeURIComponent(symbol)}`), {
    method: "DELETE",
    credentials: "include",
    headers: { Accept: "application/json" },
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new PortfolioApiError(
      payload?.error || "Failed to remove cost basis.",
      response,
      payload
    );
  }
  return payload;
}

export function fetchPortfolioMarketContext() {
  return jsonRequest("/data");
}

export function fetchPortfolioChart(symbol, mode = "intraday") {
  const horizon = mode === "swing" ? "cycle" : "swing";
  return jsonRequest(`/api/chart-read/${encodeURIComponent(String(symbol || "").toUpperCase())}?horizon=${horizon}`);
}

export function fetchMarketCandles(productId, timeframe = "1h", { signal } = {}) {
  const product = String(productId || "").toUpperCase();
  return fetch(apiUrl(`/api/market/candles/${encodeURIComponent(product)}?timeframe=${encodeURIComponent(timeframe)}&limit=180`), {
    signal,
    credentials: "include",
    headers: { Accept: "application/json" },
  }).then(async (response) => {
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new PortfolioApiError(payload?.error || "Market candles are unavailable.", response, payload);
    return payload;
  });
}

export function fetchCoinIntel(symbol) {
  return jsonRequest(`/api/coin-intel?symbol=${encodeURIComponent(String(symbol || "").toUpperCase())}`);
}

export function fetchCoinbaseOAuthStatus() {
  return jsonRequest("/api/oauth/coinbase/status");
}

// The authorize route responds with a 302 to Coinbase's consent screen, so the
// browser must navigate to it directly — this is not an XHR-able endpoint.
export function coinbaseAuthorizeUrl() {
  return apiUrl("/api/oauth/coinbase/authorize");
}

export async function disconnectCoinbaseOAuth() {
  const response = await fetch(apiUrl("/api/oauth/coinbase/disconnect"), {
    method: "POST",
    credentials: "include",
    headers: { Accept: "application/json" },
  });
  if (!response.ok) {
    throw new PortfolioApiError("Failed to disconnect Coinbase OAuth.", response, {});
  }
  return response.json().catch(() => ({ success: true }));
}
