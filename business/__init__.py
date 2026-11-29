"""Business logic layer for the Coinbase trading engine.

Exports the legacy general-purpose ``EventProcessor`` used by the
``EventBridge`` compatibility wrapper. Canonical public ingestion owns its
short-window cross-replica correlator inside the market-data component.
"""

from business.event_processor import EventProcessor

__all__ = [
    "EventProcessor",
]
