import { describe, it, expect, vi } from 'vitest';
import {
  isAlertStillActive,
  computeSignalFlags,
  computeBreakoutState,
  computeRiskBlocker,
  computePostureLabel,
  computeBreadthRead,
  isReversalRiskCurrent,
  buildWarmingSupports,
  resolveWaitHeadline,
  computeFeedStatus,
  buildCoinRead,
} from './SentimentPopupAdvanced';

// SentimentPopupAdvanced has heavy side-effect imports — mock them so the
// module loads but we only exercise the four exported pure functions.
vi.mock('../context/DataContext', () => ({ useData: () => ({}) }));
vi.mock('../hooks/useMarketHeat', () => ({ useMarketHeat: () => ({}) }));
vi.mock('../api', () => ({ API_ENDPOINTS: {}, fetchData: vi.fn() }));
vi.mock('../utils/coinHistoryCache', async (importOriginal) => ({
  ...(await importOriginal()),
  getCoinEvents: vi.fn(),
}));
vi.mock('../utils/marketPressure', () => ({ getMarketPressure: vi.fn() }));
vi.mock('../utils/coinbaseUrl', () => ({ coinbaseSpotUrl: vi.fn() }));
vi.mock('./CoinPositioning.jsx', () => ({ default: () => null }));
vi.mock('./AlertsTab', () => ({ default: () => null }));
vi.mock('./ChartReadPanel.jsx', () => ({ default: () => null }));
vi.mock('../config/api.js', () => ({ getBackendBase: () => '' }));
vi.mock('../mvp/portfolioSignals.js', () => ({
  describeEvidenceTier: () => ({ key: 'none', label: 'No history yet' }),
}));
vi.mock('../styles/sentiment-popup-advanced.css', () => ({}));

// ---------------------------------------------------------------------------
// Test clock anchor: "now" is an arbitrary fixed ms timestamp.
const NOW = 1_700_100_000_000;
const MIN = 60_000;

// ---------------------------------------------------------------------------
// isAlertStillActive
// ---------------------------------------------------------------------------

describe('isAlertStillActive', () => {
  it('returns false for an alert whose ts_ms is older than 5 minutes', () => {
    const stale = { ts_ms: NOW - 6 * MIN };
    expect(isAlertStillActive(stale, NOW)).toBe(false);
  });

  it('returns true for an alert whose ts_ms is within 5 minutes', () => {
    const fresh = { ts_ms: NOW - 3 * MIN };
    expect(isAlertStillActive(fresh, NOW)).toBe(true);
  });

  it('uses expires_at (ISO string) over ts_ms when present', () => {
    const futureExpiry = new Date(NOW + 2 * MIN).toISOString();
    const alert = { ts_ms: NOW - 10 * MIN, expires_at: futureExpiry };
    expect(isAlertStillActive(alert, NOW)).toBe(true);
  });

  it('returns false when expires_at is in the past even if ts_ms is recent', () => {
    const pastExpiry = new Date(NOW - 1 * MIN).toISOString();
    const alert = { ts_ms: NOW - 30_000, expires_at: pastExpiry };
    expect(isAlertStillActive(alert, NOW)).toBe(false);
  });

  it('returns false for a null alert', () => {
    expect(isAlertStillActive(null, NOW)).toBe(false);
  });

  it('falls back to event_ts_ms when ts_ms is absent', () => {
    const fresh = { event_ts_ms: NOW - 2 * MIN };
    expect(isAlertStillActive(fresh, NOW)).toBe(true);
  });
});

// ---------------------------------------------------------------------------
// computeSignalFlags
// ---------------------------------------------------------------------------

function makeAlert(type, ageMins, overrides = {}) {
  return { type_key: type, ts_ms: NOW - ageMins * MIN, ...overrides };
}

