"""Passive, bounded health observations for redundant public WebSockets.

The tracker deliberately has no ticker-admission or strategy-reset authority.
Coinbase's published sequence scope is contradictory, so gaps, regressions,
duplicates, and malformed counters are evidence for an operator review only.
All mutable state is fixed to the configured replica/channel topology and is
protected by one lock.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import isfinite
import threading
from typing import Any, Dict, Optional, Tuple

from core.enums import (
    ChannelType,
    PublicFeedObservationType,
    PublicFeedReplicaPhase,
)


@dataclass(frozen=True, slots=True)
class PublicFeedObservation:
    """One structured anomaly observed without changing feed admission."""

    kind: PublicFeedObservationType
    replica_id: int
    generation: int
    channel: Optional[str] = None
    previous_value: Optional[int] = None
    observed_value: Optional[int] = None
    missing_count: int = 0


@dataclass(slots=True)
class _ReplicaHealth:
    replica_id: int
    channel_counts: Dict[str, int]
    phase: PublicFeedReplicaPhase = PublicFeedReplicaPhase.NEVER_OPENED
    generation: int = 0
    open_count: int = 0
    message_count: int = 0
    control_message_count: int = 0
    other_message_count: int = 0
    heartbeat_message_count: int = 0
    invalid_envelope_count: int = 0
    generation_mismatch_count: int = 0
    invalid_sequence_count: int = 0
    sequence_duplicate_count: int = 0
    sequence_gap_count: int = 0
    sequence_missing_count: int = 0
    sequence_regression_count: int = 0
    invalid_heartbeat_counter_count: int = 0
    heartbeat_duplicate_count: int = 0
    heartbeat_gap_count: int = 0
    heartbeat_missing_count: int = 0
    heartbeat_regression_count: int = 0
    last_channel: Optional[str] = None
    last_sequence_num: Optional[int] = None
    last_heartbeat_counter: Optional[int] = None
    opened_monotonic: Optional[float] = None
    last_message_monotonic: Optional[float] = None
    last_heartbeat_monotonic: Optional[float] = None


class PublicFeedHealthTracker:
    """Own fixed-size replica observations for one public-feed component."""

    def __init__(
        self,
        *,
        replica_count: int,
        observed_channels: Sequence[str],
        heartbeat_stale_after_seconds: float,
    ) -> None:
        if (
            isinstance(replica_count, bool)
            or not isinstance(replica_count, int)
            or replica_count < 0
        ):
            raise ValueError("replica_count must be a non-negative integer")
        try:
            stale_after = float(heartbeat_stale_after_seconds)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "heartbeat_stale_after_seconds must be a finite positive number"
            ) from exc
        if not isfinite(stale_after) or stale_after <= 0:
            raise ValueError(
                "heartbeat_stale_after_seconds must be a finite positive number"
            )

        channels = tuple(
            dict.fromkeys(str(channel) for channel in observed_channels)
        )
        self._observed_channels = frozenset(channels)
        self._heartbeat_stale_after_seconds = stale_after
        self._lock = threading.RLock()
        self._replicas = {
            replica_id: _ReplicaHealth(
                replica_id=replica_id,
                channel_counts={channel: 0 for channel in channels},
            )
            for replica_id in range(int(replica_count))
        }

    @staticmethod
    def _validate_monotonic(value: float) -> float:
        try:
            normalized = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("observed_monotonic must be finite") from exc
        if not isfinite(normalized):
            raise ValueError("observed_monotonic must be finite")
        return normalized

    def _replica(self, replica_id: int) -> _ReplicaHealth:
        if isinstance(replica_id, bool) or not isinstance(replica_id, int):
            raise ValueError("replica_id must identify a configured replica")
        try:
            return self._replicas[replica_id]
        except KeyError as exc:
            raise ValueError(
                f"replica_id {replica_id} is not configured"
            ) from exc

    def begin_generation(
        self,
        replica_id: int,
        *,
        observed_monotonic: float,
    ) -> int:
        """Record one initial open or SDK-owned reconnect generation."""

        observed_at = self._validate_monotonic(observed_monotonic)
        with self._lock:
            state = self._replica(replica_id)
            state.generation += 1
            state.open_count += 1
            state.phase = PublicFeedReplicaPhase.OPEN
            state.opened_monotonic = observed_at
            state.last_message_monotonic = None
            state.last_heartbeat_monotonic = None
            state.last_channel = None
            state.last_sequence_num = None
            state.last_heartbeat_counter = None
            return state.generation

    def mark_closed(
        self,
        replica_id: int,
        *,
        generation: int,
        observed_monotonic: float,
    ) -> bool:
        """Mark only the still-current generation closed."""

        self._validate_monotonic(observed_monotonic)
        with self._lock:
            state = self._replica(replica_id)
            if generation != state.generation:
                return False
            state.phase = PublicFeedReplicaPhase.CLOSED
            return True

    @staticmethod
    def _counter(value: Any) -> Optional[int]:
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value if value >= 0 else None
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.isdecimal():
                return int(stripped)
        return None

    @staticmethod
    def _counter_observation(
        *,
        current: int,
        previous: Optional[int],
        duplicate_kind: PublicFeedObservationType,
        gap_kind: PublicFeedObservationType,
        regression_kind: PublicFeedObservationType,
        replica_id: int,
        generation: int,
        channel: Optional[str],
    ) -> Optional[PublicFeedObservation]:
        if previous is None:
            return None
        if current == previous:
            return PublicFeedObservation(
                kind=duplicate_kind,
                replica_id=replica_id,
                generation=generation,
                channel=channel,
                previous_value=previous,
                observed_value=current,
            )
        if current < previous:
            return PublicFeedObservation(
                kind=regression_kind,
                replica_id=replica_id,
                generation=generation,
                channel=channel,
                previous_value=previous,
                observed_value=current,
            )
        if current > previous + 1:
            return PublicFeedObservation(
                kind=gap_kind,
                replica_id=replica_id,
                generation=generation,
                channel=channel,
                previous_value=previous,
                observed_value=current,
                missing_count=current - previous - 1,
            )
        return None

    def observe_invalid_envelope(
        self,
        replica_id: int,
        *,
        generation: int,
        observed_monotonic: float,
    ) -> Tuple[PublicFeedObservation, ...]:
        """Record a frame that could not be represented as an envelope."""

        observed_at = self._validate_monotonic(observed_monotonic)
        with self._lock:
            state = self._replica(replica_id)
            state.message_count += 1
            if generation != state.generation or generation <= 0:
                state.generation_mismatch_count += 1
                return (
                    PublicFeedObservation(
                        kind=PublicFeedObservationType.GENERATION_MISMATCH,
                        replica_id=replica_id,
                        generation=generation,
                        previous_value=state.generation,
                        observed_value=generation,
                    ),
                )
            state.last_message_monotonic = observed_at
            state.invalid_envelope_count += 1
            return (
                PublicFeedObservation(
                    kind=PublicFeedObservationType.INVALID_ENVELOPE,
                    replica_id=replica_id,
                    generation=generation,
                ),
            )

    def observe_envelope(
        self,
        replica_id: int,
        *,
        generation: int,
        envelope: Any,
        observed_monotonic: float,
    ) -> Tuple[PublicFeedObservation, ...]:
        """Observe one parsed envelope without accepting or rejecting it."""

        if not isinstance(envelope, Mapping):
            return self.observe_invalid_envelope(
                replica_id,
                generation=generation,
                observed_monotonic=observed_monotonic,
            )

        observed_at = self._validate_monotonic(observed_monotonic)
        observations = []
        with self._lock:
            state = self._replica(replica_id)
            state.message_count += 1

            raw_channel = envelope.get("channel")
            channel = raw_channel if isinstance(raw_channel, str) else None
            if generation != state.generation or generation <= 0:
                state.generation_mismatch_count += 1
                return (
                    PublicFeedObservation(
                        kind=PublicFeedObservationType.GENERATION_MISMATCH,
                        replica_id=replica_id,
                        generation=generation,
                        channel=channel,
                        previous_value=state.generation,
                        observed_value=generation,
                    ),
                )
            state.last_message_monotonic = observed_at
            state.last_channel = channel[:128] if channel else None
            if channel in state.channel_counts:
                state.channel_counts[channel] += 1
            elif channel == ChannelType.SUBSCRIPTIONS.value:
                state.control_message_count += 1
            else:
                state.other_message_count += 1

            sequence_num = self._counter(envelope.get("sequence_num"))
            if sequence_num is None:
                if channel in self._observed_channels:
                    state.invalid_sequence_count += 1
                    observations.append(
                        PublicFeedObservation(
                            kind=PublicFeedObservationType.INVALID_SEQUENCE,
                            replica_id=replica_id,
                            generation=generation,
                            channel=channel,
                        )
                    )
            else:
                sequence_observation = self._counter_observation(
                    current=sequence_num,
                    previous=state.last_sequence_num,
                    duplicate_kind=(
                        PublicFeedObservationType.SEQUENCE_DUPLICATE
                    ),
                    gap_kind=PublicFeedObservationType.SEQUENCE_GAP,
                    regression_kind=(
                        PublicFeedObservationType.SEQUENCE_REGRESSION
                    ),
                    replica_id=replica_id,
                    generation=generation,
                    channel=channel,
                )
                if sequence_observation is not None:
                    observations.append(sequence_observation)
                    if sequence_observation.kind == (
                        PublicFeedObservationType.SEQUENCE_DUPLICATE
                    ):
                        state.sequence_duplicate_count += 1
                    elif sequence_observation.kind == (
                        PublicFeedObservationType.SEQUENCE_GAP
                    ):
                        state.sequence_gap_count += 1
                        state.sequence_missing_count += (
                            sequence_observation.missing_count
                        )
                    else:
                        state.sequence_regression_count += 1
                if (
                    state.last_sequence_num is None
                    or sequence_num > state.last_sequence_num
                ):
                    state.last_sequence_num = sequence_num

            if channel == ChannelType.HEARTBEATS.value:
                state.heartbeat_message_count += 1
                state.last_heartbeat_monotonic = observed_at
                events = envelope.get("events")
                counters = []
                invalid_counter_seen = False
                if isinstance(events, list):
                    for event in events:
                        counter = (
                            self._counter(event.get("heartbeat_counter"))
                            if isinstance(event, Mapping)
                            else None
                        )
                        if counter is None:
                            invalid_counter_seen = True
                        else:
                            counters.append(counter)
                else:
                    invalid_counter_seen = True

                if invalid_counter_seen or not counters:
                    state.invalid_heartbeat_counter_count += 1
                    observations.append(
                        PublicFeedObservation(
                            kind=(
                                PublicFeedObservationType.INVALID_HEARTBEAT_COUNTER
                            ),
                            replica_id=replica_id,
                            generation=generation,
                            channel=channel,
                        )
                    )

                for heartbeat_counter in counters:
                    heartbeat_observation = self._counter_observation(
                        current=heartbeat_counter,
                        previous=state.last_heartbeat_counter,
                        duplicate_kind=(
                            PublicFeedObservationType.HEARTBEAT_DUPLICATE
                        ),
                        gap_kind=PublicFeedObservationType.HEARTBEAT_GAP,
                        regression_kind=(
                            PublicFeedObservationType.HEARTBEAT_REGRESSION
                        ),
                        replica_id=replica_id,
                        generation=generation,
                        channel=channel,
                    )
                    if heartbeat_observation is not None:
                        observations.append(heartbeat_observation)
                        if heartbeat_observation.kind == (
                            PublicFeedObservationType.HEARTBEAT_DUPLICATE
                        ):
                            state.heartbeat_duplicate_count += 1
                        elif heartbeat_observation.kind == (
                            PublicFeedObservationType.HEARTBEAT_GAP
                        ):
                            state.heartbeat_gap_count += 1
                            state.heartbeat_missing_count += (
                                heartbeat_observation.missing_count
                            )
                        else:
                            state.heartbeat_regression_count += 1
                    if (
                        state.last_heartbeat_counter is None
                        or heartbeat_counter > state.last_heartbeat_counter
                    ):
                        state.last_heartbeat_counter = heartbeat_counter

        return tuple(observations)

    @staticmethod
    def _age(
        observed_monotonic: float,
        prior_monotonic: Optional[float],
    ) -> Optional[float]:
        if prior_monotonic is None:
            return None
        return max(0.0, observed_monotonic - prior_monotonic)

    def snapshot(self, *, observed_monotonic: float) -> dict:
        """Return a detached JSON-compatible replica-health snapshot."""

        observed_at = self._validate_monotonic(observed_monotonic)
        replicas = []
        with self._lock:
            for state in self._replicas.values():
                message_age = self._age(
                    observed_at,
                    state.last_message_monotonic,
                )
                heartbeat_age = self._age(
                    observed_at,
                    state.last_heartbeat_monotonic,
                )
                heartbeat_stale = (
                    state.phase != PublicFeedReplicaPhase.OPEN
                    or heartbeat_age is None
                    or heartbeat_age > self._heartbeat_stale_after_seconds
                )
                replicas.append({
                    "replica_id": state.replica_id,
                    "phase": state.phase.value,
                    "generation": state.generation,
                    "open_count": state.open_count,
                    "message_count": state.message_count,
                    "channel_counts": dict(state.channel_counts),
                    "control_message_count": state.control_message_count,
                    "other_message_count": state.other_message_count,
                    "heartbeat_message_count": state.heartbeat_message_count,
                    "heartbeat_stale": heartbeat_stale,
                    "generation_age_seconds": self._age(
                        observed_at,
                        state.opened_monotonic,
                    ),
                    "last_message_age_seconds": message_age,
                    "last_heartbeat_age_seconds": heartbeat_age,
                    "last_channel": state.last_channel,
                    "last_sequence_num": state.last_sequence_num,
                    "last_heartbeat_counter": state.last_heartbeat_counter,
                    "invalid_envelope_count": state.invalid_envelope_count,
                    "generation_mismatch_count": (
                        state.generation_mismatch_count
                    ),
                    "invalid_sequence_count": state.invalid_sequence_count,
                    "sequence_duplicate_count": (
                        state.sequence_duplicate_count
                    ),
                    "sequence_gap_count": state.sequence_gap_count,
                    "sequence_missing_count": state.sequence_missing_count,
                    "sequence_regression_count": (
                        state.sequence_regression_count
                    ),
                    "invalid_heartbeat_counter_count": (
                        state.invalid_heartbeat_counter_count
                    ),
                    "heartbeat_duplicate_count": (
                        state.heartbeat_duplicate_count
                    ),
                    "heartbeat_gap_count": state.heartbeat_gap_count,
                    "heartbeat_missing_count": state.heartbeat_missing_count,
                    "heartbeat_regression_count": (
                        state.heartbeat_regression_count
                    ),
                })

        return {
            "heartbeat_stale_after_seconds": (
                self._heartbeat_stale_after_seconds
            ),
            "configured_replicas": len(replicas),
            "opened_replicas": sum(
                replica["open_count"] > 0 for replica in replicas
            ),
            "connected_replicas": sum(
                replica["phase"] == PublicFeedReplicaPhase.OPEN.value
                for replica in replicas
            ),
            "fresh_heartbeat_replicas": sum(
                not replica["heartbeat_stale"] for replica in replicas
            ),
            "sequence_gap_count": sum(
                replica["sequence_gap_count"] for replica in replicas
            ),
            "sequence_missing_count": sum(
                replica["sequence_missing_count"] for replica in replicas
            ),
            "heartbeat_gap_count": sum(
                replica["heartbeat_gap_count"] for replica in replicas
            ),
            "heartbeat_missing_count": sum(
                replica["heartbeat_missing_count"] for replica in replicas
            ),
            "replicas": replicas,
        }
