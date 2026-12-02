"""Bounded in-process delivery for durable stealth lifecycle evidence."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import threading
from types import MappingProxyType
from typing import Any, Callable, Mapping, Optional
import uuid

from core.execution_ports import StealthLifecycleDeliveryPersistence
from core.models import StealthLifecycleOutboxRecord, StealthLifecycleRequeueResult
from logging_service import get_logger


logger = get_logger("StealthLifecycleDispatcher")

DEFAULT_BATCH_SIZE = 32
DEFAULT_POLL_SECONDS = 1.0
DEFAULT_LEASE_SECONDS = 30
DEFAULT_MAX_ATTEMPTS = 10
DEFAULT_MAX_BACKOFF_SECONDS = 60.0
DEFAULT_STOP_JOIN_SECONDS = 5.0


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _json_health_value(value: Any) -> Any:
    """Detach persistence health and normalize datetimes for JSON surfaces."""

    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, Mapping):
        return {str(key): _json_health_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_health_value(item) for item in value]
    return deepcopy(value)


class StealthLifecycleWakeSignal:
    """Coalescing in-process hint; the durable poll remains authoritative."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def notify_lifecycle_delivery(self) -> None:
        self._event.set()

    def clear(self) -> None:
        self._event.clear()

    def wait(self, *, timeout: float) -> bool:
        notified = self._event.wait(timeout=timeout)
        self._event.clear()
        return notified


