"""Shared typed evidence that ordered market continuity is unprovable.

The boundary model deliberately separates exact local queue loss from an
aggregate public-feed blind interval. Sequence and heartbeat counters never
become a fabricated market-event count.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import isfinite
from typing import Optional, Tuple

from core.enums import MarketContinuityCause


@dataclass(frozen=True, slots=True)
class MarketContinuityBoundary:
    """One mergeable ordered boundary with truthful evidence strength."""

    causes: Tuple[MarketContinuityCause, ...]
    affected_product_ids: Tuple[str, ...]
    discarded_event_counts: Tuple[Tuple[str, int], ...] = ()
    aggregate_blind_interval_count: int = 0
    max_aggregate_blind_seconds: Optional[float] = None

    def __post_init__(self) -> None:
        normalized_causes = []
        for cause in self.causes:
            if not isinstance(cause, MarketContinuityCause):
                raise ValueError("causes must contain enum values")
            if cause not in normalized_causes:
                normalized_causes.append(cause)
        if not normalized_causes:
            raise ValueError("causes must contain enum values")
        normalized_causes = tuple(normalized_causes)

        normalized_products_list = []
        for product_id in self.affected_product_ids:
            if not isinstance(product_id, str) or not product_id.strip():
                raise ValueError(
                    "affected_product_ids must contain non-empty strings"
                )
            normalized_product_id = product_id.strip()
            if normalized_product_id not in normalized_products_list:
                normalized_products_list.append(normalized_product_id)
        normalized_products = tuple(normalized_products_list)
        if not normalized_products:
            raise ValueError("affected_product_ids must not be empty")

        normalized_counts = {}
        for product_id, count in self.discarded_event_counts:
            normalized_product_id = (
                product_id.strip() if isinstance(product_id, str) else ""
            )
            if not normalized_product_id:
                raise ValueError(
                    "discarded_event_counts product IDs must be non-empty"
                )
            if (
                isinstance(count, bool)
                or not isinstance(count, int)
                or count <= 0
            ):
                raise ValueError(
                    "discarded_event_counts values must be positive integers"
                )
            if normalized_product_id not in normalized_products:
                raise ValueError(
                    "discarded_event_counts must refer to affected products"
                )
            normalized_counts[normalized_product_id] = (
                normalized_counts.get(normalized_product_id, 0) + count
            )

        blind_count = self.aggregate_blind_interval_count
        if (
            isinstance(blind_count, bool)
            or not isinstance(blind_count, int)
            or blind_count < 0
        ):
            raise ValueError(
                "aggregate_blind_interval_count must be a non-negative integer"
            )

        local_loss_causes = {
            MarketContinuityCause.PUBLIC_TICKER_QUEUE_LOSS,
            MarketContinuityCause.STEALTH_MARKET_QUEUE_LOSS,
        }
        has_local_loss_cause = any(
            cause in local_loss_causes for cause in normalized_causes
        )
        if bool(normalized_counts) != has_local_loss_cause:
            raise ValueError(
                "exact discarded-event counts and local-loss causes must "
                "appear together"
            )

        has_blind_interval_cause = (
            MarketContinuityCause.AGGREGATE_PUBLIC_FEED_BLIND_INTERVAL
            in normalized_causes
        )
        if bool(blind_count) != has_blind_interval_cause:
            raise ValueError(
                "aggregate blind evidence and its typed cause must appear "
                "together"
            )

        max_blind_seconds = self.max_aggregate_blind_seconds
        if blind_count:
            try:
                normalized_blind_seconds = float(max_blind_seconds)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "max_aggregate_blind_seconds must be finite and positive"
                ) from exc
            if (
                not isfinite(normalized_blind_seconds)
                or normalized_blind_seconds <= 0
            ):
                raise ValueError(
                    "max_aggregate_blind_seconds must be finite and positive"
                )
            max_blind_seconds = normalized_blind_seconds
        elif max_blind_seconds is not None:
            raise ValueError(
                "max_aggregate_blind_seconds requires aggregate blind evidence"
            )

        object.__setattr__(self, "causes", normalized_causes)
        object.__setattr__(self, "affected_product_ids", normalized_products)
        object.__setattr__(
            self,
            "discarded_event_counts",
            tuple(
                (product_id, normalized_counts[product_id])
                for product_id in normalized_products
                if product_id in normalized_counts
            ),
        )
        object.__setattr__(
            self,
            "max_aggregate_blind_seconds",
            max_blind_seconds,
        )

    @classmethod
    def exact_loss(
        cls,
        cause: MarketContinuityCause,
        discarded_event_counts: Mapping[str, int],
    ) -> "MarketContinuityBoundary":
        """Build a boundary from locally proven discarded events."""

        count_items = tuple(discarded_event_counts.items())
        return cls(
            causes=(cause,),
            affected_product_ids=tuple(
                product_id for product_id, _ in count_items
            ),
            discarded_event_counts=count_items,
        )

    @classmethod
    def aggregate_blind_interval(
        cls,
        affected_product_ids: Sequence[str],
        *,
        evidence_gap_seconds: float,
    ) -> "MarketContinuityBoundary":
        """Build one unknown-count aggregate feed boundary."""

        return cls(
            causes=(
                MarketContinuityCause.AGGREGATE_PUBLIC_FEED_BLIND_INTERVAL,
            ),
            affected_product_ids=tuple(affected_product_ids),
            aggregate_blind_interval_count=1,
            max_aggregate_blind_seconds=evidence_gap_seconds,
        )

    @classmethod
    def continuity_observer_failure(
        cls,
        affected_product_ids: Sequence[str],
    ) -> "MarketContinuityBoundary":
        """Fail closed when the authoritative liveness observer fails."""

        return cls(
            causes=(
                MarketContinuityCause.PUBLIC_FEED_CONTINUITY_OBSERVER_FAILURE,
            ),
            affected_product_ids=tuple(affected_product_ids),
        )

    @classmethod
    def invalid_ticker_structure(
        cls,
        affected_product_ids: Sequence[str],
    ) -> "MarketContinuityBoundary":
        """Build unknown-count evidence for unattributable ticker structure."""

        return cls(
            causes=(MarketContinuityCause.PUBLIC_TICKER_STRUCTURE_INVALID,),
            affected_product_ids=tuple(affected_product_ids),
        )

    def snapshot(self) -> dict:
        """Return a detached JSON-compatible diagnostic projection."""

        return {
            "causes": [cause.value for cause in self.causes],
            "affected_product_ids": list(self.affected_product_ids),
            "discarded_event_counts": {
                product_id: count
                for product_id, count in self.discarded_event_counts
            },
            "aggregate_blind_interval_count": (
                self.aggregate_blind_interval_count
            ),
            "max_aggregate_blind_seconds": self.max_aggregate_blind_seconds,
        }


def merge_market_continuity_boundaries(
    *boundaries: Optional[MarketContinuityBoundary],
) -> Optional[MarketContinuityBoundary]:
    """Merge ordered evidence without weakening or fabricating it."""

    present = tuple(boundary for boundary in boundaries if boundary is not None)
    if not present:
        return None
    if any(
        not isinstance(boundary, MarketContinuityBoundary)
        for boundary in present
    ):
        raise TypeError("boundaries must be MarketContinuityBoundary values")

    causes = []
    product_ids = []
    discarded_counts = {}
    blind_interval_count = 0
    max_blind_seconds = None

    for boundary in present:
        for cause in boundary.causes:
            if cause not in causes:
                causes.append(cause)
        for product_id in boundary.affected_product_ids:
            if product_id not in product_ids:
                product_ids.append(product_id)
        for product_id, count in boundary.discarded_event_counts:
            discarded_counts[product_id] = (
                discarded_counts.get(product_id, 0) + count
            )
        blind_interval_count += boundary.aggregate_blind_interval_count
        if boundary.max_aggregate_blind_seconds is not None:
            max_blind_seconds = max(
                max_blind_seconds or 0.0,
                boundary.max_aggregate_blind_seconds,
            )

    return MarketContinuityBoundary(
        causes=tuple(causes),
        affected_product_ids=tuple(product_ids),
        discarded_event_counts=tuple(
            (product_id, discarded_counts[product_id])
            for product_id in product_ids
            if product_id in discarded_counts
        ),
        aggregate_blind_interval_count=blind_interval_count,
        max_aggregate_blind_seconds=max_blind_seconds,
    )
