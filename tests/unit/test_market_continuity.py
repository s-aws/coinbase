"""Contracts for aggregate public-feed continuity evidence."""

from __future__ import annotations

import threading

import pytest

from business.market_continuity import AggregatePublicFeedContinuityTracker
from core.enums import MarketContinuityCause
from core.market_continuity import (
    MarketContinuityBoundary,
    merge_market_continuity_boundaries,
)


def _tracker(*, channels=("heartbeats", "ticker")):
    return AggregatePublicFeedContinuityTracker(
        replica_count=3,
        observed_channels=channels,
        blind_after_seconds=3.0,
    )


def test_boundary_merge_preserves_exact_and_unknown_evidence() -> None:
    exact = MarketContinuityBoundary.exact_loss(
        MarketContinuityCause.PUBLIC_TICKER_QUEUE_LOSS,
        {"BTC-USD": 2},
    )
    blind = MarketContinuityBoundary.aggregate_blind_interval(
        ("BTC-USD", "ETH-USD"),
        evidence_gap_seconds=4.5,
    )
    observer_failure = MarketContinuityBoundary.continuity_observer_failure(
        ("BTC-USD", "ETH-USD")
    )
    invalid_structure = MarketContinuityBoundary.invalid_ticker_structure(
        ("BTC-USD", "ETH-USD")
    )

    merged = merge_market_continuity_boundaries(
        exact,
        blind,
        observer_failure,
        invalid_structure,
    )

    assert merged is not None
    assert merged.affected_product_ids == ("BTC-USD", "ETH-USD")
    assert merged.discarded_event_counts == (("BTC-USD", 2),)
    assert merged.aggregate_blind_interval_count == 1
    assert merged.max_aggregate_blind_seconds == 4.5
    assert merged.causes == (
        MarketContinuityCause.PUBLIC_TICKER_QUEUE_LOSS,
        MarketContinuityCause.AGGREGATE_PUBLIC_FEED_BLIND_INTERVAL,
        MarketContinuityCause.PUBLIC_FEED_CONTINUITY_OBSERVER_FAILURE,
        MarketContinuityCause.PUBLIC_TICKER_STRUCTURE_INVALID,
    )


def test_invalid_ticker_structure_boundary_has_unknown_count() -> None:
    boundary = MarketContinuityBoundary.invalid_ticker_structure(
        ("BTC-USD", "ETH-USD")
    )

    assert boundary.causes == (
        MarketContinuityCause.PUBLIC_TICKER_STRUCTURE_INVALID,
    )
    assert boundary.affected_product_ids == ("BTC-USD", "ETH-USD")
    assert boundary.discarded_event_counts == ()
    assert boundary.aggregate_blind_interval_count == 0
    assert boundary.max_aggregate_blind_seconds is None


@pytest.mark.parametrize(
    ("causes", "counts", "blind_count", "blind_seconds"),
    (
        (
            (MarketContinuityCause.PUBLIC_TICKER_QUEUE_LOSS,),
            (),
            0,
            None,
        ),
        (
            (MarketContinuityCause.PUBLIC_FEED_CONTINUITY_OBSERVER_FAILURE,),
            (("BTC-USD", 1),),
            0,
            None,
        ),
        (
            (MarketContinuityCause.AGGREGATE_PUBLIC_FEED_BLIND_INTERVAL,),
            (),
            0,
            None,
        ),
        (
            (MarketContinuityCause.PUBLIC_FEED_CONTINUITY_OBSERVER_FAILURE,),
            (),
            1,
            4.0,
        ),
    ),
)
def test_boundary_rejects_mismatched_causes_and_evidence(
    causes,
    counts,
    blind_count,
    blind_seconds,
) -> None:
    with pytest.raises(ValueError):
        MarketContinuityBoundary(
            causes=causes,
            affected_product_ids=("BTC-USD",),
            discarded_event_counts=counts,
            aggregate_blind_interval_count=blind_count,
            max_aggregate_blind_seconds=blind_seconds,
        )


def test_boundary_rejects_invalid_product_without_silently_dropping_it() -> None:
    with pytest.raises(ValueError):
        MarketContinuityBoundary.continuity_observer_failure(
            ("BTC-USD", None)
        )


def test_tracker_arms_without_startup_boundary_and_detects_recovery() -> None:
    tracker = _tracker()

    assert tracker.observe_usable_envelope(
        replica_id=0,
        channel="heartbeats",
        observed_monotonic=10.0,
    ) is None
    assert tracker.observe_usable_envelope(
        replica_id=1,
        channel="ticker",
        observed_monotonic=12.5,
    ) is None

    interval = tracker.observe_usable_envelope(
        replica_id=2,
        channel="heartbeats",
        observed_monotonic=16.0,
    )

    assert interval is not None
    assert interval.evidence_gap_seconds == 3.5
    assert interval.recovered_replica_id == 2
    assert tracker.snapshot(observed_monotonic=16.0)[
        "blind_interval_count"
    ] == 1


def test_tracker_requires_heartbeat_and_ticker_channels() -> None:
    tracker = _tracker(channels=("ticker",))

    assert tracker.observe_usable_envelope(
        replica_id=0,
        channel="ticker",
        observed_monotonic=1.0,
    ) is None
    assert tracker.snapshot(observed_monotonic=10.0) == {
        "enabled": False,
        "blind_after_seconds": 3.0,
        "armed": False,
        "last_evidence_age_seconds": None,
        "last_replica_id": None,
        "last_channel": None,
        "blind_interval_count": 0,
        "monotonic_regression_count": 0,
    }


def test_tracker_rejects_boolean_replica_identity_when_enabled() -> None:
    with pytest.raises(ValueError):
        _tracker().observe_usable_envelope(
            replica_id=True,
            channel="heartbeats",
            observed_monotonic=1.0,
        )


def test_concurrent_recovery_callbacks_emit_one_interval() -> None:
    tracker = _tracker()
    tracker.observe_usable_envelope(
        replica_id=0,
        channel="heartbeats",
        observed_monotonic=1.0,
    )
    barrier = threading.Barrier(3)
    intervals = []

    def recover(replica_id: int) -> None:
        barrier.wait(timeout=1)
        interval = tracker.observe_usable_envelope(
            replica_id=replica_id,
            channel="heartbeats",
            observed_monotonic=5.0,
        )
        if interval is not None:
            intervals.append(interval)

    threads = [
        threading.Thread(target=recover, args=(replica_id,))
        for replica_id in (1, 2)
    ]
    for thread in threads:
        thread.start()
    barrier.wait(timeout=1)
    for thread in threads:
        thread.join(timeout=1)

    assert all(not thread.is_alive() for thread in threads)
    assert len(intervals) == 1
    assert intervals[0].evidence_gap_seconds == 4.0


def test_out_of_order_callback_cannot_move_union_clock_backward() -> None:
    tracker = _tracker()
    tracker.observe_usable_envelope(
        replica_id=0,
        channel="heartbeats",
        observed_monotonic=10.0,
    )

    assert tracker.observe_usable_envelope(
        replica_id=1,
        channel="ticker",
        observed_monotonic=9.0,
    ) is None

    snapshot = tracker.snapshot(observed_monotonic=10.0)
    assert snapshot["last_evidence_age_seconds"] == 0.0
    assert snapshot["monotonic_regression_count"] == 1