class StealthLifecycleDispatcher:
    """Lease, project, and acknowledge outbox rows without pausing trading."""

    def __init__(
        self,
        *,
        persistence: StealthLifecycleDeliveryPersistence,
        batch_size: int = DEFAULT_BATCH_SIZE,
        poll_seconds: float = DEFAULT_POLL_SECONDS,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        max_backoff_seconds: float = DEFAULT_MAX_BACKOFF_SECONDS,
        stop_join_seconds: float = DEFAULT_STOP_JOIN_SECONDS,
        clock: Callable[[], datetime] = _utc_now,
        lease_owner: Optional[str] = None,
        wake_signal: Optional[StealthLifecycleWakeSignal] = None,
    ) -> None:
        if persistence is None:
            raise ValueError("StealthLifecycleDispatcher requires persistence")
        if isinstance(batch_size, bool) or batch_size <= 0:
            raise ValueError("batch_size must be positive")
        if poll_seconds <= 0:
            raise ValueError("poll_seconds must be positive")
        if isinstance(lease_seconds, bool) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        if isinstance(max_attempts, bool) or max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        if max_backoff_seconds <= 0:
            raise ValueError("max_backoff_seconds must be positive")
        if stop_join_seconds <= 0:
            raise ValueError("stop_join_seconds must be positive")
        if not callable(clock):
            raise TypeError("clock must be callable")

        self._persistence = persistence
        self._batch_size = int(batch_size)
        self._poll_seconds = float(poll_seconds)
        self._lease_seconds = int(lease_seconds)
        self._max_attempts = int(max_attempts)
        self._max_backoff_seconds = float(max_backoff_seconds)
        self._stop_join_seconds = float(stop_join_seconds)
        self._clock = clock
        self._lease_owner = lease_owner or f"stealth-lifecycle-{uuid.uuid4()}"
        self._wake_signal = wake_signal or StealthLifecycleWakeSignal()

        self._lifecycle_lock = threading.Lock()
        self._health_lock = threading.Lock()
        self._shutdown_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._durable_health: dict[str, Any] = {
            "status_counts": {},
            "total_undelivered": 0,
            "oldest_undelivered_at": None,
            "quarantines": [],
        }
        self._storage_available = False
        self._last_success_at: Optional[datetime] = None
        self._last_error: Optional[str] = None

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def _record_storage_error(self, error: Exception) -> None:
        with self._health_lock:
            self._storage_available = False
            self._last_error = f"{type(error).__name__}: {error}"

    def _refresh_durable_health(self, *, raise_on_failure: bool = False) -> None:
        try:
            health = dict(
                self._persistence.get_stealth_lifecycle_delivery_health()
            )
        except Exception as error:
            self._record_storage_error(error)
            if raise_on_failure:
                raise RuntimeError(
                    "Stealth lifecycle delivery storage is unavailable"
                ) from error
            return
        with self._health_lock:
            self._durable_health = health
            self._storage_available = True

    def start(self) -> None:
        """Probe storage synchronously, then start the owned worker once."""

        with self._lifecycle_lock:
            if self.is_running:
                return
            self._refresh_durable_health(raise_on_failure=True)
            self._shutdown_event.clear()
            self._wake_signal.clear()
            self._thread = threading.Thread(
                target=self._run,
                daemon=True,
                name="StealthLifecycleDispatcher",
            )
            self._thread.start()
        logger.info("Stealth lifecycle delivery started")

    def stop(self) -> None:
        """Stop within a bound; unclaimed or leased rows remain durable."""

        with self._lifecycle_lock:
            self._shutdown_event.set()
            self._wake_signal.notify_lifecycle_delivery()
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=self._stop_join_seconds)
        if thread is not None and thread.is_alive():
            with self._health_lock:
                self._last_error = (
                    "Stealth lifecycle worker did not stop within its bound"
                )
            logger.error("Stealth lifecycle delivery stop timed out")
        else:
            logger.info("Stealth lifecycle delivery stopped")

    def _retry_delay(self, record: StealthLifecycleOutboxRecord) -> float:
        exponent = max(record.attempt_count - 1, 0)
        return min(float(2**exponent), self._max_backoff_seconds)

    def _deliver_one(self, record: StealthLifecycleOutboxRecord) -> None:
        now = self._clock()
        try:
            self._persistence.deliver_stealth_lifecycle_outbox(
                outbox_id=record.outbox_id,
                event_id=record.transition.event_id,
                lease_owner=self._lease_owner,
                now=now,
            )
        except Exception as delivery_error:
            next_attempt_at = now + timedelta(
                seconds=self._retry_delay(record)
            )
            try:
                status = (
                    self._persistence.mark_stealth_lifecycle_delivery_failed(
                        outbox_id=record.outbox_id,
                        event_id=record.transition.event_id,
                        lease_owner=self._lease_owner,
                        error=(
                            f"{type(delivery_error).__name__}: "
                            f"{delivery_error}"
                        ),
                        now=now,
                        next_attempt_at=next_attempt_at,
                        max_attempts=self._max_attempts,
                    )
                )
            except Exception as failure_error:
                self._record_storage_error(failure_error)
                logger.exception(
                    "Lifecycle delivery failure could not release event %s",
                    record.transition.event_id,
                )
                return
            with self._health_lock:
                self._last_error = (
                    f"event_id={record.transition.event_id} "
                    f"status={status.value} "
                    f"error={type(delivery_error).__name__}: {delivery_error}"
                )
            logger.warning(
                "Lifecycle delivery event %s moved to %s",
                record.transition.event_id,
                status.value,
            )
            return

        with self._health_lock:
            self._storage_available = True
            self._last_success_at = now
            self._last_error = None

    def _run(self) -> None:
        try:
            while not self._shutdown_event.is_set():
                now = self._clock()
                try:
                    records = list(
                        self._persistence.claim_stealth_lifecycle_outbox(
                            lease_owner=self._lease_owner,
                            now=now,
                            limit=self._batch_size,
                            lease_seconds=self._lease_seconds,
                        )
                    )
                except Exception as error:
                    self._record_storage_error(error)
                    logger.exception("Lifecycle outbox claim failed")
                    self._wake_signal.wait(timeout=self._poll_seconds)
                    continue

                with self._health_lock:
                    self._storage_available = True
                for record in records:
                    if self._shutdown_event.is_set():
                        break
                    self._deliver_one(record)
                self._refresh_durable_health()
                if not records:
                    self._wake_signal.wait(timeout=self._poll_seconds)
        except Exception as error:
            self._record_storage_error(error)
            logger.exception("Stealth lifecycle delivery worker exited")

    def snapshot_health(self) -> Mapping[str, Any]:
        """Return detached worker and durable evidence health."""

        captured_at = self._clock()
        with self._health_lock:
            payload = {
                "worker_running": self.is_running,
                "storage_available": self._storage_available,
                **_json_health_value(self._durable_health),
                "last_success_at": _json_health_value(self._last_success_at),
                "last_error": self._last_error,
                "captured_at": _json_health_value(captured_at),
            }
        return MappingProxyType(payload)

    def requeue_quarantined(
        self,
        event_id: str,
    ) -> StealthLifecycleRequeueResult:
        """Requeue one exact quarantined event and wake its ordered lane."""

        result = self._persistence.requeue_stealth_lifecycle_outbox(
            event_id,
            now=self._clock(),
        )
        self._refresh_durable_health()
        self._wake_signal.notify_lifecycle_delivery()
        return result
