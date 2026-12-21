import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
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
import {
  deriveProximityState,
  normalizeRiskLevels,
  portfolioRiskSummary,
  sortHoldingsByUrgency,
} from "./portfolioRisk.js";
import PortfolioDeepDiveDrawer from "./PortfolioDeepDiveDrawer.jsx";
import { AddZoneReadout, CleanZoneRadar, RecentAlertsControls } from "./PortfolioCockpitExtensions.jsx";

const BACKGROUND_RETRY_MS = 20000;
const BACKGROUND_RETRY_LIMIT = 6;


const moneyFormatter = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 2,
});

function money(value) {
  if (value === null || value === undefined || value === "") return "Unavailable";
  const parsed = Number(value);
  return Number.isFinite(parsed) ? moneyFormatter.format(parsed) : "Unavailable";
}

// Unit prices span orders of magnitude (AMP ~$0.0004, ETH ~$4,000). money() is
// fixed at 2dp, which collapses every sub-cent price to "$0.00" and makes the
// levels card unreadable, so per-unit prices use the shared significant-digit
// formatter. Aggregates (totals, position value, P&L) keep money() for grouped,
// cents-accurate reads.
function unitPrice(value) {
  if (value === null || value === undefined || value === "") return "Unavailable";
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return "Unavailable";
  // At a dollar and above, money() already reads well and keeps thousands
  // separators ($4,281.55). Below that it rounds everything to "$0.00", so
  // hand off to the shared significant-digit formatter.
  if (Math.abs(parsed) >= 1) return money(parsed);
  return `$${parsed.toLocaleString("en-US", { maximumFractionDigits: 12 })}`;
}

function number(value, maximumFractionDigits = 8) {
  if (value === null || value === undefined || value === "") return "Unavailable";
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return "Unavailable";
  return new Intl.NumberFormat("en-US", { maximumFractionDigits }).format(parsed);
}

function percent(value, { signed = false } = {}) {
  if (value === null || value === undefined || value === "") return "Unavailable";
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return "Unavailable";
  return `${signed && parsed > 0 ? "+" : ""}${parsed.toFixed(2)}%`;
}

// Color class for a signed money/percent result: up amber, down violet,
// zero or unknown muted. Presentation only; never changes the value shown.
function signClass(value) {
  if (value === null || value === undefined || value === "") return "is-neutral";
  const n = Number(value);
  if (!Number.isFinite(n) || n === 0) return "is-neutral";
  return n > 0 ? "is-positive" : "is-negative";
}

