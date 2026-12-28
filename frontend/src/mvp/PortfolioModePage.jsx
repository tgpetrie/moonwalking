import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CoinOpen, useCoinPositions, useOpenCoin } from "./CoinDetail.jsx";
import { Telemetry, useDeskControls } from "./Desk.jsx";
import CoinPositioning from "../components/CoinPositioning.jsx";
import HoldingsBriefPanel from "./HoldingsBriefPanel.jsx";
import {
  fetchPortfolioIntel,
  fetchPortfolioMarketContext,
  fetchCoinbaseOAuthStatus,
  coinbaseAuthorizeUrl,
  disconnectCoinbaseOAuth,
  saveManualCostBasis,
  deleteManualCostBasis,
} from "./portfolioApi.js";
import {
  concentrationLabel,
  deriveHoldingRead,
  describePosture,
  describeEvidenceTier,
  indexLiveRankings,
} from "./portfolioSignals.js";
import { consistentProximityState, portfolioRiskSummary } from "./portfolioRisk.js";
import { dateTime, money, percent, signClass, unitPrice } from "./portfolioFormat.js";
import { MATERIAL_USD, knownCosts, marketTrend, stopRollup } from "./postureResolver.js";
import OrderPreviewModal from "./OrderPreviewModal.jsx";
import PortfolioTriage from "./PortfolioTriage.jsx";
import StopSweepModal from "./StopSweepModal.jsx";
import { positionWithPlan } from "./positionLevels.js";
import { portfolioTotals, revalue, withAllocation } from "./portfolioTotals.js";
import { savedPlace } from "./stopTiers.js";
import { CleanZoneRadar } from "./PortfolioCockpitExtensions.jsx";

const BACKGROUND_RETRY_MS = 20000;
const BACKGROUND_RETRY_LIMIT = 6;
// Balances only change with a trade or a transfer, and each re-read costs the
// server about a minute of work. Prices never wait for it: the brief has them.
const BALANCE_REREAD_MS = 10 * 60 * 1000;


function number(value, maximumFractionDigits = 8) {
  if (value === null || value === undefined || value === "") return "Unavailable";
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return "Unavailable";
  return new Intl.NumberFormat("en-US", { maximumFractionDigits }).format(parsed);
}