describe('computeSignalFlags – risk types require freshness', () => {
  it('does NOT flag hasReversal for a stale reversal alert (8 min old)', () => {
    const alerts = [makeAlert('reversal_warning', 8)];
    const flags = computeSignalFlags(alerts, NOW);
    expect(flags.hasReversal).toBe(false);
  });

  it('flags hasReversal for a fresh reversal alert (2 min old)', () => {
    const alerts = [makeAlert('reversal_warning', 2)];
    const flags = computeSignalFlags(alerts, NOW);
    expect(flags.hasReversal).toBe(true);
  });

  it('does NOT flag hasFakeout for a stale fakeout alert (7 min old)', () => {
    const alerts = [makeAlert('fakeout_detected', 7)];
    const flags = computeSignalFlags(alerts, NOW);
    expect(flags.hasFakeout).toBe(false);
  });

  it('does NOT flag hasExhaustion for a stale exhaustion alert (6 min old)', () => {
    const alerts = [makeAlert('exhaustion_signal', 6)];
    const flags = computeSignalFlags(alerts, NOW);
    expect(flags.hasExhaustion).toBe(false);
  });

  it('flags hasReversal via trend_break type key', () => {
    const alerts = [makeAlert('trend_break', 1)];
    const flags = computeSignalFlags(alerts, NOW);
    expect(flags.hasReversal).toBe(true);
  });

  it('flags hasFakeout for a fresh fakeout alert', () => {
    const alerts = [makeAlert('fakeout_detected', 3)];
    const flags = computeSignalFlags(alerts, NOW);
    expect(flags.hasFakeout).toBe(true);
  });
});

describe('computeSignalFlags – momentum and squeeze require freshness', () => {
  it('flags momentum while breakout evidence is active', () => {
    const alerts = [makeAlert('breakout_up', 3)];
    const flags = computeSignalFlags(alerts, NOW);
    expect(flags.hasMomentum).toBe(true);
  });

  it('clears momentum after breakout evidence expires', () => {
    const alerts = [makeAlert('breakout_up', 6)];
    const flags = computeSignalFlags(alerts, NOW);
    expect(flags.hasMomentum).toBe(false);
  });

  it('honors backend expires_at for momentum evidence', () => {
    const active = makeAlert('moonshot_detected', 30, {
      expires_at: new Date(NOW + MIN).toISOString(),
    });
    const expired = makeAlert('moonshot_detected', 1, {
      expires_at: new Date(NOW - MIN).toISOString(),
    });
    expect(computeSignalFlags([active], NOW).hasMomentum).toBe(true);
    expect(computeSignalFlags([expired], NOW).hasMomentum).toBe(false);
  });

  it('flags squeeze inside TTL and clears it after TTL', () => {
    expect(computeSignalFlags([makeAlert('squeeze_break', 2)], NOW).hasSqueeze).toBe(true);
    expect(computeSignalFlags([makeAlert('squeeze_break', 7)], NOW).hasSqueeze).toBe(false);
  });
});

describe('computeBreakoutState', () => {
  it('reports breakout only while the evidence is active', () => {
    expect(computeBreakoutState([makeAlert('breakout_up', 2)], NOW)).toBe('Breakout Up');
    expect(computeBreakoutState([makeAlert('breakout_up', 6)], NOW)).toBe('No breakout');
  });

  it('does not let an expired newest row hide a still-active breakout row', () => {
    const rows = [makeAlert('breakout_up', 6), makeAlert('breakout_up', 2)];
    expect(computeBreakoutState(rows, NOW)).toBe('Breakout Up');
  });
});

describe('computeSignalFlags – edge cases', () => {
  it('returns all false for an empty array', () => {
    const flags = computeSignalFlags([], NOW);
    expect(flags).toEqual({
      hasReversal: false,
      hasFakeout: false,
      hasSqueeze: false,
      hasExhaustion: false,
      hasMomentum: false,
    });
  });

  it('returns all false for null input', () => {
    const flags = computeSignalFlags(null, NOW);
    expect(flags).toEqual({
      hasReversal: false,
      hasFakeout: false,
      hasSqueeze: false,
      hasExhaustion: false,
      hasMomentum: false,
    });
  });

  it('uses expires_at over ts_ms for risk freshness', () => {
    const futureExpiry = new Date(NOW + 3 * MIN).toISOString();
    // ts_ms is stale but expires_at says it's still live
    const alerts = [{ type_key: 'reversal_warning', ts_ms: NOW - 10 * MIN, expires_at: futureExpiry }];
    const flags = computeSignalFlags(alerts, NOW);
    expect(flags.hasReversal).toBe(true);
  });
});

