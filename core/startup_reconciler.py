"""Read-only reconciliation of exchange-open and local order sets.

Coinbase's OPEN-order list can prove that a placement remains open, but absence
from that list cannot prove whether it filled, cancelled, failed, or expired.
This module therefore reports identity drift only. ``main.py`` routes locally
open placements missing from the venue OPEN set to the authoritative REST
execution reconciler instead of stamping a synthetic terminal status.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol, Set

from core.enums import OrderStatus, StealthOrderStatus
from logging_service import get_logger


logger = get_logger("StartupReconciler")


class ReconciliationRestClient(Protocol):
    """Read-only exchange capability required by open-set reconciliation."""

    def list_orders(self, **kwargs: Any) -> Any: ...


class ReconciliationOrderStatusReader(Protocol):
    """Complete local identity/status evidence required by reconciliation."""

    def list_reconciliation_order_statuses(self) -> Mapping[str, str]: ...


_TERMINAL_LOCAL_STATUSES = frozenset(
    {
        OrderStatus.FILLED.value,
        OrderStatus.CANCELLED.value,
        OrderStatus.EXPIRED.value,
        OrderStatus.FAILED.value,
    }
)
_PRE_REVEAL_LOCAL_STATUSES = frozenset(
    {
        StealthOrderStatus.HIDDEN.value,
        StealthOrderStatus.PENDING.value,
        StealthOrderStatus.TRIGGERED.value,
    }
)
_NON_EXCHANGE_OPEN_STATUSES = (
    _TERMINAL_LOCAL_STATUSES | _PRE_REVEAL_LOCAL_STATUSES
)


@dataclass
class ReconciliationReport:
    """Structured OPEN-set comparison keyed only by ``client_order_id``."""

    exchange_open_count: int = 0
    local_open_count: int = 0
    unknown_to_local: List[str] = field(default_factory=list)
    open_on_exchange_terminal_locally: List[str] = field(default_factory=list)
    closed_on_exchange_open_locally: List[str] = field(default_factory=list)
    in_sync: List[str] = field(default_factory=list)

    @property
    def has_drift(self) -> bool:
        return bool(
            self.unknown_to_local
            or self.open_on_exchange_terminal_locally
            or self.closed_on_exchange_open_locally
        )

    def summary(self) -> Dict[str, Any]:
        return {
            "exchange_open_count": self.exchange_open_count,
            "local_open_count": self.local_open_count,
            "in_sync_count": len(self.in_sync),
            "unknown_to_local_count": len(self.unknown_to_local),
            "open_on_exchange_terminal_locally_count": len(
                self.open_on_exchange_terminal_locally
            ),
            "closed_on_exchange_open_locally_count": len(
                self.closed_on_exchange_open_locally
            ),
            "has_drift": self.has_drift,
        }


def _fetch_exchange_open_client_order_ids(
    rest_client: ReconciliationRestClient,
) -> Set[str]:
    """Return every exchange-open internal client identity with full paging."""

    client_order_ids: Set[str] = set()
    cursor: Optional[str] = None
    seen_cursors: Set[str] = set()
    while True:
        request_kwargs: Dict[str, Any] = {
            "order_status": [OrderStatus.OPEN.value]
        }
        if cursor is not None:
            request_kwargs["cursor"] = cursor
        response = rest_client.list_orders(**request_kwargs)
        payload = (
            response.to_dict() if hasattr(response, "to_dict") else response
        )
        if not isinstance(payload, dict):
            raise RuntimeError(
                "Coinbase open-orders response was not a mapping"
            )
        if payload.get("success") is False:
            raise RuntimeError(
                "Coinbase open-orders response reported failure"
            )
        orders = payload.get("orders")
        if not isinstance(orders, list):
            raise RuntimeError(
                "Coinbase open-orders response omitted a valid orders list"
            )
        for order in orders:
            if not isinstance(order, dict):
                raise RuntimeError(
                    "Coinbase open-orders response contained a malformed order"
                )
            client_order_id = order.get("client_order_id")
            if not client_order_id:
                raise RuntimeError(
                    "Coinbase open order omitted client_order_id"
                )
            client_order_ids.add(str(client_order_id))

        has_next = payload.get("has_next", False)
        if not isinstance(has_next, bool):
            raise RuntimeError(
                "Coinbase open-orders response has invalid has_next"
            )
        if not has_next:
            return client_order_ids
        next_cursor = payload.get("cursor")
        if not isinstance(next_cursor, str) or not next_cursor:
            raise RuntimeError(
                "Coinbase open-orders response indicated another page "
                "without a cursor"
            )
        if next_cursor in seen_cursors:
            raise RuntimeError(
                "Coinbase open-orders pagination repeated a cursor"
            )
        seen_cursors.add(next_cursor)
        cursor = next_cursor


def _fetch_local_order_statuses(
    order_status_reader: ReconciliationOrderStatusReader,
) -> Dict[str, str]:
    """Validate one complete injected local identity/status snapshot."""

    raw_statuses = order_status_reader.list_reconciliation_order_statuses()
    if not isinstance(raw_statuses, Mapping):
        raise RuntimeError(
            "Local reconciliation order statuses were not a mapping"
        )

    statuses: Dict[str, str] = {}
    for raw_client_order_id, raw_status in raw_statuses.items():
        if not isinstance(raw_client_order_id, str):
            raise RuntimeError(
                "Local reconciliation evidence contained a non-text "
                "client_order_id"
            )
        client_order_id = raw_client_order_id.strip()
        if not client_order_id:
            raise RuntimeError(
                "Local reconciliation evidence contained an empty "
                "client_order_id"
            )
        if not isinstance(raw_status, str) or not raw_status.strip():
            raise RuntimeError(
                "Local reconciliation evidence contained an empty status for "
                f"client_order_id={client_order_id}"
            )
        if client_order_id in statuses:
            raise RuntimeError(
                "Local reconciliation evidence contained duplicate normalized "
                f"client_order_id={client_order_id}"
            )
        statuses[client_order_id] = raw_status.strip().upper()
    return statuses


def run_startup_reconciliation(
    *,
    rest_client: ReconciliationRestClient,
    order_status_reader: ReconciliationOrderStatusReader,
    fail_on_drift: bool = False,
) -> Optional[ReconciliationReport]:
    """Compare exchange OPEN identities with local rows without mutation."""

    logger.info("Startup reconciliation: starting (REST OPEN vs local status)")
    try:
        exchange_ids = _fetch_exchange_open_client_order_ids(rest_client)
    except Exception:
        logger.exception(
            "Startup reconciliation skipped: could not fetch open orders "
            "from REST. Exchange state was not verified."
        )
        return None
    try:
        local_statuses = _fetch_local_order_statuses(order_status_reader)
    except Exception:
        logger.exception(
            "Startup reconciliation skipped: local status evidence unavailable"
        )
        return None

    local_open_ids = {
        client_order_id
        for client_order_id, status in local_statuses.items()
        if status not in _NON_EXCHANGE_OPEN_STATUSES
    }
    report = ReconciliationReport(
        exchange_open_count=len(exchange_ids),
        local_open_count=len(local_open_ids),
    )
    for client_order_id in sorted(exchange_ids):
        if client_order_id in local_open_ids:
            report.in_sync.append(client_order_id)
        elif client_order_id in local_statuses:
            report.open_on_exchange_terminal_locally.append(client_order_id)
        else:
            report.unknown_to_local.append(client_order_id)
    report.closed_on_exchange_open_locally.extend(
        sorted(local_open_ids - exchange_ids)
    )

    summary = report.summary()
    if report.has_drift:
        logger.warning(
            "Startup reconciliation: identity drift detected; exact execution "
            "reconciliation must resolve owned closed placements.",
            extra={"reconciliation_summary": summary},
        )
        for client_order_id in report.unknown_to_local:
            logger.warning(
                "Drift: exchange has OPEN order with no local record "
                "client_order_id=%s",
                client_order_id,
                extra={"client_order_id": client_order_id},
            )
        for client_order_id in report.open_on_exchange_terminal_locally:
            logger.warning(
                "Drift: exchange shows OPEN but local status is terminal "
                "client_order_id=%s",
                client_order_id,
                extra={"client_order_id": client_order_id},
            )
        for client_order_id in report.closed_on_exchange_open_locally:
            logger.warning(
                "Drift: local status shows exchange-active but REST OPEN omits "
                "client_order_id=%s",
                client_order_id,
                extra={"client_order_id": client_order_id},
            )
        if fail_on_drift:
            raise RuntimeError(f"Startup reconciliation drift: {summary}")
    else:
        logger.info(
            "Startup reconciliation: clean (no OPEN-set drift)",
            extra={"reconciliation_summary": summary},
        )
    return report
