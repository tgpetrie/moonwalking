import { Suspense, createContext, lazy, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { DataProvider } from "../context/DataContext.jsx";
import { WatchlistProvider } from "../context/WatchlistContext.jsx";
import { useHeldPosition } from "./heldPosition.js";

// The live board's coin drawer (chart read, alerts, positioning, paper
// reaction). Loaded on first open so member pages do not pay for it upfront.
const SentimentPopupAdvanced = lazy(() => import("../components/SentimentPopupAdvanced.jsx"));

const CoinDetailContext = createContext(null);
const CoinHostContext = createContext(null);

/** Opens the shared coin drawer, or null outside a CoinDetailProvider. */
export function useOpenCoin() {
  return useContext(CoinDetailContext);
}

export const normalizeCoinSymbol = (value) =>
  String(value || "").trim().toUpperCase().replace(/-USDC?$/, "");

/**
 * Lets the page on screen hand its held positions to the coin sheet. The sheet
 * then shows the same live levels as the page's own rows. `onChange` hears
 * every open and close (symbol or null). Returns `show(symbol, context)`, which
 * moves the sheet without calling back: for Back/Forward and deep links.
 */
export function useCoinPositions(positions, onChange) {
  const host = useContext(CoinHostContext);
  const callback = useRef(onChange);
  callback.current = onChange;
  // Published after every page render: positions change with each price poll.
  useEffect(() => { host?.publish(positions); }, [host, positions]);
  useEffect(() => {
    if (!host) return undefined;
    host.listen((symbol) => callback.current?.(symbol));
    return () => { host.listen(null); host.publish(null); host.show(null); };
  }, [host]);
  return host?.show ?? null;
}

/**
 * One coin sheet for every member page, the same one the live board opens.
 * Its data and watchlist providers mount only while it is open.
 */
export function CoinDetailProvider({ children, renderDrawer, owner = null }) {
  const [open, setOpen] = useState(null);
  const [positions, setPositions] = useState(null);
  const listener = useRef(null);
  const show = useCallback((symbol, context = null) => {
    const normalized = normalizeCoinSymbol(symbol);
    setOpen(normalized ? { symbol: normalized, context } : null);
  }, []);
  const openCoin = useCallback((symbol, context = null) => {
    const normalized = normalizeCoinSymbol(symbol);
    if (!normalized) return;
    show(normalized, context);
    listener.current?.(normalized);
  }, [show]);
  const close = useCallback(() => { show(null); listener.current?.(null); }, [show]);
  const host = useMemo(() => ({ publish: setPositions, show, listen: (next) => { listener.current = next; } }), [show]);
  // Away from the Portfolio page, look the holding up so the levels match it.
  const held = useHeldPosition(open && !positions ? open.symbol : null, owner);
  const position = open ? positions?.get(open.symbol) ?? held : null;
  return (
    <CoinHostContext.Provider value={host}>
    <CoinDetailContext.Provider value={openCoin}>
      {children}
      {open && (renderDrawer
        ? renderDrawer({ ...open, position, onClose: close })
        : <Suspense fallback={null}>
          <DataProvider>
            <WatchlistProvider>
              <SentimentPopupAdvanced key={open.symbol} isOpen symbol={open.symbol} defaultTab={open.context?.tab ?? "coin"}
                position={position} launchContext={open.context} onClose={close} />
            </WatchlistProvider>
          </DataProvider>
        </Suspense>)}
    </CoinDetailContext.Provider>
    </CoinHostContext.Provider>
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
