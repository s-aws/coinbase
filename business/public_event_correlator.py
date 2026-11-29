"""Bounded occurrence correlation for redundant public WebSocket feeds.

Coinbase public ticker payloads do not carry one cross-connection event ID.
This correlator therefore makes a deliberately narrow claim: matching payloads
from different connection generations inside a short monotonic window are
treated as redundant copies. Repeated payloads from the same connection are
new occurrences and remain admissible market evidence.

The state is process-local and diagnostic. Missing source metadata, invalid
clock evidence, serialization failures, and capacity pressure all prefer
possible duplicate delivery over silently discarding uncertain market data.
"""

from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import threading
from typing import Any, Deque, Dict, Optional, Set, Tuple


ConnectionIdentity = Tuple[int, int]
CorrelationKey = Tuple[str, str]


@dataclass
class _OccurrenceCohort:
    """One admitted occurrence and the replica copies matched to it."""

    cohort_id: int
    key: CorrelationKey
    opened_monotonic: float
    sources: Set[ConnectionIdentity]


class CrossReplicaEventCorrelator:
    """Atomically collapse near-simultaneous copies from redundant sockets."""

    def __init__(
        self,
        *,
        window_seconds: float = 0.250,
        max_active_cohorts: int = 10_000,
    ) -> None:
        if (
            isinstance(window_seconds, bool)
            or not math.isfinite(float(window_seconds))
            or float(window_seconds) <= 0
        ):
            raise ValueError("window_seconds must be a positive finite number")
        if (
            isinstance(max_active_cohorts, bool)
            or not isinstance(max_active_cohorts, int)
            or max_active_cohorts <= 0
        ):
            raise ValueError("max_active_cohorts must be a positive integer")

        self.window_seconds = float(window_seconds)
        self.max_active_cohorts = max_active_cohorts

        self._lock = threading.Lock()
        self._next_cohort_id = 0
        self._latest_processed_monotonic = float("-inf")
        self._cohorts: OrderedDict[int, _OccurrenceCohort] = OrderedDict()
        self._cohort_ids_by_key: Dict[CorrelationKey, Deque[int]] = {}

        self._admitted_occurrences = 0
        self._suppressed_replica_copies = 0
        self._expired_cohorts = 0
        self._capacity_evictions = 0
        self._fail_open_admissions = 0
        self._max_matched_replica_delay_seconds = 0.0

    @staticmethod
    def _connection_identity(
        replica_id: Optional[int],
        generation: Optional[int],
    ) -> Optional[ConnectionIdentity]:
        for value in (replica_id, generation):
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < 0
            ):
                return None
        return replica_id, generation

    @staticmethod
    def _hash_event(channel: str, event: dict) -> str:
        normalized = json.dumps(
            [channel, event],
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return sha256(normalized.encode()).hexdigest()

    def _record_fail_open(self) -> bool:
        with self._lock:
            self._admitted_occurrences += 1
            self._fail_open_admissions += 1
        return True

    def claim_event(
        self,
        *,
        channel: str,
        event: dict,
        replica_id: Optional[int],
        generation: Optional[int],
        observed_monotonic: float,
    ) -> bool:
        """Return whether one public event occurrence should be admitted.

        The first source for a normalized channel/event payload opens and wins
        a cohort. A different connection identity can join that cohort once
        and is suppressed as a redundant copy. If the same source has already
        appeared in every live cohort for that payload, it opens a new cohort
        and the repeated payload is admitted as new evidence.
        """

        try:
            source = self._connection_identity(replica_id, generation)
            if source is None or not isinstance(channel, str) or not channel:
                return self._record_fail_open()
            if isinstance(observed_monotonic, bool):
                return self._record_fail_open()
            normalized_monotonic = float(observed_monotonic)
            if not math.isfinite(normalized_monotonic):
                return self._record_fail_open()
            event_hash = self._hash_event(channel, event)

            with self._lock:
                # Callback threads sample receipt time before contending for
                # this lock. Clamp an older sample to the latest serialized
                # claim so expiration order remains deterministic.
                now = max(
                    normalized_monotonic,
                    self._latest_processed_monotonic,
                )
                self._latest_processed_monotonic = now
                self._expire_locked(now)

                key = (channel, event_hash)
                for cohort_id in self._cohort_ids_by_key.get(key, ()):
                    cohort = self._cohorts.get(cohort_id)
                    if cohort is None or source in cohort.sources:
                        continue
                    cohort.sources.add(source)
                    self._suppressed_replica_copies += 1
                    matched_delay = max(
                        0.0,
                        now - cohort.opened_monotonic,
                    )
                    self._max_matched_replica_delay_seconds = max(
                        self._max_matched_replica_delay_seconds,
                        matched_delay,
                    )
                    return False

                while len(self._cohorts) >= self.max_active_cohorts:
                    self._remove_oldest_locked(capacity_eviction=True)

                cohort_id = self._next_cohort_id
                self._next_cohort_id += 1
                cohort = _OccurrenceCohort(
                    cohort_id=cohort_id,
                    key=key,
                    opened_monotonic=now,
                    sources={source},
                )
                self._cohorts[cohort_id] = cohort
                self._cohort_ids_by_key.setdefault(key, deque()).append(
                    cohort_id
                )
                self._admitted_occurrences += 1
                return True
        except Exception:
            # Correlation is subordinate to market evidence. Any unexpected
            # defect admits the event and remains visible in health counters.
            return self._record_fail_open()

    def _expire_locked(self, now: float) -> None:
        while self._cohorts:
            oldest = next(iter(self._cohorts.values()))
            if now - oldest.opened_monotonic < self.window_seconds:
                return
            self._remove_oldest_locked(capacity_eviction=False)

    def _remove_oldest_locked(self, *, capacity_eviction: bool) -> None:
        cohort_id, cohort = self._cohorts.popitem(last=False)
        cohort_ids = self._cohort_ids_by_key.get(cohort.key)
        if cohort_ids is not None:
            if cohort_ids and cohort_ids[0] == cohort_id:
                cohort_ids.popleft()
            else:
                try:
                    cohort_ids.remove(cohort_id)
                except ValueError:
                    pass
            if not cohort_ids:
                self._cohort_ids_by_key.pop(cohort.key, None)
        if capacity_eviction:
            self._capacity_evictions += 1
        else:
            self._expired_cohorts += 1

    def snapshot(self) -> dict:
        """Return detached bounded health for the correlation heuristic."""

        with self._lock:
            return {
                "window_seconds": self.window_seconds,
                "max_active_cohorts": self.max_active_cohorts,
                "active_cohorts": len(self._cohorts),
                "active_payload_keys": len(self._cohort_ids_by_key),
                "admitted_occurrences": self._admitted_occurrences,
                "suppressed_replica_copies": (
                    self._suppressed_replica_copies
                ),
                "expired_cohorts": self._expired_cohorts,
                "capacity_evictions": self._capacity_evictions,
                "fail_open_admissions": self._fail_open_admissions,
                "max_matched_replica_delay_seconds": (
                    self._max_matched_replica_delay_seconds
                ),
            }
