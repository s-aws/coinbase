"""Aggregate public-feed continuity observation.

The tracker owns only the union-liveness clock needed to recognize a recovered
blind interval. Passive per-replica diagnostics remain in
``business.public_feed_health``; the shared boundary value lives in
``core.market_continuity``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite
import threading
from typing import Optional

from core.enums import ChannelType


@dataclass(frozen=True, slots=True)
class AggregatePublicFeedBlindInterval:
    """One recovered interval with no usable evidence from any replica."""

    previous_evidence_monotonic: float
    recovered_monotonic: float
    evidence_gap_seconds: float
    recovered_replica_id: int
    recovered_channel: str


class AggregatePublicFeedContinuityTracker:
    """Own the bounded union-liveness clock for redundant public feeds."""

    def __init__(
        self,
        *,
        replica_count: int,
        observed_channels: Sequence[str],
        blind_after_seconds: float,
    ) -> None:
        if (
            isinstance(replica_count, bool)
            or not isinstance(replica_count, int)
            or replica_count < 0
        ):
            raise ValueError("replica_count must be a non-negative integer")
        try:
            threshold = float(blind_after_seconds)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "blind_after_seconds must be finite and positive"
            ) from exc
        if not isfinite(threshold) or threshold <= 0:
            raise ValueError("blind_after_seconds must be finite and positive")

        channels = frozenset(str(channel) for channel in observed_channels)
        self._replica_ids = frozenset(range(replica_count))
        self._observed_channels = channels
        self._blind_after_seconds = threshold
        self._enabled = bool(
            replica_count
            and ChannelType.HEARTBEATS.value in channels
            and ChannelType.TICKER.value in channels
        )
        self._lock = threading.RLock()
        self._last_evidence_monotonic: Optional[float] = None
        self._last_replica_id: Optional[int] = None
        self._last_channel: Optional[str] = None
        self._blind_interval_count = 0
        self._monotonic_regression_count = 0

    @staticmethod
    def _validate_monotonic(value: float) -> float:
        try:
            normalized = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("observed_monotonic must be finite") from exc
        if not isfinite(normalized):
            raise ValueError("observed_monotonic must be finite")
        return normalized

    def observe_usable_envelope(
        self,
        *,
        replica_id: int,
        channel: str,
        observed_monotonic: float,
    ) -> Optional[AggregatePublicFeedBlindInterval]:
        """Observe one parsed configured-channel envelope atomically."""

        if not self._enabled:
            return None
        if isinstance(replica_id, bool) or not isinstance(replica_id, int):
            raise ValueError("replica_id must identify a configured replica")
        if replica_id not in self._replica_ids:
            raise ValueError("replica_id must identify a configured replica")
        if channel not in self._observed_channels:
            return None
        observed_at = self._validate_monotonic(observed_monotonic)

        with self._lock:
            previous = self._last_evidence_monotonic
            if previous is None:
                self._last_evidence_monotonic = observed_at
                self._last_replica_id = replica_id
                self._last_channel = channel
                return None
            if observed_at < previous:
                self._monotonic_regression_count += 1
                return None
            if observed_at == previous:
                return None

            self._last_evidence_monotonic = observed_at
            self._last_replica_id = replica_id
            self._last_channel = channel
            evidence_gap = observed_at - previous
            if evidence_gap <= self._blind_after_seconds:
                return None

            self._blind_interval_count += 1
            return AggregatePublicFeedBlindInterval(
                previous_evidence_monotonic=previous,
                recovered_monotonic=observed_at,
                evidence_gap_seconds=evidence_gap,
                recovered_replica_id=replica_id,
                recovered_channel=channel,
            )

    def snapshot(self, *, observed_monotonic: float) -> dict:
        """Return a detached JSON-compatible continuity projection."""

        observed_at = self._validate_monotonic(observed_monotonic)
        with self._lock:
            last_evidence = self._last_evidence_monotonic
            return {
                "enabled": self._enabled,
                "blind_after_seconds": self._blind_after_seconds,
                "armed": last_evidence is not None,
                "last_evidence_age_seconds": (
                    None
                    if last_evidence is None
                    else max(0.0, observed_at - last_evidence)
                ),
                "last_replica_id": self._last_replica_id,
                "last_channel": self._last_channel,
                "blind_interval_count": self._blind_interval_count,
                "monotonic_regression_count": (
                    self._monotonic_regression_count
                ),
            }
