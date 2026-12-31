import React, { Suspense, lazy, useState, useMemo, useEffect, useCallback, useRef } from 'react';
import { getBrowserTimeZone } from '../utils/browserTimeZone.js';
import { useMarketHeat } from '../hooks/useMarketHeat';
import { useData } from '../context/DataContext';
import { API_ENDPOINTS, fetchData } from '../api';
import { getCoinEvents, isCoinEventActive } from '../utils/coinHistoryCache';
import { getMarketPressure } from '../utils/marketPressure';
import {
  PRIORITY_FADING_MS,
  buildPriorityEvidence,
  buildPriorityItems,
} from '../utils/priorityEngine.js';
import CoinPositioning from './CoinPositioning.jsx';
import { coinbaseBookUrl, coinbaseSpotUrl } from '../utils/coinbaseUrl';
import { tokenIconUrl } from '../utils/tokenIcon.js';
import AlertsTab from './AlertsTab';
import ChartReadPanel from './ChartReadPanel.jsx';
import CoinHeaderStrip, { VERDICT_WORDS } from './CoinHeaderStrip.jsx';
import CoinOutcomeHistory from './CoinOutcomeHistory.jsx';
import PaperExecutionControls from './PaperExecutionControls.jsx';
import RiskLevelsChart from './RiskLevelsChart.jsx';
import { positionWithPlan, riskLevelsForPosition } from '../mvp/positionLevels.js';
import { resolvePosture } from '../mvp/postureResolver.js';
import '../styles/sentiment-popup-advanced.css';

// Only a held coin needs it, so the live board never downloads it.
const PositionPlaybook = lazy(() => import('../mvp/PositionPlaybook.jsx'));

// The Coin Dossier chart opens on the multi-year cycle: PEAK → A → B → C → D → E,
// the accumulation base and the upside targets are the first thing on screen.
export const DEFAULT_CHART_HORIZON = 'cycle';

const REFRESH_MS = 15000;
const COIN_REFRESH_MS = 30000;
const INTEL_REFRESH_MS = 60000;
const TAPE_MIN = 12;

const normalizeTab = (value) => {
  const raw = String(value || '').trim().toLowerCase();
  if (raw === 'alerts' || raw === 'feed' || raw === 'global') return 'coin';
  if (raw === 'levels' || raw === 'risk' || raw === 'sell') return 'levels';
  if (raw === 'intel' || raw === 'sources') return 'intel';
  if (raw === 'playbook' || raw === 'position') return 'playbook';
  return 'coin';
};

const normalizeSymbol = (value) => {
  const raw = String(value || '').trim().toUpperCase();
  if (!raw) return null;
  if (raw.includes('-')) return raw.split('-', 1)[0] || null;
  if (raw.endsWith('USD') && raw.length > 3) return raw.slice(0, -3) || null;
  return raw;
};

const resolveTvSymbol = (sym, exchange = 'auto') => {
  const s = String(sym || '').toUpperCase().replace(/[^A-Z0-9]/g, '');
  const coinbase = s ? `COINBASE:${s}USD` : 'COINBASE:BTCUSD';
  const binance = s ? `BINANCE:${s}USDT` : 'BINANCE:BTCUSDT';

  if (exchange === 'coinbase') return { symbol: coinbase, source: 'coinbase' };
  if (exchange === 'binance') return { symbol: binance, source: 'binance' };

  if (!s) return { symbol: coinbase, source: 'coinbase' };
  if (s === 'BTC' || s === 'ETH') return { symbol: coinbase, source: 'coinbase' };
  if (s.length > 6) return { symbol: binance, source: 'binance' };
  return { symbol: coinbase, source: 'coinbase' };
};

const buildTradingViewEmbedUrl = (tvSymbol) => {
  const params = new URLSearchParams({
    symbol: tvSymbol,
    interval: '15',
    theme: 'dark',
    style: '1',
    timezone: getBrowserTimeZone(),
    withdateranges: '1',
    hide_side_toolbar: '0',
    allow_symbol_change: '1',
  });
  return `https://s.tradingview.com/widgetembed/?${params.toString()}`;
};

const toNumber = (value) => {
  // Number(null) and Number('') are 0, which would print missing data as a real 0.00%.
  if (value === null || value === '') return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
};

const formatPercent = (value) => {
  const n = toNumber(value);
  if (n === null) return 'No data yet';
  const abs = Math.abs(n);
  const digits = abs >= 10 ? 1 : abs >= 1 ? 2 : 3;
  return `${n >= 0 ? '+' : ''}${n.toFixed(digits)}%`;
};

const trendScore = (change1m, change3m, change1h) => {
  let score = 0;
  if (change1m !== null) score += change1m > 0 ? 1 : change1m < 0 ? -1 : 0;
  if (change3m !== null) score += change3m > 0 ? 2 : change3m < 0 ? -2 : 0;
  if (change1h !== null) score += change1h > 0 ? 3 : change1h < 0 ? -3 : 0;
  return score;
};

const trendLabel = (score) => {
  if (score >= 4) return 'Bullish';
  if (score >= 2) return 'Leaning Bullish';
  if (score <= -4) return 'Bearish';
  if (score <= -2) return 'Leaning Bearish';
  return 'Neutral';
};

const toneClass = (value) => {
  const n = toNumber(value);
  if (n === null) return 'neutral';
  if (n > 0) return 'positive';
  if (n < 0) return 'negative';
  return 'neutral';
};

const gaugePosition = (indexValue) => {
  const score = Math.max(0, Math.min(100, Number(indexValue) || 0));
  const angle = 180 - ((score / 100) * 180);
  const radians = (angle * Math.PI) / 180;
  const cx = 100 + 80 * Math.cos(radians);
  const cy = 100 - 80 * Math.sin(radians);
  const offset = 251.2 - (251.2 * score / 100);
  return { cx, cy, offset };
};

const pressureLabel = (indexValue) => {
  const score = Math.max(0, Math.min(100, Number(indexValue) || 0));
  if (score <= 20) return 'Fear';
  if (score <= 40) return 'Cautious';
  if (score <= 60) return 'Neutral';
  if (score <= 80) return 'Risk-On';
  return 'Euphoria';
};

const normalizeTsMs = (value) => {
  if (value === null || value === undefined || value === '') return null;
  if (typeof value === 'number' && Number.isFinite(value)) {
    return value < 1e12 ? value * 1000 : value;
  }
  const n = Number(value);
  if (Number.isFinite(n)) return n < 1e12 ? n * 1000 : n;
  const parsed = Date.parse(String(value));
  return Number.isFinite(parsed) ? parsed : null;
};

const parseCoinInsights = (payload) => {
  const root = payload?.data && typeof payload.data === 'object' ? payload.data : (payload || {});
  return {
    symbol: normalizeSymbol(root.symbol) || null,
    price: toNumber(root.price),
    change1m: toNumber(root.change_1m ?? root.change1m ?? root.metrics?.change_1m ?? root.metrics?.change1m),
    change3m: toNumber(root.change_3m ?? root.change3m ?? root.metrics?.change_3m ?? root.metrics?.change3m),
    change1h: toNumber(root.change_1h ?? root.change1h ?? root.d1h ?? root.metrics?.change_1h ?? root.metrics?.change1h),
    volumeChange1h: toNumber(root.volume_change_1h ?? root.volumeChange1h ?? root.metrics?.volume_change_1h ?? root.metrics?.volumeChange1h),
    tape: Array.isArray(root.tape)
      ? root.tape
      : Array.isArray(root.coin_tape)
        ? root.coin_tape
        : Array.isArray(root.metrics?.tape)
          ? root.metrics.tape
          : Array.isArray(root.samples)
          ? root.samples
            : [],
    updatedAt: root.updated_at ?? root.updatedAt ?? root.timestamp ?? null,
    history: root.history && typeof root.history === 'object' ? root.history : null,
    baselineStatus: root.baseline_status && typeof root.baseline_status === 'object' ? root.baseline_status : null,
    sources: root.sources && typeof root.sources === 'object' ? root.sources : {},
    marketSentiment: root.market_sentiment && typeof root.market_sentiment === 'object' ? root.market_sentiment : null,
  };
};

const clamp = (value, min, max) => {
  const n = Number(value);
  if (!Number.isFinite(n)) return min;
  if (n < min) return min;
  if (n > max) return max;
  return n;
};

const coinScoreLabel = (score) => {
  if (score === null) return 'Warming up';
  if (score <= 35) return 'Cautious';
  if (score <= 65) return 'Neutral';
  return 'Aggressive';
};

const humanTime = (value) => {
  const tsMs = normalizeTsMs(value);
  if (!Number.isFinite(tsMs)) return 'No update yet';
  return new Date(tsMs).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
};

const formatCompactNumber = (value) => {
  const n = toNumber(value);
  if (n === null) return 'No data yet';
  const abs = Math.abs(n);
  if (abs >= 1000) {
    return new Intl.NumberFormat(undefined, {
      notation: 'compact',
      maximumFractionDigits: 1,
    }).format(n);
  }
  return new Intl.NumberFormat(undefined, {
    maximumFractionDigits: 0,
  }).format(Math.round(n));
};

const sentimentLabelFromScore = (score) => {
  const n = toNumber(score);
  if (n === null) return null;
  if (n >= 0.2) return 'Bullish';
  if (n <= -0.2) return 'Bearish';
  return 'Mixed';
};

const sentimentClassFromLabel = (label) => {
  const raw = String(label || '').trim().toLowerCase();
  if (raw.includes('bull')) return 'positive';
  if (raw.includes('bear')) return 'negative';
  return 'neutral';
};

const isProxySocialSource = (source) => {
  const raw = String(source || '').trim().toLowerCase();
  return raw === 'coingecko';
};

const parseSentimentPayload = (value) => {
  if (!value && value !== 0) return null;

  if (typeof value === 'object') {
    const labelRaw = String(value.label || value.sentiment || '').trim();
    const netScore = toNumber(value.net_score ?? value.netScore ?? value.score ?? value.value);
    const bullishPct = toNumber(value.bullish_pct ?? value.bullishPct ?? value.bullish);
    const bearishPct = toNumber(value.bearish_pct ?? value.bearishPct ?? value.bearish);
    const label = labelRaw || sentimentLabelFromScore(netScore) || (bullishPct !== null || bearishPct !== null ? 'Mixed' : null);
    if (!label && netScore === null && bullishPct === null && bearishPct === null) return null;
    return {
      label: label || 'Mixed',
      netScore,
      bullishPct,
      bearishPct,
    };
  }

  const numeric = toNumber(value);
  if (numeric !== null) {
    const normalized = Math.abs(numeric) <= 1
      ? numeric
      : numeric >= 0 && numeric <= 100
        ? ((numeric - 50) / 50)
        : Math.max(-1, Math.min(1, numeric / 100));
    return {
      label: sentimentLabelFromScore(normalized) || 'Mixed',
      netScore: normalized,
      bullishPct: Math.max(0, Math.min(100, Math.round((normalized + 1) * 50))),
      bearishPct: Math.max(0, Math.min(100, Math.round((1 - normalized) * 50))),
    };
  }

  const text = String(value || '').trim();
  if (!text) return null;
  return {
    label: text,
    netScore: null,
    bullishPct: null,
    bearishPct: null,
  };
};

const parseSocialMetrics = (value) => {
  const root = value && typeof value === 'object' ? value : {};
  return {
    socialVolume24h: toNumber(root.social_volume_24h ?? root.socialVolume24h),
    socialEngagement24h: toNumber(root.social_engagement_24h ?? root.socialEngagement24h),
    socialDominance24h: toNumber(root.social_dominance_24h ?? root.socialDominance24h),
    sentiment24h: parseSentimentPayload(root.sentiment_24h ?? root.sentiment24h),
    socialRank: toNumber(root.social_rank ?? root.socialRank),
    socialHeat: toNumber(root.social_heat ?? root.socialHeat),
    socialHeatTrend: String((root.social_heat_trend ?? root.socialHeatTrend) || '').trim().toLowerCase() || null,
    posts60m: toNumber(root.posts_60m ?? root.posts60m),
    posts24h: toNumber(root.posts_24h ?? root.posts24h),
    uniqueAuthors24h: toNumber(root.unique_authors_24h ?? root.uniqueAuthors24h),
    trendingRank: toNumber(root.trending_rank ?? root.trendingRank),
    trendingSource: String(root.trending_source ?? root.trendingSource ?? '').trim() || null,
    source: String(root.source || '').trim().toLowerCase() || null,
    updatedAt: root.updated_at ?? root.updatedAt ?? null,
  };
};

