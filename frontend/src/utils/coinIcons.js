import { useEffect, useMemo, useState } from "react";
import { getBackendBase } from "../config/api.js";

// Module-level so every logo consumer on the page (watchlist cards, Risk
// Board) shares one resolved-icon cache and one queue of lookups.
const coinIconCache = new Map();
const coinIconInFlight = new Set();
const listeners = new Set();
const COIN_ICON_MAX_ROUNDS = 12;
const COIN_ICON_RETRY_MS = 1500;

function notify() {
  for (const listener of listeners) listener();
}

// Batches symbols into /api/coin-icons. The backend resolves a capped number
// per call and returns the rest as `pending`, which this keeps re-requesting
// until covered or a small round limit is hit. The lookup is shared work, not
// owned by whichever component asked first: it carries on and notifies every
// subscriber, so a component that skipped a symbol because it was already in
// flight still gets it.
async function resolveIcons(targets, round = 0) {
  const wanted = targets.filter((symbol) => !coinIconCache.has(symbol) && !coinIconInFlight.has(symbol));
  if (!wanted.length) return;
  wanted.forEach((symbol) => coinIconInFlight.add(symbol));
  let pending = [];
  try {
    const query = new URLSearchParams({ symbols: wanted.join(",") });
    const response = await fetch(`${getBackendBase()}/api/coin-icons?${query}`, { headers: { Accept: "application/json" } });
    if (response.ok) {
      const payload = await response.json();
      for (const [symbol, url] of Object.entries(payload?.icons || {})) coinIconCache.set(symbol, url || null);
      pending = Array.isArray(payload?.pending) ? payload.pending : [];
      notify();
    }
  } catch {
    // Best-effort: logos fall back to the static CDN guesses, then initials.
  } finally {
    wanted.forEach((symbol) => coinIconInFlight.delete(symbol));
  }
  if (pending.length && round < COIN_ICON_MAX_ROUNDS) {
    setTimeout(() => resolveIcons(pending, round + 1), COIN_ICON_RETRY_MS);
  }
}

export function useCoinIconMap(symbols) {
  const [, forceRender] = useState(0);
  // Key on the sorted set, not the display order: the watchlist re-sorts on
  // every price tick, and an order-based key cancelled the lookup before the
  // backend answered, so most logos never arrived.
  const key = useMemo(() => [...new Set(symbols)].sort().join(","), [symbols]);
  useEffect(() => {
    const listener = () => forceRender((value) => value + 1);
    listeners.add(listener);
    return () => listeners.delete(listener);
  }, []);
  useEffect(() => {
    if (key) resolveIcons(key.split(","));
  }, [key]);
  return coinIconCache;
}