function finiteOrNull(value) {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

/** How much of the book has a full Coinbase stop, and the drop to every stop. */
function StopRollup({ holdings }) {
  const { held, armed, unprotected, unchecked, unmeasured, riskUsd } = stopRollup(holdings);
  if (!held) return null;
  return (
    <span className="desk-total-parts">
      {[
        `Stops armed: ${armed}/${held} held`,
        `Est. risk to stops: ${unmeasured === held ? "unavailable" : `~$${Math.round(riskUsd).toLocaleString("en-US")}`}${unmeasured && unmeasured < held ? ` (${unmeasured} not measured)` : ""}`,
        unprotected > 0 && `${unprotected} over $${MATERIAL_USD} without a stop`,
        unchecked > 0 && `${unchecked} not checked`,
      ].filter(Boolean).join(" · ")}
    </span>
  );
}

function estimated24hPnl(holdings, summary) {
  const explicit = finiteOrNull(summary?.pnl_24h_usd ?? summary?.total_24h_pnl_usd);
  if (explicit !== null) return explicit;
  let total = 0;
  for (const holding of holdings || []) {
    const value = finiteOrNull(holding.market_value_usd);
    const change = finiteOrNull(holding.price_change_24h_pct);
    if (value === null || change === null || change <= -100) return null;
    total += value - value / (1 + change / 100);
  }
  return total;
}

function TotalBreakdown({ totals }) {
  const { coins, cash, unpriced, stale, staleCount } = totals;
  return (
    <small className="desk-total-parts">
      Coins {money(coins)} + Cash {money(cash)}
      {staleCount > 0 && ` · includes ${money(stale)} in ${staleCount} coin${staleCount === 1 ? "" : "s"} at an older price`}
      {unpriced > 0 && ` · ${unpriced} unpriced coin${unpriced === 1 ? "" : "s"} not counted`}
    </small>
  );
}

function PortfolioPulseBar({ holdings, summary, total, marketContext }) {
  const risk = portfolioRiskSummary(holdings);
  const pnl24h = estimated24hPnl(holdings, summary);
  const regime = marketContext?.market_regime || marketContext?.regime || summary?.market_regime || "Market regime unavailable";
  return (
    <section className="mw-portfolio-pulse" aria-label="Portfolio pulse">
      <article><span>Total portfolio value</span><strong>{money(total)}</strong></article>
      <article><span>24h P&amp;L</span><strong className={pnl24h < 0 ? "is-negative" : "is-positive"}>{money(pnl24h)}</strong></article>
      <article><span>Value at risk to stop</span><strong>{money(risk.risk)}</strong><small>Known stop levels only</small></article>
      <article className="mw-portfolio-pulse__regime"><span>Market regime</span><strong>{typeof regime === "string" ? regime : regime.label ?? "Market regime unavailable"}</strong><small>BTC / ETH correlation {finiteOrNull(marketContext?.btc_eth_correlation)?.toFixed(2) ?? "unavailable"}</small></article>
    </section>
  );
}

const COST_BASIS_LABELS = {
  complete: "Complete",
  partial: "Partial",
  unavailable: "Unavailable",
  blended: "Blended (manual)",
  manual: "Manual entry",
};

function CostBasisStatus({ holding }) {
  const basis = holding?.cost_basis || {};
  if (holding?.is_cash) return <span className="mw-portfolio-basis is-complete">Cash</span>;
  const status = basis.status || "unavailable";
  const label = COST_BASIS_LABELS[status] || "Unavailable";
  return (
    <span className={`mw-portfolio-basis is-${status}`}>
      {label} cost basis
    </span>
  );
}

function SetupState({ state, onRetry, onConnectCoinbase }) {
  const code = state?.code || "coinbase_not_configured";
  const ownerOnly = code === "portfolio_owner_only";
  const unsafe = code === "unsafe_coinbase_permissions";
  const dependency = code === "coinbase_auth_dependency_missing";

  let title = "Connect your Coinbase account";
  let copy =
    "Sign in with Coinbase to load your balances and fills. BHABIT requests read-only access — no trading or transfer scopes are granted.";

  if (ownerOnly) {
    title = "This portfolio is private";
    copy = "Sign in with the configured owner account to view Coinbase balances and fills.";
  } else if (unsafe) {
    title = "Unsafe Coinbase permissions blocked";
    copy = "Replace this key with a portfolio-specific key that has View enabled and both Trade and Transfer disabled.";
  } else if (dependency) {
    title = "Coinbase authentication support is missing";
    copy = "Install the backend deployment requirements, then restart the service.";
  }

  // Offer the personal-OAuth path for every recoverable setup state — anything
  // that isn't "another owner's private portfolio", an unsafe key, or a missing
  // backend dependency. Connecting your own Coinbase account resolves all of
  // those (server-config codes included), so it should be the primary CTA.
  const showOAuthButton = Boolean(onConnectCoinbase) && !ownerOnly && !unsafe && !dependency;

  return (
    <section className="mw-panel mw-portfolio-setup">
      <div className="mw-portfolio-setup__mark" aria-hidden="true">P</div>
      <div>
        <p className="mw-eyebrow">Private Portfolio Mode</p>
        <h2>{title}</h2>
        <p>{state?.error || copy}</p>
        {!ownerOnly && !showOAuthButton ? (
          <div className="mw-portfolio-secret-list" aria-label="Required server variables">
            <code>COINBASE_PORTFOLIO_OWNER_EMAIL</code>
            <code>COINBASE_API_KEY_NAME</code>
            <code>COINBASE_API_KEY_SECRET</code>
          </div>
        ) : null}
        <div className="mw-inline-actions">
          {showOAuthButton ? (
            <button
              type="button"
              className="mw-button mw-button--primary"
              onClick={onConnectCoinbase}
            >
              Connect Coinbase OAuth
            </button>
          ) : (
            <button type="button" className="mw-button mw-button--primary" onClick={onRetry}>
              Check Again
            </button>
          )}
          <span className="mw-portfolio-safety-note">No trading routes are enabled.</span>
        </div>
      </div>
    </section>
  );
}

function HoldingIntel({ intel }) {
  if (!intel) return null;
  const posture = describePosture(intel);
  const history = intel.history || {};
  const board = intel.board || {};
  const evidence = describeEvidenceTier(history.sample_size);
  const canQuoteRate = evidence.quoteRate
    && history.follow_through_pct !== null
    && history.follow_through_pct !== undefined;
  const change1m = finiteOrNull(board.change_1m);
  const change3m = finiteOrNull(board.change_3m);
  const volChange = finiteOrNull(board.volume_change_1h_pct);
  const hasBoard = change1m !== null || change3m !== null || volChange !== null;

  return (
    <div className="mw-holding-intel">
      <div className="mw-holding-intel__header">
        <span className={`mw-posture-chip is-${posture.tone}`} data-posture={posture.posture}>
          {posture.label}
          {posture.confidence !== null ? ` · ${posture.confidence}` : ""}
        </span>
        {posture.isDescriptive ? (
          <span className="mw-holding-intel__tag" title="Plain 24h price read — not a predictive BHABIT signal">
            24h price read
          </span>
        ) : null}
        {intel.active_alert_count ? (
          <span className="mw-holding-intel__alerts">
            {intel.active_alert_count} active alert{intel.active_alert_count === 1 ? "" : "s"}
          </span>
        ) : null}
      </div>
      {posture.shortRead ? (
        <p className="mw-holding-intel__read">{posture.shortRead}</p>
      ) : null}
      {hasBoard ? (
        <div className="mw-holding-intel__board">
          {change1m !== null ? <span>1m {percent(change1m, { signed: true })}</span> : null}
          {change3m !== null ? <span>3m {percent(change3m, { signed: true })}</span> : null}
          {volChange !== null ? <span>1h vol {percent(volChange, { signed: true })}</span> : null}
        </div>
      ) : null}
      {intel.positioning ? (
        <div className="mw-holding-intel__positioning">
          <CoinPositioning positioning={intel.positioning} compact />
        </div>
      ) : null}
      <div className="mw-holding-intel__evidence">
        <span className={`mw-evidence-tier is-${evidence.tone}`} title="How much comparable forward-outcome history backs this read">
          {evidence.label}
        </span>
        {canQuoteRate ? (
          <p className="mw-holding-intel__history">
            Follow-through <strong>{percent(history.follow_through_pct)}</strong>
            {finiteOrNull(history.median_favorable_pct) !== null
              ? ` · median favorable ${percent(history.median_favorable_pct, { signed: true })}`
              : ""}
          </p>
        ) : (
          <p className="mw-holding-intel__history is-muted">{evidence.blurb}</p>
        )}
      </div>
    </div>
  );
}

// Manual cost-basis entry. Coins transferred in (or bought elsewhere) have no
// Advanced Trade fills, so P&L stays locked until the owner supplies an average
// price. Only shown for holdings BHABIT could not fully price from fills.
function CostBasisEntry({ holding, onSaved }) {
  const basis = holding.cost_basis || {};
  const status = basis.status;
  const isManual = status === "manual" || status === "blended";
  const editable = status === "partial" || status === "unavailable" || isManual;

  const [open, setOpen] = useState(false);
  const [value, setValue] = useState(
    basis.manual_average_price != null ? String(basis.manual_average_price) : ""
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  if (!editable || holding.is_cash) return null;

  const submit = async (event) => {
    event.preventDefault();
    const price = Number(value);
    if (!Number.isFinite(price) || price <= 0) {
      setError("Enter a positive average price.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await saveManualCostBasis({ symbol: holding.symbol, averagePrice: price });
      setOpen(false);
      onSaved?.();
    } catch (err) {
      setError(err?.payload?.error || err?.message || "Could not save.");
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    setBusy(true);
    setError(null);
    try {
      await deleteManualCostBasis(holding.symbol);
      onSaved?.();
    } catch (err) {
      setError(err?.payload?.error || err?.message || "Could not remove.");
    } finally {
      setBusy(false);
    }
  };

  if (!open) {
    return (
      <div className="mw-cost-basis-entry">
        {isManual ? (
          <>
            <span className="mw-cost-basis-entry__current">
              Manual average {unitPrice(basis.manual_average_price)}
            </span>
            <button type="button" className="mw-cost-basis-entry__link" onClick={() => setOpen(true)}>
              Edit
            </button>
            <button type="button" className="mw-cost-basis-entry__link is-danger" onClick={remove} disabled={busy}>
              Remove
            </button>
          </>
        ) : (
          <button type="button" className="mw-cost-basis-entry__link" onClick={() => setOpen(true)}>
            + Add cost basis to unlock P&amp;L
          </button>
        )}
        {error ? <span className="mw-cost-basis-entry__error">{error}</span> : null}
      </div>
    );
  }

  return (
    <form className="mw-cost-basis-entry is-open" onSubmit={submit}>
      <label className="mw-cost-basis-entry__label" htmlFor={`cb-${holding.symbol}`}>
        Average price paid per {holding.symbol} (USD)
      </label>
      <div className="mw-cost-basis-entry__row">
        <input
          id={`cb-${holding.symbol}`}
          type="number"
          step="any"
          min="0"
          inputMode="decimal"
          className="mw-cost-basis-entry__input"
          value={value}
          onChange={(event) => setValue(event.target.value)}
          placeholder="0.00"
          autoFocus
        />
        <button type="submit" className="mw-button mw-button--primary mw-button--sm" disabled={busy}>
          {busy ? "Saving" : "Save"}
        </button>
        <button type="button" className="mw-button mw-button--ghost mw-button--sm" onClick={() => setOpen(false)} disabled={busy}>
          Cancel
        </button>
      </div>
      {status === "partial" ? (
        <p className="mw-cost-basis-entry__hint">
          Applied to the {number(basis.unknown_quantity)} {holding.symbol} without a verified fill; your known fills are kept.
        </p>
      ) : null}
      {error ? <span className="mw-cost-basis-entry__error">{error}</span> : null}
    </form>
  );
}

const RANGE_ZONE_LABELS = {
  near_support: "Near support",
  lower_range: "Lower range",
  mid_range: "Mid-range",
  upper_range: "Upper range",
  near_resistance: "Near resistance",
};

// Descriptive price levels from recent candles (swing support/resistance, ATR
// band, range position, volatility, momentum, volume). Explicitly labeled
// "not yet outcome-validated" — BHABIT reports what price did, it does not
// claim these levels predict anything.
function HoldingLevels({ levels }) {
  if (!levels) return null;
  const support = finiteOrNull(levels.support);
  const resistance = finiteOrNull(levels.resistance);
  const bandLow = finiteOrNull(levels.band_low);
  const bandHigh = finiteOrNull(levels.band_high);
  const rangePos = finiteOrNull(levels.range_position_pct);
  const volatility = finiteOrNull(levels.volatility_pct);
  const momentum = finiteOrNull(levels.momentum_1h_pct);
  const volumeRatio = finiteOrNull(levels.volume_ratio);
  const zone = RANGE_ZONE_LABELS[levels.range_zone] || null;

  if (support === null && resistance === null && bandLow === null) return null;

  return (
    <div className="mw-holding-levels">
      <div className="mw-holding-levels__header">
        <span className="mw-holding-levels__title">Recent levels</span>
        <span className="mw-holding-levels__tag" title="Descriptive price levels — BHABIT has not yet outcome-validated these">
          not yet outcome-validated
        </span>
      </div>

      {support !== null && resistance !== null ? (
        <div className="mw-holding-levels__range">
          <span className="mw-holding-levels__end">S {unitPrice(support)}</span>
          <div className="mw-holding-levels__track" aria-hidden="true">
            {rangePos !== null ? (
              <span className="mw-holding-levels__marker" style={{ left: `${rangePos}%` }} />
            ) : null}
          </div>
          <span className="mw-holding-levels__end">R {unitPrice(resistance)}</span>
        </div>
      ) : null}

      <div className="mw-holding-levels__grid">
        {zone ? <div><span>Position</span><strong>{zone}</strong></div> : null}
        {bandLow !== null && bandHigh !== null ? (
          <div><span>ATR band</span><strong>{unitPrice(bandLow)} – {unitPrice(bandHigh)}</strong></div>
        ) : null}
        {volatility !== null ? (
          <div><span>Volatility</span><strong>{percent(volatility)} ATR</strong></div>
        ) : null}
        {momentum !== null ? (
          <div><span>1h momentum</span><strong>{percent(momentum, { signed: true })}</strong></div>
        ) : null}
        {volumeRatio !== null ? (
          <div><span>Volume vs base</span><strong>{volumeRatio.toFixed(2)}×</strong></div>
        ) : null}
      </div>
    </div>
  );
}

function HoldingCard({ holding, liveRow, onCostBasisChange }) {
  const read = deriveHoldingRead(holding, liveRow);
  const basis = holding.cost_basis || {};
  const planEvidence = describeEvidenceTier(holding.intel?.history?.sample_size);
  const pnlKnown = holding.unrealized_pnl_usd !== null
    && holding.unrealized_pnl_usd !== undefined
    && holding.unrealized_pnl_usd !== ""
    && Number.isFinite(Number(holding.unrealized_pnl_usd));

  return (
    <article className="mw-panel mw-holding-card">
      <div className="mw-holding-card__topline">
        <div>
          <span className="mw-holding-card__symbol"><CoinOpen symbol={holding.symbol} source="portfolio">{holding.symbol}</CoinOpen></span>
          <span className="mw-holding-card__name">{holding.name}</span>
        </div>
        <span className={`mw-holding-read is-${read.tone}`}>
          {read.label}{read.score !== null ? ` · ${read.score}` : ""}
        </span>
      </div>

      <p className="mw-holding-card__read-copy">{read.explanation}</p>

      <HoldingIntel intel={holding.intel} />

      <div className="mw-holding-card__metrics">
        <div><span>Value</span><strong>{money(holding.market_value_usd)}</strong></div>
        <div><span>Quantity</span><strong>{number(holding.quantity)}</strong></div>
        <div><span>Allocation</span><strong>{percent(holding.allocation_pct)}</strong></div>
        <div><span>24h move</span><strong className={signClass(holding.price_change_24h_pct)}>{percent(holding.price_change_24h_pct, { signed: true })}</strong></div>
      </div>

      <div className="mw-holding-card__detail-grid">
        <div><span>Position impact</span><strong>{concentrationLabel(holding.allocation_pct)}</strong></div>
        <div>
          <span>Unrealized result</span>
          <strong className={pnlKnown ? signClass(holding.unrealized_pnl_usd) : "is-neutral"}>
            {pnlKnown
              ? `${money(holding.unrealized_pnl_usd)} · ${percent(holding.unrealized_pnl_pct, { signed: true })}`
              : "Unknown until cost basis is complete"}
          </strong>
        </div>
        <div>
          <span>Cost basis</span>
          <strong>
            <CostBasisStatus holding={holding} />
            {basis.average_price ? ` · ${unitPrice(basis.average_price)} average` : ""}
          </strong>
        </div>
        <div>
          <span>Historical plan</span>
          <strong className={`is-tier-${planEvidence.key}`}>{planEvidence.label}</strong>
        </div>
      </div>

      {basis.status === "partial" ? (
        <p className="mw-holding-card__truth-note">
          {number(basis.unknown_quantity)} {holding.symbol} has no verified Advanced Trade fill cost. It may have been transferred in, so BHABIT will not invent an acquisition price.
        </p>
      ) : null}
      <CostBasisEntry holding={holding} onSaved={onCostBasisChange} />
      <HoldingLevels levels={holding.levels} />
      <div className="mw-holding-card__plan-lock">
        {planEvidence.quoteRate
          ? `Levels above are descriptive; follow-through draws on ${planEvidence.count >= 100 ? "100+" : planEvidence.count} comparable outcomes — a base rate, not a guarantee.`
          : "Levels above describe recent price behavior only. BHABIT won't attach target probabilities until comparable outcomes accumulate."}
      </div>
    </article>
  );
}

function OpenOrders({ orders, known }) {
  return (
    <section className="mw-panel mw-portfolio-orders">
      <div className="mw-panel__header">
        <div><h3>Open Orders</h3><span>Read-only reconciliation</span></div>
        <span className="mw-status-chip">{orders.length ? `${orders.length} open` : known ? "None open" : "Unavailable"}</span>
      </div>
      {orders.length ? (
        <div className="mw-table-shell">
          <table className="mw-table">
            <thead><tr><th>Asset</th><th>Side</th><th>Size</th><th>Stop</th><th>Limit</th><th>Status</th></tr></thead>
            <tbody>
              {orders.map((order) => {
                const intel = order.intel || {};
                const hint = intel.order_type_hint
                  ? intel.order_type_hint.replace(/_/g, " ")
                  : null;
                const distance = finiteOrNull(intel.distance_from_current_pct);
                return (
                  <Fragment key={order.order_id}>
                    <tr>
                      <td><strong>{order.symbol}</strong><span>{dateTime(order.created_at)}</span></td>
                      <td>{order.side || "Unavailable"}</td>
                      <td>{number(order.base_size ?? order.quote_size)}</td>
                      <td>{order.stop_price ? unitPrice(order.stop_price) : "—"}</td>
                      <td>{unitPrice(order.limit_price)}</td>
                      <td>{order.status}</td>
                    </tr>
                    {hint || intel.context ? (
                      <tr className="mw-order-intel-row">
                        <td colSpan={6}>
                          {hint ? <span className="mw-order-intel-tag">{hint}</span> : null}
                          {distance !== null ? (
                            <span className="mw-order-intel-distance">
                              {percent(distance, { signed: true })} from current
                            </span>
                          ) : null}
                          {intel.context ? (
                            <span className="mw-order-intel-context">{intel.context}</span>
                          ) : null}
                        </td>
                      </tr>
                    ) : null}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : <p className="mw-portfolio-empty-copy">{known ? "No open Coinbase orders were returned for this portfolio." : "Coinbase open orders could not be checked. Refresh to try again."}</p>}
    </section>
  );
}

export default function PortfolioModePage({ owner }) {
  const [portfolio, setPortfolio] = useState(null);
  const [marketContext, setMarketContext] = useState();
  const [oauthConnected, setOauthConnected] = useState(false);
  const [state, setState] = useState({ loading: true, error: null });
  const [focusedSymbol, setFocusedSymbol] = useState(() => new URLSearchParams(window.location.search).get("focus")?.trim().toUpperCase() || null);
  const [controls, setControls] = useDeskControls();
  const [order, setOrder] = useState(null); // { holding, intent, plan, place } behind the open order preview
  const [sweep, setSweep] = useState(null); // { symbols } behind the open stop sweep, null symbols for every coin
  const previewOrder = (holding, intent, plan) => setOrder({ holding, intent, plan, place: savedPlace(owner) });
  const [brief, setBrief] = useState();
  // Undefined means the initial request is pending. Null means use portfolio levels.
  const onBrief = useCallback((update) => {
    setBrief((last) => (typeof update === "function" ? update(last) : update) ?? null);
  }, []);
  const [armedPlans, setArmedPlans] = useState(() => {
    const plans = {};
    let keys;
    try { keys = Object.keys(window.localStorage); } catch { return plans; }
    for (const key of keys) {
      if (!owner || !key.startsWith(`bhabit.paper_plan.${encodeURIComponent(owner)}.`)) continue;
      try {
        const plan = JSON.parse(window.localStorage.getItem(key));
        if (plan?.owner === owner && plan?.paper && plan.status === "armed" && plan.action !== "buy") plans[plan.symbol] = plan;
      } catch { /* Ignore unreadable saved previews. */ }
    }
    return plans;
  });

  const refreshOAuthStatus = useCallback(async () => {
    try {
      const status = await fetchCoinbaseOAuthStatus();
      setOauthConnected(Boolean(status?.connected));
    } catch {
      setOauthConnected(false);
    }
  }, []);

  const load = useCallback(async ({ force = false } = {}) => {
    setState((current) => ({ ...current, loading: true, error: null }));
    // The market board only decorates rows: never hold the holdings for it.
    fetchPortfolioMarketContext().then(setMarketContext, () => setMarketContext((last) => last ?? null));
    const [portfolioResult] = await Promise.allSettled([fetchPortfolioIntel({ force })]);
    refreshOAuthStatus();
    if (portfolioResult.status === "fulfilled") {
      setPortfolio(portfolioResult.value);
      setState({ loading: false, error: null });
      return;
    }
    setState({
      loading: false,
      error: portfolioResult.reason?.payload || {
        code: "coinbase_unavailable",
        error: portfolioResult.reason?.message || "Portfolio data is unavailable.",
      },
    });
  }, [refreshOAuthStatus]);

  // Full-page navigation: the browser is handed to Coinbase's consent screen and
  // returned to /mvp/portfolio by the backend callback once tokens are stored.
  const handleConnectCoinbase = useCallback(() => {
    window.location.href = coinbaseAuthorizeUrl();
  }, []);

  const handleDisconnectCoinbase = useCallback(async () => {
    if (!window.confirm("Disconnect your Coinbase OAuth connection?")) return;
    try {
      await disconnectCoinbaseOAuth();
      setOauthConnected(false);
      load({ force: true });
    } catch (error) {
      console.error("Failed to disconnect Coinbase OAuth:", error);
      setState((current) => ({
        ...current,
        error: {
          code: "disconnect_error",
          error: "Failed to disconnect Coinbase OAuth.",
        },
      }));
    }
  }, [load]);

  useEffect(() => { load(); }, [load]);

  // The server answered with its last load and is refreshing behind it. Read
  // again until a newer copy arrives, a bounded number of times (a slow
  // refresh can outlast one 20 s wait), then at the slow pace.
  const loaded = Boolean(portfolio);
  const servedFromBackground = portfolio?.cache === "background";
  const backgroundRetries = useRef(0);
  useEffect(() => {
    if (state.loading || !loaded) return undefined;
    if (!servedFromBackground) backgroundRetries.current = 0;
    const retry = servedFromBackground && backgroundRetries.current < BACKGROUND_RETRY_LIMIT;
    const read = () => {
      // A tab nobody is looking at waits until it is looked at again.
      if (!retry && document.hidden) return;
      backgroundRetries.current = retry ? backgroundRetries.current + 1 : 0;
      load();
    };
    let due = false;
    const timer = window.setTimeout(() => { due = true; read(); }, retry ? BACKGROUND_RETRY_MS : BALANCE_REREAD_MS);
    const onVisible = () => { if (due) read(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
    // `state` is a new object after every load, failed ones included.
  }, [state, loaded, servedFromBackground, load]);

  const rankings = useMemo(() => indexLiveRankings(marketContext), [marketContext]);
  const holdings = Array.isArray(portfolio?.holdings) ? portfolio.holdings : [];
  const cryptoHoldings = holdings.filter((holding) => !holding.is_cash);
  const cashHoldings = holdings.filter((holding) => holding.is_cash);
  const ordersKnown = portfolio?.orders_known !== false;
  // A failed order read is not zero orders.
  const summary = { ...portfolio?.summary, ...(!ordersKnown && { open_order_count: "Unknown" }) };
  const intelSummary = portfolio?.intel_summary || null;
  const intelAvailable = Boolean(portfolio?.intel_available);
  const market = marketContext?.data ?? marketContext;
  const pricedHoldings = cryptoHoldings.map((holding) => {
    const plan = armedPlans[String(holding.symbol || "").toUpperCase()];
    const row = brief?.snapshot?.entries?.find(entry => entry.symbol === holding.symbol);
    const quote = market?.quotes?.[holding.symbol] ?? market?.latest_by_symbol?.[holding.symbol];
    const levels = holding.risk_levels ?? holding.levels ?? {};
    // The brief carries the live feed price its status was judged against;
    // show that one so the price and the status always agree.
    const feedState = brief?.offline && row?.feed_state ? "OFFLINE" : row?.feed_state;
    const livePrice = feedState === "LIVE" ? finiteOrNull(row.price) : null;
    // A coin with its own live price is fresh whatever the overall feed says.
    const priceStale = feedState ? feedState !== "LIVE"
      : Boolean(brief?.freshness?.price_feed_stale) || portfolio?.status === "stale";
    const merged = {
      ...revalue(holding, livePrice),
      volume_24h_usd: holding.volume_24h_usd ?? quote?.volume_24h_usd,
      volume_24h: holding.volume_24h ?? quote?.volume_24h,
      briefEntry: row, tier: row?.tier ?? holding.tier,
      ...(plan && { armed_plan: plan }),
      levels_stale_as_of: row?.available && row?.stale ? row.as_of ?? null : undefined,
      risk_levels: row?.available ? {
        ...levels,
        stop: row.active_stop ?? row.stop_trigger ?? levels.stop, trim: row.first_trim ?? levels.trim,
        support_low: row.support_low ?? levels.support_low, support_high: row.support_high ?? levels.support_high,
        hourly_atr: row.atr ?? levels.hourly_atr, support_touches: row.support_touches ?? levels.support_touches,
      } : levels,
    };
    merged.price_feed_stale = priceStale;
    merged.fee_rate = portfolio?.fee_rate ?? null;
    merged.reported_proximity_state = row?.proximity_state ?? holding.proximity_state;
    merged.proximity_state = consistentProximityState(merged.reported_proximity_state, merged);
    return merged;
  });
  const totals = portfolioTotals(pricedHoldings, cashHoldings, summary);
  const portfolioTotal = totals.known ? totals.total : null;
  const displayedHoldings = withAllocation(pricedHoldings, totals.total);
  const positions = new Map();
  for (const holding of displayedHoldings) {
    const symbol = String(holding.symbol || "").toUpperCase();
    if (!positions.has(symbol)) positions.set(symbol, {
      ...holding, owner, portfolio_total_usd: portfolioTotal, cash_usd: totals.cash,
      // The sheet is drawn outside this page. The order screen stays here, so it outlives the sheet.
      onPreviewOrder: (intent, plan) => previewOrder(holding, intent, plan),
    });
  }
  // Looked up on every render, so Refresh Preview never reuses the levels from the click.
  const orderRow = order && displayedHoldings.find((row) => row.symbol === order.holding.symbol && row.account_id === order.holding.account_id);

  // One coin sheet for the whole page. Whatever opens it (mark, symbol, row or
  // "Open deep dive"), a held coin is kept in ?focus= so it can be linked to.
  const openCoin = useOpenCoin();
  const shown = useRef(null);
  const showCoin = useCoinPositions(positions, (symbol) => {
    const next = symbol && positions.has(symbol) ? symbol : null;
    shown.current = next;
    if (next === focusedSymbol) return;
    const url = new URL(window.location.href);
    if (next) url.searchParams.set("focus", next); else url.searchParams.delete("focus");
    window.history.pushState(window.history.state, "", url);
    setFocusedSymbol(next);
  });
  const openHolding = (symbol) => openCoin?.(symbol, { source: "portfolio", symbol, tab: "playbook" });
  // Alerts also name coins that are not held; those have no playbook.
  const openAlertCoin = (symbol) => (positions.has(symbol) ? openHolding(symbol)
    : openCoin?.(symbol, { source: "portfolio", symbol, tab: "coin" }));
  // Deep links and Back/Forward: the address decides what is open. Market-mover
  // alerts link coins that are not held; those wait for the portfolio, so a held
  // coin is never opened without its position.
  const linkedHeld = positions.has(focusedSymbol);
  const linked = focusedSymbol && (linkedHeld || (portfolio && /^[A-Z0-9]{1,20}$/.test(focusedSymbol))) ? focusedSymbol : null;
  useEffect(() => {
    if (linked === shown.current) return;
    shown.current = linked;
    showCoin?.(linked, { source: "portfolio", symbol: linked, tab: linkedHeld ? "playbook" : "coin" });
  }, [linked, linkedHeld, showCoin]);

  useEffect(() => {
    const syncFocus = () => setFocusedSymbol(new URLSearchParams(window.location.search).get("focus")?.trim().toUpperCase() || null);
    window.addEventListener("popstate", syncFocus);
    return () => window.removeEventListener("popstate", syncFocus);
  }, []);

  useEffect(() => {
    const onPlan = (event) => {
      const plan = event.detail;
      if (plan?.symbol && plan.owner === owner) setArmedPlans((current) => ({ ...current, [plan.symbol]: plan }));
    };
    window.addEventListener("bhabit:paper-plan", onPlan);
    return () => window.removeEventListener("bhabit:paper-plan", onPlan);
  }, [owner]);

  if (state.loading && !portfolio) {
    return (
      <section className="mw-panel mw-portfolio-loading" aria-live="polite">
        <p className="mw-eyebrow">Private Portfolio Mode</p>
        <h2>Loading Coinbase portfolio</h2>
        <p>Checking owner access, View-only permissions, balances, and fills.</p>
      </section>
    );
  }
  if (state.error && !portfolio) {
    return <SetupState state={state.error} onRetry={() => load({ force: true })} onConnectCoinbase={handleConnectCoinbase} />;
  }

  return (
    <div className="desk mw-portfolio-mode">
      <Telemetry controls={controls} onChange={setControls} market={marketContext} brief={brief} snapshot={portfolio}
        failing={Boolean(state.error && portfolio)} />
      <section className="desk-title">
        <div><h1>Portfolio Cockpit</h1>
          <span>{money(portfolioTotal)} total · {cryptoHoldings.length} coins{portfolio?.permissions?.can_trade ? "" : " · View only"}</span>
          {totals.known && <TotalBreakdown totals={totals} />}
          <StopRollup holdings={displayedHoldings} />
        </div>
        <div className="mw-portfolio-command__refresh">
          <span>
            Balances updated {dateTime(portfolio?.updated_at)}
            {servedFromBackground ? " · refreshing in the background" : ""}
          </span>
          {cryptoHoldings.length ? (
            <button type="button" className="mw-button mw-button--primary" aria-haspopup="dialog" onClick={() => setSweep({ symbols: null })}>
              Set stops
            </button>
          ) : null}
          <button type="button" className="mw-button mw-button--ghost" disabled={state.loading} onClick={() => load({ force: true })}>
            {state.loading ? "Refreshing" : "Refresh Coinbase"}
          </button>
          {oauthConnected ? (
            <button type="button" className="mw-button mw-button--ghost" onClick={handleDisconnectCoinbase}>
              Disconnect OAuth
            </button>
          ) : null}
        </div>
      </section>

      {state.error ? <p className="mw-auth-feedback mw-auth-feedback--error">{state.error.error}</p> : null}

      <HoldingsBriefPanel onBrief={onBrief} controls={controls} holdings={displayedHoldings} onOpenCoin={openAlertCoin} />
      <PortfolioTriage key={owner} owner={owner} observationsReady={brief !== undefined && marketContext !== undefined}
        holdings={displayedHoldings} market={marketTrend(marketContext, cryptoHoldings)}
        onOpen={openHolding} onPreviewOrder={(holding, intent) => previewOrder(holding, intent)}
        onSetStops={(symbols) => setSweep({ symbols })} focusedSymbol={focusedSymbol} />
      {order && <OrderPreviewModal holding={positionWithPlan(orderRow, order.plan)} initialIntent={order.intent} initialPlace={order.place}
        onClose={() => setOrder(null)} onPlaced={() => load({ force: true })} />}
      {sweep && <StopSweepModal owner={owner} symbols={sweep.symbols} costs={knownCosts(displayedHoldings)} onClose={() => setSweep(null)} onPlaced={() => load({ force: true })} />}
      <CleanZoneRadar />
      <details className="desk-more"><summary>Portfolio metrics, cost basis &amp; open orders</summary>
      <PortfolioPulseBar holdings={displayedHoldings} summary={summary} total={portfolioTotal} marketContext={marketContext} />
      <section className="mw-portfolio-summary" aria-label="Portfolio summary">
        <article className="mw-panel mw-portfolio-stat"><span>Cash available</span><strong>{money(totals.cash)}</strong><small>{cashHoldings.map((holding) => holding.symbol).join(" · ") || "No cash balance"}</small></article>
        <article className="mw-panel mw-portfolio-stat"><span>Known unrealized P&amp;L</span><strong className={signClass(totals.pnl)}>{money(totals.pnl)}</strong><small>Only complete cost basis included</small></article>
        <article className="mw-panel mw-portfolio-stat"><span>Cost-basis coverage</span><strong>{percent(summary.cost_basis_coverage_pct)}</strong><small>{summary.open_order_count || 0} open orders</small></article>
      </section>

      <section className="mw-portfolio-holdings" aria-label="Portfolio holdings">
        <div className="mw-portfolio-section-title">
          <div><p className="mw-eyebrow">Holdings</p><h2>One uncomplicated answer per position</h2></div>
          {intelAvailable && intelSummary ? (
            <span className="mw-intel-coverage" title="Holdings with a live BHABIT signal — vs. holdings with any read (signal or descriptive 24h)">
              Signal coverage {percent(intelSummary.signal_coverage_pct)}
              {" · "}
              {intelSummary.holdings_with_signals}/{intelSummary.total_holdings} holdings
              {intelSummary.read_coverage_pct !== undefined && intelSummary.read_coverage_pct !== null ? (
                <span className="mw-intel-coverage__read">
                  {" · "}reads {percent(intelSummary.read_coverage_pct)}
                </span>
              ) : null}
            </span>
          ) : (
            <span>Labels describe current evidence, not promised outcomes.</span>
          )}
        </div>
        {cryptoHoldings.length ? (
          <div className="mw-portfolio-holding-grid">
            {cryptoHoldings.map((holding) => (
              <HoldingCard key={holding.account_id || holding.symbol} holding={displayedHoldings.find((row) => row.symbol === holding.symbol && row.account_id === holding.account_id) || holding} liveRow={rankings[holding.symbol]} onCostBasisChange={() => load({ force: true })} />
            ))}
          </div>
        ) : <article className="mw-panel mw-portfolio-empty-copy">Coinbase returned no non-cash holdings for this portfolio.</article>}
      </section>

      <OpenOrders orders={Array.isArray(portfolio?.open_orders) ? portfolio.open_orders : []} known={ordersKnown} />

      <section className="mw-panel mw-portfolio-proof">
        {(() => {
          const dbSize = finiteOrNull(intelSummary?.outcome_db_size) || 0;
          const systemTier = describeEvidenceTier(dbSize);
          return (
            <>
              <div>
                <p className="mw-eyebrow">Historical calibration</p>
                <h3 className={`is-tier-${systemTier.key}`}>
                  {dbSize > 0 ? `${systemTier.label} base` : "No history yet"}
                </h3>
              </div>
              <p>
                {dbSize > 0
                  ? `BHABIT has graded ${number(dbSize)} forward outcomes system-wide. Per-holding confidence varies — each card shows how much comparable evidence backs its own read, from Emerging to Deep.`
                  : "BHABIT is still collecting forward outcomes. Until comparable evidence accumulates, holding reads stay descriptive rather than claiming target probabilities or protection prices."}
              </p>
            </>
          );
        })()}
      </section>
      </details>
    </div>
  );
}