function finiteOrNull(value) {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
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

function driverSummary(holding, state) {
  const levels = normalizeRiskLevels(holding);
  if (state === "STOP_HIT") return "Live price is at or below the protection level.";
  if (state === "NEAR_STOP") return "Live price is inside the stop buffer.";
  if (state === "BROKE_SUPPORT") return "Live price is below the support zone.";
  if (state === "TESTING_SUPPORT") return "Live price is testing the support zone.";
  if (state === "NEAR_TRIM") return "Live price is approaching the trim level.";
  if (state === "TRIM_HIT") return "Live price has reached the trim level.";
  if (state === "ABOVE_SUPPORT" && levels.supportLow !== null) return "Live price is above the current support zone.";
  return "Level data is warming; no driver is available yet.";
}

function RiskRangeGauge({ holding }) {
  const levels = normalizeRiskLevels(holding);
  const values = [levels.stop, levels.supportLow, levels.supportHigh, levels.price, levels.entry, levels.trim].filter((value) => value !== null);
  if (values.length < 2) return <div className="mw-risk-gauge mw-risk-gauge--empty">Range levels unavailable</div>;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const position = (value) => `${Math.max(0, Math.min(100, max === min ? 50 : ((value - min) / (max - min)) * 100))}%`;
  return (
    <div className="mw-risk-gauge" aria-label={`Stop to trim range for ${holding.symbol}`}>
      <div className="mw-risk-gauge__track">
        {levels.supportLow !== null ? (
          <span className="mw-risk-gauge__support" style={{ left: position(levels.supportLow), width: `${((levels.supportHigh - levels.supportLow) / (max - min || 1)) * 100}%` }} />
        ) : null}
        {levels.stop !== null ? <span className="mw-risk-gauge__level is-stop" style={{ left: position(levels.stop) }} title={`Stop ${unitPrice(levels.stop)}`} /> : null}
        {levels.entry !== null ? <span className="mw-risk-gauge__level is-entry" style={{ left: position(levels.entry) }} title={`Avg entry ${unitPrice(levels.entry)}`} /> : null}
        {levels.price !== null ? <span className="mw-risk-gauge__price" style={{ left: position(levels.price) }} title={`Live ${unitPrice(levels.price)}`} /> : null}
        {levels.trim !== null ? <span className="mw-risk-gauge__level is-trim" style={{ left: position(levels.trim) }} title={`Trim ${unitPrice(levels.trim)}`} /> : null}
      </div>
      <div className="mw-risk-gauge__labels"><span>Stop {unitPrice(levels.stop)}</span><span>Avg {unitPrice(holding.average_entry_price ?? holding.cost_basis?.average_price)}</span><span>Trim {unitPrice(levels.trim)}</span></div>
    </div>
  );
}

function PortfolioPulseBar({ holdings, summary, marketContext }) {
  const risk = portfolioRiskSummary(holdings);
  const pnl24h = estimated24hPnl(holdings, summary);
  const regime = marketContext?.market_regime || marketContext?.regime || summary?.market_regime || "Market regime unavailable";
  return (
    <section className="mw-portfolio-pulse" aria-label="Portfolio pulse">
      <article><span>Total portfolio value</span><strong>{money(summary.total_value_usd)}</strong></article>
      <article><span>24h P&amp;L</span><strong className={pnl24h < 0 ? "is-negative" : "is-positive"}>{money(pnl24h)}</strong></article>
      <article><span>Value at risk to stop</span><strong>{money(risk.risk)}</strong><small>Known stop levels only</small></article>
      <article className="mw-portfolio-pulse__regime"><span>Market regime</span><strong>{typeof regime === "string" ? regime : regime.label ?? "Market regime unavailable"}</strong><small>BTC / ETH correlation {finiteOrNull(marketContext?.btc_eth_correlation)?.toFixed(2) ?? "unavailable"}</small></article>
    </section>
  );
}

function PortfolioRiskTable({ holdings, onOpen, focusedSymbol }) {
  const sorted = sortHoldingsByUrgency(holdings);
  return (
    <section className="mw-panel mw-risk-board" aria-label="Holdings urgency table">
      <div className="mw-risk-board__heading"><div><p className="mw-eyebrow">Portfolio command center</p><h2>Holdings by urgency</h2></div><span>Stop → Support → Add → Trim</span></div>
      {sorted.length ? <div className="mw-risk-table-wrap"><table className="mw-risk-table"><thead><tr><th>Holding</th><th>Stop-to-trim range</th><th>State</th><th>Add / dip-buy</th><th>Driver</th><th>Value at risk</th></tr></thead><tbody>
        {sorted.map((holding) => {
          const state = holding.proximity_state || deriveProximityState(holding);
          const risk = portfolioRiskSummary([holding]).risk;
          return <tr key={holding.account_id || holding.symbol} onClick={() => onOpen?.(holding.symbol)} onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onOpen?.(holding.symbol); } }} tabIndex={0} aria-current={focusedSymbol === holding.symbol.toUpperCase() || undefined} className="mw-risk-table__row"><th scope="row"><strong>{holding.symbol}</strong><small>{money(holding.market_value_usd)}</small></th><td><RiskRangeGauge holding={holding} /></td><td><span className={`mw-risk-state is-${state.toLowerCase()}`}>{state.replaceAll("_", " ")}</span><span className={`mw-armed-badge ${normalizeRiskLevels(holding).armed ? "is-armed" : ""}`}>{normalizeRiskLevels(holding).armed ? "Armed" : "Unarmed"}</span></td><td><AddZoneReadout holding={holding} compact /></td><td className="mw-risk-driver">{driverSummary(holding, state)}</td><td>{money(risk)}</td></tr>;
        })}
      </tbody></table></div> : <p className="mw-portfolio-empty-copy">No non-cash holdings are available.</p>}
    </section>
  );
}

