"""What an ordinary hour looks like for the coins the owner was alerted about.

The Scorecard shows where the price was an hour after each alert. A coin that
drifts or bounces around anyway would make any alert look meaningful, so each
coin's ordinary hour is set beside it, from Coinbase's hourly candles.
"""

import logging
import statistics
import threading
import time

HOUR_S = 3600
FRESH_S = 6 * 3600  # an ordinary hour barely changes; ask again after this
RETRY_S = 900  # a coin whose candles failed is asked again after this


def hour_stats(candles, now):
    """Rises, falls and the typical size of one hour, or None without candles.

    ``candles`` are [start, low, high, open, close, volume]; the hour that is
    still forming is left out.
    """
    up = down = 0
    sizes = []
    for candle in candles or []:
        try:
            start = float(candle[0])
            opened, closed = float(candle[3]), float(candle[4])
        except (TypeError, ValueError, IndexError):
            continue
        if opened <= 0 or start + HOUR_S > now:
            continue
        move = (closed / opened - 1) * 100
        sizes.append(abs(move))
        up += move > 0
        down += move < 0
    if not sizes:
        return None
    return {"up": up, "down": down, "size": round(statistics.median(sizes), 3)}


class UsualHours:
    """Each coin's ordinary hour, fetched in the background and kept a while.

    A page asks for dozens of coins at once, so no request waits for Coinbase:
    it gets what is known and the number of coins still on the way.
    """

    def __init__(self, fetch, pace=lambda: None, clock=time.time):
        self._fetch, self._pace, self._clock = fetch, pace, clock
        self._kept = {}  # symbol -> (asked_at, stats or None)
        self._queue = set()
        self._lock = threading.Lock()
        self._worker = None

    def lookup(self, symbols):
        """(stats by symbol, how many of ``symbols`` have not been tried yet)."""
        now = self._clock()
        with self._lock:
            for symbol in symbols:
                asked, stats = self._kept.get(symbol, (None, None))
                if asked is None or now - asked > (FRESH_S if stats else RETRY_S):
                    self._queue.add(symbol)
            known = {
                symbol: self._kept[symbol][1]
                for symbol in symbols
                if symbol in self._kept and self._kept[symbol][1]
            }
            waiting = sum(symbol not in self._kept for symbol in symbols)
            if self._queue and self._worker is None:
                self._worker = threading.Thread(
                    target=self._drain, name="usual-hours", daemon=True
                )
                self._worker.start()
        return known, waiting

    def wait(self, timeout=None):
        """Block until the background fetch is done (used by tests)."""
        worker = self._worker
        if worker is not None:
            worker.join(timeout)

    def _drain(self):
        while True:
            with self._lock:
                if not self._queue:
                    self._worker = None
                    return
                symbol = next(iter(self._queue))
            try:
                self._pace()
                stats = hour_stats(self._fetch(symbol), self._clock())
            except Exception:
                logging.warning("Scorecard: no candles for %s", symbol, exc_info=True)
                stats = None
            with self._lock:
                kept = self._kept.get(symbol, (None, None))[1]
                # A failed refresh keeps the figures already held.
                self._kept[symbol] = (self._clock(), stats or kept)
                self._queue.discard(symbol)
