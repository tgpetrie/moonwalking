import { useEffect, useMemo, useState } from "react";
import { getBackendBase } from "../config/api.js";

// Module-level so every AssetLogo/useCoinIconMap consumer on the page shares
// one resolved-icon cache instead of each card re-requesting the same symbol.
const coinIconCache = new Map();
const coinIconInFlight = new Set();
const COIN_ICON_MAX_ROUNDS = 12;
const COIN_ICON_RETRY_MS = 1500;

// Batches the visible symbol list into /api/coin-icons instead of one request
// per card, and keeps re-requesting only the still-unresolved remainder
// (the backend caps how many it resolves per call) until the batch is
// covered or a small round limit is hit.
export function useCoinIconMap(symbols) {
  const [, forceRender] = useState(0);
  // Key on the sorted set, not the display order: the watchlist re-sorts on
  // every price tick, and an order-based key cancelled the lookup before the
  // backend answered, so most logos never arrived.
  const key = useMemo(() => [...new Set(symbols)].sort().join(","), [symbols]);
  useEffect(() => {
    let mounted = true;
    let rounds = 0;
    async function resolve(targets) {
      const wanted = targets.filter((symbol) => !coinIconCache.has(symbol) && !coinIconInFlight.has(symbol));
      if (!wanted.length || !mounted) return;
      wanted.forEach((symbol) => coinIconInFlight.add(symbol));
      try {
        const query = new URLSearchParams({ symbols: wanted.join(",") });
        const response = await fetch(`${getBackendBase()}/api/coin-icons?${query}`, { headers: { Accept: "application/json" } });
        if (!response.ok) return;
        const payload = await response.json();
        // The cache is shared by every card, so keep a late answer even if
        // this effect has since been replaced.
        for (const [symbol, url] of Object.entries(payload?.icons || {})) coinIconCache.set(symbol, url || null);
        forceRender((value) => value + 1);
        const pending = Array.isArray(payload?.pending) ? payload.pending : [];
        if (pending.length && rounds < COIN_ICON_MAX_ROUNDS) {
          rounds += 1;
          pending.forEach((symbol) => coinIconInFlight.delete(symbol));
          setTimeout(() => resolve(pending), COIN_ICON_RETRY_MS);
        }
      } catch {
        // Best-effort: cards fall back to the static CDN guesses, then initials.
      } finally {
        wanted.forEach((symbol) => coinIconInFlight.delete(symbol));
      }
    }
    if (key) resolve(key.split(","));
    return () => {
      mounted = false;
    };
  }, [key]);
  return coinIconCache;
}
