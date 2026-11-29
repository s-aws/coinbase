"""Instance-owned read projections for operator transports.

The store owns only bounded, disposable presentation state produced by the
runtime.  Logical stealth orders remain owned by ``StealthOrderManager`` and
are read fresh through the execution application boundary for every operator
projection.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from threading import Lock
from typing import Any, Dict, Mapping, Optional, Protocol

from core.enums import EngineState, OrderStatus


MAX_OPERATOR_LOGS = 100
MAX_TERMINAL_OPERATOR_ORDERS = 1_000
TERMINAL_OPERATOR_ORDER_STATUSES = frozenset({
    OrderStatus.FILLED.value,
    OrderStatus.CANCELLED.value,
    OrderStatus.EXPIRED.value,
    OrderStatus.FAILED.value,
})


class StealthProjectionReader(Protocol):
    """Application capability required by the operator projection store."""

    def snapshot_stealth_order_projection(self) -> Dict[str, Dict[str, Any]]:
        """Return detached, persistence-enriched logical stealth orders."""
        ...


class MarketMetricsReader(Protocol):
    """Narrow live-metrics capability required by operator projections."""

    def snapshot(self) -> Mapping[str, Any]:
        """Return the current detached metrics payload."""
        ...


class OperatorProjectionStore:
    """Bounded operator state composed around authoritative read owners.

    Direct order, position, engine-status, and log projections are retained in
    a short-lock presentation cache.  Stealth orders and market metrics are
    deliberately absent from that cache: each snapshot asks their authoritative
    in-process owner for a fresh detached view.
    """

    def __init__(
        self,
        *,
        stealth_reader: StealthProjectionReader,
        product_catalog: Mapping[str, Any],
        market_metrics_reader: MarketMetricsReader,
    ) -> None:
        if stealth_reader is None:
            raise ValueError("stealth_reader is required")
        if market_metrics_reader is None:
            raise ValueError("market_metrics_reader is required")
        self._stealth_reader = stealth_reader
        self._product_catalog = deepcopy(dict(product_catalog))
        self._market_metrics_reader = market_metrics_reader
        self._lock = Lock()
        self._state: Dict[str, Any] = {
            "orders": {},
            "positions": {},
            "engine_status": {
                "running": False,
                "engine_state": EngineState.STARTING.value,
                "threads_active": 0,
                "event_queue_depth": 0,
                "taker_fee_rate": None,
                "effective_fee_rate": None,
                "target_movement_factor": None,
                "fee_regime_factor": None,
                "volume_ratio": None,
                "overnight_margin_active": None,
                "margin_window_type": None,
                "last_update": None,
            },
            "logs": [],
        }

    def snapshot_products(self) -> Dict[str, Any]:
        """Return the composed runtime product catalog."""

        return deepcopy(self._product_catalog)

    def snapshot_stealth_orders(self) -> Dict[str, Dict[str, Any]]:
        """Read fresh logical orders without retaining a competing cache."""

        return deepcopy(
            self._stealth_reader.snapshot_stealth_order_projection()
        )

    def snapshot_market_metrics(self) -> Dict[str, Any]:
        """Read current metrics, degrading to an empty projection on failure."""

        try:
            return deepcopy(dict(self._market_metrics_reader.snapshot()))
        except Exception:
            return {}

    def snapshot_state(
        self,
        *,
        stealth_orders: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Return one detached operator state with fresh owned projections.

        Potentially blocking owner reads happen before the short state lock.
        A caller that already read and normalized stealth orders may supply
        them so one publication never performs the authoritative read twice.
        """

        resolved_stealth_orders = (
            self.snapshot_stealth_orders()
            if stealth_orders is None
            else deepcopy(dict(stealth_orders))
        )
        market_metrics = self.snapshot_market_metrics()
        with self._lock:
            snapshot = deepcopy(self._state)
        snapshot["stealth_orders"] = resolved_stealth_orders
        snapshot["market_metrics"] = market_metrics
        return snapshot

    def update_order(
        self,
        client_order_id: str,
        order_data: Mapping[str, Any],
    ) -> None:
        """Project one direct execution update with bounded terminal history."""

        status = getattr(
            order_data.get("status"),
            "value",
            order_data.get("status"),
        )
        with self._lock:
            orders = self._state["orders"]
            if status in TERMINAL_OPERATOR_ORDER_STATUSES:
                orders.pop(client_order_id, None)
            orders[client_order_id] = {
                **deepcopy(dict(order_data)),
                "updated_at": datetime.utcnow().isoformat(),
            }
            if status not in TERMINAL_OPERATOR_ORDER_STATUSES:
                return
            terminal_client_order_ids = [
                existing_client_order_id
                for existing_client_order_id, existing_order in orders.items()
                if getattr(
                    existing_order.get("status"),
                    "value",
                    existing_order.get("status"),
                )
                in TERMINAL_OPERATOR_ORDER_STATUSES
            ]
            excess = (
                len(terminal_client_order_ids)
                - MAX_TERMINAL_OPERATOR_ORDERS
            )
            for expired_client_order_id in terminal_client_order_ids[
                : max(0, excess)
            ]:
                orders.pop(expired_client_order_id, None)

    def update_position(
        self,
        product_id: str,
        position_data: Mapping[str, Any],
    ) -> None:
        """Project one position update."""

        with self._lock:
            self._state["positions"][product_id] = {
                **deepcopy(dict(position_data)),
                "updated_at": datetime.utcnow().isoformat(),
            }

    def update_engine_status(self, status_data: Mapping[str, Any]) -> None:
        """Project one engine-status update."""

        with self._lock:
            self._state["engine_status"].update(deepcopy(dict(status_data)))
            self._state["engine_status"]["last_update"] = (
                datetime.utcnow().isoformat()
            )

    def add_log_entry(
        self,
        level: str,
        message: str,
        context: Optional[Mapping[str, Any]] = None,
    ) -> None:
        """Append one bounded operator log entry."""

        entry = {
            "timestamp": datetime.utcnow().isoformat(),
            "level": level,
            "message": message,
            "context": deepcopy(dict(context or {})),
        }
        with self._lock:
            logs = self._state["logs"]
            logs.append(entry)
            if len(logs) > MAX_OPERATOR_LOGS:
                del logs[:-MAX_OPERATOR_LOGS]
