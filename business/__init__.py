"""Business logic layer for the Coinbase trading engine.

Exports EventProcessor, the atomic WebSocket event deduplicator owned by the
public market-data component. ``EventBridge`` remains a compatibility wrapper
for isolated legacy callers and tests.
"""

from business.event_processor import EventProcessor

__all__ = [
    "EventProcessor",
]
