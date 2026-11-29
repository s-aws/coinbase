"""Passive public-feed replica health must remain bounded and non-authoritative."""

from business.public_feed_health import PublicFeedHealthTracker
from core.enums import PublicFeedObservationType, PublicFeedReplicaPhase


def _tracker(*, replica_count: int = 2) -> PublicFeedHealthTracker:
    return PublicFeedHealthTracker(
        replica_count=replica_count,
        observed_channels=("heartbeats", "ticker"),
        heartbeat_stale_after_seconds=5.0,
    )


def test_sequence_and_heartbeat_anomalies_are_passive_counters() -> None:
    tracker = _tracker()
    generation = tracker.begin_generation(0, observed_monotonic=10.0)

    first = tracker.observe_envelope(
        0,
        generation=generation,
        observed_monotonic=11.0,
        envelope={
            "channel": "heartbeats",
            "sequence_num": 100,
            "events": [{"heartbeat_counter": "500"}],
        },
    )
    gaps = tracker.observe_envelope(
        0,
        generation=generation,
        observed_monotonic=12.0,
        envelope={
            "channel": "heartbeats",
            "sequence_num": 103,
            "events": [{"heartbeat_counter": 504}],
        },
    )
    regressions = tracker.observe_envelope(
        0,
        generation=generation,
        observed_monotonic=13.0,
        envelope={
            "channel": "ticker",
            "sequence_num": 102,
            "events": [],
        },
    )

    assert first == ()
    assert [observation.kind for observation in gaps] == [
        PublicFeedObservationType.SEQUENCE_GAP,
        PublicFeedObservationType.HEARTBEAT_GAP,
    ]
    assert [observation.missing_count for observation in gaps] == [2, 3]
    assert [observation.kind for observation in regressions] == [
        PublicFeedObservationType.SEQUENCE_REGRESSION,
    ]

    health = tracker.snapshot(observed_monotonic=14.0)
    replica = health["replicas"][0]
    assert health["fresh_heartbeat_replicas"] == 1
    assert health["sequence_gap_count"] == 1
    assert health["sequence_missing_count"] == 2
    assert health["heartbeat_gap_count"] == 1
    assert health["heartbeat_missing_count"] == 3
    assert replica["last_sequence_num"] == 103
    assert replica["last_heartbeat_counter"] == 504
    assert replica["sequence_regression_count"] == 1


def test_reconnect_generation_resets_counter_baselines() -> None:
    tracker = _tracker(replica_count=1)
    first_generation = tracker.begin_generation(0, observed_monotonic=1.0)
    tracker.observe_envelope(
        0,
        generation=first_generation,
        observed_monotonic=2.0,
        envelope={
            "channel": "ticker",
            "sequence_num": 900,
            "events": [],
        },
    )

    second_generation = tracker.begin_generation(0, observed_monotonic=3.0)
    observations = tracker.observe_envelope(
        0,
        generation=second_generation,
        observed_monotonic=4.0,
        envelope={
            "channel": "ticker",
            "sequence_num": 1,
            "events": [],
        },
    )
    stale_generation = tracker.observe_envelope(
        0,
        generation=first_generation,
        observed_monotonic=5.0,
        envelope={
            "channel": "ticker",
            "sequence_num": 901,
            "events": [],
        },
    )

    assert observations == ()
    assert [item.kind for item in stale_generation] == [
        PublicFeedObservationType.GENERATION_MISMATCH,
    ]
    health = tracker.snapshot(observed_monotonic=6.0)
    replica = health["replicas"][0]
    assert replica["generation"] == 2
    assert replica["open_count"] == 2
    assert replica["last_sequence_num"] == 1
    assert replica["last_message_age_seconds"] == 2.0
    assert replica["generation_mismatch_count"] == 1


def test_health_staleness_and_close_are_observations_only() -> None:
    tracker = _tracker(replica_count=1)
    generation = tracker.begin_generation(0, observed_monotonic=20.0)
    tracker.observe_envelope(
        0,
        generation=generation,
        observed_monotonic=21.0,
        envelope={
            "channel": "heartbeats",
            "sequence_num": 1,
            "events": [{"heartbeat_counter": 1}],
        },
    )

    assert tracker.snapshot(observed_monotonic=25.0)["replicas"][0][
        "heartbeat_stale"
    ] is False
    assert tracker.snapshot(observed_monotonic=27.0)["replicas"][0][
        "heartbeat_stale"
    ] is True
    assert tracker.mark_closed(
        0,
        generation=generation,
        observed_monotonic=28.0,
    ) is True

    health = tracker.snapshot(observed_monotonic=29.0)
    assert health["connected_replicas"] == 0
    assert health["replicas"][0]["phase"] == PublicFeedReplicaPhase.CLOSED.value


def test_unknown_channels_do_not_expand_the_fixed_channel_map() -> None:
    tracker = _tracker(replica_count=1)
    generation = tracker.begin_generation(0, observed_monotonic=1.0)

    tracker.observe_envelope(
        0,
        generation=generation,
        observed_monotonic=2.0,
        envelope={
            "channel": "future_channel_from_venue",
            "sequence_num": 1,
            "events": [],
        },
    )

    replica = tracker.snapshot(observed_monotonic=3.0)["replicas"][0]
    assert replica["channel_counts"] == {"heartbeats": 0, "ticker": 0}
    assert replica["other_message_count"] == 1


def test_invalid_configured_envelope_fields_remain_observable() -> None:
    tracker = _tracker(replica_count=1)
    generation = tracker.begin_generation(0, observed_monotonic=1.0)

    observations = tracker.observe_envelope(
        0,
        generation=generation,
        observed_monotonic=2.0,
        envelope={
            "channel": "heartbeats",
            "sequence_num": True,
            "events": [{"heartbeat_counter": "not-a-counter"}],
        },
    )

    assert [item.kind for item in observations] == [
        PublicFeedObservationType.INVALID_SEQUENCE,
        PublicFeedObservationType.INVALID_HEARTBEAT_COUNTER,
    ]
    replica = tracker.snapshot(observed_monotonic=3.0)["replicas"][0]
    assert replica["invalid_sequence_count"] == 1
    assert replica["invalid_heartbeat_counter_count"] == 1
