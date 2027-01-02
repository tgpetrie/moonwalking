// src/components/DashboardShell.jsx
import { useState, useEffect, useMemo, useRef, useCallback } from "react";
import FreshnessStamp, { FRESHNESS_SEVERITY, deriveFreshness, toEpochMs } from "./ui/FreshnessStamp.jsx";
import VolumeBannerScroll from "./VolumeBannerScroll.jsx";
import TopBannerScroll from "./TopBannerScroll.jsx";
import SentimentPopupAdvanced from "./SentimentPopupAdvanced.jsx";
import AlertsPanelGlobal from "./AlertsPanelGlobal.jsx";
import AnomalyStream from "./AnomalyStream.jsx";
import { useDashboardData } from "../hooks/useDashboardData";
import { useWatchlist } from "../context/WatchlistContext.jsx";
import AlertsDock from "./AlertsDock.jsx";
import AskBhabitPanel from "./AskBhabitPanel.jsx";
import { getMarketPressure } from "../utils/marketPressure";
import BoardWrapper from "./BoardWrapper.jsx";
import GainersTable1Min from "./GainersTable1Min.jsx";
import GainersTable3Min from "./GainersTable3Min.jsx";
import LosersTable3Min from "./LosersTable3Min.jsx";
import WatchlistPanel from "./WatchlistPanel.jsx";
import { ROW_CUE_LEGEND } from "../utils/rowCue.js";
import { liveLabelWords } from "../utils/signalWords.js";
import LiveLeaderboard from "./LiveLeaderboard.jsx";
import IndustryPulse from "./IndustryPulse.jsx";
import { useMacroCycleScan } from "../hooks/useMacroCycleScan.js";
import useHoldingSymbols from "./alerts/useHoldingSymbols.js";
import bhabitWordmark from "../assets/brand/bhabit-wordmark.svg";
import moonRabbitMark from "../assets/brand/moon-rabbit-mark.svg";

// One navigation row: live radar views on the left, desk pages after the divider.
const WORKSPACE_VIEWS = [
  ["live", "Live Tape"],
  ["atlas", "Cycle Atlas & Pulse"],
];
const DESK_PAGES = [
  ["/app/watchlists", "Watchlists"],
  ["/app/portfolio", "Portfolio"],
  ["/app/scorecard", "Scorecard"],
];

const BOARD_MOVEMENT_LEGEND = [
  {
    symbol: "CONFIRMED",
    tone: "neutral",
    label: "Move quality",
    detail: "Tape confirmed means current upside tape strength scores high; Tape confirmed down means current downside tape strength scores high. Recent momentum, volume, and activity are all reading well in that direction. It does not guarantee every timeframe agrees; open the coin for the full multi-factor read. Unconfirmed lacks support. Extended may be late to chase. Thin flags weak liquidity or sparse evidence.",
  },
  {
    symbol: "+2 / -2",
    tone: "neutral",
    label: "Board rank shift",
    detail: "Position changed on the board. This is not price direction.",
  },
  {
    symbol: "2↑ / 2↓",
    tone: "neutral",
    label: "Losers board shift",
    detail: "Moved up or down the losers list. Still a rank change, not price direction.",
  },
];

const BOARD_ACTION_LEGEND = [
  {
    kind: "star",
    tone: "neutral",
    label: "Watchlist star",
    detail: "Empty means not pinned. Filled means the coin is on your watchlist.",
  },
  {
    kind: "trade",
    tone: "neutral",
    label: "Trade button",
    detail: "Open Coinbase Advanced Trade in a new tab.",
  },
];

function LegendStarIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" className="bh-board-help__action-svg">
      <polygon points="12,2 15,9 22,9.5 17,14.5 18.5,22 12,18 5.5,22 7,14.5 2,9.5 9,9" />
    </svg>
  );
}

function LegendTradeIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="bh-board-help__action-svg">
      <circle cx="12" cy="12" r="10" />
      <path d="M14.8 8.3c-.6-.8-1.6-1.3-2.8-1.3-1.8 0-3 1-3 2.4 0 1.6 1.3 2.1 2.9 2.5 1.7.4 3.1.8 3.1 2.5 0 1.4-1.2 2.6-3.2 2.6-1.3 0-2.5-.5-3.3-1.5" />
      <line x1="12" y1="5.7" x2="12" y2="18.3" />
    </svg>
  );
}

function LegendPersistenceIcon() {
  return (
    <span className="bh-board-help__persist" aria-hidden="true">
      <span className="bh-board-help__persist-dot" />
      <span className="bh-board-help__persist-count">3x</span>
    </span>
  );
}

function BoardRowLegend() {
  const detailsRef = useRef(null);

  useEffect(() => {
    const closeLegend = () => {
      if (detailsRef.current) detailsRef.current.open = false;
    };
    const handlePointerDown = (event) => {
      const details = detailsRef.current;
      if (details?.open && !details.contains(event.target)) closeLegend();
    };
    const handleKeyDown = (event) => {
      if (event.key === "Escape") closeLegend();
    };

    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, []);

  return (
    <details ref={detailsRef} className="bh-board-help">
      <summary className="bh-board-help__toggle">Legend</summary>
      <div className="bh-board-help__popover" role="note">
        <div className="bh-board-help__title">How to read the row symbols</div>
        <div className="bh-board-help__note bh-board-help__note--lead">
          These are v0.3 heuristic rules, not yet statistically calibrated. The moves named here are the lowest lines. The words on a row use them as they are; an alert asks more of a jumpy or thin coin. Each row can show one current cue, one recent-memory cue from the last few minutes, and one persistence marker.
        </div>

        <section className="bh-board-help__section" aria-label="Cue symbols">
          <div className="bh-board-help__section-title">Cue Symbols</div>
          <div className="bh-board-help__grid">
            {ROW_CUE_LEGEND.map((item) => (
              <div key={item.key} className="bh-board-help__row">
                <span className={`bh-board-help__icon bh-board-help__icon--${item.tone}`} aria-hidden="true">
                  {item.emoji}
                </span>
                <span className="bh-board-help__copy">
                  <span className="bh-board-help__label-line">
                    <span className="bh-board-help__label">{item.label}</span>
                    <span className="bh-board-help__source">{item.source}</span>
                  </span>
                  <span className="bh-board-help__desc">{item.detail}</span>
                </span>
              </div>
            ))}
          </div>
        </section>

        <section className="bh-board-help__section" aria-label="Recent context markers">
          <div className="bh-board-help__section-title">Recent Context</div>
          <div className="bh-board-help__row">
            <span className="bh-board-help__icon bh-board-help__icon--neutral" aria-hidden="true">
              •
            </span>
            <span className="bh-board-help__copy">
              <span className="bh-board-help__label">Small blue marker</span>
              <span className="bh-board-help__desc">
                A second distinct alert is still in memory: 10m for liquidity, 8m for impulse/risk, and 5m for heating/context.
              </span>
            </span>
          </div>
          <div className="bh-board-help__row">
            <span className="bh-board-help__icon bh-board-help__icon--persistence" aria-hidden="true">
              <LegendPersistenceIcon />
            </span>
            <span className="bh-board-help__copy">
              <span className="bh-board-help__label">Small purple dot</span>
              <span className="bh-board-help__desc">
                Repeat board presence or streak of at least 2 refreshes. A count appears at 3 or more and caps visually at 9x.
              </span>
            </span>
          </div>
        </section>

        <section className="bh-board-help__section" aria-label="Board movement markers">
          <div className="bh-board-help__section-title">Board Movement</div>
          {BOARD_MOVEMENT_LEGEND.map((item) => (
            <div key={item.symbol} className="bh-board-help__row">
              <span className={`bh-board-help__icon bh-board-help__icon--${item.tone}`} aria-hidden="true">
                {item.symbol}
              </span>
              <span className="bh-board-help__copy">
                <span className="bh-board-help__label">{item.label}</span>
                <span className="bh-board-help__desc">{item.detail}</span>
              </span>
            </div>
          ))}
        </section>

        <div className="bh-board-help__note">Click any non-icon part of a row to open that coin's detail view.</div>

        <section className="bh-board-help__section" aria-label="Row actions">
          <div className="bh-board-help__section-title">Row Actions</div>
          {BOARD_ACTION_LEGEND.map((item) => (
            <div key={item.kind} className="bh-board-help__row">
              <span className={`bh-board-help__icon bh-board-help__icon--${item.tone}`} aria-hidden="true">
                {item.kind === "star" ? <LegendStarIcon /> : <LegendTradeIcon />}
              </span>
              <span className="bh-board-help__copy">
                <span className="bh-board-help__label">{item.label}</span>
                <span className="bh-board-help__desc">{item.detail}</span>
              </span>
            </div>
          ))}
        </section>
      </div>
    </details>
  );
}

function LiveRankingRail({ items = [], onInfo, onExpand }) {
  const leaders = Array.isArray(items) ? items.slice(0, 8) : [];
  if (!leaders.length) return null;

  return (
    <section className="bh-live-leaders" aria-label="Live strength ranking">
      <div className="bh-live-leaders__head" onClick={onExpand} role="button" tabIndex={0} onKeyDown={(e) => e.key === "Enter" && onExpand?.()}>
        <span>Live Strength</span>
        <span>relative setup rank · price + volume + confirmation + persistence</span>
        <span className="bh-live-leaders__expand">View full leaderboard ▸</span>
      </div>
      <div className="bh-live-leaders__rail">
        {leaders.map((item) => {
          const evidence = Array.isArray(item?.live_reasons) ? item.live_reasons.join(" · ") : "";
          const inputRead = Number.isFinite(Number(item?.observed_inputs))
            ? `${item.observed_inputs}/${item.expected_inputs || 6} inputs live`
            : `${item.data_quality ?? 0}% input coverage`;
          const title = `#${item.live_rank} of ${item.universe_size} · ${item.live_score}/100 ${liveLabelWords(item.live_label) || ""} · ${inputRead}${evidence ? ` · ${evidence}` : ""}`;
          return (
            <button
              type="button"
              className="bh-live-leader"
              key={item.symbol}
              title={title}
              onClick={() => onInfo?.(item.symbol)}
            >
              <span className="bh-live-leader__rank">{item.live_rank}</span>
              <span className="bh-live-leader__symbol">{item.symbol}</span>
              <span className="bh-live-leader__score">{item.live_score}</span>
              <span className="bh-live-leader__label">{liveLabelWords(item.live_label)}</span>
            </button>
          );
        })}
      </div>
    </section>
  );
}

function useBoardOrderFrozen(status) {
  const [wasFrozen, setWasFrozen] = useState(false);
  // Connecting and warming don't confirm that a frozen board has recovered.
  const frozen = status === "stale" || status === "offline"
    || (wasFrozen && status !== "live" && status !== "delayed");
  if (frozen !== wasFrozen) setWasFrozen(frozen);
  return frozen;
}

function BoardEvidenceLine({ summary }) {
  const sampleSize = Number(summary?.sample_size || 0);
  if (!summary || summary?.status !== "measured") {
    const minimumSamples = Number(summary?.minimum_samples || 100);
    const spanDays = Number(summary?.collection_span_days || 0);
    const minimumDays = Number(summary?.minimum_span_days || 14);
    const matched = Number(summary?.matched_sample_size || 0);
    return (
      <div className="board-section-evidence">
        Learning clean episodes · n={sampleSize}/{minimumSamples} · {spanDays.toFixed(1)}/{minimumDays} days
        {matched ? ` · ${matched} matched controls` : ""} · instant signals stay live
      </div>
    );
  }
  const continuation = Number(summary?.continuation_rate);
  const reversal = Number(summary?.reversal_rate);
  const lift = Number(summary?.continuation_lift_vs_control);
  const cost = Number(summary?.estimated_round_trip_cost_pct);
  return (
    <div className="board-section-evidence" title="Independent 15-minute episodes, net of estimated costs, compared with same-direction non-board movers">
      {summary.read} · 15m continuation {Number.isFinite(continuation) ? `${Math.round(continuation * 100)}%` : "—"}
      {Number.isFinite(lift) ? ` · lift ${lift >= 0 ? "+" : ""}${Math.round(lift * 100)} pts` : ""}
      {Number.isFinite(reversal) ? ` · reversal ${Math.round(reversal * 100)}%` : ""}
      {Number.isFinite(cost) ? ` · net of ${cost.toFixed(2)}% cost` : ""} · n={sampleSize}
    </div>
  );
}

export default function DashboardShell({ onInfo }) {
  const [workspaceView, setWorkspaceView] = useState("live");
  const BANNER_SPEED = 36;
  // Use centralized data hook with loading states
  const { gainers1m, gainers3m, losers3m, bannerVolume1h, bannerPrice1h, alerts, loading, error, lastUpdated, fatal, coverage, warming, warming3m, staleSeconds, partial, lastGoodTs, alertsMeta, liveRankings, boardOutcomes, lastFetchTs, threeMinPublishedAt } = useDashboardData();
  // Stamps own the clock and report status changes, so rows don't re-render on every tick.
  const [, setFreshnessRevision] = useState(0);
  const onFreshnessChange = useCallback(() => setFreshnessRevision((revision) => revision + 1), []);
  // With cached rows and no fetch yet this session, age the outage from the cached
  // last-good time so the boards can still reach Offline.
  const fetchMs = Number.isFinite(lastFetchTs) ? lastFetchTs : toEpochMs(lastGoodTs);
  const boardInputs = {
    ignition: { cadence: "1m", hasData: (gainers1m?.length || 0) > 0, loading, warming, sourceAgeSeconds: staleSeconds ?? 0, lastSuccessMs: fetchMs, lastFetchMs: fetchMs },
    gainers3m: { cadence: "3m", hasData: (gainers3m?.length || 0) > 0, loading, warming: warming || warming3m, sourceAgeSeconds: staleSeconds ?? 0, lastSuccessMs: threeMinPublishedAt?.gainers ?? null, lastFetchMs: fetchMs },
    losers3m: { cadence: "3m", hasData: (losers3m?.length || 0) > 0, loading, warming: warming || warming3m, sourceAgeSeconds: staleSeconds ?? 0, lastSuccessMs: threeMinPublishedAt?.losers ?? null, lastFetchMs: fetchMs },
  };
  // Use the same data snapshot for the rows and their freshness so a stale
  // publish can't reorder the board before the stamp reports the change.
  const nowMs = Date.now();
  const boardState = {
    ignition: deriveFreshness({ ...boardInputs.ignition, nowMs }).status,
    gainers3m: deriveFreshness({ ...boardInputs.gainers3m, nowMs }).status,
    losers3m: deriveFreshness({ ...boardInputs.losers3m, nowMs }).status,
  };
  // Held here so a frozen board keeps its order across workspace views.
  const ignitionOrder = useRef(null);
  const gainers3mOrder = useRef(null);
  const losers3mOrder = useRef(null);
  const ignitionFrozen = useBoardOrderFrozen(boardState.ignition);
  const gainers3mFrozen = useBoardOrderFrozen(boardState.gainers3m);
  const losers3mFrozen = useBoardOrderFrozen(boardState.losers3m);
  const boardStats = boardOutcomes?.boards || {};
  const { items: watchlistItems, toggle: toggleWatchlist, isAuthenticated } = useWatchlist();
  const [sentimentSymbol, setSentimentSymbol] = useState(null);
  const [sentimentLaunchContext, setSentimentLaunchContext] = useState(null);
  const [sentimentOpen, setSentimentOpen] = useState(false);
  const [sentimentDefaultTab, setSentimentDefaultTab] = useState("coin");
  const [alertsOpen, setAlertsOpen] = useState(false);
  const [leaderboardOpen, setLeaderboardOpen] = useState(false);
  const partialStreakRef = useRef(0);
  const boardRef = useRef(null);

  // Clear board-level hover state when leaving the board.
  // Row components own the active hover coordinates.
  useEffect(() => {
    const board = boardRef.current || document.querySelector(".board-core");
    if (!board) return;

    const onLeaveBoard = () => {
      board.setAttribute("data-row-hover", "0");
    };

    board.addEventListener("pointerleave", onLeaveBoard);

    return () => {
      board.removeEventListener("pointerleave", onLeaveBoard);
    };
  }, []);

  useEffect(() => {
    const board = boardRef.current;
    if (!board) return;
    const target =
      board.querySelector(".bh-rail") ||
      board.querySelector(".bh-rail-stack") ||
      board.querySelector(".bh-board") ||
      board;

    const updateMuralCenter = () => {
      const b = board.getBoundingClientRect();
      const t = target.getBoundingClientRect();
      const bw = b.width || 1;
      const bh = b.height || 1;
      const x = Math.max(0, Math.min(100, ((t.left + t.width / 2 - b.left) / bw) * 100));
      const y = Math.max(0, Math.min(100, ((t.top + t.height * 0.20 - b.top) / bh) * 100));
      board.style.setProperty("--mural-pos-x", `${x}%`);
      board.style.setProperty("--mural-pos-y", `${y}%`);
    };

    updateMuralCenter();

    let ro = null;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(updateMuralCenter);
      ro.observe(board);
      if (target !== board) {
        ro.observe(target);
      }
    }

    window.addEventListener("resize", updateMuralCenter, { passive: true });
    window.addEventListener("scroll", updateMuralCenter, { passive: true });

    return () => {
      if (ro) ro.disconnect();
      window.removeEventListener("resize", updateMuralCenter);
      window.removeEventListener("scroll", updateMuralCenter);
    };
  }, []);

  const handleInfo = (symbol, launchContext = null) => {
    const sym = symbol?.toString()?.toUpperCase();
    if (sym) {
      console.log("INFO_CLICK", sym);
      setSentimentSymbol(sym);
      setSentimentLaunchContext(launchContext || null);
      setSentimentDefaultTab("coin");
      setSentimentOpen(true);
    }
  };

  const handleOpenAlerts = () => {
    setAlertsOpen(true);
  };

  const handleToggleWatchlist = (symbol, price = null) => {
    toggleWatchlist({ symbol, price });
  };

  const watchlistSymbols = useMemo(() => watchlistItems.map((item) => item.symbol), [watchlistItems]);
  // One scan poll shared by Industry Pulse and the INTELLIGENCE_LOG desk tape.
  const cycleScanState = useMacroCycleScan(watchlistSymbols);
  // Coinbase holdings resolve to an empty set when signed out or unavailable.
  const holdingSymbolSet = useHoldingSymbols({ enabled: isAuthenticated === true, cached: false });
  const heldSymbols = useMemo(() => Array.from(holdingSymbolSet), [holdingSymbolSet]);
  const onInfoProp = onInfo || handleInfo;
  const uiLoading = loading || warming;

  // Removed global rabbit-hot wake handlers — reveal is per-row via CSS backdrop-filter

  const counts = Object.values(coverage || {}).filter((v) => typeof v === "number");
  const total = counts.reduce((a, b) => a + b, 0);
  const hasZeros = counts.some((v) => v === 0);
  const isPartial = !fatal && (total === 0 || hasZeros);
  const partialStreak = useMemo(() => {
    if (!lastUpdated) {
      return 0;
    }
    return isPartial ? partialStreakRef.current + 1 : 0;
  }, [lastUpdated, isPartial]);
  useEffect(() => {
    partialStreakRef.current = partialStreak;
  }, [partialStreak]);

  // Listen for "openInfo" events from anywhere (e.g. TokenRowUnified)
  useEffect(() => {
    const handler = (e) => {
      if (!e.detail) return;
      const sym = String(e.detail).toUpperCase();
      console.log("INFO_CLICK", sym);
      setSentimentSymbol(sym);
      setSentimentDefaultTab("coin");
      setSentimentOpen(true);
    };
    window.addEventListener("openInfo", handler);
    return () => window.removeEventListener("openInfo", handler);
  }, []);

  // Derive `status` from live/partial/fatal indicators. Do not store as derived state
  const formatTempTime = (value) => {
    if (!value) return "—";
    const date = value instanceof Date ? value : new Date(value);
    return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  };

  const STALE_THRESHOLD = 45; // seconds; matches the board stale limit (FRESHNESS_THRESHOLDS)

  const status = useMemo(() => {
    const coreReady = (gainers1m?.length || 0) > 0 || (gainers3m?.length || 0) > 0 || (losers3m?.length || 0) > 0;
    const isStale = staleSeconds !== null && staleSeconds > STALE_THRESHOLD;

    // The pill reads the worst board state, so it can never say LIVE while a board is late.
    const worstBoard = Object.values(boardState).reduce(
      (worst, s) => ((FRESHNESS_SEVERITY[s] ?? -1) > (FRESHNESS_SEVERITY[worst] ?? -1) ? s : worst),
      null
    );

    if (fatal) return "DEGRADED";
    if (error && !coreReady) return "OFFLINE";
    if (worstBoard === "offline") return "OFFLINE";
    if (warming) return "WARMING";
    if (isStale || worstBoard === "stale") return "STALE";
    if (!coreReady && partialStreak >= 2) return "DEGRADED";
    if (worstBoard === "delayed") return "DELAYED";
    if (worstBoard === "warming") return "WARMING";
    if (worstBoard === "connecting") return "CONNECTING";

    return "LIVE";
  }, [fatal, error, warming, staleSeconds, partialStreak, gainers1m, gainers3m, losers3m, boardState.ignition, boardState.gainers3m, boardState.losers3m]);

  const lastUpdatedLabel = useMemo(
    () => formatTempTime(lastUpdated || lastGoodTs),
    [lastUpdated, lastGoodTs]
  );

  const pressurePill = useMemo(() => {
    const mp = getMarketPressure({ market_pressure: alertsMeta?.market_pressure });
    const h = Number(mp.index ?? 50);
    // 41 to 60 is what the server calls Neutral: no side is leading.
    const tone = h >= 65 ? "hot" : h > 60 ? "warm" : h > 40 ? "neutral" : "cold";
    const label = h >= 80 ? "EXTREME" : h >= 65 ? "HOT" : h > 60 ? "WARM" : h > 40 ? "NEUTRAL" : h >= 25 ? "COOL" : "COLD";
    return { value: h, tone, label };
  }, [alertsMeta?.market_pressure]);

  return (
    <div className="bh-app">
      <header className="bh-topbar bh-topbar--unified">
        <div className="bh-logo">
          <a className="bh-brand" href="/" aria-label="BHABIT home">
            <img className="bh-brand__mark" src={moonRabbitMark} alt="" width="28" height="28" />
            <span className="bh-brand__lockup">
              <img className="bh-brand__wordmark" src={bhabitWordmark} alt="" />
              <span className="bh-brand__tagline">Profit Buying Impulse</span>
            </span>
          </a>
          <div className="live-status">
            <span className={`bh-status-pill bh-status-pill--${status.toLowerCase()}`}>{status}</span>
            <span className="live-updated">
              <span className="live-updated-time">{lastUpdatedLabel}</span>
            </span>
            {alertsMeta.market_pressure ? (
              <span className={`bh-pressure-pill bh-pressure-pill--${pressurePill.tone}`} title={`Market Pressure: ${pressurePill.value.toFixed(0)}`}>
                {pressurePill.label} {pressurePill.value.toFixed(0)}
              </span>
            ) : null}
            {status === "WARMING" ? (
              <span className="live-warming">Warming up data…</span>
            ) : null}
          </div>
        </div>
        <div className="bh-topnav">
          <nav className="bh-workspace-tabs bh-utabs bh-topnav__views" aria-label="Workspace views">
            {WORKSPACE_VIEWS.map(([key, label]) => (
              <button type="button" key={key} aria-pressed={workspaceView === key}
                onClick={() => setWorkspaceView(key)}>{label}</button>
            ))}
          </nav>
          <span className="bh-topnav__divider" aria-hidden="true" />
          <nav className="bh-utabs bh-topnav__desk" aria-label="Desk pages">
            {DESK_PAGES.map(([href, label]) => (
              <a key={href} href={href} className="bh-topbar-link">{label}</a>
            ))}
          </nav>
        </div>
      </header>

      <div ref={boardRef} className="board-core mw-board" data-board="1">
        {/* 1 Hour Price Change Banner - Full Width */}
        {workspaceView === "live" ? <div className="bh-banner-block">
          <div className="bh-banner-label">1H PRICE</div>
          <TopBannerScroll tokens={bannerPrice1h} loading={uiLoading} speed={BANNER_SPEED} />
        </div> : null}

        <main className="bh-main">
          <BoardWrapper>
            <div className="bh-board-shell" data-board-hover="0">
              <div className="bh-board">
                <div className="bh-rail">
                  <div className="bh-rail-stack">
                    {workspaceView === "atlas" ? <>
                      <LiveRankingRail items={liveRankings} onInfo={onInfoProp} onExpand={() => setLeaderboardOpen(true)} />
                      <IndustryPulse symbols={watchlistSymbols} onInfo={onInfoProp} scanState={cycleScanState} />
                    </> : <>
                    <div className="bh-board-legend-bar">
                      <BoardRowLegend />
                    </div>

                    <section className="bh-board-row-full">
                      <div className="bh-panel bh-panel--rail" data-hover-origin="center" data-freshness={boardState.ignition}>
                        <div className="board-section">
                          <div className="board-section-header board-section-header--center board-section-header--gain">
                            <div className="board-section-title board-section-title--center">IGNITION (1M)</div>
                            <FreshnessStamp
                              {...boardInputs.ignition}
                              onStatusChange={onFreshnessChange}
                              className="board-section-freshness"
                            />
                            <BoardEvidenceLine summary={boardStats.ignition_1m} />
                          </div>
                          <GainersTable1Min
                            tokens={gainers1m}
                            frozen={ignitionFrozen}
                            orderMemory={ignitionOrder}
                            loading={uiLoading}
                            onInfo={onInfoProp}
                            onToggleWatchlist={handleToggleWatchlist}
                            watchlist={watchlistSymbols}
                          />
                        </div>
                      </div>
                    </section>

                    <div className="board-section">
                      <section className="bh-3m-grid">
                        <div className="bh-panel bh-panel-half" data-hover-origin="right" data-freshness={boardState.gainers3m}>
                          <div className="board-section">
                            <div className="board-section-header board-section-header--center board-section-header--gain">
                              <div className="board-section-title board-section-title--center">CONFIRMATION · GAINERS (3M)</div>
                              <FreshnessStamp
                                {...boardInputs.gainers3m}
                                onStatusChange={onFreshnessChange}
                                className="board-section-freshness"
                              />
                              <BoardEvidenceLine summary={boardStats.confirmation_3m_up} />
                            </div>
                            <GainersTable3Min
                              tokens={gainers3m}
                              frozen={gainers3mFrozen}
                              orderMemory={gainers3mOrder}
                              loading={uiLoading}
                              warming3m={warming3m}
                              onInfo={onInfoProp}
                              onToggleWatchlist={handleToggleWatchlist}
                              watchlist={watchlistSymbols}
                            />
                          </div>
                        </div>
                        <div className="bh-panel bh-panel-half" data-hover-origin="left" data-freshness={boardState.losers3m}>
                          <div className="board-section">
                            <div className="board-section-header board-section-header--center board-section-header--loss">
                              <div className="board-section-title board-section-title--center">CONFIRMATION · LOSERS (3M)</div>
                              <FreshnessStamp
                                {...boardInputs.losers3m}
                                onStatusChange={onFreshnessChange}
                                className="board-section-freshness"
                              />
                              <BoardEvidenceLine summary={boardStats.confirmation_3m_down} />
                            </div>
                            <LosersTable3Min
                              tokens={losers3m}
                              frozen={losers3mFrozen}
                              orderMemory={losers3mOrder}
                              loading={uiLoading}
                              warming3m={warming3m}
                              onInfo={onInfoProp}
                              onToggleWatchlist={handleToggleWatchlist}
                              watchlist={watchlistSymbols}
                            />
                          </div>
                        </div>
                      </section>
                    </div>

                    </>}
                    {workspaceView === "atlas" ? <>
                    <section className="bh-board-row-full">
                      <div className="bh-panel bh-panel--rail">
                        <AnomalyStream
                          data={{ gainers_1m: gainers1m, losers_3m: losers3m, alerts: alerts || [], updated_at: lastUpdated }}
                          volumeData={bannerVolume1h || []}
                          cycleScan={cycleScanState.status === "ready" ? cycleScanState.scan : null}
                          scanError={cycleScanState.error}
                          watchSymbols={watchlistSymbols}
                          heldSymbols={heldSymbols}
                        />
                      </div>
                    </section>

                    <section className="bh-board-row-full bh-row-watchlist">
                      <div className="bh-panel bh-panel--rail">
                        <div className="board-section">
                          <div className="board-section-header">
                            <div className="board-section-title">Watchlist</div>
                          </div>
                          <div className="bh-row-block">
                            <WatchlistPanel onInfo={onInfoProp} />
                          </div>
                        </div>
                      </div>
                    </section>
                    </> : null}
                  </div>
                </div>
              </div>
            </div>
          </BoardWrapper>
        </main>

        {/* 1 Hour Volume Banner - Full Width */}
        {workspaceView === "live" ? <div className="bh-banner-block">
          <div className="bh-banner-label">1H VOLUME</div>
          <VolumeBannerScroll tokens={bannerVolume1h} loading={uiLoading} speed={BANNER_SPEED} />
        </div> : null}
      </div>

      {/* Insights floating card aligned to board rails */}
      <SentimentPopupAdvanced
        key={`${sentimentSymbol || "GLOBAL"}-${sentimentDefaultTab}`}
        isOpen={sentimentOpen}
        symbol={sentimentSymbol || undefined}
        defaultTab={sentimentDefaultTab}
        onClose={() => {
          setSentimentOpen(false);
          setSentimentSymbol(null);
          setSentimentLaunchContext(null);
          setSentimentDefaultTab("coin");
        }}
        launchContext={sentimentLaunchContext}
      />

      <AlertsPanelGlobal
        isOpen={alertsOpen}
        onClose={() => setAlertsOpen(false)}
        onOpenCoinSentiment={(symbol, ctx) => {
          handleInfo(symbol, ctx);
          setAlertsOpen(false);
        }}
      />

      <AskBhabitPanel />
      <AlertsDock onOpenAlerts={handleOpenAlerts} />

      {leaderboardOpen && (
        <LiveLeaderboard
          items={liveRankings}
          onClose={() => setLeaderboardOpen(false)}
          onInfo={(symbol) => {
            setLeaderboardOpen(false);
            handleInfo(symbol);
          }}
        />
      )}
    </div>
  );
}
