"""Bounded, instance-owned persistence of engine-observed market ticks.

Ticker ingress submits at most one candidate per product per second to a
bounded in-memory queue. A dedicated worker performs PostgreSQL work through
an injected persistence capability, so telemetry latency and failure cannot
block the ticker decision path. Queue saturation and persistence errors drop
telemetry only; both remain observable through ``snapshot_health()``.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from queue import Empty, Full, Queue
import threading
import time
from typing import Optional

from business.market_data_ports import MarketDataPersistence
from calculation.formatter import safe_bid_ask_spread
from logging_service import get_logger


logger = get_logger("MarketTickRecorder")

_DEFAULT_MIN_INTERVAL_SECONDS = 1.0
_DEFAULT_RETENTION_DAYS = 7
_DEFAULT_SWEEP_INTERVAL_SECONDS = 3600
_DEFAULT_QUEUE_MAXSIZE = 1024
_WORKER_POLL_SECONDS = 0.1
_DEFAULT_STOP_JOIN_SECONDS = 1.0


def _positive_finite_or_none(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    try:
        candidate = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(candidate) or candidate <= 0:
        return None
    return candidate


@dataclass(frozen=True)
class _QueuedMarketTick:
    """One source observation attributed to its execution-product route."""

    product_id: str
    trading_product_id: str
    recorded_at: float
    price: float
    best_bid: Optional[float]
    best_ask: Optional[float]


class MarketTickRecorder:
    """Best-effort market telemetry with bounded asynchronous persistence."""

    def __init__(
        self,
        persistence: MarketDataPersistence,
        *,
        min_interval_seconds: float = _DEFAULT_MIN_INTERVAL_SECONDS,
        retention_days: int = _DEFAULT_RETENTION_DAYS,
        sweep_interval_seconds: int = _DEFAULT_SWEEP_INTERVAL_SECONDS,
        queue_maxsize: int = _DEFAULT_QUEUE_MAXSIZE,
    ) -> None:
        if persistence is None:
            raise ValueError("MarketTickRecorder requires persistence")
        if min_interval_seconds < 0:
            raise ValueError("min_interval_seconds must be non-negative")
        if retention_days <= 0:
            raise ValueError("retention_days must be positive")
        if sweep_interval_seconds <= 0:
            raise ValueError("sweep_interval_seconds must be positive")
        if queue_maxsize <= 0:
            raise ValueError("queue_maxsize must be positive")

        self._persistence = persistence
        self._min_interval_seconds = float(min_interval_seconds)
        self._retention_days = int(retention_days)
        self._sweep_interval_seconds = int(sweep_interval_seconds)
        self._queue: Queue[_QueuedMarketTick] = Queue(
            maxsize=int(queue_maxsize)
        )

        self._last_submitted_at: dict[tuple[str, str], float] = {}
        self._throttle_lock = threading.Lock()
        self._health_lock = threading.Lock()
        self._submitted = 0
        self._written = 0
        self._queue_dropped = 0
        self._write_failures = 0
        self._retention_failures = 0

        self._lifecycle_lock = threading.Lock()
        self._shutdown_event = threading.Event()
        self._started = False
        self._writer_thread: Optional[threading.Thread] = None
        self._retention_thread: Optional[threading.Thread] = None

    def record(
        self,
        product_id: str,
        price: Optional[float],
        best_bid: Optional[float] = None,
        best_ask: Optional[float] = None,
        now: Optional[float] = None,
        *,
        trading_product_id: Optional[str] = None,
    ) -> bool:
        """Submit one downsampled tick without performing database work.

        ``True`` means the sample was accepted by the bounded queue, not that
        PostgreSQL has committed it. ``False`` means invalid input, throttle,
        shutdown, or telemetry-only queue loss.
        """

        effective_trading_product_id = trading_product_id or product_id
        if not product_id or not effective_trading_product_id or price is None:
            return False
        if self._shutdown_event.is_set():
            return False

        try:
            price_value = float(price)
            recorded_at = time.time() if now is None else float(now)
        except (TypeError, ValueError, OverflowError):
            return False
        if (
            not math.isfinite(price_value)
            or price_value <= 0
            or not math.isfinite(recorded_at)
        ):
            return False

        admitted_bid = _positive_finite_or_none(best_bid)
        admitted_ask = _positive_finite_or_none(best_ask)
        if (
            admitted_bid is not None
            and admitted_ask is not None
            and safe_bid_ask_spread(admitted_bid, admitted_ask) is None
        ):
            admitted_bid = None
            admitted_ask = None

        queued_tick = _QueuedMarketTick(
            product_id=str(product_id),
            trading_product_id=str(effective_trading_product_id),
            recorded_at=recorded_at,
            price=price_value,
            best_bid=admitted_bid,
            best_ask=admitted_ask,
        )

        with self._throttle_lock:
            if self._shutdown_event.is_set():
                return False
            route_key = (
                queued_tick.product_id,
                queued_tick.trading_product_id,
            )
            last = self._last_submitted_at.get(route_key, 0.0)
            if (recorded_at - last) < self._min_interval_seconds:
                return False

            # Preserve the old recorder's failure throttle: even a failed or
            # dropped attempt suppresses another candidate until the next
            # interval, avoiding a hot-loop against unavailable telemetry.
            self._last_submitted_at[route_key] = recorded_at
            try:
                self._queue.put_nowait(queued_tick)
            except Full:
                with self._health_lock:
                    self._queue_dropped += 1
                return False

        with self._health_lock:
            self._submitted += 1
        return True

    def _write_loop(self) -> None:
        while not self._shutdown_event.is_set() or not self._queue.empty():
            try:
                tick = self._queue.get(timeout=_WORKER_POLL_SECONDS)
            except Empty:
                continue

            try:
                self._persistence.insert_market_tick(
                    product_id=tick.product_id,
                    trading_product_id=tick.trading_product_id,
                    recorded_at=tick.recorded_at,
                    price=tick.price,
                    best_bid=tick.best_bid,
                    best_ask=tick.best_ask,
                )
            except Exception as exc:
                with self._health_lock:
                    self._write_failures += 1
                logger.warning(
                    "market_tick insert failed for %s: %s: %s",
                    tick.product_id,
                    type(exc).__name__,
                    exc,
                )
            else:
                with self._health_lock:
                    self._written += 1
            finally:
                self._queue.task_done()

    def sweep_once(self) -> int:
        """Delete expired telemetry, swallowing persistence failures."""

        try:
            return self._persistence.delete_market_ticks_older_than(
                self._retention_days
            )
        except Exception as exc:
            with self._health_lock:
                self._retention_failures += 1
            logger.warning("market_tick retention sweep failed: %s", exc)
            return 0

    def _retention_loop(self) -> None:
        while not self._shutdown_event.is_set():
            deleted = self.sweep_once()
            if deleted:
                logger.info("market_tick retention: removed %s rows", deleted)
            if self._shutdown_event.wait(self._sweep_interval_seconds):
                return

    def start(self) -> None:
        """Start the writer and retention workers exactly once."""

        with self._lifecycle_lock:
            if self._shutdown_event.is_set():
                raise RuntimeError("MarketTickRecorder cannot start after stop")
            if self._started:
                return

            writer = threading.Thread(
                target=self._write_loop,
                name="market-tick-writer",
                daemon=True,
            )
            retention = threading.Thread(
                target=self._retention_loop,
                name="market-tick-retention",
                daemon=True,
            )
            self._writer_thread = writer
            self._retention_thread = retention
            try:
                writer.start()
                retention.start()
            except Exception:
                self._shutdown_event.set()
                raise
            self._started = True

    def stop(
        self,
        join_timeout_seconds: float = _DEFAULT_STOP_JOIN_SECONDS,
    ) -> None:
        """Signal sticky stop and perform bounded worker joins."""

        with self._lifecycle_lock:
            self._shutdown_event.set()
            workers = (self._writer_thread, self._retention_thread)
        timeout = max(0.0, float(join_timeout_seconds))
        current = threading.current_thread()
        for worker in workers:
            if worker is None or worker is current or not worker.is_alive():
                continue
            worker.join(timeout=timeout)

    def snapshot_health(self) -> dict[str, int | bool]:
        """Return a detached process-local telemetry health snapshot."""

        with self._health_lock:
            return {
                "started": self._started,
                "stopping": self._shutdown_event.is_set(),
                "queue_depth": self._queue.qsize(),
                "queue_capacity": self._queue.maxsize,
                "submitted": self._submitted,
                "written": self._written,
                "queue_dropped": self._queue_dropped,
                "write_failures": self._write_failures,
                "retention_failures": self._retention_failures,
            }
