"""Closed-candle evidence producer for the paper decision loop's allowlist.

A single background thread fetches up to 300 one-hour and 300 fifteen-minute
Coinbase candles for each allowlisted product after each UTC 15-minute close
(the one-hour series only when a new hour has closed), keeps closed bars only,
and publishes two ``trade-evidence-envelope-v1`` envelopes per product:

* ``chart_read``: ``build_wave_analysis`` over the closed 1h bars, actionable,
  good for one hour after the newest closed bar.
* ``structure_posture``: ``radar_structure`` over the closed 15m and 1h bars,
  context only, with its cutoff at the newest closed 15m bar's close (not the
  wall-clock quarter hour, which would overstate freshness while a feed lags).

Every HTTP fetch, resample and wave read runs on this thread, outside the
cache lock. The lock only guards swapping a finished entry into the published
map and copying that map out, so a reader never waits on the network.

This module reads public market data only. It never authenticates with
Coinbase and never submits, edits or cancels an order.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import copy
import logging
import math
import threading
import time
from typing import Any

from trade_input_contract import chart_read_envelope, structure_posture_envelope

logger = logging.getLogger(__name__)

STEP_15M = 900
STEP_1H = 3600
CANDLE_COUNT = 300
# Coinbase publishes a bar a few seconds after it closes.
SETTLE_SECONDS = 5.0
RETRY_BASE_SECONDS = 5.0
RETRY_MAX_SECONDS = 120.0
MAX_RETRIES_PER_BOUNDARY = 6
IDLE_WAKE_SECONDS = 60.0

FetchCandles = Callable[[str, int, int], Any]
ClosedFilter = Callable[[Any, int, float], list]


def _default_closed(candles: Any, step: int, now: float) -> list:
    rows = []
    for candle in candles or []:
        try:
            if float(candle[0]) + step <= now:
                rows.append(candle)
        except (TypeError, ValueError, IndexError):
            continue
    rows.sort(key=lambda candle: float(candle[0]))
    return rows


def clean_closed_candles(
    candles: Any,
    step: int,
    now: float,
    *,
    closed_filter: ClosedFilter | None = None,
) -> list[list[float]]:
    """Closed, well-formed, grid-aligned bars, deduplicated, strictly ascending.

    ``closed_filter`` (``app._closed_candles``) drops bars that have not closed
    by ``now``. A repeated open time keeps its first occurrence: Coinbase
    lists newest first, so that is the latest copy of the bar.
    """
    closed = (closed_filter or _default_closed)(candles, step, now)
    by_open: dict[float, list[float]] = {}
    for candle in closed:
        if not isinstance(candle, (list, tuple)) or len(candle) < 6:
            continue
        try:
            values = [float(value) for value in candle[:6]]
        except (TypeError, ValueError, OverflowError):
            continue
        if not all(math.isfinite(value) for value in values):
            continue
        opened = values[0]
        if opened < 0 or opened % step or opened + step > now:
            continue
        by_open.setdefault(opened, [int(opened), *values[1:]])
    return [by_open[key] for key in sorted(by_open)]


def build_product_evidence(
    product_id: str,
    closed_1h: list[list[float]],
    closed_15m: list[list[float]],
    *,
    read_as_of: float,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Both envelopes for one product from already-cleaned closed bars.

    ``read_as_of`` bounds the bars the reads may use. ``available_at_ts`` is
    sampled after the reads finish, so it is the time the evidence actually
    existed.
    """
    try:
        from chart_reader import build_wave_analysis
        from chart_structure import radar_structure
    except ImportError:  # pragma: no cover - package-relative import
        from backend.chart_reader import build_wave_analysis
        from backend.chart_structure import radar_structure

    wave = build_wave_analysis(closed_1h, "1h", as_of_ts=read_as_of)
    structure = radar_structure(closed_15m, closed_1h, as_of_ts=read_as_of)
    available = max(float(clock()), float(read_as_of))
    chart_read = chart_read_envelope(
        {"wave_analysis": wave},
        product_id=product_id,
        as_of_ts=available,
        timeframe="1h",
        structure=structure,
    )
    posture = None
    if closed_15m:
        posture = structure_posture_envelope(
            structure,
            product_id=product_id,
            as_of_ts=available,
            evidence_cutoff_ts=closed_15m[-1][0] + STEP_15M,
        )
    return {
        "product_id": product_id,
        "computed_at": available,
        "read_as_of": float(read_as_of),
        "last_closed_1h_open": closed_1h[-1][0] if closed_1h else None,
        "last_closed_15m_open": closed_15m[-1][0] if closed_15m else None,
        "structure": structure,
        "trade_evidence": {
            "chart_read": chart_read,
            "structure_posture": posture,
        },
    }


