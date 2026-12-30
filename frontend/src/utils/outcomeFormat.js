// How a time and a later price move read, shared by the coin window's Track
// Record and the Alerts page so one number cannot be written two ways.

const CLOCK = new Intl.DateTimeFormat('en-US', { hour: 'numeric', minute: '2-digit' });

// "9:10 PM". Some browsers put a narrow no-break space before the PM.
export const clockTime = (ts) => CLOCK.format(ts * 1000).replace(/\s/g, ' ');

export const dayName = (ts) => {
  const day = new Date(ts * 1000);
  const today = new Date();
  const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
  if (day.toDateString() === today.toDateString()) return 'Today';
  if (day.toDateString() === yesterday.toDateString()) return 'Yesterday';
  return day.toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    ...(day.getFullYear() !== today.getFullYear() && { year: 'numeric' }),
  });
};

// Rounded before the sign is read, so a hair under zero isn't "-0.00%".
const roundMove = (pct) => Math.round(pct * 100) / 100;

export const formatMove = (pct) => {
  const move = roundMove(pct);
  return `${move > 0 ? '+' : ''}${move.toFixed(2)}%`;
};

export const moveTone = (pct) => {
  const move = roundMove(pct);
  if (move === 0) return 'flat';
  return move > 0 ? 'up' : 'down';
};
