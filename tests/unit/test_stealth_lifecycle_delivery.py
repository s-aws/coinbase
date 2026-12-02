"""Owned-worker contracts for durable stealth lifecycle delivery."""

from datetime import datetime, timezone
from threading import Event
import uuid

import pytest

from business.stealth_lifecycle_delivery import (
    StealthLifecycleDispatcher,
    StealthLifecycleWakeSignal,
)
from core.enums import (
    StealthLifecycleDeliveryStatus,
    StealthLifecycleEvent,
    StealthOrderStatus,
)
from core.models import (
    StealthLifecycleOutboxRecord,
    StealthLifecycleRequeueResult,
    StealthLifecycleTransition,
)


def _record(*, attempt_count: int = 1) -> StealthLifecycleOutboxRecord:
    now = datetime.now(timezone.utc)
    transition = StealthLifecycleTransition(
        event_id=str(uuid.uuid4()),
        client_order_id=str(uuid.uuid4()),
        root_client_order_id=str(uuid.uuid4()),
        event=StealthLifecycleEvent.CONDITION_MET,
        status_from=StealthOrderStatus.PENDING,
        status_to=StealthOrderStatus.TRIGGERED,
        occurred_at=now,
        contract_version=2,
    )
    return StealthLifecycleOutboxRecord(
        outbox_id=1,
        transition=transition,
        delivery_status=StealthLifecycleDeliveryStatus.LEASED,
        attempt_count=attempt_count,
        next_attempt_at=now,
        enqueued_at=now,
    )


def _durable_health():
    return {
        "status_counts": {
            status.value: 0 for status in StealthLifecycleDeliveryStatus
        },
        "total_undelivered": 0,
        "oldest_undelivered_at": None,
        "quarantines": [],
    }


class _Persistence:
    def __init__(self, record=None, *, delivery_error=None):
        self.record = record
        self.delivery_error = delivery_error
        self.claimed = False
        self.empty_claimed = Event()
        self.delivered = Event()
        self.failed = Event()
        self.requeued = None

    def get_stealth_lifecycle_delivery_health(self, **_kwargs):
        return _durable_health()

    def claim_stealth_lifecycle_outbox(self, **_kwargs):
        if self.claimed or self.record is None:
            self.empty_claimed.set()
            return []
        self.claimed = True
        return [self.record]

    def deliver_stealth_lifecycle_outbox(self, **_kwargs):
        if self.delivery_error is not None:
            raise self.delivery_error
        self.delivered.set()
        return True

    def mark_stealth_lifecycle_delivery_failed(self, **_kwargs):
        self.failed.set()
        return StealthLifecycleDeliveryStatus.QUARANTINED

    def requeue_stealth_lifecycle_outbox(self, event_id, **_kwargs):
        self.requeued = event_id
        return StealthLifecycleRequeueResult(
            event_id=event_id,
            client_order_id="logical-order",
            delivery_status=StealthLifecycleDeliveryStatus.RETRY,
            changed=True,
        )


def test_worker_delivers_claimed_rows_and_stops_with_owned_thread() -> None:
    persistence = _Persistence(_record())
    dispatcher = StealthLifecycleDispatcher(
        persistence=persistence,
        poll_seconds=0.01,
        stop_join_seconds=1.0,
    )

    dispatcher.start()
    assert persistence.delivered.wait(timeout=1.0)
    assert dispatcher.snapshot_health()["storage_available"] is True
    dispatcher.stop()

    assert dispatcher.is_running is False


def test_projection_failure_is_laned_for_quarantine_not_raised_to_runtime() -> None:
    persistence = _Persistence(
        _record(attempt_count=10),
        delivery_error=RuntimeError("projection failed"),
    )
    dispatcher = StealthLifecycleDispatcher(
        persistence=persistence,
        poll_seconds=0.01,
        max_attempts=10,
        stop_join_seconds=1.0,
    )

    dispatcher.start()
    assert persistence.failed.wait(timeout=1.0)
    dispatcher.stop()

    assert "status=QUARANTINED" in dispatcher.snapshot_health()["last_error"]


def test_start_fails_closed_when_delivery_storage_is_unavailable() -> None:
    persistence = _Persistence()

    def fail_health(**_kwargs):
        raise RuntimeError("database unavailable")

    persistence.get_stealth_lifecycle_delivery_health = fail_health
    dispatcher = StealthLifecycleDispatcher(persistence=persistence)

    with pytest.raises(RuntimeError, match="storage is unavailable"):
        dispatcher.start()
    assert dispatcher.is_running is False


def test_exact_requeue_delegates_by_event_id() -> None:
    persistence = _Persistence()
    dispatcher = StealthLifecycleDispatcher(persistence=persistence)
    event_id = str(uuid.uuid4())

    result = dispatcher.requeue_quarantined(event_id)

    assert persistence.requeued == event_id
    assert result.changed is True


def test_shared_signal_wakes_an_already_idle_dispatcher() -> None:
    persistence = _Persistence()
    wake_signal = StealthLifecycleWakeSignal()
    dispatcher = StealthLifecycleDispatcher(
        persistence=persistence,
        poll_seconds=10.0,
        stop_join_seconds=1.0,
        wake_signal=wake_signal,
    )

    dispatcher.start()
    assert persistence.empty_claimed.wait(timeout=1.0)
    persistence.record = _record()
    wake_signal.notify_lifecycle_delivery()

    assert persistence.delivered.wait(timeout=1.0)
    dispatcher.stop()


def test_durable_poll_remains_fallback_when_no_hint_is_sent() -> None:
    persistence = _Persistence()
    dispatcher = StealthLifecycleDispatcher(
        persistence=persistence,
        poll_seconds=0.01,
        stop_join_seconds=1.0,
    )

    dispatcher.start()
    assert persistence.empty_claimed.wait(timeout=1.0)
    persistence.record = _record()

    assert persistence.delivered.wait(timeout=1.0)
    dispatcher.stop()