function dateTime(value) {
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
          <span className="mw-holding-card__symbol">{holding.symbol}</span>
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

function OpenOrders({ orders }) {
  return (
    <section className="mw-panel mw-portfolio-orders">
      <div className="mw-panel__header">
        <div><h3>Open Orders</h3><span>Read-only reconciliation</span></div>
        <span className="mw-status-chip">{orders.length ? `${orders.length} open` : "None open"}</span>
      </div>
      {orders.length ? (
        <div className="mw-table-shell">
          <table className="mw-table">
            <thead><tr><th>Asset</th><th>Side</th><th>Size</th><th>Limit</th><th>Status</th></tr></thead>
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
                      <td>{unitPrice(order.limit_price)}</td>
                      <td>{order.status}</td>
                    </tr>
                    {hint || intel.context ? (
                      <tr className="mw-order-intel-row">
                        <td colSpan={5}>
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
      ) : <p className="mw-portfolio-empty-copy">No open Coinbase orders were returned for this portfolio.</p>}
    </section>
  );
}

export default function PortfolioModePage() {
  const [portfolio, setPortfolio] = useState(null);
  const [marketContext, setMarketContext] = useState(null);
  const [oauthConnected, setOauthConnected] = useState(false);
  const [state, setState] = useState({ loading: true, error: null });
  const [focusedSymbol, setFocusedSymbol] = useState(() => new URLSearchParams(window.location.search).get("focus")?.trim().toUpperCase() || null);
  const [brief, setBrief] = useState(null);
  const [armedPlans, setArmedPlans] = useState(() => {
    const plans = {};
    for (const key of Object.keys(window.localStorage)) {
      if (!key.startsWith("bhabit.paper_plan.")) continue;
      try {
        const plan = JSON.parse(window.localStorage.getItem(key));
        if (plan?.paper && plan.status === "armed" && plan.action !== "buy") plans[plan.symbol] = plan;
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
    fetchPortfolioMarketContext().then(setMarketContext, () => {});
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
  // refresh can outlast one 20 s wait).
  const servedFromBackground = portfolio?.cache === "background";
  const backgroundRetries = useRef(0);
  useEffect(() => {
    if (!servedFromBackground) {
      backgroundRetries.current = 0;
      return undefined;
    }
    if (backgroundRetries.current >= BACKGROUND_RETRY_LIMIT) return undefined;
    const timer = window.setTimeout(() => {
      backgroundRetries.current += 1;
      load();
    }, BACKGROUND_RETRY_MS);
    return () => window.clearTimeout(timer);
  }, [portfolio, servedFromBackground, load]);

  const rankings = useMemo(() => indexLiveRankings(marketContext), [marketContext]);
  const holdings = Array.isArray(portfolio?.holdings) ? portfolio.holdings : [];
  const cryptoHoldings = holdings.filter((holding) => !holding.is_cash);
  const cashHoldings = holdings.filter((holding) => holding.is_cash);
  const summary = portfolio?.summary || {};
  const intelSummary = portfolio?.intel_summary || null;
  const intelAvailable = Boolean(portfolio?.intel_available);
  const displayedHoldings = cryptoHoldings.map((holding) => {
    const plan = armedPlans[String(holding.symbol || "").toUpperCase()];
    const row = brief?.snapshot?.entries?.find(entry => entry.symbol === holding.symbol);
    const levels = holding.risk_levels ?? holding.levels ?? {};
    return {
      ...holding,
      ...(plan && { armed_plan: plan }),
      proximity_state: (row?.proximity_state ?? holding.proximity_state)?.toUpperCase(),
      risk_levels: row?.available ? {
        ...levels,
        stop: row.stop_trigger ?? levels.stop, trim: row.first_trim ?? levels.trim,
        support_low: row.support_low ?? levels.support_low, support_high: row.support_high ?? levels.support_high,
        hourly_atr: row.atr ?? levels.hourly_atr, support_touches: row.support_touches ?? levels.support_touches,
      } : levels,
    };
  });
  const focusedHolding = displayedHoldings.find((holding) => String(holding.symbol || "").toUpperCase() === focusedSymbol) || null;

  const openHolding = (symbol) => {
    const normalized = String(symbol || "").trim().toUpperCase();
    if (!normalized) return;
    const url = new URL(window.location.href);
    if (focusedSymbol === normalized) return;
    url.searchParams.set("focus", normalized);
    window.history.pushState(window.history.state, "", url);
    setFocusedSymbol(normalized);
  };
  const closeHolding = () => {
    const url = new URL(window.location.href);
    url.searchParams.delete("focus");
    window.history.pushState(window.history.state, "", url);
    setFocusedSymbol(null);
  };

  useEffect(() => {
    const syncFocus = () => setFocusedSymbol(new URLSearchParams(window.location.search).get("focus")?.trim().toUpperCase() || null);
    window.addEventListener("popstate", syncFocus);
    return () => window.removeEventListener("popstate", syncFocus);
  }, []);

  useEffect(() => {
    const onPlan = (event) => {
      const plan = event.detail;
      if (plan?.symbol) setArmedPlans((current) => ({ ...current, [plan.symbol]: plan }));
    };
    window.addEventListener("bhabit:paper-plan", onPlan);
    return () => window.removeEventListener("bhabit:paper-plan", onPlan);
  }, []);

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
    <div className="mw-stack mw-portfolio-mode">
      <section className="mw-panel mw-portfolio-command">
        <div>
          <div className="mw-portfolio-command__eyebrow-row">
            <p className="mw-eyebrow">Private Portfolio Mode</p>
            <span className="mw-status-chip mw-status-chip--accent">View only</span>
            {portfolio?.status === "stale" ? <span className="mw-status-chip">Stale</span> : null}
          </div>
          <h2>Your Coinbase trading cockpit</h2>
          <p>Balances, cost-basis truth, and BHABIT market-condition reads. No trading or transfer action exists in Stage 1.</p>
        </div>
        <div className="mw-portfolio-command__refresh">
          <span>
            Updated {dateTime(portfolio?.updated_at)}
            {servedFromBackground ? " · refreshing in the background" : ""}
          </span>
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

      <HoldingsBriefPanel onBrief={setBrief} />
      <PortfolioPulseBar holdings={displayedHoldings} summary={summary} marketContext={marketContext} />
      <PortfolioRiskTable holdings={displayedHoldings} onOpen={openHolding} focusedSymbol={focusedSymbol} />
      <RecentAlertsControls briefAlerts={brief?.recent_alerts} holdings={displayedHoldings} />
      <CleanZoneRadar />

      <section className="mw-portfolio-summary" aria-label="Portfolio summary">
        <article className="mw-panel mw-portfolio-stat"><span>Cash available</span><strong>{money(summary.cash_value_usd)}</strong><small>{cashHoldings.map((holding) => holding.symbol).join(" · ") || "No cash balance"}</small></article>
        <article className="mw-panel mw-portfolio-stat"><span>Known unrealized P&amp;L</span><strong className={signClass(summary.known_unrealized_pnl_usd)}>{money(summary.known_unrealized_pnl_usd)}</strong><small>Only complete cost basis included</small></article>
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
              <HoldingCard key={holding.account_id || holding.symbol} holding={displayedHoldings.find((row) => row.account_id === holding.account_id) || holding} liveRow={rankings[holding.symbol]} onCostBasisChange={() => load({ force: true })} />
            ))}
          </div>
        ) : <article className="mw-panel mw-portfolio-empty-copy">Coinbase returned no non-cash holdings for this portfolio.</article>}
      </section>

      <OpenOrders orders={Array.isArray(portfolio?.open_orders) ? portfolio.open_orders : []} />

      {focusedHolding ? <PortfolioDeepDiveDrawer key={focusedHolding.symbol} holding={{ ...focusedHolding, portfolio_total_usd: summary.total_value_usd }} onClose={closeHolding} /> : null}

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
    </div>
  );
}
