const COINBASE_ORIGIN = "https://www.coinbase.com";

// Trade destinations always use the USD spot pair, never a backend URL override.
export function getCoinbaseAdvancedSpotUrl(coin) {
  const candidates = typeof coin === "string"
    ? [coin]
    : [coin?.product_id, coin?.productId, coin?.product, coin?.pair,
        coin?.symbol, coin?.base_currency, coin?.ticker, coin?.base];
  for (const candidate of candidates) {
    if (typeof candidate !== "string") continue;
    const base = candidate.trim().toUpperCase().split(/[-/]/)[0].trim();
    if (/^[A-Z0-9]+$/.test(base)) {
      return `${COINBASE_ORIGIN}/advanced-trade/spot/${base}-USD`;
    }
  }
  return null;
}

/**
 * The Advanced Trade book for a portfolio coin: the book its open stop rests
 * on, so the page opened is the one that shows the order. Otherwise USDC.
 */
export function coinbaseBookUrl(symbol, openOrders = []) {
  const base = String(symbol || "").trim().toUpperCase();
  if (!/^[A-Z0-9]+$/.test(base)) return null;
  const books = [`${base}-USD`, `${base}-USDC`];
  const orders = (Array.isArray(openOrders) ? openOrders : [])
    .filter((order) => books.includes(String(order?.product_id || "").toUpperCase()));
  const book = (orders.find((order) => order.protects_downside) ?? orders[0])?.product_id;
  return `${COINBASE_ORIGIN}/advanced-trade/spot/${book ? book.toUpperCase() : `${base}-USDC`}`;
}

// News/source navigation is separate from the generated Coinbase Trade link.
export function getExternalAlertSourceUrl(value) {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value);
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return null;
    if (["www.coinbase.com", "coinbase.com"].includes(url.hostname.replace(/\.$/, ""))) return null;
    return url.href;
  } catch {
    return null;
  }
}

export const coinbaseSpotUrl = getCoinbaseAdvancedSpotUrl;
export default coinbaseSpotUrl;
