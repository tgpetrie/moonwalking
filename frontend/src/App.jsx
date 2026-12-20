import { useEffect, useState } from "react";
import { WatchlistProvider, useWatchlist } from "./context/WatchlistContext.jsx";
import { IntelligenceProvider } from "./context/IntelligenceContext.jsx";
import { DataProvider } from "./context/DataContext.jsx";
import DashboardShell from "./components/DashboardShell.jsx";
import MvpApp from "./mvp/MvpApp.jsx";
import bhabitRabbitStencil from "./assets/brand/moon-rabbit-silhouette.svg";

const mvpRouteSet = new Set([
  "/login",
  "/signup",
  "/forgot-password",
  "/reset-password",
  "/scorecard",
  "/scorecard-redesign",
  "/scorecard-compare",
  "/risk-board",
  "/app/dashboard",
  "/app/watchlists",
  "/app/portfolio",
  "/app/settings",
]);

function isMvpRoute(pathname) {
  return (
    mvpRouteSet.has(pathname) ||
    pathname.startsWith("/app/") ||
    pathname.startsWith("/u/")
  );
}

function IntelligenceBridge({ children }) {
  const { items } = useWatchlist();
  const watchSymbols = items.map((item) => item.symbol);

  return (
    <IntelligenceProvider watchSymbols={watchSymbols}>
      {children}
    </IntelligenceProvider>
  );
}

function LegacyDashboardApp() {
  return (
    <DataProvider>
      <WatchlistProvider>
        <IntelligenceBridge>
          {/* One background rabbit; hovered board rows brighten the part behind them (bhabit-alignment.css). */}
          <div className="bh-legacy-stage" style={{ "--bh-rabbit-stencil": `url(${bhabitRabbitStencil})` }}>
            <div className="bh-page-backdrop" aria-hidden="true" />
            <div className="bh-rabbit-stencil" aria-hidden="true" data-testid="bh-rabbit-stencil" />
            <div className="bh-shell">
              <DashboardShell />
            </div>
          </div>
        </IntelligenceBridge>
      </WatchlistProvider>
    </DataProvider>
  );
}

export default function App() {
  const [pathname, setPathname] = useState(() => window.location.pathname || "/");

  useEffect(() => {
    const syncPath = () => setPathname(window.location.pathname || "/");
    const { pushState, replaceState } = window.history;

    const wrapHistoryMethod = (method) =>
      function wrappedHistoryMethod(...args) {
        const result = method.apply(this, args);
        window.dispatchEvent(new Event("locationchange"));
        return result;
      };

    window.history.pushState = wrapHistoryMethod(pushState);
    window.history.replaceState = wrapHistoryMethod(replaceState);

    window.addEventListener("popstate", syncPath);
    window.addEventListener("locationchange", syncPath);

    return () => {
      window.history.pushState = pushState;
      window.history.replaceState = replaceState;
      window.removeEventListener("popstate", syncPath);
      window.removeEventListener("locationchange", syncPath);
    };
  }, []);

  if (isMvpRoute(pathname)) {
    return <MvpApp />;
  }

  return <LegacyDashboardApp />;
}