// ---------------------------------------------------------------------------
// isReversalRiskCurrent
// ---------------------------------------------------------------------------

// PRIORITY_FADING_MS = 3.5 * 60 * 1000 = 210_000 ms
const FADING_MS = 3.5 * 60 * 1000;

describe('isReversalRiskCurrent', () => {
  it('returns false when entry is null', () => {
    expect(isReversalRiskCurrent(null)).toBe(false);
  });

  it('returns false when stateLabel is not Reversal Risk', () => {
    expect(isReversalRiskCurrent({ stateLabel: 'Building', noConfirmMs: 0 })).toBe(false);
  });

  it('returns true when stateLabel is Reversal Risk and noConfirmMs is within PRIORITY_FADING_MS', () => {
    expect(isReversalRiskCurrent({ stateLabel: 'Reversal Risk', noConfirmMs: 2 * 60 * 1000 })).toBe(true);
  });

  it('returns false when stateLabel is Reversal Risk but noConfirmMs >= PRIORITY_FADING_MS (stale)', () => {
    expect(isReversalRiskCurrent({ stateLabel: 'Reversal Risk', noConfirmMs: FADING_MS })).toBe(false);
  });

  it('returns false when stateLabel is Reversal Risk and noConfirmMs is well past threshold', () => {
    expect(isReversalRiskCurrent({ stateLabel: 'Reversal Risk', noConfirmMs: 10 * 60 * 1000 })).toBe(false);
  });

  it('returns false when noConfirmMs is absent (safe default — no veto without data)', () => {
    expect(isReversalRiskCurrent({ stateLabel: 'Reversal Risk' })).toBe(false);
  });

  it('returns true just inside the PRIORITY_FADING_MS boundary', () => {
    expect(isReversalRiskCurrent({ stateLabel: 'Reversal Risk', noConfirmMs: FADING_MS - 1 })).toBe(true);
  });
});

// ---------------------------------------------------------------------------
// computeRiskBlocker
// ---------------------------------------------------------------------------

