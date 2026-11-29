"""Narrow persistence capabilities consumed by public market telemetry.

Concrete SQL and connection ownership stay in ``database``.  Market-data
state holders depend only on this structural contract so they can remain
instance-owned and deterministic in tests.
"""

from __future__ import annotations

from typing import Any, Mapping, Protocol, Sequence


class MarketDataPersistence(Protocol):
    """Best-effort tick history persistence used by market-data services."""

    def insert_market_tick(
        self,
        *,
        product_id: str,
        recorded_at: float,
        price: float,
        best_bid: float | None,
        best_ask: float | None,
    ) -> None: ...

    def delete_market_ticks_older_than(self, retention_days: int) -> int: ...

    def load_recent_market_ticks(
        self,
        lookback_minutes: int,
    ) -> Sequence[Mapping[str, Any]]: ...