const parseIntel = (payload) => {
  const root = payload && typeof payload === 'object' ? payload : {};
  const eventsRaw = root.events && typeof root.events === 'object' ? root.events : null;
  const newsRaw = root.news && typeof root.news === 'object' ? root.news : null;
  const events = eventsRaw || newsRaw || { status: 'offline', items: [] };
  const news = newsRaw || eventsRaw || { status: 'offline', items: [] };
  const social = root.social && typeof root.social === 'object' ? root.social : { status: 'offline', items: [], metrics: null };
  return {
    symbol: normalizeSymbol(root.symbol) || null,
    status: String(root.status || events.status || social.status || 'offline'),
    coinId: root.coin_id || null,
    events: {
      status: String(events.status || 'offline'),
      items: Array.isArray(events.items) ? events.items : [],
    },
    news: {
      status: String(news.status || 'offline'),
      items: Array.isArray(news.items) ? news.items : [],
    },
    social: {
      status: String(social.status || 'offline'),
      items: Array.isArray(social.items) ? social.items : [],
      metrics: parseSocialMetrics(social.metrics),
    },
    providers: Array.isArray(root.providers) ? root.providers : [],
    ts: root.ts || null,
  };
};

const horizonTone = (value) => {
  const n = toNumber(value);
  if (n === null) return 'neutral';
  if (n > 0) return 'positive';
  if (n < 0) return 'negative';
  return 'neutral';
};

const SupportRail = ({ items = [] }) => {
  const visible = Array.isArray(items) ? items.filter((item) => item && item.value) : [];
  if (!visible.length) return null;

  return (
    <div className="cp-support-rail">
      {visible.map((item) => (
        <article key={item.label} className={`cp-support-pill cp-support-pill--${item.tone || "neutral"}`}>
          <span className="cp-support-pill__label">{item.label}</span>
          <strong className="cp-support-pill__value">{item.value}</strong>
          {item.sub ? <span className="cp-support-pill__sub">{item.sub}</span> : null}
        </article>
      ))}
    </div>
  );
};

const symbolFromAlert = (alert) => {
  const raw = String(alert?.symbol || alert?.product_id || '').toUpperCase();
  if (!raw) return null;
  if (raw.includes('-')) return raw.split('-', 1)[0] || null;
  return raw;
};

const alertTsMs = (alert) => {
  return (
    (Number.isFinite(alert?.event_ts_ms) && alert.event_ts_ms) ||
    (Number.isFinite(alert?.ts_ms) && alert.ts_ms) ||
    normalizeTsMs(alert?.event_ts) ||
    normalizeTsMs(alert?.ts) ||
    0
  );
};

const alertIdentity = (alert) => {
  if (alert?.id != null) return String(alert.id);
  if (alert?.alert_id != null) return String(alert.alert_id);
  const symbol = symbolFromAlert(alert) || '';
  const type = String(alert?.type_key || alert?.type || '').toLowerCase();
  return `${symbol}:${type}:${alertTsMs(alert)}`;
};

// Returns true if the alert is still within its active window.
// Prefers backend `expires_at`/`ttl_seconds`; legacy rows use the existing
// backend-aligned five-minute fallback shared with the browser cache.
export const isAlertStillActive = (alert, nowMs) => isCoinEventActive(alert, nowMs);

// Pure, exported for testing. All present-tense signal flags require active
// evidence, including momentum and squeeze families.
export const computeSignalFlags = (coinAlerts, nowMs) => {
  const recent = Array.isArray(coinAlerts) ? coinAlerts.slice(0, 12) : [];
  const activeTypes = recent
    .filter((alert) => isAlertStillActive(alert, nowMs))
    .map((alert) => String(alert?.type_key || alert?.type || '').toLowerCase());
  return {
    hasReversal:   activeTypes.some((t) => t.includes('reversal') || t.includes('trend_break')),
    hasFakeout:    activeTypes.some((t) => t.includes('fakeout')),
    hasSqueeze:    activeTypes.some((t) => t.includes('squeeze') || t.includes('volatility_expansion')),
    hasExhaustion: activeTypes.some((t) => t.includes('exhaustion')),
    hasMomentum:   activeTypes.some((t) => t.includes('moonshot') || t.includes('breakout') || t.includes('coin_fomo')),
  };
};

export const computeBreakoutState = (coinAlerts, nowMs) => {
  const top = Array.isArray(coinAlerts)
    ? coinAlerts.find((alert) => isAlertStillActive(alert, nowMs))
    : null;
  if (!top) return 'No breakout';
  const type = String(top.type_key || top.type || '').toLowerCase();
  if (type.includes('moonshot') || type.includes('breakout')) return 'Breakout Up';
  if (type.includes('crater') || type.includes('dump')) return 'Breakout Down';
  return 'No breakout';
};

// Returns the most specific blocker message for an active risk flag,
// or null if no hard risk is present. `reversalRiskCurrent` is a boolean
// pre-computed by `isReversalRiskCurrent` — do not pass the raw stateLabel.
export const computeRiskBlocker = (signalFlags, reversalRiskCurrent) => {
  if (signalFlags?.hasFakeout)    return 'A recent fakeout warning is still active.';
  if (signalFlags?.hasReversal)   return 'Reversal risk is still active.';
  if (signalFlags?.hasExhaustion) return 'An exhaustion warning is still active.';
  if (reversalRiskCurrent)        return 'Reversal risk pattern is still active.';
  return null;
};

// Returns true only when the Event Evolution Reversal Risk state is still being
// actively confirmed. Uses `noConfirmMs` — the same field and threshold
// (`PRIORITY_FADING_MS`) the system already uses to classify entries as 'Fading'.
// A genuinely current Reversal Risk (noConfirmMs < 3.5 min) remains a hard veto;
// a stale one that persists only due to score-decay does not.
export const isReversalRiskCurrent = (coinPriorityEntry) => {
  if (coinPriorityEntry?.stateLabel !== 'Reversal Risk') return false;
  return (coinPriorityEntry?.noConfirmMs ?? Infinity) < PRIORITY_FADING_MS;
};

// The board badge and this popup read the same live rankings, but the per-coin
// insights that gate `metricsReady` load separately. Without consulting the
// live ranking while warming, an empty supports list renders "Nothing
// meaningful is confirming the setup yet." on a row the board is
// simultaneously badging "Tape confirmed" from the very same data.
export const buildWarmingSupports = (coinLiveRanking) => {
  const score = Number(coinLiveRanking?.live_score);
  if (!Number.isFinite(score) || score < 65) return [];
  return [`Live tape strength is ${score}/100.`];
};

// Headline for the WAIT posture. At score >= 65 the board badges the same coin
// "Tape confirmed", so "no clean setup is active" would read as a flat
// contradiction; name the narrower thing that is actually true instead.
export const resolveWaitHeadline = ({ breakoutUp, score, fading = false }) => {
  if (fading) return 'The earlier push has lost steam.';
  if (breakoutUp) return 'Breakout detected, but confirmation is incomplete.';
  if (Number(score) >= 65)
    return 'Tape strength is notable, but the multi-factor setup is not aligned yet.';
  return 'No clean setup is active right now.';
};

// Pure posture decision table. Returns the label and tone for the current coin
// setup. Callers must handle the `metricsReady` guard separately.
export const computePostureLabel = ({
  score, alignmentLabel, volumeConfirms, persistenceGood, breadthUp,
  historyWeak, hardRisk, breakoutUp, change1m, change3m, canonicalState,
}) => {
  const alignedUp   = alignmentLabel === 'Aligned Up';
  const alignedDown = alignmentLabel === 'Aligned Down';
  const canonicalWeak = canonicalState === 'Fading' || canonicalState === 'Fragile';
  // Both short-term timeframes must be positive for the early gate.
  const shortTermUp = change1m != null && change1m > 0 && change3m != null && change3m > 0;

  if (hardRisk || alignedDown || score < 42)
    return 'STAY CLEAR';
  if (canonicalWeak)
    return 'WAIT';
  if (score >= 70 && alignedUp && volumeConfirms && persistenceGood && breadthUp >= 0.45 && !historyWeak)
    return 'STRONG SETUP';
  if (score >= 60 && volumeConfirms && alignedUp)
    return 'WATCH CLOSE';
  if (score >= 55 && shortTermUp && volumeConfirms && breakoutUp)
    return 'EARLY SETUP';
  return 'WAIT';
};

const POSITIVE_READS = ['STRONG SETUP', 'WATCH CLOSE', 'EARLY SETUP'];

const sentences = (parts) => parts.filter(Boolean)
  .map((part) => `${part.charAt(0).toUpperCase()}${part.slice(1)}.`).join(' ');