describe('computeRiskBlocker – specific messages per flag type', () => {
  it('returns fakeout message when hasFakeout is set', () => {
    expect(computeRiskBlocker({ hasFakeout: true, hasReversal: false, hasExhaustion: false }, false))
      .toBe('A recent fakeout warning is still active.');
  });

  it('returns reversal message when hasReversal is set (and no fakeout)', () => {
    expect(computeRiskBlocker({ hasFakeout: false, hasReversal: true, hasExhaustion: false }, false))
      .toBe('Reversal risk is still active.');
  });

  it('returns exhaustion message when hasExhaustion is set (no fakeout/reversal)', () => {
    expect(computeRiskBlocker({ hasFakeout: false, hasReversal: false, hasExhaustion: true }, false))
      .toBe('An exhaustion warning is still active.');
  });

  it('returns state message when reversalRiskCurrent is true and no signal flags', () => {
    expect(computeRiskBlocker({ hasFakeout: false, hasReversal: false, hasExhaustion: false }, true))
      .toBe('Reversal risk pattern is still active.');
  });

  it('fakeout message takes priority over reversal and reversalRiskCurrent when all are set', () => {
    expect(computeRiskBlocker({ hasFakeout: true, hasReversal: true, hasExhaustion: true }, true))
      .toBe('A recent fakeout warning is still active.');
  });

  it('returns null when no flags are set and reversalRiskCurrent is false', () => {
    expect(computeRiskBlocker({ hasFakeout: false, hasReversal: false, hasExhaustion: false }, false))
      .toBeNull();
  });

  it('returns null when signalFlags is null and reversalRiskCurrent is false', () => {
    expect(computeRiskBlocker(null, false)).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// computePostureLabel
// ---------------------------------------------------------------------------

const BASE_GOOD = {
  score: 72,
  alignmentLabel: 'Aligned Up',
  volumeConfirms: true,
  persistenceGood: true,
  breadthUp: 0.55,
  historyWeak: false,
  hardRisk: false,
  breakoutUp: true,
  change1m: 0.3,
  change3m: 0.5,
};

describe('computePostureLabel – hard vetoes', () => {
  it('returns STAY CLEAR when hardRisk is true regardless of score', () => {
    expect(computePostureLabel({ ...BASE_GOOD, hardRisk: true })).toBe('STAY CLEAR');
  });

  it('returns STAY CLEAR when alignmentLabel is Aligned Down', () => {
    expect(computePostureLabel({ ...BASE_GOOD, alignmentLabel: 'Aligned Down' })).toBe('STAY CLEAR');
  });

  it('returns STAY CLEAR when score is below 42', () => {
    expect(computePostureLabel({ ...BASE_GOOD, score: 41 })).toBe('STAY CLEAR');
  });

  it('keeps canonical Fading and Fragile states non-bullish', () => {
    expect(computePostureLabel({ ...BASE_GOOD, canonicalState: 'Fading' })).toBe('WAIT');
    expect(computePostureLabel({ ...BASE_GOOD, canonicalState: 'Fragile' })).toBe('WAIT');
  });
});

describe('computePostureLabel – STRONG SETUP', () => {
  it('returns STRONG SETUP when all quality gates pass', () => {
    expect(computePostureLabel(BASE_GOOD)).toBe('STRONG SETUP');
  });

  it('does NOT return STRONG SETUP when historyWeak is true', () => {
    const result = computePostureLabel({ ...BASE_GOOD, historyWeak: true });
    expect(result).not.toBe('STRONG SETUP');
  });

  it('does NOT return STRONG SETUP when score is below 70', () => {
    const result = computePostureLabel({ ...BASE_GOOD, score: 69 });
    expect(result).not.toBe('STRONG SETUP');
  });

  it('does NOT return STRONG SETUP when breadth is unavailable', () => {
    expect(computePostureLabel({ ...BASE_GOOD, breadthUp: null })).toBe('WATCH CLOSE');
  });

  it('keeps the existing 0.45 breadth threshold unchanged', () => {
    expect(computePostureLabel({ ...BASE_GOOD, breadthUp: 0.45 })).toBe('STRONG SETUP');
    expect(computePostureLabel({ ...BASE_GOOD, breadthUp: 0.449 })).toBe('WATCH CLOSE');
  });
});

describe('computeBreadthRead', () => {
  it('keeps absent breadth unavailable without hostile-breadth claims', () => {
    const read = computeBreadthRead({ breadth_up: null });
    expect(read.available).toBe(false);
    expect(read.value).toBeNull();
    expect(read.status).toBe('Unavailable');
    expect(read.badge).toBeNull();
    expect(read.blocker).not.toBe('Most of the market is not helping it.');
    expect(JSON.stringify(read)).not.toContain('BREADTH WEAK');
  });

  it('keeps measured zero breadth genuinely weak', () => {
    expect(computeBreadthRead({ breadth_up: 0 })).toMatchObject({
      available: true,
      value: 0,
      status: 'Hostile',
      badge: 'BREADTH WEAK',
      blocker: 'Most of the market is not helping it.',
    });
  });

  it('preserves supportive and mixed thresholds', () => {
    expect(computeBreadthRead({ breadth_up: 0.56 }).status).toBe('Supportive');
    expect(computeBreadthRead({ breadth_up: 0.45 }).status).toBe('Mixed');
    expect(computeBreadthRead({ breadth_up: 0.44 }).status).toBe('Hostile');
  });
});

describe('computePostureLabel – WATCH CLOSE', () => {
  it('returns WATCH CLOSE when score >= 60, volumeConfirms, alignedUp (no persistence/breadth)', () => {
    expect(computePostureLabel({
      ...BASE_GOOD,
      score: 62,
      persistenceGood: false,
      breadthUp: 0.3,
      historyWeak: true,
    })).toBe('WATCH CLOSE');
  });
});

describe('computePostureLabel – EARLY SETUP', () => {
  it('returns EARLY SETUP when 1m+3m positive, volume confirms, breakout active, 1h not required', () => {
    expect(computePostureLabel({
      ...BASE_GOOD,
      score: 57,
      alignmentLabel: 'Mixed',   // 1h has NOT caught up yet
      volumeConfirms: true,
      breakoutUp: true,
      change1m: 0.4,
      change3m: 0.2,
      persistenceGood: false,
      breadthUp: 0.2,
    })).toBe('EARLY SETUP');
  });

  it('does NOT return EARLY SETUP when 1m is negative (shortTermUp false)', () => {
    expect(computePostureLabel({
      ...BASE_GOOD,
      score: 57,
      alignmentLabel: 'Mixed',
      volumeConfirms: true,
      breakoutUp: true,
      change1m: -0.1,  // negative 1m
      change3m: 0.5,
    })).toBe('WAIT');
  });

  it('does NOT return EARLY SETUP when 3m is negative', () => {
    expect(computePostureLabel({
      ...BASE_GOOD,
      score: 57,
      alignmentLabel: 'Mixed',
      volumeConfirms: true,
      breakoutUp: true,
      change1m: 0.2,
      change3m: -0.1,  // negative 3m
    })).toBe('WAIT');
  });

  it('does NOT return EARLY SETUP when breakoutUp is false', () => {
    expect(computePostureLabel({
      ...BASE_GOOD,
      score: 57,
      alignmentLabel: 'Mixed',
      volumeConfirms: true,
      breakoutUp: false,
      change1m: 0.3,
      change3m: 0.3,
    })).toBe('WAIT');
  });

  it('does NOT return EARLY SETUP when hardRisk is true', () => {
    expect(computePostureLabel({
      ...BASE_GOOD,
      score: 57,
      alignmentLabel: 'Mixed',
      volumeConfirms: true,
      breakoutUp: true,
      change1m: 0.3,
      change3m: 0.3,
      hardRisk: true,
    })).toBe('STAY CLEAR');
  });
});

describe('computePostureLabel – WAIT fallback', () => {
  it('returns WAIT when score is acceptable but no gate fires', () => {
    expect(computePostureLabel({
      score: 55,
      alignmentLabel: 'Mixed',
      volumeConfirms: false,
      persistenceGood: false,
      breadthUp: 0.2,
      historyWeak: false,
      hardRisk: false,
      breakoutUp: false,
      change1m: -0.1,
      change3m: 0.1,
    })).toBe('WAIT');
  });
});

// ---------------------------------------------------------------------------
// Exhaustion is caution, not a hard veto
// ---------------------------------------------------------------------------

// Exhaustion-only scenarios use computeSignalFlags to produce a real flags
// object, then verify computePostureLabel is NOT forced to STAY CLEAR.
// hasExhaustion should appear in the blocker message but must not collapse
// an otherwise valid early setup.

describe('exhaustion – caution not veto', () => {
  it('fresh exhaustion alone does NOT make hardRisk — posture can still be EARLY SETUP', () => {
    // hardRisk = hasFakeout || hasReversal || reversalRiskCurrent
    // hasExhaustion is excluded from hardRisk so this must not STAY CLEAR
    const hardRiskWithExhaustionOnly = false; // exhaustion removed from formula
    expect(computePostureLabel({
      ...BASE_GOOD,
      score: 57,
      alignmentLabel: 'Mixed',
      volumeConfirms: true,
      breakoutUp: true,
      change1m: 0.3,
      change3m: 0.3,
      hardRisk: hardRiskWithExhaustionOnly,
    })).toBe('EARLY SETUP');
  });

  it('fresh exhaustion alert is still flagged by computeSignalFlags', () => {
    const fresh = [makeAlert('exhaustion_signal', 2)];
    const flags = computeSignalFlags(fresh, NOW);
    expect(flags.hasExhaustion).toBe(true);
  });

  it('fresh exhaustion returns an exhaustion blocker message (caution visible in blockers)', () => {
    const flags = { hasFakeout: false, hasReversal: false, hasExhaustion: true };
    expect(computeRiskBlocker(flags, false)).toBe('An exhaustion warning is still active.');
  });

  it('exhaustion + genuine fakeout still causes STAY CLEAR (fakeout is the veto, not exhaustion)', () => {
    expect(computePostureLabel({
      ...BASE_GOOD,
      score: 57,
      alignmentLabel: 'Mixed',
      volumeConfirms: true,
      breakoutUp: true,
      change1m: 0.3,
      change3m: 0.3,
      hardRisk: true, // hasFakeout would drive this
    })).toBe('STAY CLEAR');
  });
});

// ---------------------------------------------------------------------------
// Event Evolution Reversal Risk — currentness gate
// ---------------------------------------------------------------------------

describe('isReversalRiskCurrent – veto when current, pass when stale', () => {
  it('current Reversal Risk (noConfirmMs < PRIORITY_FADING_MS) can reach STAY CLEAR via hardRisk', () => {
    // isReversalRiskCurrent returns true → hardRisk = true → STAY CLEAR
    const currentEntry = { stateLabel: 'Reversal Risk', noConfirmMs: 1 * 60 * 1000 };
    expect(isReversalRiskCurrent(currentEntry)).toBe(true);
    expect(computePostureLabel({
      ...BASE_GOOD,
      score: 57,
      alignmentLabel: 'Mixed',
      volumeConfirms: true,
      breakoutUp: true,
      change1m: 0.3,
      change3m: 0.3,
      hardRisk: isReversalRiskCurrent(currentEntry),
    })).toBe('STAY CLEAR');
  });

  it('stale risk becomes canonical Fading and cannot produce a bullish posture', () => {
    const staleEntry = { stateLabel: 'Fading', noConfirmMs: 5 * 60 * 1000 };
    expect(isReversalRiskCurrent(staleEntry)).toBe(false);
    expect(computePostureLabel({
      ...BASE_GOOD,
      score: 57,
      alignmentLabel: 'Mixed',
      volumeConfirms: true,
      breakoutUp: true,
      change1m: 0.3,
      change3m: 0.3,
      hardRisk: isReversalRiskCurrent(staleEntry),
      canonicalState: staleEntry.stateLabel,
    })).toBe('WAIT');
  });

  it('Dominant stateLabel is never a Reversal Risk regardless of noConfirmMs', () => {
    const dominantEntry = { stateLabel: 'Dominant', noConfirmMs: 0 };
    expect(isReversalRiskCurrent(dominantEntry)).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// Board/popup truthfulness: the board badges "Tape confirmed" at live_score
// >= 65. These two helpers keep the popup from contradicting that badge while
// still refusing to overstate the setup.
// ---------------------------------------------------------------------------

describe('buildWarmingSupports', () => {
  it('surfaces live tape strength while per-coin metrics are still warming', () => {
    expect(buildWarmingSupports({ live_score: 72 })).toEqual([
      'Live tape strength is 72/100.',
    ]);
  });

  it('stays silent below the board badge threshold', () => {
    expect(buildWarmingSupports({ live_score: 64 })).toEqual([]);
  });

  it('includes the exact boundary the board badge uses', () => {
    expect(buildWarmingSupports({ live_score: 65 })).toHaveLength(1);
  });

  it('stays silent when no live ranking is available', () => {
    expect(buildWarmingSupports(undefined)).toEqual([]);
    expect(buildWarmingSupports({})).toEqual([]);
    expect(buildWarmingSupports({ live_score: null })).toEqual([]);
    expect(buildWarmingSupports({ live_score: 'abc' })).toEqual([]);
  });

  it('never leaves supports empty on a coin the board is badging confirmed', () => {
    // The original defect: board shows "Tape confirmed", popup shows
    // "Nothing meaningful is confirming the setup yet."
    expect(buildWarmingSupports({ live_score: 67 }).length).toBeGreaterThan(0);
  });
});

describe('resolveWaitHeadline', () => {
  it('does not claim "no clean setup" when the board says tape confirmed', () => {
    const headline = resolveWaitHeadline({ breakoutUp: false, score: 67 });
    expect(headline).not.toMatch(/No clean setup/i);
    expect(headline).toMatch(/Tape strength is notable/);
  });

  it('keeps the plain wording below the badge threshold', () => {
    expect(resolveWaitHeadline({ breakoutUp: false, score: 58 })).toBe(
      'No clean setup is active right now.',
    );
  });

  it('still prioritises the breakout wording', () => {
    expect(resolveWaitHeadline({ breakoutUp: true, score: 72 })).toBe(
      'Breakout detected, but confirmation is incomplete.',
    );
    expect(resolveWaitHeadline({ breakoutUp: true, score: 20 })).toBe(
      'Breakout detected, but confirmation is incomplete.',
    );
  });

  it('switches wording exactly at the board badge boundary', () => {
    expect(resolveWaitHeadline({ breakoutUp: false, score: 65 })).toMatch(/Tape strength/);
    expect(resolveWaitHeadline({ breakoutUp: false, score: 64 })).toMatch(/No clean setup/);
  });

  it('does not call a fading push a breakout', () => {
    expect(resolveWaitHeadline({ breakoutUp: true, score: 72, fading: true })).toBe(
      'The earlier push has lost steam.',
    );
  });

  it('handles a missing score without claiming strength', () => {
    expect(resolveWaitHeadline({ breakoutUp: false, score: undefined })).toBe(
      'No clean setup is active right now.',
    );
  });
});

describe('computeFeedStatus – reports feed availability, not trust', () => {
  it('reports a live feed as Live', () => {
    expect(computeFeedStatus({ status: 'live' }, null)).toEqual({
      value: 'Live',
      tone: 'positive',
    });
  });

  it('reports a non-live feed as Cached', () => {
    expect(computeFeedStatus({ status: 'cached' }, null)).toEqual({
      value: 'Cached',
      tone: 'neutral',
    });
    expect(computeFeedStatus(null, null)).toEqual({ value: 'Cached', tone: 'neutral' });
  });

  it('reports an errored feed as Degraded, and the error outranks a live status', () => {
    expect(computeFeedStatus(null, new Error('boom'))).toEqual({
      value: 'Degraded',
      tone: 'negative',
    });
    expect(computeFeedStatus({ status: 'live' }, new Error('boom'))).toEqual({
      value: 'Degraded',
      tone: 'negative',
    });
  });

  it('never grades confidence — no trust vocabulary survives', () => {
    const values = [
      computeFeedStatus({ status: 'live' }, null).value,
      computeFeedStatus({ status: 'cached' }, null).value,
      computeFeedStatus(null, new Error('boom')).value,
    ];
    expect(values).not.toContain('High');
    expect(values).not.toContain('Medium');
    expect(values).not.toContain('Low');
  });
});

describe('buildCoinRead – one read, nothing beside it that argues', () => {
  // A coin that is falling on every timeframe, with shrinking volume.
  const falling = {
    ready: true,
    ranking: { live_score: 41, data_quality: 100, live_reasons: ['spot selling', 'breaking away from market'] },
    change1m: -0.4, change3m: -1.2, volumeChange1h: -30,
    alignmentLabel: 'Aligned Down', volumeConfirms: true, persistenceStreak: 13,
    signalFlags: {}, breakoutState: 'No breakout', breadthRead: { value: 0.5 },
  };
  // One that is rising with volume behind it.
  const rising = {
    ready: true,
    ranking: { live_score: 72, data_quality: 100, live_reasons: ['spot buying', 'breaking away from market'] },
    change1m: 0.4, change3m: 1.2, volumeChange1h: 40,
    alignmentLabel: 'Aligned Up', volumeConfirms: true, persistenceStreak: 4, priorityState: 'Dominant',
    signalFlags: { hasMomentum: true }, breakoutState: 'Breakout Up', breadthRead: { value: 0.6 },
  };

  it('never counts a fall as help', () => {
    const read = buildCoinRead(falling);
    expect(read.label).toBe('STAY CLEAR');
    // "spot buying" in the feed is not help while the price is dropping.
    expect(read.supports).toEqual([]);
    expect(buildCoinRead({ ...falling, ranking: { ...falling.ranking, live_reasons: ['spot buying'] } }).supports).toEqual([]);
    expect(read.blockers).toContain('It is falling on its own, apart from the wider market.');
    expect(read.blockers).toContain('Short-term direction is still down.');
    expect(read.invalidation).toBeNull();
  });

  it('says what would change Stay clear, naming every cause', () => {
    expect(buildCoinRead(falling).upgrade)
      .toBe('The price has to stop falling. Strength has to reach 42 (now 41).');
    const warned = buildCoinRead({ ...rising, signalFlags: { hasReversal: true } });
    expect(warned.label).toBe('STAY CLEAR');
    expect(warned.headline).toBe('A reversal warning is on, even though the price is ticking up.');
    expect(warned.upgrade).toBe('The warning has to clear.');
  });

  it('counts a rise as help, and breaking away as a good sign only on the way up', () => {
    const read = buildCoinRead(rising);
    expect(read.label).toBe('STRONG SETUP');
    expect(read.supports).toContain('A breakout signal is active.');
    expect(read.supports).toContain('Volume is supporting the move.');
    expect(read.blockers).toEqual([]);
    expect(read.invalidation).toMatch(/breakout fails/);
    expect(buildCoinRead({ ...rising, breakoutState: 'No breakout', signalFlags: {}, alignmentLabel: 'Mixed', ranking: { ...rising.ranking, live_score: 50 } }).supports)
      .toContain('Volume is supporting the move.');
  });

  it('does not call it a setup while the levels under the chart say Protect now', () => {
    const read = buildCoinRead({ ...rising, planSignal: { label: 'Protect now', tone: 'negative' } });
    expect([read.label, read.tone]).toEqual(['WAIT', 'neutral']);
    expect(read.headline).toBe('It was lining up, but the risk plan says “Protect now”.');
    expect(read.blockers[0]).toBe('The risk plan says “Protect now”.');
    expect(read.upgrade).toContain('The “Protect now” warning has to clear.');
    // A caution is a note beside the setup, not a reason to drop it.
    expect(buildCoinRead({ ...rising, planSignal: { label: 'Top watch', tone: 'caution' } }).label).toBe('STRONG SETUP');
  });

  it('does not present a breakout that has turned down as active', () => {
    const read = buildCoinRead({
      ...rising, change1m: -0.2, change3m: -0.6, alignmentLabel: 'Mixed', priorityState: 'Fading',
    });
    expect(read.label).toBe('WAIT');
    expect(read.headline).toBe('The earlier push has lost steam.');
    expect(read.supports).not.toContain('A breakout signal is active.');
    expect(read.blockers).toContain('An earlier breakout is losing steam.');
  });

  it('lists exactly what a Wait is still missing', () => {
    const read = buildCoinRead({
      ...rising, change1m: 0.1, change3m: -0.2, volumeChange1h: 4, volumeConfirms: false,
      alignmentLabel: 'Mixed', breakoutState: 'No breakout', signalFlags: {}, priorityState: null,
      ranking: { live_score: 52, data_quality: 100 },
    });
    expect(read.label).toBe('WAIT');
    expect(read.upgrade)
      .toBe('1m, 3m and 1h have to be up together. Volume has to rise with the price. Strength has to reach 60 (now 52).');
  });

  it('says it is still reading rather than giving a verdict too early', () => {
    expect(buildCoinRead({ ready: false, loading: true }).label).toBe('CHECKING');
    expect(buildCoinRead({ ready: false }).label).toBe('WAIT');
  });
});
