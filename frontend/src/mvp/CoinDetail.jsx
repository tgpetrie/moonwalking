import { Suspense, createContext, lazy, useCallback, useContext, useState } from "react";
import { DataProvider } from "../context/DataContext.jsx";
import { WatchlistProvider } from "../context/WatchlistContext.jsx";

// The live board's coin drawer (chart read, alerts, positioning, paper
// reaction). Loaded on first open so member pages do not pay for it upfront.
const SentimentPopupAdvanced = lazy(() => import("../components/SentimentPopupAdvanced.jsx"));

const CoinDetailContext = createContext(null);

/** Opens the shared coin drawer, or null outside a CoinDetailProvider. */
export function useOpenCoin() {
  return useContext(CoinDetailContext);
}

export const normalizeCoinSymbol = (value) =>
  String(value || "").trim().toUpperCase().replace(/-USDC?$/, "");

/**
 * One coin drawer for every member page, the same one the live board opens.
 * Its data and watchlist providers mount only while it is open.
 */
export function CoinDetailProvider({ children, renderDrawer }) {
  const [open, setOpen] = useState(null);
  const openCoin = useCallback((symbol, context = null) => {
    const normalized = normalizeCoinSymbol(symbol);
    if (normalized) setOpen({ symbol: normalized, context });
  }, []);
  const close = () => setOpen(null);
  return (
    <CoinDetailContext.Provider value={openCoin}>
      {children}
      {open && (renderDrawer
        ? renderDrawer({ ...open, onClose: close })
        : <Suspense fallback={null}>
          <DataProvider>
            <WatchlistProvider>
              <SentimentPopupAdvanced key={open.symbol} isOpen symbol={open.symbol} defaultTab="coin"
                launchContext={open.context} onClose={close} />
            </WatchlistProvider>
          </DataProvider>
        </Suspense>)}
    </CoinDetailContext.Provider>
  );
}

/**
 * Makes a coin's name or mark open the coin drawer. Clicks never reach the
 * row or card around it, so row actions (focus, select, remove) stay separate.
 * `mark` is a second, mouse-only target for the logo: the name carries the
 * keyboard and screen-reader action. Outside a provider it renders as plain
 * content.
 */
export function CoinOpen({ symbol, source, mark = false, label, className = "", children }) {
  const openCoin = useOpenCoin();
  const normalized = normalizeCoinSymbol(symbol);
  if (!openCoin || !normalized) return children;
  const hidden = mark && !label;
  return (
    <button
      type="button"
      className={`cp-coin-open${mark ? " cp-coin-open--mark" : ""}${className ? ` ${className}` : ""}`}
      aria-haspopup="dialog"
      aria-label={label}
      aria-hidden={hidden || undefined}
      tabIndex={hidden ? -1 : undefined}
      title={`Open ${normalized} details`}
      onClick={(event) => {
        event.stopPropagation();
        event.preventDefault();
        openCoin(normalized, source ? { source, symbol: normalized } : null);
      }}
      onKeyDown={(event) => event.stopPropagation()}
    >
      {children}
    </button>
  );
}