def _expected_last_open(now: float, step: int) -> float:
    """Open time of the newest bar that has closed by ``now``."""
    return math.floor(now / step) * step - step


class PaperLoopFeed:
    """Background producer plus a short-lock published cache."""

    def __init__(
        self,
        products: Iterable[str],
        fetch_candles: FetchCandles,
        *,
        closed_filter: ClosedFilter | None = None,
        clock: Callable[[], float] = time.time,
        on_cycle: Callable[[], Any] | None = None,
        settle_seconds: float = SETTLE_SECONDS,
    ) -> None:
        self.products = tuple(dict.fromkeys(str(p).upper() for p in products))
        self._fetch = fetch_candles
        self._closed_filter = closed_filter
        self._clock = clock
        self._on_cycle = on_cycle
        self._settle = float(settle_seconds)
        self._lock = threading.Lock()
        self._published: dict[str, dict[str, Any]] = {}
        self._series_1h: dict[str, list[list[float]]] = {}
        self._next_due = {product: 0.0 for product in self.products}
        self._retries = {product: 0 for product in self.products}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lifecycle = threading.Lock()

    # ── published cache ────────────────────────────────────────────────────

    def snapshot(self) -> dict[str, dict[str, Any]]:
        """Deep copy of the published entries; the lock is held only to copy
        the references (entries are replaced whole, never mutated)."""
        with self._lock:
            entries = dict(self._published)
        return copy.deepcopy(entries)

    def _publish(self, product: str, entry: dict[str, Any]) -> None:
        with self._lock:
            self._published[product] = entry

    # ── one refresh ────────────────────────────────────────────────────────

    def _fetch_closed(self, product: str, step: int, now: float) -> list | None:
        raw = self._fetch(product, step, CANDLE_COUNT)
        if not raw:
            return None
        return clean_closed_candles(raw, step, now, closed_filter=self._closed_filter)

    def refresh(self, product: str) -> bool:
        """Fetch, read and publish one product. True when both series reached
        the newest closed boundary; False asks the scheduler for a retry."""
        now = self._clock()
        expected_1h = _expected_last_open(now, STEP_1H)
        expected_15m = _expected_last_open(now, STEP_15M)
        series_1h = self._series_1h.get(product) or []
        if not series_1h or series_1h[-1][0] < expected_1h:
            fetched = self._fetch_closed(product, STEP_1H, now)
            if fetched:
                series_1h = fetched
                self._series_1h[product] = fetched
        closed_15m = self._fetch_closed(product, STEP_15M, now) or []
        if not series_1h:
            return False
        entry = build_product_evidence(
            product,
            series_1h,
            closed_15m,
            read_as_of=self._clock(),
            clock=self._clock,
        )
        self._publish(product, entry)
        return bool(
            series_1h[-1][0] >= expected_1h
            and closed_15m
            and closed_15m[-1][0] >= expected_15m
        )

    def _schedule(
        self,
        product: str,
        complete: bool,
        now: float,
        started: float | None = None,
    ) -> None:
        # A UTC 15m close (every 1h close is one too) that passed while this
        # refresh ran is not in what it fetched: refresh right after it
        # settles rather than waiting for the following quarter hour.
        crossed = math.floor(now / STEP_15M) * STEP_15M
        if started is not None and started < crossed <= now:
            self._retries[product] = 0
            self._next_due[product] = crossed + self._settle
            return
        boundary = crossed + STEP_15M + self._settle
        if complete:
            self._retries[product] = 0
            self._next_due[product] = boundary
            return
        self._retries[product] += 1
        if self._retries[product] > MAX_RETRIES_PER_BOUNDARY:
            # Give up on this boundary; the next close starts afresh.
            self._retries[product] = 0
            self._next_due[product] = boundary
            return
        delay = min(
            RETRY_BASE_SECONDS * 2 ** (self._retries[product] - 1), RETRY_MAX_SECONDS
        )
        self._next_due[product] = min(now + delay, boundary)

    def run_due(self) -> list[str]:
        """Refresh every product that is due. Returns the products refreshed."""
        refreshed = []
        for product in self.products:
            if self._stop.is_set():
                break
            started = self._clock()
            if started < self._next_due[product]:
                continue
            try:
                complete = self.refresh(product)
            except Exception:
                logger.warning(
                    "[PaperLoopFeed] refresh failed for %s", product, exc_info=True
                )
                complete = False
            self._schedule(product, complete, self._clock(), started)
            refreshed.append(product)
        return refreshed

    def seconds_until_due(self) -> float:
        if not self._next_due:
            return IDLE_WAKE_SECONDS
        return max(0.0, min(self._next_due.values()) - self._clock())

    # ── thread ─────────────────────────────────────────────────────────────

    def _run(self) -> None:
        while not self._stop.is_set():
            self.run_due()
            if self._on_cycle is not None:
                try:
                    self._on_cycle()
                except Exception:
                    logger.debug("[PaperLoopFeed] cycle hook failed", exc_info=True)
            self._stop.wait(min(max(self.seconds_until_due(), 1.0), IDLE_WAKE_SECONDS))

    def start(self) -> "PaperLoopFeed":
        """Start the worker unless one is alive.

        A worker that was asked to stop but has not exited yet (a ``stop()``
        that timed out while it was blocked in a fetch) is never joined by a
        second one: ``start()`` leaves it alone until it has actually exited.
        """
        with self._lifecycle:
            thread = self._thread
            if thread is not None and thread.is_alive():
                return self
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="paper-loop-feed", daemon=True
            )
            self._thread.start()
        return self

    def stop(self, timeout: float = 5.0) -> bool:
        """Ask the worker to exit and wait up to ``timeout``. True once it has.

        If it is still alive afterwards, its handle and the stop request are
        kept, so ``running`` is False, ``stopping`` is True, and ``start()``
        will not launch a duplicate.
        """
        with self._lifecycle:
            self._stop.set()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        with self._lifecycle:
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None
            return self._thread is None or not self._thread.is_alive()

    @property
    def stop_requested(self) -> bool:
        return self._stop.is_set()

    @property
    def stopping(self) -> bool:
        """Asked to stop, but the worker has not exited yet."""
        thread = self._thread
        return self._stop.is_set() and thread is not None and thread.is_alive()

    @property
    def running(self) -> bool:
        thread = self._thread
        return not self._stop.is_set() and thread is not None and thread.is_alive()


def published_inputs(
    snapshot: Mapping[str, Mapping[str, Any]], products: Iterable[str]
) -> list[tuple[str, Mapping[str, Any]]]:
    """``(product, entry)`` for each allowlisted product that has an entry."""
    return [
        (product, snapshot[product])
        for product in products
        if isinstance(snapshot.get(product), Mapping)
    ]


__all__ = [
    "PaperLoopFeed",
    "build_product_evidence",
    "clean_closed_candles",
    "published_inputs",
]