// The one read of a coin: whether this is a place to buy it now. Everything the
// window says about that comes from here, so no two parts can disagree.
export const buildCoinRead = ({
  ready, loading = false, ranking = null, change1m = null, change3m = null, volumeChange1h = null,
  alignmentLabel, volumeConfirms = false, persistenceStreak = null, priorityState = null,
  reversalRiskCurrent = false, signalFlags = {}, breakoutState = 'No breakout', breadthRead = null,
  historyLabel = null, planSignal = null,
}) => {
  if (!ready) {
    return {
      label: loading ? 'CHECKING' : 'WAIT',
      tone: 'neutral',
      headline: loading ? 'Reading the live prices.' : 'Not enough live price history yet.',
      supports: buildWarmingSupports(ranking),
      blockers: ['The short-term windows are still filling.'],
      nextLabel: 'What would change it',
      upgrade: loading ? null : 'Check again after the next few live updates.',
      invalidation: null,
      history: null,
    };
  }

  const score = Number(ranking?.live_score ?? 50);
  const evidence = Number(ranking?.data_quality ?? 0);
  const observedInputs = Number(ranking?.observed_inputs ?? Math.round(evidence * 6 / 100));
  const expectedInputs = Number(ranking?.expected_inputs || 6);
  const breadthUp = breadthRead?.value ?? null;
  const alignedUp = alignmentLabel === 'Aligned Up';
  const alignedDown = alignmentLabel === 'Aligned Down';
  const weakening = ['Fragile', 'Fading'].includes(priorityState);
  const fading = weakening || priorityState === 'Reversal Risk';
  const persistenceGood = ['Dominant', 'Persistent'].includes(priorityState) || persistenceStreak >= 3;
  const persistenceWeak = weakening || !persistenceGood;
  const breakoutUp = breakoutState === 'Breakout Up' || Boolean(signalFlags.hasMomentum);
  const hardRisk = Boolean(signalFlags.hasFakeout || signalFlags.hasReversal || reversalRiskCurrent);
  const turnedDown = (change3m ?? 0) < 0;
  const buyingVolume = volumeConfirms && (change3m ?? 0) > 0;
  const liveReasons = Array.isArray(ranking?.live_reasons) ? ranking.live_reasons : [];
  const says = (pattern) => liveReasons.some((reason) => pattern.test(reason));
  // The feed flags a coin leaving the market in either direction (live_ranking.py).
  const apart = says(/breaking away/i) ? Math.sign(change3m || change1m || 0) : 0;
  const planSaysProtect = planSignal?.tone === 'negative';
  const historyPct = Number(String(historyLabel || '').match(/(\d+(?:\.\d+)?)%/)?.[1] ?? NaN);
  const historyWeak = Number.isFinite(historyPct) && historyPct < 35;

  const called = computePostureLabel({
    score, alignmentLabel, volumeConfirms, persistenceGood, breadthUp,
    historyWeak, hardRisk, breakoutUp, change1m, change3m, canonicalState: priorityState,
  });
  // The levels under the chart can say "Protect now"; the read must not say buy beside it.
  const vetoed = planSaysProtect && POSITIVE_READS.includes(called);
  const label = vetoed ? 'WAIT' : called;
  const positive = POSITIVE_READS.includes(label);

  const tapeIsUp = (change3m ?? 0) * 0.6 + (change1m ?? 0) * 0.4 >= 0.15;
  let headline;
  if (label === 'STAY CLEAR') {
    const warning = signalFlags.hasFakeout ? 'A fakeout warning is on' : 'A reversal warning is on';
    headline = hardRisk ? `${warning}${tapeIsUp ? ', even though the price is ticking up' : ''}.`
      : alignedDown ? 'The price is falling on every live timeframe.'
      : `Strength is weak: ${score} out of 100.`;
  } else if (planSaysProtect) {
    headline = `${vetoed ? 'It was lining up, but the' : 'The'} risk plan says “${planSignal.label}”.`;
  } else if (positive && signalFlags.hasExhaustion) {
    headline = 'It is moving up, but an exhaustion warning is on.';
  } else if (label === 'STRONG SETUP') {
    headline = 'Price, volume and follow-through agree.';
  } else if (label === 'WATCH CLOSE') {
    headline = 'The setup is improving, but still needs a clean hold.';
  } else if (label === 'EARLY SETUP') {
    headline = alignedUp
      ? 'A breakout is starting. It needs more confirmation.'
      : 'A breakout is starting before the 1h view has turned up.';
  } else {
    headline = resolveWaitHeadline({ breakoutUp, score, fading: fading || (breakoutUp && turnedDown) });
  }

  const supports = [];
  if (breakoutUp && !fading && !turnedDown) supports.push('A breakout signal is active.');
  if (buyingVolume) supports.push('Volume is supporting the move.');
  if (alignedUp) supports.push('The short timeframes agree upward.');
  if (score >= 65) supports.push(`Live strength is ${score}/100.`);
  if (says(/spot buying/i) && !turnedDown) supports.push('Real spot buying is present.');
  if (apart > 0) supports.push('It is outperforming the wider market.');

  // Warnings lead, so the four-line limit never drops one.
  const blockers = [];
  const riskBlocker = computeRiskBlocker(signalFlags, reversalRiskCurrent);
  if (riskBlocker) blockers.push(riskBlocker);
  if (planSaysProtect) blockers.push(`The risk plan says “${planSignal.label}”.`);
  if (alignedDown) blockers.push('Short-term direction is still down.');
  if (alignmentLabel === 'Mixed') blockers.push('The 1m, 3m, and 1h views do not agree.');
  if (apart < 0) blockers.push('It is falling on its own, apart from the wider market.');
  if (breakoutUp && (weakening || turnedDown)) blockers.push('An earlier breakout is losing steam.');
  if (turnedDown && volumeChange1h >= 10) blockers.push('Volume is rising while it falls.');
  else if (!buyingVolume) blockers.push('Volume has not confirmed a move up.');
  if (persistenceWeak && label !== 'STAY CLEAR') blockers.push('The move has not held its rank yet.');
  if (breadthRead?.blocker) blockers.push(breadthRead.blocker);
  if (historyWeak) blockers.push(`Comparable signals only worked ${historyPct}% of the time.`);
  if (evidence > 0 && evidence < 50) blockers.push(`Only ${observedInputs}/${expectedInputs} live inputs are available.`);

  // What is still missing for a better read, matching the rules above.
  let nextLabel = 'What would change it';
  let needs;
  if (label === 'STAY CLEAR') {
    needs = [
      hardRisk && 'the warning has to clear',
      alignedDown && 'the price has to stop falling',
      score < 42 && `strength has to reach 42 (now ${score})`,
    ];
  } else if (label === 'WAIT') {
    needs = [
      planSaysProtect && `the “${planSignal.label}” warning has to clear`,
      fading && 'the move has to pick up again',
      !alignedUp && '1m, 3m and 1h have to be up together',
      !buyingVolume && 'volume has to rise with the price',
      score < 60 && `strength has to reach 60 (now ${score})`,
    ];
  } else if (label === 'EARLY SETUP') {
    nextLabel = 'What would make it stronger';
    needs = [
      !alignedUp && 'the 1h view has to turn up and hold',
      score < 60 && `strength has to reach 60 (now ${score})`,
    ];
  } else if (label === 'WATCH CLOSE') {
    nextLabel = 'What would make it stronger';
    needs = [
      score < 70 && `strength has to reach 70 (now ${score})`,
      !persistenceGood && 'it has to hold its rank',
      !(breadthUp >= 0.45) && 'the wider market has to help',
    ];
  } else {
    nextLabel = 'How to act';
    needs = ['buy a pullback or a fresh hold, not a sudden jump'];
  }

  return {
    label,
    tone: label === 'STAY CLEAR' ? 'negative' : positive ? 'positive' : 'neutral',
    headline,
    supports: supports.slice(0, 3),
    blockers: blockers.slice(0, 4),
    nextLabel,
    upgrade: sentences(needs) || 'It has to hold through the next updates.',
    invalidation: !positive ? null
      : breakoutUp ? 'Stop trusting it if the breakout fails, volume fades, or the rank drops sharply.'
      : 'Stop trusting it if the 1m and 3m moves turn down.',
    history: historyLabel,
  };
};

export const computeBreadthRead = (marketPressure) => {
  const raw = marketPressure?.breadth_up;
  const value = raw === null || raw === undefined || raw === '' ? null : Number(raw);
  if (!Number.isFinite(value)) {
    return {
      available: false,
      value: null,
      status: 'Unavailable',
      tone: 'neutral',
      inline: 'breadth unavailable',
      hero: null,
      badge: null,
      blocker: 'Market breadth is unavailable.',
      risk: 'broad tape support is unavailable',
    };
  }
  if (value >= 0.56) {
    return {
      available: true,
      value,
      status: 'Supportive',
      tone: 'positive',
      inline: 'breadth supports upside',
      hero: 'breadth supportive',
      badge: null,
      blocker: null,
      risk: null,
    };
  }
  if (value <= 0.44) {
    return {
      available: true,
      value,
      status: 'Hostile',
      tone: 'negative',
      inline: 'breadth is hostile',
      hero: 'breadth weak',
      badge: 'BREADTH WEAK',
      blocker: 'Most of the market is not helping it.',
      risk: 'broad tape support is weak',
    };
  }
  return {
    available: true,
    value,
    status: 'Mixed',
    tone: 'neutral',
    inline: 'breadth is mixed',
    hero: null,
    badge: null,
    blocker: null,
    risk: null,
  };
};

// Reports whether the external intel feed answered — nothing more. The previous
// wording ("Trust level: High/Medium/Low") named a data-availability signal as
// if it graded how much the read could be trusted, which is the same defect
// `e684ab52` removed from Market Mood's freshness readout.
export const computeFeedStatus = (coinIntel, coinIntelError) => {
  if (coinIntelError) return { value: 'Degraded', tone: 'negative' };
  if (coinIntel?.status === 'live') return { value: 'Live', tone: 'positive' };
  return { value: 'Cached', tone: 'neutral' };
};

const parseEventNumber = (value) => {
  if (value === '' || value === null || value === undefined) return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
};

const buildLaunchEventContext = (launchContext) => {
  const raw = launchContext && typeof launchContext === 'object' ? launchContext : null;
  if (!raw) return null;

  const alert = raw.alert && typeof raw.alert === 'object' ? raw.alert : null;
  const direct = raw.event_context && typeof raw.event_context === 'object' ? raw.event_context : null;
  const source = direct || alert || raw;
  if (!source || typeof source !== 'object') return null;

  const evidence = source.evidence && typeof source.evidence === 'object'
    ? source.evidence
    : {};
  const typeKey = String(source.type_key || source.type || '').trim().toUpperCase();
  const window = String(evidence.window || source.window || '').trim();
  const price = parseEventNumber(evidence.price ?? source.price ?? null);
  const pct = parseEventNumber(evidence.pct ?? source.pct ?? null);

  const normalized = {};
  if (typeKey) normalized.type_key = typeKey;

  const normalizedEvidence = {};
  if (window) normalizedEvidence.window = window;
  if (price !== null) normalizedEvidence.price = price;
  if (pct !== null) normalizedEvidence.pct = pct;

  if (Object.keys(normalizedEvidence).length > 0) {
    normalized.evidence = normalizedEvidence;
  }

  return Object.keys(normalized).length > 0 ? normalized : null;
};

const buildAlertBanner = (launchContext) => {
  if (!launchContext || launchContext.source !== 'alerts_center') return null;
  const alert = launchContext.alert;
  if (!alert || typeof alert !== 'object') return null;

  const typeKey = String(alert.type_key || alert.type || '').trim().toUpperCase();
  if (!typeKey) return null;

  const evidence = alert.evidence && typeof alert.evidence === 'object' ? alert.evidence : {};
  const price = parseEventNumber(evidence.price ?? alert.price ?? null);
  const alertWindow = String(evidence.window || alert.window || '').trim();
  const theRead = alert.the_read && typeof alert.the_read === 'object' ? alert.the_read : null;

  const locationParts = [];
  if (alertWindow && price !== null) locationParts.push(`${alertWindow} near $${price}`);
  else if (alertWindow) locationParts.push(`${alertWindow} window`);
  else if (price !== null) locationParts.push(`near $${price}`);

  const headline = locationParts.length
    ? `${typeKey} · ${locationParts[0]}`
    : typeKey;

  const watchLine = theRead?.summary
    || (price !== null ? `Watch whether $${price} holds with continued activity.` : 'Watch for confirmation or rejection of this level.');

  return { headline, watchLine, tone: theRead?.tone || 'neutral' };
};

const formatPlanPrice = (value) => {
  const n = toNumber(value);
  if (n === null) return '—';
  const digits = n >= 1000 ? 2 : n >= 1 ? 4 : n >= 0.01 ? 6 : 8;
  return `$${n.toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: digits })}`;
};

const planOutcomeLabel = (value) => ({
  target_first: 'Target first',
  stop_first: 'Stop first',
  expired: 'No boundary in 24h',
}[value] || 'Still open');

