import React from 'react';

// The one read of a coin, at the top of the coin window: whether now is a place
// to buy it, why, and what would change that. Nothing else in the window gives a
// second answer. Under it, the levels from the risk plan.

const finite = (value) => typeof value === 'number' && Number.isFinite(value);
const positive = (value) => finite(value) && value > 0;

const defaultPlanPrice = (value) => (positive(value)
  ? `$${value.toLocaleString(undefined, { maximumFractionDigits: value >= 1000 ? 2 : value >= 1 ? 4 : value >= 0.01 ? 6 : 8 })}`
  : '—');

/** What each tape posture is called on screen. */
export const VERDICT_WORDS = {
  CHECKING: 'Checking…',
  'STAY CLEAR': 'Stay clear',
  WAIT: 'Wait',
  'WATCH CLOSE': 'Watch closely',
  'EARLY SETUP': 'Early setup',
  'STRONG SETUP': 'Strong setup',
};

const defaultMove = (value) => `${value > 0 ? '+' : ''}${value.toFixed(2)}%`;

/**
 * The live moves the read rests on, one line. Missing ones are left out. The
 * score and rank join them only when they back the verdict: a high number beside
 * "Stay clear" or "Wait" reads as a second answer.
 */
function factsLine(changes, ranking, tone, formatMove) {
  const facts = [['1m', changes?.change1m], ['3m', changes?.change3m], ['1h', changes?.change1h]]
    .filter(([, value]) => finite(value))
    .map(([name, value]) => `${name} ${formatMove(value)}`);
  const score = ranking?.live_score;
  if (tone === 'positive' && score !== null && score !== undefined && finite(Number(score))) {
    const rank = Number(ranking.live_rank);
    const size = Number(ranking.universe_size);
    facts.push(rank > 0 && size > 0 ? `strength ${score}/100, rank ${rank} of ${size}` : `strength ${score}/100`);
  }
  return facts.join(' · ');
}

/**
 * Everything the block shows, as plain data.
 *
 * `posture` is the read ({label, tone, headline, upgrade}), `changes` the live
 * 1m/3m/1h moves, `liveRanking` the live tape rank, `plan` the risk-levels plan
 * and `held` one line about the owner's position, when they hold the coin.
 */
export function buildCoinStrip({
  plan = null, posture = null, liveRanking = null, changes = null, held = null,
  formatPlanPrice = defaultPlanPrice, formatMove = defaultMove,
} = {}) {
  const stop = plan?.available ? plan.stop || {} : {};
  const profit = plan?.available ? plan.profit || {} : {};
  const price = (value) => (positive(value) ? formatPlanPrice(value) : '—');
  // Only a pair under the live price is shown. Without one, the level on file stands alone.
  const waiting = !positive(stop.trigger_price) && !positive(stop.passed_price) && positive(stop.level_on_file);

  const levels = [
    {
      key: 'support',
      label: 'Support fails',
      value: price(stop.invalidation_price),
      title: 'Recent structural support from the risk plan. An hourly close below it weakens the setup.',
    },
    {
      key: 'stop',
      label: waiting ? 'Stop level (price not live)' : 'Stop / limit (uncal.)',
      value: waiting ? price(stop.level_on_file) : `${price(stop.trigger_price)} / ${price(stop.limit_price)}`,
      title: stop.note || 'Suggested stop trigger, then the sell limit. The limit is an uncalibrated placeholder, not a liquidity estimate.',
    },
    {
      key: 'trim',
      label: 'First trim',
      value: price(profit.first_trim_price),
      title: 'The risk plan\'s first trim area.',
    },
  ];

  return {
    verdict: VERDICT_WORDS[posture?.label] || 'Wait',
    tone: posture?.tone || 'neutral',
    reason: posture?.headline || 'Not enough live price history yet.',
    next: posture?.upgrade || null,
    nextLabel: posture?.nextLabel || 'What would change it',
    facts: factsLine(changes, liveRanking, posture?.tone, formatMove),
    held,
    levels,
  };
}

export default function CoinHeaderStrip(props) {
  const strip = buildCoinStrip(props);
  return (
    <section className={`cp-strip cp-strip--${strip.tone}`} data-testid="coin-strip" aria-label="Coin summary">
      <div className="cp-strip__read">
        <strong className="cp-strip__verdict" data-testid="coin-verdict">{strip.verdict}</strong>
        <p className="cp-strip__headline" data-testid="coin-strip-headline">{strip.reason}</p>
      </div>
      {strip.next ? <p className="cp-strip__line" data-testid="coin-strip-next"><span>{strip.nextLabel}</span> {strip.next}</p> : null}
      {strip.held ? <p className="cp-strip__line" data-testid="coin-strip-held"><span>You hold it</span> {strip.held}</p> : null}
      {strip.facts ? <p className="cp-strip__facts" data-testid="coin-strip-facts">{strip.facts}</p> : null}
      <dl className="cp-strip__levels" data-testid="coin-strip-levels">
        {strip.levels.map((level) => (
          <div key={level.key} className={`cp-strip__level cp-strip__level--${level.key}`} title={level.title}>
            <dt>{level.label}</dt>
            <dd>{level.value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
