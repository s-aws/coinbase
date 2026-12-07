"""Narrow capabilities consumed by the public market-data component.

Concrete SQL and connection ownership stay in ``database``.  Market-data
state holders depend only on structural contracts so they can remain
instance-owned and deterministic in tests without importing execution,
operator, persistence, or exchange implementations.
"""

from __future__ import annotations

from threading import Event
from typing import Any, Callable, Dict, Mapping, Optional, Protocol, Sequence

from core.enums import TickerPublicationDisposition
from core.market_continuity import MarketContinuityBoundary


MarketDataWebSocketOpenCallback = Callable[[], None]
MarketDataWebSocketMessageCallback = Callable[[str], None]


class MarketDataWebSocketClient(Protocol):
    """One public market-data WebSocket connection."""

    def connect(self) -> None: ...

    def disconnect(self) -> None: ...

    def subscribe(
        self,
        *,
        products: Sequence[str],
        channels: Sequence[str],
    ) -> None: ...

    def sleep_with_exception_check(
        self,
        duration: float,
    ) -> Optional[bool]: ...


class MarketDataWebSocketClientBuilder(Protocol):
    """Build one fresh public client for a redundant feed worker."""

    def __call__(
        self,
        *,
        on_open: MarketDataWebSocketOpenCallback,
        on_message: MarketDataWebSocketMessageCallback,
    ) -> MarketDataWebSocketClient: ...


class MarketDataWebSocketConnectionRunner(Protocol):
    """Run the shared mechanical lifecycle for one WebSocket connection."""

    def __call__(
        self,
        *,
        client_builder: MarketDataWebSocketClientBuilder,
        products: Sequence[str],
        channels: Sequence[str],
        on_open: MarketDataWebSocketOpenCallback,
        on_message: MarketDataWebSocketMessageCallback,
        shutdown_event: Event,
        reconnect_event: Optional[Event] = None,
        reconnect_on_close: bool = False,
        on_connection_closed: Optional[Callable[[Exception], None]] = None,
        on_disconnect_failed: Optional[Callable[[Exception], None]] = None,
    ) -> bool: ...


class MarketDataStrategySink(Protocol):
    """Ordered strategy decisions driven by accepted public ticker evidence."""

    def set_public_market_feed_available(self, available: bool) -> None:
        """Publish aggregate public-evidence availability."""
        ...

    def publish_ticker_update(
        self,
        product_id: str,
        ticker_data: Dict[str, Any],
        *,
        event_time: Optional[Any] = None,
    ) -> TickerPublicationDisposition: ...

    def publish_market_continuity_boundary(
        self,
        boundary: MarketContinuityBoundary,
        *,
        event_time: Optional[Any] = None,
    ) -> tuple[str, ...]: ...

    def process_due_anchor_repricing(
        self,
        product_id: str,
        ticker_data: Dict[str, Any],
        *,
        event_time: Optional[Any] = None,
        received_monotonic: Optional[float] = None,
    ) -> int: ...


class MarketDataProjectionSink(Protocol):
    """Bounded market projections published for operator presentation."""

    def publish_engine_status(self, status_data: Dict[str, Any]) -> None:
        """Merge bounded public-feed health into operator status."""
        ...

    def publish_ticker(
        self,
        product_id: str,
        price: float,
        price_24h: Optional[float] = None,
        cb_time: Any = None,
        *,
        source_product_id: Optional[str] = None,
    ) -> None: ...

    def record_spread(
        self,
        product_id: str,
        bid: float,
        ask: float,
        *,
        source_product_id: Optional[str] = None,
    ) -> None: ...


class MarketDataPersistence(Protocol):
    """Best-effort tick history persistence used by market-data services."""

    def insert_market_tick(
        self,
        *,
        product_id: str,
        trading_product_id: Optional[str] = None,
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