export function RiskLevelsPanel({ data, loading, error, compact = false, onOpen, waveAnalysis = null }) {
  if (loading && !data) {
    return <div className="risk-levels-loading">Building risk levels from completed candles…</div>;
  }
  if (error) {
    return <div className="risk-levels-empty">Risk levels are temporarily unavailable.</div>;
  }
  const plan = data?.plan;
  const history = data?.history;
  if (!plan?.available) {
    return (
      <div className="risk-levels-empty">
        {plan?.reason || 'The candle structure is still warming. No stop level will be invented.'}
      </div>
    );
  }

  const stop = plan.stop || {};
  const profit = plan.profit || {};
  const structure = plan.market_structure || {};
  const supportZone = plan.support_zone || {};
  const topSignal = plan.top_signal || {};
  const outcomes = history?.outcomes || {};

  if (compact) {
    // One tight row: the four order-placing prices and the way into the full
    // plan. A real top/exit warning keeps its label and advice; "no top
    // signal" takes no space.
    const warning = topSignal.tone && topSignal.tone !== 'neutral' && topSignal.label;
    return (
      <section className={`risk-levels-compact risk-levels-compact--row risk-levels-compact--${topSignal.tone || 'neutral'}`} aria-label="Sell-side intelligence" data-testid="risk-levels-compact">
        <div className="risk-levels-compact__row">
          <div className="risk-levels-compact__grid">
            <div><span>Stop trigger</span><strong>{formatPlanPrice(stop.trigger_price)}</strong></div>
            <div><span>Sell limit (uncalibrated)</span><strong>{formatPlanPrice(stop.limit_price)}</strong></div>
            <div><span>Support fails</span><strong>{formatPlanPrice(stop.invalidation_price)}</strong></div>
            <div><span>First trim</span><strong>{formatPlanPrice(profit.first_trim_price)}</strong></div>
          </div>
          <button type="button" className="risk-levels-compact__open" onClick={onOpen}>Open risk levels</button>
        </div>
        {stop.note ? <p className="risk-levels-compact__warning">{stop.note}</p> : null}
        {warning ? (
          <p className="risk-levels-compact__warning"><strong>{topSignal.label}.</strong> {topSignal.action}</p>
        ) : null}
      </section>
    );
  }

  return (
    <div className="risk-levels">
      <section className={`risk-levels-hero risk-levels-hero--${topSignal.tone || 'neutral'}`}>
        <div>
          <span className="risk-levels-eyebrow">Top / exit signal</span>
          <h2>{topSignal.label || 'No top signal'}</h2>
          <p>{topSignal.action}</p>
        </div>
        <div className="risk-levels-score">
          <span>Risk flags</span>
          <strong>{topSignal.score ?? 0}/10</strong>
        </div>
      </section>

      <RiskLevelsChart key={plan.product_id} plan={plan} waveAnalysis={waveAnalysis} />

      <section className="risk-levels-grid" aria-label="Suggested risk levels">
        <article className="risk-level-card risk-level-card--stop">
          <span>Stop trigger</span>
          <strong>{formatPlanPrice(stop.trigger_price)}</strong>
          <small>{stop.distance_pct == null && stop.note ? stop.note : `${formatPercent(stop.distance_pct)} from now · ${stop.risk_band || 'structural'} risk`}</small>
        </article>
        <article className="risk-level-card risk-level-card--limit">
          <span>Sell limit (uncalibrated)</span>
          <strong>{formatPlanPrice(stop.limit_price)}</strong>
          <small>Legacy ATR placeholder after the trigger; not a liquidity or slippage estimate</small>
        </article>
        <article className="risk-level-card">
          <span>Structure invalidates</span>
          <strong>{formatPlanPrice(stop.invalidation_price)}</strong>
          <small>Recent support; an hourly close below weakens the setup</small>
        </article>
        <article className="risk-level-card risk-level-card--target">
          <span>First trim area</span>
          <strong>{formatPlanPrice(profit.first_trim_price)}</strong>
          <small>
            {profit.reward_risk_ratio != null
              ? `${profit.reward_risk_ratio.toFixed(2)}R · ${formatPercent(profit.reward_pct)}`
              : 'No overhead resistance inside the measured range'}
          </small>
        </article>
      </section>

      <section className="risk-levels-explain">
        <article>
          <h3>Why the stop goes there</h3>
          <ul>{(stop.why || []).map((reason) => <li key={reason}>{reason}</li>)}</ul>
          {stop.note ? <div className="risk-levels-warning">{stop.note}</div> : null}
          <div className="risk-levels-warning">{stop.execution_warning}</div>
        </article>
        <article>
          <h3>Support / re-entry watch</h3>
          <div className="risk-levels-zone">
            {formatPlanPrice(supportZone.low)} – {formatPlanPrice(supportZone.high)}
          </div>
          <p>{supportZone.why}</p>
          <dl>
            <div><dt>Resistance</dt><dd>{formatPlanPrice(structure.resistance)}</dd></div>
            <div><dt>ATR</dt><dd>{formatPlanPrice(structure.atr)}</dd></div>
            <div><dt>Range position</dt><dd>{structure.range_position_pct ?? '—'}%</dd></div>
            <div><dt>Window</dt><dd>{structure.window_hours ?? '—'}h</dd></div>
          </dl>
        </article>
      </section>

      <section className="risk-levels-reasons">
        <h3>Why the top signal says “{topSignal.label}”</h3>
        <ul>{(topSignal.reasons || []).map((reason) => <li key={reason}>{reason}</li>)}</ul>
      </section>

      <section className="risk-history">
        <div className="risk-history__head">
          <div>
            <span>Level history</span>
            <strong>{history?.total_plans || 0} recorded plans</strong>
          </div>
          <p>{history?.disclosure}</p>
        </div>
        <div className="risk-history__counts">
          <div><span>Target first</span><strong>{outcomes.target_first || 0}</strong></div>
          <div><span>Stop first</span><strong>{outcomes.stop_first || 0}</strong></div>
          <div><span>No boundary</span><strong>{outcomes.expired || 0}</strong></div>
          <div><span>Still open</span><strong>{history?.open_plans || 0}</strong></div>
        </div>
        {(history?.history || []).length ? (
          <div className="risk-history__rows">
            {history.history.slice(0, 8).map((row) => (
              <div className="risk-history__row" key={row.plan_id}>
                <span>{new Date(row.created_ts * 1000).toLocaleString()}</span>
                <strong data-outcome={row.outcome || 'open'}>{planOutcomeLabel(row.outcome)}</strong>
                <span>{formatPlanPrice(row.start_price)} → {formatPlanPrice(row.last_price)}</span>
              </div>
            ))}
          </div>
        ) : (
          <div className="risk-levels-empty">This is the first recorded plan for this coin. Live prices will grade it forward.</div>
        )}
      </section>

      <p className="risk-levels-disclosure">{plan.methodology?.disclosure}</p>
    </div>
  );
}

// ---------------------------------------------------------------------------

