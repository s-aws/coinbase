"""Contracts for short-window redundant public-event correlation."""

from __future__ import annotations

import threading

import pytest

from business.public_event_correlator import CrossReplicaEventCorrelator


def _claim(
    correlator: CrossReplicaEventCorrelator,
    *,
    replica_id: int | None,
    generation: int | None = 1,
    observed_monotonic: float = 10.0,
    channel: str = "ticker",
    event: dict | None = None,
) -> bool:
    return correlator.claim_event(
        channel=channel,
        event=event or {"type": "update", "tickers": [{"price": "100"}]},
        replica_id=replica_id,
        generation=generation,
        observed_monotonic=observed_monotonic,
    )


def test_distinct_replica_copies_join_one_occurrence() -> None:
    correlator = CrossReplicaEventCorrelator()

    assert _claim(correlator, replica_id=0, observed_monotonic=10.000)
    assert not _claim(correlator, replica_id=1, observed_monotonic=10.010)
    assert not _claim(correlator, replica_id=2, observed_monotonic=10.020)

    health = correlator.snapshot()
    assert health["active_cohorts"] == 1
    assert health["admitted_occurrences"] == 1
    assert health["suppressed_replica_copies"] == 2
    assert health["max_matched_replica_delay_seconds"] == pytest.approx(0.020)


def test_same_source_repeat_opens_a_new_occurrence_with_fifo_matching() -> None:
    correlator = CrossReplicaEventCorrelator()

    assert _claim(correlator, replica_id=0, observed_monotonic=10.000)
    assert _claim(correlator, replica_id=0, observed_monotonic=10.010)
    assert not _claim(correlator, replica_id=1, observed_monotonic=10.020)
    assert not _claim(correlator, replica_id=1, observed_monotonic=10.030)
    assert not _claim(correlator, replica_id=2, observed_monotonic=10.040)
    assert not _claim(correlator, replica_id=2, observed_monotonic=10.050)

    health = correlator.snapshot()
    assert health["active_cohorts"] == 2
    assert health["admitted_occurrences"] == 2
    assert health["suppressed_replica_copies"] == 4


def test_expired_payload_and_distinct_channel_are_admitted() -> None:
    correlator = CrossReplicaEventCorrelator(window_seconds=0.250)

    assert _claim(correlator, replica_id=0, observed_monotonic=10.000)
    assert _claim(
        correlator,
        replica_id=1,
        observed_monotonic=10.250,
    )
    assert _claim(
        correlator,
        replica_id=2,
        observed_monotonic=10.251,
        channel="heartbeats",
    )

    health = correlator.snapshot()
    assert health["admitted_occurrences"] == 3
    assert health["expired_cohorts"] == 1
    assert health["active_payload_keys"] == 2


def test_connection_generation_participates_in_source_identity() -> None:
    correlator = CrossReplicaEventCorrelator()

    assert _claim(
        correlator,
        replica_id=0,
        generation=1,
        observed_monotonic=10.000,
    )
    assert not _claim(
        correlator,
        replica_id=0,
        generation=2,
        observed_monotonic=10.010,
    )


def test_missing_identity_and_serialization_failure_admit_fail_open() -> None:
    correlator = CrossReplicaEventCorrelator()

    class Unserializable:
        def __str__(self) -> str:
            raise RuntimeError("cannot serialize")

    assert _claim(correlator, replica_id=None)
    assert _claim(
        correlator,
        replica_id=0,
        event={"value": Unserializable()},
    )

    health = correlator.snapshot()
    assert health["admitted_occurrences"] == 2
    assert health["fail_open_admissions"] == 2
    assert health["active_cohorts"] == 0


def test_non_mapping_wire_values_are_correlated_without_normalization() -> None:
    correlator = CrossReplicaEventCorrelator()

    assert correlator.claim_event(
        channel="ticker",
        event=["malformed", None],
        replica_id=0,
        generation=1,
        observed_monotonic=10.0,
    )
    assert not correlator.claim_event(
        channel="ticker",
        event=["malformed", None],
        replica_id=1,
        generation=1,
        observed_monotonic=10.01,
    )

    assert correlator.snapshot()["suppressed_replica_copies"] == 1


def test_capacity_evicts_oldest_cohort_and_prefers_duplicate_leakage() -> None:
    correlator = CrossReplicaEventCorrelator(max_active_cohorts=1)
    first_event = {"type": "update", "tickers": [{"price": "100"}]}
    second_event = {"type": "update", "tickers": [{"price": "101"}]}

    assert _claim(correlator, replica_id=0, event=first_event)
    assert _claim(correlator, replica_id=0, event=second_event)
    assert _claim(correlator, replica_id=1, event=first_event)

    health = correlator.snapshot()
    assert health["capacity_evictions"] == 2
    assert health["active_cohorts"] == 1
    assert health["admitted_occurrences"] == 3


def test_concurrent_replica_claims_admit_exactly_one_copy() -> None:
    correlator = CrossReplicaEventCorrelator()
    barrier = threading.Barrier(4)
    results: list[bool] = []
    results_lock = threading.Lock()

    def claim(replica_id: int) -> None:
        barrier.wait(timeout=1)
        admitted = _claim(
            correlator,
            replica_id=replica_id,
            observed_monotonic=10.0,
        )
        with results_lock:
            results.append(admitted)

    threads = [
        threading.Thread(target=claim, args=(replica_id,))
        for replica_id in range(3)
    ]
    for thread in threads:
        thread.start()
    barrier.wait(timeout=1)
    for thread in threads:
        thread.join(timeout=1)

    assert all(not thread.is_alive() for thread in threads)
    assert results.count(True) == 1
    assert results.count(False) == 2


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"window_seconds": 0}, "window_seconds"),
        ({"window_seconds": float("inf")}, "window_seconds"),
        ({"max_active_cohorts": 0}, "max_active_cohorts"),
        ({"max_active_cohorts": True}, "max_active_cohorts"),
    ],
)
def test_configuration_must_be_positive_and_bounded(kwargs, message) -> None:
    with pytest.raises(ValueError, match=message):
        CrossReplicaEventCorrelator(**kwargs)
