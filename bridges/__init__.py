"""Bridges between OrderEngine and external subsystems.

EventBridge is the compatibility wrapper for atomic event deduplication.
Production public ingress owns ``EventProcessor`` directly inside the public
market-data component. StealthOrderBridge connects the stealth manager to main
startup, scheduling, reconciliation, and accepted ticker updates.
"""

from bridges.event_bridge import EventBridge

__all__ = [
    'EventBridge',
]