const SentimentPopupAdvanced = ({ isOpen, onClose, symbol, defaultTab = 'coin', launchContext = null, position = null }) => {
  const {
    error,
    refresh,
    pipelineStatus,
  } = useMarketHeat();
  const {
    activeAlerts = [],
    alertsRecent = [],
    connectionStatus = 'STALE',
    staleSeconds = null,
    lastFetchTs = null,
    marketPressure: market_pressure = null,
    gainers_1m = [],
    gainers_3m = [],
    losers_3m = [],
    liveRankings = [],
  } = useData() || {};

  const [activeTab, setActiveTab] = useState(normalizeTab(defaultTab));
  const [chartExchange, setChartExchange] = useState('auto');
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [refreshCount, setRefreshCount] = useState(0);

  const [coinInsights, setCoinInsights] = useState(null);
  const [coinInsightsLoading, setCoinInsightsLoading] = useState(false);
  const [coinInsightsError, setCoinInsightsError] = useState(null);

  const [coinIntel, setCoinIntel] = useState(null);
  const [coinIntelLoading, setCoinIntelLoading] = useState(false);
  const [coinIntelError, setCoinIntelError] = useState(null);

  const [coinPositioning, setCoinPositioning] = useState(null);
  const [coinPositioningLoading, setCoinPositioningLoading] = useState(false);

  // One chart read per time horizon, kept so switching back is instant. The
  // dossier opens on the multi-year cycle, the most informative structural
  // view; the swing read loads alongside it for the header strip and levels.
  const [chartHorizon, setChartHorizon] = useState(DEFAULT_CHART_HORIZON);
  const [chartReads, setChartReads] = useState({});
  const [chartErrors, setChartErrors] = useState({});
  const chartCacheRef = useRef({});
  const chartInflightRef = useRef(new Set());
  const chartGenerationRef = useRef(0);
  const chartReadLoading = Boolean(isOpen && normalizeSymbol(symbol))
    && !(chartHorizon in chartReads) && !chartErrors[chartHorizon];
  const chartReadError = chartErrors[chartHorizon] || null;
  const chartRead = chartReads[chartHorizon] || null;
  // While another view loads, the panel keeps showing the last read (dimmed).
  const lastChartReadRef = useRef(null);
  if (chartRead) lastChartReadRef.current = chartRead;
  const chartReadShown = chartRead || (chartReadLoading ? lastChartReadRef.current : null);
  // Risk Levels draws on 1h candles, so it always uses the swing (1h) read.
  const swingChartRead = chartReads.swing || null;

  const [ownRiskLevels, setRiskLevels] = useState(null);
  // A held coin shows its portfolio row's levels everywhere in this sheet.
  const riskLevels = useMemo(() => riskLevelsForPosition(ownRiskLevels, position, coinInsights?.price), [ownRiskLevels, position, coinInsights?.price]);
  const [riskLevelsLoading, setRiskLevelsLoading] = useState(false);
  const [riskLevelsError, setRiskLevelsError] = useState(null);

  const coinSymbol = useMemo(() => normalizeSymbol(symbol), [symbol]);
  // From the portfolio, open the book this coin's own orders rest on.
  const fromPortfolio = Boolean(position) || launchContext?.source === 'portfolio';
  const coinbaseTradeUrl = useMemo(
    () => (fromPortfolio ? coinbaseBookUrl(coinSymbol, position?.open_orders) : coinbaseSpotUrl({ symbol: coinSymbol })),
    [coinSymbol, fromPortfolio, position]
  );
  const coinLiveRanking = useMemo(
    () => (Array.isArray(liveRankings)
      ? liveRankings.find((row) => normalizeSymbol(row?.symbol || row?.product_id) === coinSymbol) || null
      : null),
    [liveRankings, coinSymbol]
  );
  const chartEventContext = useMemo(
    () => buildLaunchEventContext(launchContext),
    [launchContext]
  );
  const alertBanner = useMemo(
    () => buildAlertBanner(launchContext),
    [launchContext]
  );

  useEffect(() => {
    if (isOpen) setActiveTab(normalizeTab(defaultTab));
  }, [isOpen, defaultTab]);

  useEffect(() => {
    const onEsc = (evt) => {
      if (evt.key === 'Escape' && isOpen) onClose();
    };
    if (isOpen) {
      document.addEventListener('keydown', onEsc);
      document.body.style.overflow = 'hidden';
    }
    return () => {
      document.removeEventListener('keydown', onEsc);
      document.body.style.overflow = '';
    };
  }, [isOpen, onClose]);

  useEffect(() => {
    if (!isOpen || !coinSymbol) {
      setCoinPositioning(null);
      return undefined;
    }
    let cancelled = false;
    setCoinPositioningLoading(true);
    const change = coinLiveRanking?.price_change_percentage_24h;
    const suffix = Number.isFinite(change) ? `?change_24h_pct=${change}` : '';
    fetchData(`/api/positioning/${encodeURIComponent(coinSymbol)}${suffix}`)
      .then((p) => { if (!cancelled) setCoinPositioning(p); })
      .catch(() => { if (!cancelled) setCoinPositioning(null); })
      .finally(() => { if (!cancelled) setCoinPositioningLoading(false); });
    return () => { cancelled = true; };
  }, [isOpen, coinSymbol, coinLiveRanking]);

  // Fetch one horizon's read unless it is cached or already on its way. A
  // response for a coin the modal has since left is dropped by generation, not
  // by the horizon switch, so switching views never strands a request.
  const loadChartHorizon = useCallback((horizon) => {
    if (!isOpen || !coinSymbol) return;
    if (horizon in chartCacheRef.current || chartInflightRef.current.has(horizon)) return;
    const generation = chartGenerationRef.current;
    const inflight = chartInflightRef.current;
    inflight.add(horizon);
    setChartErrors((errors) => {
      if (!errors[horizon]) return errors;
      const next = { ...errors };
      delete next[horizon];
      return next;
    });
    const endpoint = API_ENDPOINTS.chartRead
      ? API_ENDPOINTS.chartRead(coinSymbol, chartEventContext, horizon)
      : `/api/chart-read/${encodeURIComponent(coinSymbol)}${horizon === 'swing' ? '' : `?horizon=${horizon}`}`;
    fetchData(endpoint)
      .then((read) => {
        if (generation !== chartGenerationRef.current) return;
        chartCacheRef.current = { ...chartCacheRef.current, [horizon]: read };
        setChartReads(chartCacheRef.current);
      })
      .catch(() => {
        if (generation !== chartGenerationRef.current) return;
        setChartErrors((errors) => ({ ...errors, [horizon]: 'unavailable' }));
      })
      .finally(() => { inflight.delete(horizon); });
  }, [isOpen, coinSymbol, chartEventContext]);

  useEffect(() => {
    // A different coin starts again from the default view with nothing cached.
    chartGenerationRef.current += 1;
    chartCacheRef.current = {};
    chartInflightRef.current = new Set();
    lastChartReadRef.current = null;
    setChartReads({});
    setChartErrors({});
    setChartHorizon(DEFAULT_CHART_HORIZON);
  }, [isOpen, coinSymbol, chartEventContext]);

  useEffect(() => {
    // The view on screen first, then the swing read (header strip, risk levels,
    // paper ticket) and the cycle read (multi-year levels on every view).
    loadChartHorizon(chartHorizon);
    loadChartHorizon('swing');
    loadChartHorizon('cycle');
  }, [chartHorizon, loadChartHorizon]);

  const loadCoinInsights = useCallback(async ({ silent = false } = {}) => {
    if (!coinSymbol || !isOpen) {
      setCoinInsights(null);
      setCoinInsightsError(null);
      return null;
    }
    if (!silent) setCoinInsightsLoading(true);
    try {
      const endpoint = API_ENDPOINTS.insights
        ? API_ENDPOINTS.insights(coinSymbol)
        : `/api/insights/${encodeURIComponent(coinSymbol)}`;
      const payload = await fetchData(endpoint);
      const parsed = parseCoinInsights(payload);
      setCoinInsights(parsed);
      setCoinInsightsError(null);
      return parsed;
    } catch (err) {
      setCoinInsightsError(String(err?.message || err || 'Failed to load coin pressure'));
      return null;
    } finally {
      if (!silent) setCoinInsightsLoading(false);
    }
  }, [coinSymbol, isOpen]);

  const loadCoinIntel = useCallback(async ({ silent = false } = {}) => {
    if (!coinSymbol || !isOpen) {
      setCoinIntel(null);
      setCoinIntelError(null);
      return null;
    }
    if (!silent) setCoinIntelLoading(true);
    try {
      const endpoint = API_ENDPOINTS.coinIntel
        ? API_ENDPOINTS.coinIntel(coinSymbol)
        : `/api/coin-intel?symbol=${encodeURIComponent(coinSymbol)}`;
      const payload = await fetchData(endpoint);
      const parsed = parseIntel(payload);
      setCoinIntel(parsed);
      setCoinIntelError(null);
      return parsed;
    } catch (err) {
      setCoinIntelError(String(err?.message || err || 'Failed to load coin intel'));
      return null;
    } finally {
      if (!silent) setCoinIntelLoading(false);
    }
  }, [coinSymbol, isOpen]);

  const loadRiskLevels = useCallback(async ({ silent = false } = {}) => {
    if (!coinSymbol || !isOpen) {
      setRiskLevels(null);
      setRiskLevelsError(null);
      return null;
    }
    if (!silent) setRiskLevelsLoading(true);
    try {
      const endpoint = API_ENDPOINTS.riskLevels
        ? API_ENDPOINTS.riskLevels(coinSymbol)
        : `/api/risk-levels/${encodeURIComponent(coinSymbol)}`;
      const payload = await fetchData(endpoint);
      if (payload?.status === 'degraded') throw new Error(payload.error || 'Risk levels degraded');
      setRiskLevels(payload || null);
      setRiskLevelsError(null);
      return payload;
    } catch (err) {
      setRiskLevelsError(String(err?.message || err || 'Failed to load risk levels'));
      return null;
    } finally {
      if (!silent) setRiskLevelsLoading(false);
    }
  }, [coinSymbol, isOpen]);

  // Price fell through a plan made earlier: ask once for levels at the new price.
  const passedPlan = riskLevels?.plan?.from_position ? null : riskLevels?.plan?.stop?.passed_price ?? null;
  useEffect(() => {
    if (passedPlan !== null) loadRiskLevels({ silent: true });
  }, [passedPlan, loadRiskLevels]);

  useEffect(() => {
    if (!isOpen || !coinSymbol) {
      setCoinInsights(null);
      setCoinInsightsError(null);
      setCoinInsightsLoading(false);
      return;
    }

    let cancelled = false;
    const run = async (silent = false) => {
      if (cancelled) return;
      await loadCoinInsights({ silent });
    };

    run(false);
    const id = setInterval(() => run(true), COIN_REFRESH_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [isOpen, coinSymbol, loadCoinInsights]);

  useEffect(() => {
    if (!isOpen || !coinSymbol) {
      if (!coinSymbol) {
        setCoinIntel(null);
        setCoinIntelError(null);
        setCoinIntelLoading(false);
      }
      return;
    }

    let cancelled = false;
    const run = async (silent = false) => {
      if (cancelled) return;
      await loadCoinIntel({ silent });
    };

    run(activeTab !== 'intel');
    const id = setInterval(() => run(true), INTEL_REFRESH_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [isOpen, coinSymbol, loadCoinIntel, activeTab]);

  useEffect(() => {
    if (!isOpen || !coinSymbol) {
      setRiskLevels(null);
      setRiskLevelsError(null);
      setRiskLevelsLoading(false);
      return;
    }
    loadRiskLevels({ silent: false });
  }, [isOpen, coinSymbol, loadRiskLevels]);

  const fallbackAllAlerts = useMemo(() => {
    const merged = [
      ...(Array.isArray(activeAlerts) ? activeAlerts : []),
      ...(Array.isArray(alertsRecent) ? alertsRecent : []),
    ];
    const seen = new Set();
    const out = [];
    for (const row of merged) {
      if (!row || typeof row !== 'object') continue;
      const key = alertIdentity(row);
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(row);
    }
    return out;
  }, [activeAlerts, alertsRecent]);

  const fallbackCoinAlerts = useMemo(() => {
    if (!coinSymbol) return [];
    const filtered = fallbackAllAlerts.filter((a) => symbolFromAlert(a) === coinSymbol);
    return [...filtered].sort((a, b) => alertTsMs(b) - alertTsMs(a));
  }, [fallbackAllAlerts, coinSymbol]);

  const cachedCoinHistory = useMemo(() => {
    if (!coinSymbol) return [];
    const cached = getCoinEvents(coinSymbol);
    return [...cached].sort((a, b) => alertTsMs(b) - alertTsMs(a));
  }, [coinSymbol, activeAlerts, alertsRecent]);

  const coinAlerts = useMemo(() => {
    if (!coinSymbol) return [];
    if (fallbackCoinAlerts.length) return fallbackCoinAlerts;
    return cachedCoinHistory;
  }, [coinSymbol, fallbackCoinAlerts, cachedCoinHistory]);

  const nowMs = Date.now();

  const activeCoinAlerts = useMemo(
    () => coinAlerts.filter((alert) => isAlertStillActive(alert, nowMs)),
    [coinAlerts, nowMs]
  );

  const breakoutState = useMemo(
    () => computeBreakoutState(coinAlerts, nowMs),
    [coinAlerts, nowMs]
  );

  const change1m = toNumber(coinInsights?.change1m);
  const change3m = toNumber(coinInsights?.change3m);
  const change1h = toNumber(coinInsights?.change1h);
  const volumeChange1h = toNumber(coinInsights?.volumeChange1h);
  const tape = Array.isArray(coinInsights?.tape) ? coinInsights.tape : [];
  const storedTapeSamples = Math.max(0, Number(coinInsights?.history?.samples) || tape.length || 0);
  const tapeIsPersistent = coinInsights?.history?.persistent === true;
  const tapeCount = Math.max(
    tape.length,
    coinAlerts.length,
    [change1m, change3m, change1h, volumeChange1h].filter((v) => v !== null).length * 3
  );
  const lastCoinUpdateTs = coinInsights?.updatedAt || coinAlerts[0]?.event_ts_ms || coinAlerts[0]?.ts_ms || coinAlerts[0]?.event_ts || coinAlerts[0]?.ts || null;
  const hasLastCoinUpdate = Number.isFinite(normalizeTsMs(lastCoinUpdateTs));
  const metricsReady = tapeCount >= TAPE_MIN && Number.isFinite(normalizeTsMs(lastCoinUpdateTs));
  const alignmentScore = trendScore(change1m, change3m, change1h);
  const hasCoinTape = metricsReady;

  const volumeConfirms = useMemo(() => {
    if (change3m === null || volumeChange1h === null) return false;
    if (Math.abs(volumeChange1h) < 10) return false;
    const priceSign = change3m > 0 ? 1 : change3m < 0 ? -1 : 0;
    const volSign = volumeChange1h > 0 ? 1 : volumeChange1h < 0 ? -1 : 0;
    return priceSign !== 0 && priceSign === volSign;
  }, [change3m, volumeChange1h]);

  const signalFlags = useMemo(
    () => computeSignalFlags(coinAlerts, nowMs),
    [coinAlerts, nowMs],
  );

  const persistenceStreak = useMemo(() => {
    for (const alert of activeCoinAlerts) {
      const streak = toNumber(alert?.evidence?.streak ?? alert?.extra?.streak);
      if (streak !== null && streak > 0) return Math.round(streak);
      const type = String(alert?.type_key || alert?.type || '').toLowerCase();
      if (type.includes('persistent')) return 1;
    }
    return null;
  }, [activeCoinAlerts]);

  const coinScore = useMemo(() => {
    if (!hasCoinTape) return null;
    let score = 50;
    if (change1m !== null) score += clamp(change1m * 2.5, -14, 14);
    if (change3m !== null) score += clamp(change3m * 4.0, -20, 20);
    if (change1h !== null) score += clamp(change1h * 2.5, -20, 20);
    if (volumeChange1h !== null) score += clamp(volumeChange1h / 10, -14, 14);
    score += alignmentScore * 3;
    if (volumeConfirms) score += 8;
    if (signalFlags.hasMomentum) score += 6;
    if (signalFlags.hasFakeout) score -= 10;
    if (signalFlags.hasReversal) score -= 6;
    if (signalFlags.hasExhaustion) score -= 8;
    return Math.round(clamp(score, 0, 100));
  }, [
    hasCoinTape,
    change1m,
    change3m,
    change1h,
    volumeChange1h,
    alignmentScore,
    volumeConfirms,
    signalFlags,
  ]);

  const primaryAction = useMemo(() => {
    const topType = String(activeCoinAlerts[0]?.type_key || activeCoinAlerts[0]?.type || '').toLowerCase();
    if (topType.includes('fakeout')) return 'Fakeout risk: avoid chasing and wait for reclaim confirmation.';
    if (topType.includes('reversal') || topType.includes('trend_break')) return 'Reversal signal active: wait for retest confirmation before entry.';
    if (topType.includes('squeeze') || topType.includes('volatility_expansion')) return 'Compression just broke: watch continuation on the next close.';
    if (topType.includes('exhaustion')) return 'Exhaustion flagged: tighten risk and avoid late momentum entries.';
    if (topType.includes('whale') || topType.includes('stealth')) return 'Participation is leading price: watch for directional confirmation.';
    if (breakoutState === 'Breakout Up') return 'Momentum is expanding: watch continuation above the recent high.';
    if (breakoutState === 'Breakout Down') return 'Breakdown pressure is active: avoid countertrend entries until reclaim.';
    if (alignmentScore >= 3 && volumeConfirms) return 'Trend and volume align: favor pullback entries over chasing.';
    if (alignmentScore <= -3 && volumeConfirms) return 'Downtrend and volume align: protect longs and wait for base formation.';
    return 'No high-conviction setup yet: wait for alignment plus volume confirmation.';
  }, [activeCoinAlerts, breakoutState, alignmentScore, volumeConfirms]);

  const socialMetrics = coinIntel?.social?.metrics || null;
  const socialHeat = toNumber(socialMetrics?.socialHeat);
  const socialVolume24h = toNumber(socialMetrics?.socialVolume24h ?? socialMetrics?.posts24h);
  const socialEngagement24h = toNumber(socialMetrics?.socialEngagement24h);
  const socialDominance24h = toNumber(socialMetrics?.socialDominance24h);
  const socialRank = toNumber(socialMetrics?.socialRank);
  const socialPosts60m = toNumber(socialMetrics?.posts60m);
  const socialPosts24h = toNumber(socialMetrics?.posts24h);
  const socialUniqueAuthors24h = toNumber(socialMetrics?.uniqueAuthors24h);
  const socialTrendingRank = toNumber(socialMetrics?.trendingRank);
  const socialTrendingSource = String(socialMetrics?.trendingSource || '').trim() || null;
  const socialSentiment = socialMetrics?.sentiment24h || null;
  const socialSentimentLabel = String(socialSentiment?.label || '').trim() || null;
  const socialSentimentNet = toNumber(socialSentiment?.netScore);
  const socialSentimentDisplay = socialSentimentLabel || sentimentLabelFromScore(socialSentimentNet);
  const socialUpdatedAt = socialMetrics?.updatedAt || null;
  const socialSource = String(socialMetrics?.source || '').trim().toLowerCase() || null;
  const socialIsProxy = isProxySocialSource(socialSource);

  const socialSourceLabel = useMemo(() => {
    if (!socialSource) return null;
    if (socialSource === 'coinpaprika') return 'CoinPaprika';
    if (socialSource === 'coingecko') return 'CoinGecko';
    if (socialSource === 'lunarcrush') return 'LunarCrush';
    if (socialSource === 'mixed') return 'Mixed';
    return socialSource;
  }, [socialSource]);

  const socialHeatTrend = useMemo(() => {
    if (socialIsProxy) return null;
    const raw = String(socialMetrics?.socialHeatTrend || '').trim().toLowerCase();
    if (raw.includes('rise') || raw.includes('spike') || raw.includes('up')) return 'rising';
    if (raw.includes('collapse') || raw.includes('fall') || raw.includes('down')) return 'collapsing';
    if (raw.includes('flat') || raw.includes('neutral') || raw.includes('stable')) return 'flat';
    if (socialPosts60m !== null && socialPosts24h !== null && socialPosts24h > 0) {
      const expectedHourly = Math.max(1, socialPosts24h / 24);
      const ratio = socialPosts60m / expectedHourly;
      if (ratio >= 1.5) return 'rising';
      if (ratio <= 0.6) return 'collapsing';
      return 'flat';
    }
    return null;
  }, [socialMetrics, socialPosts60m, socialPosts24h, socialIsProxy]);

  const socialHeatTone = socialHeat === null ? 'neutral' : socialHeat >= 66 ? 'positive' : socialHeat <= 35 ? 'negative' : 'neutral';
  const socialSentimentTone = sentimentClassFromLabel(socialSentimentDisplay);

  const hasMeaningfulSocialMetrics = useMemo(() => (
    socialHeat !== null ||
    (socialVolume24h !== null && socialVolume24h > 0) ||
    (socialEngagement24h !== null && socialEngagement24h > 0) ||
    (socialDominance24h !== null && socialDominance24h > 0) ||
    (socialRank !== null && socialRank > 0) ||
    (socialPosts60m !== null && socialPosts60m > 0) ||
    (socialUniqueAuthors24h !== null && socialUniqueAuthors24h > 0) ||
    (socialTrendingRank !== null && socialTrendingRank > 0) ||
    Boolean(socialSentimentDisplay)
  ), [
    socialHeat,
    socialVolume24h,
    socialEngagement24h,
    socialDominance24h,
    socialRank,
    socialPosts60m,
    socialUniqueAuthors24h,
    socialTrendingRank,
    socialSentimentDisplay,
  ]);

  const socialActionLine = useMemo(() => {
    if (socialIsProxy) return null;
    if (change3m === null) return null;
    if (socialHeat === null && !socialHeatTrend) return null;

    const rising = socialHeatTrend === 'rising';
    const collapsing = socialHeatTrend === 'collapsing';
    const heatSpike = rising || (socialHeat !== null && socialHeat >= 70);
    const heatCollapse = collapsing || (socialHeat !== null && socialHeat <= 35);

    if (change3m > 0 && rising) {
      return 'Momentum is supported by attention: favor pullbacks and avoid chasing extension.';
    }
    if (change3m > 0 && heatCollapse) {
      return 'Price is up but attention is fading: treat this as thin and watch for fakeout risk.';
    }
    if (change3m < 0 && heatSpike) {
      return 'Capitulation chatter is spiking: wait for reclaim confirmation before countertrend entries.';
    }
    if (Math.abs(change3m) < 0.05 && heatSpike) {
      return 'Attention is leading price: set breakout and breakdown alerts before the next impulse.';
    }
    return null;
  }, [change3m, socialHeat, socialHeatTrend, socialIsProxy]);

  const dataStaleAgeSeconds = useMemo(() => {
    if (Number.isFinite(staleSeconds)) return Math.max(0, Number(staleSeconds));
    if (staleSeconds && typeof staleSeconds === 'object') {
      const nums = Object.values(staleSeconds)
        .map((v) => Number(v))
        .filter((v) => Number.isFinite(v));
      if (nums.length) return Math.max(...nums);
    }
    if (Number.isFinite(lastFetchTs)) {
      return Math.max(0, Math.round((Date.now() - Number(lastFetchTs)) / 1000));
    }
    return null;
  }, [staleSeconds, lastFetchTs]);

  const dataLinkState = useMemo(() => {
    const status = String(connectionStatus || '').toUpperCase();
    if (status === 'LIVE') {
      return { tone: 'live', text: 'DATA: CONNECTED' };
    }
    if (status === 'DOWN') {
      return { tone: 'offline', text: 'DATA: DOWN' };
    }
    if (Number.isFinite(dataStaleAgeSeconds)) {
      return { tone: 'stale', text: `DATA: STALE (${Math.round(dataStaleAgeSeconds)}s)` };
    }
    return { tone: 'stale', text: 'DATA: STALE' };
  }, [connectionStatus, dataStaleAgeSeconds]);

  const structureState = useMemo(() => {
    if (signalFlags.hasFakeout) return 'Fakeout';
    if (signalFlags.hasReversal) return 'Reversal';
    if (signalFlags.hasExhaustion) return 'Exhaustion';
    if (signalFlags.hasSqueeze) return 'Expansion';
    if (signalFlags.hasMomentum) return 'Momentum';
    return 'Calm';
  }, [signalFlags]);

  const tvResolved = resolveTvSymbol(coinSymbol, chartExchange);
  const tvUrl = buildTradingViewEmbedUrl(tvResolved.symbol);
  const coinPanelNeedsWarmup = activeTab === 'coin' && coinSymbol && !metricsReady;
  const liveLabelRaw = coinPanelNeedsWarmup ? (coinInsightsLoading ? 'BOOTING' : 'WARMING') : String(pipelineStatus || 'STALE').toUpperCase();
  const liveClass = liveLabelRaw === 'LIVE' ? 'live' : liveLabelRaw === 'OFFLINE' ? 'offline' : 'stale';
  const marketPressureSummary = useMemo(
    () => getMarketPressure({ market_pressure }),
    [market_pressure]
  );
  const breadthRead = useMemo(
    () => computeBreadthRead(marketPressureSummary),
    [marketPressureSummary]
  );

  const sourceHealth = useMemo(() => {
    const baseline = coinInsights?.baselineStatus || {};
    const socialStatus = String(coinIntel?.social?.status || 'offline').toLowerCase();
    const newsStatus = String(coinIntel?.news?.status || coinIntel?.events?.status || 'offline').toLowerCase();
    const newsCount = Math.max(
      coinIntel?.news?.items?.length || 0,
      coinIntel?.events?.items?.length || 0
    );
    const breadthUniverse = Number(market_pressure?.symbol_count);
    const macroLive = Number.isFinite(Number(coinInsights?.marketSentiment?.value));
    return [
      {
        label: 'Price tape',
        value: metricsReady ? 'Live' : coinInsightsLoading ? 'Warming' : 'Unavailable',
        tone: metricsReady ? 'positive' : 'neutral',
        sub: metricsReady ? 'Coinbase snapshots are current.' : 'Short windows are still filling.',
      },
      {
        label: 'Volume',
        value: baseline.volume_1h ? 'Live' : 'Unavailable',
        tone: baseline.volume_1h ? 'positive' : 'negative',
        sub: baseline.volume_1h ? 'Current and prior 1h windows are present.' : 'No trustworthy 1h comparison yet.',
      },
      {
        label: 'Market breadth',
        value: breadthRead.available ? 'Live' : 'Unavailable',
        tone: breadthRead.available ? 'positive' : 'neutral',
        sub: breadthRead.available
          ? (Number.isFinite(breadthUniverse) && breadthUniverse > 0 ? `${breadthUniverse} Coinbase markets tracked.` : 'Cross-market participation is current.')
          : 'Broad-market participation is missing.',
      },
      {
        label: 'Macro mood',
        value: macroLive ? 'Live' : 'Unavailable',
        tone: macroLive ? 'positive' : 'negative',
        sub: macroLive ? `${coinInsights.marketSentiment.classification || 'Fear & Greed'} · market-wide only.` : 'No market-wide mood source.',
      },
      {
        label: 'Coin social',
        value: hasMeaningfulSocialMetrics ? 'Live' : socialStatus === 'stale' ? 'Stale / empty' : 'Unavailable',
        tone: hasMeaningfulSocialMetrics ? 'positive' : 'negative',
        sub: hasMeaningfulSocialMetrics ? `${socialSourceLabel || 'External'} coin context is present.` : 'Not included in the trading read.',
      },
      {
        label: 'News / events',
        value: newsStatus === 'live' ? (newsCount ? `Live · ${newsCount}` : 'Live · no items') : 'Unavailable',
        tone: newsStatus === 'live' ? (newsCount ? 'positive' : 'neutral') : 'negative',
        sub: newsCount ? 'Coin-specific catalyst items are present.' : 'No catalyst is being assumed.',
      },
    ];
  }, [
    coinInsights,
    coinInsightsLoading,
    coinIntel,
    market_pressure,
    marketPressureSummary,
    breadthRead,
    metricsReady,
    hasMeaningfulSocialMetrics,
    socialSourceLabel,
  ]);

  const priorityEvidence = useMemo(
    () => buildPriorityEvidence({ activeAlerts, recentAlerts: alertsRecent, nowMs }),
    [activeAlerts, alertsRecent, nowMs]
  );

  const priorityEntries = useMemo(
    () =>
      buildPriorityItems({
        alerts: priorityEvidence,
        gainers1m: gainers_1m,
        gainers3m: gainers_3m,
        losers3m: losers_3m,
        marketPressure: marketPressureSummary,
        nowMs,
      }),
    [priorityEvidence, gainers_1m, gainers_3m, losers_3m, marketPressureSummary, nowMs]
  );

  const coinPriorityEntry = useMemo(
    () => priorityEntries.find((entry) => entry.symbol === coinSymbol) || null,
    [priorityEntries, coinSymbol]
  );
  const coinEvidenceEmptyCopy = useMemo(() => {
    if (!coinSymbol) return 'No live coin signal right now.';
    if (!fallbackCoinAlerts.length && cachedCoinHistory.length) {
      return `No live coin signal right now. Showing cached ${coinSymbol} history while live tape rebuilds.`;
    }
    if (coinPriorityEntry?.rankSummary) {
      return `No live coin signal right now. ${coinSymbol} is still holding ${coinPriorityEntry.rankSummary}.`;
    }
    const last = hasLastCoinUpdate ? ` Last tape ${humanTime(lastCoinUpdateTs)}.` : '';
    return `No live coin signal right now for ${coinSymbol}.${last}`;
  }, [
    coinSymbol,
    fallbackCoinAlerts.length,
    cachedCoinHistory.length,
    coinPriorityEntry,
    hasLastCoinUpdate,
    lastCoinUpdateTs,
  ]);

  const alignmentLabel = useMemo(() => {
    if (change1m === null && change3m === null && change1h === null) return 'Warming';
    const parts = [change1m, change3m, change1h].filter((v) => v !== null);
    const allUp = parts.length > 0 && parts.every((v) => v > 0);
    const allDown = parts.length > 0 && parts.every((v) => v < 0);
    if (allUp) return 'Aligned Up';
    if (allDown) return 'Aligned Down';
    return 'Mixed';
  }, [change1m, change3m, change1h]);

  const simpleCoinRead = useMemo(() => buildCoinRead({
    ready: metricsReady,
    loading: !coinInsights && !coinInsightsError,
    ranking: coinLiveRanking,
    change1m,
    change3m,
    volumeChange1h,
    alignmentLabel,
    volumeConfirms,
    persistenceStreak,
    priorityState: coinPriorityEntry?.stateLabel ?? null,
    reversalRiskCurrent: isReversalRiskCurrent(coinPriorityEntry),
    signalFlags,
    breakoutState,
    breadthRead,
    historyLabel: coinAlerts.find((alert) => alert?.the_read?.history?.label)?.the_read?.history?.label || null,
    planSignal: riskLevels?.plan?.available ? riskLevels.plan.top_signal : null,
  }), [
    metricsReady, coinInsights, coinInsightsError, coinLiveRanking, change1m, change3m, volumeChange1h,
    alignmentLabel, volumeConfirms, persistenceStreak, coinPriorityEntry, signalFlags, breakoutState,
    breadthRead, coinAlerts, riskLevels,
  ]);

  // The read is about buying. For a held coin, the Portfolio page's own call goes beside it.
  const heldLine = useMemo(() => {
    if (!position) return null;
    const { posture, label, brief } = position.page_read ?? resolvePosture(positionWithPlan(position, ownRiskLevels?.plan));
    // One colon: the call already says what "Unprotected" would.
    if (['SET_STOP', 'TRIM', 'REVIEW_RESISTANCE'].includes(posture)) return `Your Portfolio says ${label}: ${brief.replace(/^Unprotected: /, '')}`;
    if (posture === 'ACCUMULATE' && !POSITIVE_READS.includes(simpleCoinRead.label)) {
      return `Your Portfolio says ${label} because the price is in its support zone. Wait for this read to turn before adding.`;
    }
    return simpleCoinRead.label === 'STAY CLEAR'
      ? 'This is about buying more. Your stop and trim levels are in Position Playbook.'
      : null;
  }, [position, ownRiskLevels?.plan, simpleCoinRead.label]);

  const intelHero = useMemo(() => {
    const hasEvents = Boolean(coinIntel?.events?.items?.length);
    const hasSocial = hasMeaningfulSocialMetrics || Boolean(coinIntel?.social?.items?.length);
    if (coinIntelError) {
      return { label: 'Mixed context', detail: 'External feeds are degraded, so this read is tape-led for now.', tone: 'neutral' };
    }
    if (hasEvents && hasSocial) {
      return { label: 'Catalyst present', detail: 'External context and attention are both active around this coin.', tone: 'neutral' };
    }
    if (hasEvents) {
      return { label: 'Catalyst present', detail: 'There is event context beyond the tape. Check whether the move is confirming it.', tone: 'neutral' };
    }
    if (socialActionLine || (socialHeatTrend === 'rising' && !socialIsProxy)) {
      return { label: 'Social attention rising', detail: 'Attention is building, but the tape still decides whether it matters.', tone: 'neutral' };
    }
    if (hasSocial) {
      return { label: 'Mixed context', detail: 'External attention exists, but the driver is still unclear.', tone: 'neutral' };
    }
    return { label: 'Tape-led', detail: 'No meaningful external driver detected. Treat this as a tape-first move.', tone: 'neutral' };
  }, [coinIntel, hasMeaningfulSocialMetrics, coinIntelError, socialActionLine, socialHeatTrend, socialIsProxy]);

  const intelSupport = useMemo(() => ([
    {
      label: 'Live rank',
      value: coinLiveRanking ? `#${coinLiveRanking.live_rank} · ${coinLiveRanking.live_score}` : 'Building',
      tone: 'neutral',
    },
    { label: 'Attention', value: socialHeatTrend ? (socialHeatTrend === 'rising' ? 'Rising' : socialHeatTrend === 'collapsing' ? 'Fading' : 'Flat') : 'Quiet', tone: socialHeatTrend === 'rising' ? 'positive' : socialHeatTrend === 'collapsing' ? 'negative' : 'neutral' },
    { label: 'Source mix', value: socialSourceLabel || (coinIntel?.events?.items?.length ? 'Events only' : 'Tape only'), tone: 'neutral' },
    { label: 'Feed status', ...computeFeedStatus(coinIntel, coinIntelError) },
  ]), [coinLiveRanking, socialHeatTrend, socialSourceLabel, coinIntel, coinIntelError]);

  const handleOverlayClick = (event) => {
    if (event.target.classList.contains('sentiment-overlay')) onClose();
  };

  const handleRefresh = async () => {
    setIsRefreshing(true);
    setRefreshCount((count) => count + 1);
    await Promise.all([
      refresh({ freshLatest: true }),
      loadCoinInsights({ silent: false }),
      loadCoinIntel({ silent: false }),
      loadRiskLevels({ silent: false }),
    ]);
    setTimeout(() => setIsRefreshing(false), 700);
  };

  if (!isOpen) return null;

  const showPlaybook = Boolean(position) && activeTab === 'playbook';
  const headerPrice = toNumber(
    riskLevels?.plan?.current_price ?? riskLevels?.entry?.current_price
      ?? coinLiveRanking?.current_price ?? coinLiveRanking?.price ?? launchContext?.price ?? null
  );
  const headerChange = [[change1h, '1H'], [change3m, '3M'], [change1m, '1M']].find(([value]) => value !== null) || null;
  const headerChangeTone = headerChange ? (headerChange[0] >= 0 ? 'up' : 'down') : 'flat';

  return (
    <div
      className={`sentiment-overlay ${isOpen ? 'active' : ''}`}
      onClick={handleOverlayClick}
      role="dialog"
      aria-modal="true"
      aria-labelledby="sentimentTitle"
    >
      <div className="sentiment-popup" data-sentiment-symbol={coinSymbol || ''}>
        <header className="popup-header">
          <div className="header-left">
            <img
              className="header-icon header-icon--token"
              src={tokenIconUrl(coinSymbol)}
              alt=""
              aria-hidden="true"
              onError={(e) => { e.currentTarget.style.display = "none"; }}
            />
            <div className="header-text cp-identity" data-testid="coin-identity">
              <h1 id="sentimentTitle" className="cp-identity__ticker">{coinSymbol || 'Coin Dossier'}</h1>
              <div className="cp-identity__quote">
                <span className="cp-identity__price" data-testid="coin-identity-price">
                  {headerPrice !== null ? formatPlanPrice(headerPrice) : '—'}
                </span>
                {headerChange ? (
                  <span className={`cp-identity__change cp-identity__change--${headerChangeTone}`} data-testid="coin-identity-change">
                    {formatPercent(headerChange[0])} <small>{headerChange[1]}</small>
                  </span>
                ) : null}
              </div>
              <p className="subtitle">Coin Dossier · coin-scoped state, tape, and context.</p>
            </div>
          </div>

          <div className="header-right">
            {coinbaseTradeUrl ? (
              <a
                className="coinbase-trade-cta"
                href={coinbaseTradeUrl}
                target="_blank"
                rel="noopener noreferrer"
                aria-label={fromPortfolio ? `Open ${coinSymbol} on Coinbase Advanced` : `Trade ${coinSymbol} on Coinbase Advanced`}
                title={`Open ${coinbaseTradeUrl.split('/').pop()} on Coinbase Advanced Trade`}
              >
                {fromPortfolio ? <span>CB ↗</span> : <>
                  <span className="coinbase-trade-cta-icon" aria-hidden="true">$</span>
                  <span>Trade {coinSymbol}</span>
                </>}
              </a>
            ) : null}
            <div className={`live-indicator ${liveClass}`}>
              <span className={`pulse ${liveClass}`} aria-hidden="true" />
              <span className="live-text">{liveLabelRaw}</span>
            </div>
            <div className={`data-link-state ${dataLinkState.tone}`}>{dataLinkState.text}</div>
            <button className="close-btn" onClick={onClose} aria-label="Close popup">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M18 6L6 18M6 6l12 12"/>
              </svg>
            </button>
          </div>
        </header>

        <main className="tab-content">
          {error ? (
            <div className="coin-history-note error mw-fetch-note">Pulse feed temporarily unavailable. Showing last known tape snapshot.</div>
          ) : null}

            <section className="tab-panel active" aria-label="Coin Dossier Card">
              {!coinSymbol ? (
                <div className="tab-empty tab-empty--compact">Choose a coin from the board to load its local state.</div>
              ) : (
                <>
                  {position ? (
                    <div className="coin-sheet-tabs" role="tablist" aria-label={`${coinSymbol} views`}>
                      {[['coin', 'Chart & read'], ['playbook', 'Position Playbook']].map(([key, name]) => {
                        const selected = (activeTab === 'playbook') === (key === 'playbook');
                        return (
                          <button key={key} type="button" role="tab" id={`coin-sheet-tab-${key}`} aria-selected={selected}
                            aria-controls="coin-sheet-view" tabIndex={selected ? 0 : -1} onClick={() => setActiveTab(key)}
                            onKeyDown={(event) => {
                              if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
                              const other = key === 'coin' ? 'playbook' : 'coin';
                              setActiveTab(other);
                              document.getElementById(`coin-sheet-tab-${other}`)?.focus();
                            }}>{name}</button>
                        );
                      })}
                    </div>
                  ) : null}

                  <div id="coin-sheet-view" {...(position && { role: 'tabpanel', 'aria-labelledby': `coin-sheet-tab-${showPlaybook ? 'playbook' : 'coin'}` })}>
                  {showPlaybook ? (
                    <Suspense fallback={<div className="risk-levels-loading">Loading your position…</div>}>
                      <PositionPlaybook position={position} plan={ownRiskLevels?.plan} />
                    </Suspense>
                  ) : <>
                  <CoinHeaderStrip
                    plan={riskLevels?.plan}
                    posture={simpleCoinRead}
                    changes={{ change1m, change3m, change1h }}
                    liveRanking={coinLiveRanking}
                    held={heldLine}
                    formatMove={formatPercent}
                    formatPlanPrice={formatPlanPrice}
                  />
                  {alertBanner ? (
                    <div className="mw-alert-banner" data-tone={alertBanner.tone}>
                      <span className="mw-alert-banner__headline">{alertBanner.headline}</span>
                      <span className="mw-alert-banner__watch">{alertBanner.watchLine}</span>
                    </div>
                  ) : null}

                  {/* Chart & Read is the hero: always open, first thing on screen. */}
                  <section className="cp-chart-hero" aria-label="Chart and read" data-testid="coin-chart-hero">
                    <ChartReadPanel
                      data={chartReadShown}
                      loading={chartReadLoading}
                      error={chartReadError}
                      horizon={chartHorizon}
                      onHorizonChange={setChartHorizon}
                      cycleAnatomy={chartReads.cycle?.multiyear_cycle_anatomy || chartReads.cycle?.multi_year_context?.multiyear_cycle_anatomy || null}
                      afterSetup={(
                        // The four order-placing prices sit right under the chart.
                        <RiskLevelsPanel
                          data={riskLevels}
                          loading={riskLevelsLoading}
                          error={riskLevels?.plan?.from_position ? null : riskLevelsError}
                          compact
                          onOpen={() => setActiveTab('levels')}
                        />
                      )}
                    />
                  </section>

                  <section className="cp-full-chart mw-coin-chart-block" aria-label="Full candlestick chart">
                    <div className="section-header">
                      <h3>Full candlestick chart</h3>
                      <div className="mini-toggle" role="group" aria-label="Chart source">
                        {['auto', 'coinbase', 'binance'].map((opt) => (
                          <button
                            key={opt}
                            type="button"
                            className={`mini-toggle-btn ${chartExchange === opt ? 'active' : ''}`}
                            onClick={() => setChartExchange(opt)}
                            aria-pressed={chartExchange === opt}
                          >
                            {opt === 'auto' ? 'Auto' : opt === 'coinbase' ? 'Coinbase' : 'Binance'}
                          </button>
                        ))}
                        <span className="mini-toggle-label">Using {tvResolved.source}</span>
                      </div>
                    </div>
                    <div className="tradingview-widget-container" style={{ height: '360px' }}>
                      <iframe
                        key={`${tvResolved.symbol}-${tvResolved.source}`}
                        src={tvUrl}
                        style={{ width: '100%', height: '100%', border: 'none', borderRadius: 'var(--r-3)' }}
                        title={`${coinSymbol} chart`}
                        sandbox="allow-scripts allow-same-origin allow-forms allow-popups"
                        referrerPolicy="no-referrer"
                        loading="lazy"
                      />
                    </div>
                  </section>
                  </>}
                  </div>

                  <details className="cp-evidence-drawer">
                    <summary>See the evidence</summary>
                    <div className="cp-evidence-drawer__body">
                      {/* The reasons behind the verdict, in full, for anyone who wants them. */}
                      <section className={`cp-tape-posture cp-tape-posture--${simpleCoinRead.tone}`} data-testid="coin-tape-posture">
                        <div className="section-header">
                          <h3>{simpleCoinRead.label === 'CHECKING' ? 'Checking…' : `Why it says ${VERDICT_WORDS[simpleCoinRead.label]}`}</h3>
                          <p className="section-desc">
                            {coinLiveRanking
                              ? `${coinLiveRanking.observed_inputs ?? Math.round((coinLiveRanking.data_quality || 0) * 6 / 100)} of ${coinLiveRanking.expected_inputs || 6} live inputs.`
                              : `Updated ${humanTime(lastCoinUpdateTs)}.`}
                          </p>
                        </div>
                        <div className="cp-tape-posture__columns">
                          <div>
                            <h4>What helps</h4>
                            {simpleCoinRead.supports.length ? (
                              <ul>{simpleCoinRead.supports.map((item) => <li key={item}>{item}</li>)}</ul>
                            ) : (
                              <p>Nothing meaningful is confirming the setup yet.</p>
                            )}
                          </div>
                          <div>
                            <h4>What blocks it</h4>
                            {simpleCoinRead.blockers.length ? (
                              <ul>{simpleCoinRead.blockers.map((item) => <li key={item}>{item}</li>)}</ul>
                            ) : (
                              <p>No major blocker is active.</p>
                            )}
                          </div>
                        </div>
                        {simpleCoinRead.invalidation ? (
                          <p className="cp-tape-posture__line"><span>When to stop trusting it</span> {simpleCoinRead.invalidation}</p>
                        ) : null}
                        {simpleCoinRead.history ? (
                          <p className="cp-tape-posture__line"><span>History</span> {simpleCoinRead.history}</p>
                        ) : null}
                      </section>

                      <div className="section-header">
                        <h3>Source health</h3>
                        <p className="section-desc">Unavailable sources are excluded; they are never filled with neutral guesses.</p>
                      </div>
                      <SupportRail items={sourceHealth} />

                      {coinInsightsLoading && !coinInsights ? (
                        <div className="coin-history-note coin-history-note--compact">Advanced insights are still loading.</div>
                      ) : null}
                      {coinInsightsError ? (
                        <div className="coin-history-note coin-history-note--compact error mw-fetch-note">Some supporting evidence is temporarily unavailable.</div>
                      ) : null}

                      <AlertsTab
                        filterSymbol={coinSymbol}
                        compact
                        hideHeader
                        hideFoot
                        emptyCopy={coinEvidenceEmptyCopy}
                      />
                    </div>
                  </details>

                  <CoinOutcomeHistory
                    key={coinSymbol}
                    symbol={coinSymbol}
                    refreshCount={refreshCount}
                    formatPlanPrice={formatPlanPrice}
                  />

                  <div className="cp-meta-footer">
                    <span>Feed {liveLabelRaw}</span>
                    <span>Last update {humanTime(lastCoinUpdateTs)}</span>
                    <span>Scope coin-only</span>
                    <span>Chart {tvResolved.source}</span>
                  </div>
                </>
              )}
            </section>
            <details className="cp-dossier-section" open={activeTab === 'levels'}>
              <summary onClick={(event) => { event.preventDefault(); setActiveTab(activeTab === 'levels' ? 'coin' : 'levels'); }}>Risk Levels</summary>
            <section className="tab-panel active cp-risk-levels-panel">
              {!coinSymbol ? (
                <div className="tab-empty tab-empty--compact">Select a coin to build its risk levels.</div>
              ) : (
                <RiskLevelsPanel
                  data={riskLevels}
                  loading={riskLevelsLoading}
                  error={riskLevels?.plan?.from_position ? null : riskLevelsError}
                  waveAnalysis={swingChartRead?.wave_analysis}
                />
              )}
            </section>
            </details>

            <details className="cp-dossier-section" open={activeTab === 'intel'}>
              <summary onClick={(event) => { event.preventDefault(); setActiveTab(activeTab === 'intel' ? 'coin' : 'intel'); }}>Intel &amp; sentiment sources</summary>
            <section className="tab-panel active cp-intel-panel">
              {!coinSymbol ? (
                <div className="tab-empty tab-empty--compact">Select a coin to load external context.</div>
              ) : (
                <>
                  <section className="cp-section cp-section--hero">
                    <div className={`cp-hero cp-hero--${intelHero.tone}`}>
                      <div className="cp-hero__eyebrow">External Driver</div>
                      <div className="cp-hero__title">{intelHero.label}</div>
                      <div className="cp-hero__sub">{intelHero.detail}</div>
                    </div>
                  </section>

                  <section className="cp-section">
                    <SupportRail items={intelSupport.map((item) => ({
                      ...item,
                      sub:
                        item.label === 'Trust level'
                          ? 'Plumbing is secondary. Use this only to calibrate trust.'
                          : item.label === 'Source mix'
                            ? 'What kind of context is actually feeding this read.'
                            : item.label === 'Attention'
                              ? 'Whether the move has external eyes on it.'
                              : 'Last external refresh.',
                    }))} />
                  </section>

                  <div className="info-section">
                    <div className="section-header">
                      <h3>Positioning</h3>
                      <p className="section-desc">Derivatives funding &amp; open interest (Hyperliquid). Context, not a signal.</p>
                    </div>
                    {coinPositioningLoading && !coinPositioning ? (
                      <div className="tab-empty tab-empty--compact">Loading positioning...</div>
                    ) : (
                      <CoinPositioning positioning={coinPositioning} />
                    )}
                  </div>

                  {coinIntelLoading && !coinIntel ? <div className="coin-history-note coin-history-note--compact">Loading coin intel...</div> : null}
                  {coinIntelError ? (
                    <div className="coin-history-note coin-history-note--compact error mw-fetch-note">External context is degraded. The read below is tape-led until outside sources reconnect.</div>
                  ) : null}

                  <div className="info-section">
                    <div className="section-header">
                      <h3>Events</h3>
                      <p className="section-desc">External catalyst evidence. If this is empty, the move is probably tape-led.</p>
                    </div>
                    {coinIntel?.events?.items?.length ? (
                      <div className="feed-list cp-intel-feed">
                        {coinIntel.events.items.slice(0, 5).map((item, idx) => (
                          <div className="news-item" key={`ev-${item.id || idx}`}>
                            <div className="news-item-header">
                              <span className="news-item-source">{humanTime(item.when)}</span>
                              <span className="news-item-time">{item.source_url ? 'Source' : ''}</span>
                            </div>
                            <div className="news-item-title">{item.title || item.name || 'Untitled event'}</div>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <div className="tab-empty tab-empty--compact">No meaningful external driver detected. Move appears tape-led.</div>
                    )}
                  </div>

                  <div className="info-section">
                    <div className="section-header">
                      <h3>Context</h3>
                      <p className="section-desc">Attention, trust, and source mix. Social is context, not a hero KPI.</p>
                    </div>
                    {hasMeaningfulSocialMetrics ? (
                      <>
                        <div className="mw-score-chips">
                          {!socialIsProxy && socialHeat !== null ? (
                            <div className={`mw-chip ${socialHeatTone}`}>
                              <span>Social Heat</span>
                              <strong>{Math.round(socialHeat)}</strong>
                            </div>
                          ) : null}
                          {socialVolume24h !== null && socialVolume24h > 0 ? (
                            <div className="mw-chip neutral">
                              <span>Audience</span>
                              <strong>{formatCompactNumber(socialVolume24h)}</strong>
                            </div>
                          ) : null}
                          {socialEngagement24h !== null && socialEngagement24h > 0 ? (
                            <div className="mw-chip neutral">
                              <span>24h Engagement</span>
                              <strong>{formatCompactNumber(socialEngagement24h)}</strong>
                            </div>
                          ) : null}
                          {socialPosts60m !== null && socialPosts60m > 0 ? (
                            <div className="mw-chip neutral">
                              <span>Posts 60m</span>
                              <strong>{formatCompactNumber(socialPosts60m)}</strong>
                            </div>
                          ) : null}
                          {socialDominance24h !== null && socialDominance24h > 0 ? (
                            <div className="mw-chip neutral">
                              <span>Dominance</span>
                              <strong>{socialDominance24h.toFixed(2)}%</strong>
                            </div>
                          ) : null}
                          {!socialIsProxy && socialSentimentDisplay ? (
                            <div className={`mw-chip ${socialSentimentTone}`}>
                              <span>Sentiment</span>
                              <strong>{socialSentimentDisplay}</strong>
                            </div>
                          ) : null}
                          {socialRank !== null && socialRank > 0 ? (
                            <div className="mw-chip neutral">
                              <span>Social Rank</span>
                              <strong>#{Math.round(socialRank)}</strong>
                            </div>
                          ) : null}
                          {socialTrendingRank !== null && socialTrendingRank > 0 ? (
                            <div className="mw-chip positive">
                              <span>CoinGecko Trending</span>
                              <strong>#{Math.round(socialTrendingRank)}</strong>
                            </div>
                          ) : null}
                          {socialUniqueAuthors24h !== null && socialUniqueAuthors24h > 0 ? (
                            <div className="mw-chip neutral">
                              <span>Authors 24h</span>
                              <strong>{formatCompactNumber(socialUniqueAuthors24h)}</strong>
                            </div>
                          ) : null}
                          {!socialIsProxy && socialHeatTrend ? (
                            <div className={`mw-chip ${socialHeatTrend === 'rising' ? 'positive' : socialHeatTrend === 'collapsing' ? 'negative' : 'neutral'}`}>
                              <span>Heat Trend</span>
                              <strong>{socialHeatTrend === 'rising' ? 'Rising' : socialHeatTrend === 'collapsing' ? 'Collapsing' : 'Flat'}</strong>
                            </div>
                          ) : null}
                          {socialSourceLabel ? (
                            <div className="mw-chip neutral">
                              <span>Source</span>
                              <strong>{socialSourceLabel}</strong>
                            </div>
                          ) : null}
                          {socialUpdatedAt ? (
                            <div className="mw-chip neutral">
                              <span>Updated</span>
                              <strong>{humanTime(socialUpdatedAt)}</strong>
                            </div>
                          ) : null}
                        </div>
                        {socialIsProxy ? (
                          <div className="coin-history-note">
                            Community proxy only: this is audience/search/context data, not direct Reddit/X sentiment.
                            {socialTrendingSource ? ` Trending source: ${socialTrendingSource}.` : ''}
                          </div>
                        ) : null}
                        {socialActionLine ? <div className="coin-history-note mw-intel-action">{socialActionLine}</div> : null}
                      </>
                    ) : (
                      <div className="tab-empty tab-empty--compact">No meaningful external context detected. Treat this as tape-first until something confirms.</div>
                    )}
                  </div>

                  <div className="info-section">
                    <div className="section-header">
                      <h3>Social Pulse</h3>
                      <p className="section-desc">Recent external items, shown only as supporting evidence.</p>
                    </div>
                    {coinIntel?.social?.items?.length ? (
                      <div className="feed-list cp-intel-feed">
                        {coinIntel.social.items.slice(0, 5).map((item, idx) => (
                          <div className="news-item" key={`so-${item.id || idx}`}>
                            <div className="news-item-header">
                              <span className="news-item-source">{item.author || 'Unknown'}</span>
                              <span className="news-item-time">{humanTime(item.when)}</span>
                            </div>
                            <div className="news-item-title">{item.text || 'No text available'}</div>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <div className="tab-empty tab-empty--compact">No social items available right now.</div>
                    )}
                  </div>

                  <div className="cp-meta-footer">
                    <span>Feed {coinIntel?.status || 'offline'}</span>
                    <span>Cached {Math.round(INTEL_REFRESH_MS / 1000)}s</span>
                    <span>Provider {socialSourceLabel || 'mixed'}</span>
                    <span>ID {coinIntel?.coinId || 'unlinked'}</span>
                  </div>
                </>
              )}
            </section>
            </details>
          {coinSymbol ? <PaperExecutionControls collapsible
            productId={`${coinSymbol}-USD`}
            preview={swingChartRead?.paper_order_ticket ? {
              ...swingChartRead.paper_order_ticket,
              multi_year_context: chartReads.cycle?.multi_year_context,
            } : null}
          /> : null}
        </main>

        <footer className="popup-footer">
          <div className="footer-left">
            <span className="data-source">
              Coinbase live tape
              {storedTapeSamples ? ` · latest ${storedTapeSamples} shown` : ''}
              {tapeIsPersistent && Number(coinInsights?.history?.retention_seconds) ? ` · ${Math.round(Number(coinInsights.history.retention_seconds) / 3600)}h retained` : ''}
              {' · Coin scope only'}
            </span>
          </div>
          <div className="footer-right">
            <button
              className={`refresh-btn ${isRefreshing ? 'refreshing' : ''}`}
              onClick={handleRefresh}
              aria-label="Refresh data"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M23 4v6h-6M1 20v-6h6"/>
                <path d="M3.51 9a9 9 0 0114.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0020.49 15"/>
              </svg>
              Refresh
            </button>
          </div>
        </footer>
      </div>
    </div>
  );
};

export default SentimentPopupAdvanced;
