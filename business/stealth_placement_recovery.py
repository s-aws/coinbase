"""Fail-closed startup recovery for unresolved stealth placement attempts."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Protocol, Sequence

from core.execution_ports import StealthPlacementPersistence
from core.models import StealthPlacementAttempt
from logging_service import get_logger


class PlacementHistoryRestClient(Protocol):
    """Authenticated Coinbase order-history capability used at startup."""

    def list_orders(self, **kwargs: Any) -> Any: ...


def _response_mapping(response: Any) -> Mapping[str, Any]:
    payload = response.to_dict() if hasattr(response, "to_dict") else response
    if not isinstance(payload, Mapping):
        raise RuntimeError("Coinbase List Orders response was not a mapping")
    if payload.get("success") is False:
        raise RuntimeError("Coinbase List Orders response reported failure")
    return payload


def _history_decimal(
    value: Any,
    field_name: str,
    *,
    placement_client_order_id: str,
) -> Decimal:
    try:
        normalized = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise RuntimeError(
            f"Coinbase order history has invalid {field_name} for "
            f"client_order_id={placement_client_order_id}"
        ) from exc
    if not normalized.is_finite() or normalized <= 0:
        raise RuntimeError(
            f"Coinbase order history {field_name} must be positive for "
            f"client_order_id={placement_client_order_id}"
        )
    return normalized


class StealthPlacementRecovery:
    """Resolve durable attempts before stealth hydration or strategy activation."""

    def __init__(
        self,
        *,
        persistence: StealthPlacementPersistence,
        rest_client: PlacementHistoryRestClient,
    ) -> None:
        self._persistence = persistence
        self._rest_client = rest_client
        self._logger = get_logger("StealthPlacementRecovery")

    def _list_complete_order_history(self) -> List[Mapping[str, Any]]:
        orders: List[Mapping[str, Any]] = []
        cursor: Optional[str] = None
        seen_cursors: set[str] = set()
        while True:
            request: Dict[str, Any] = {"order_status": None}
            if cursor is not None:
                request["cursor"] = cursor
            payload = _response_mapping(self._rest_client.list_orders(**request))
            page_orders = payload.get("orders")
            if not isinstance(page_orders, list):
                raise RuntimeError(
                    "Coinbase List Orders response omitted a valid orders list"
                )
            for order in page_orders:
                if not isinstance(order, Mapping):
                    raise RuntimeError(
                        "Coinbase List Orders response contained a malformed order"
                    )
                client_order_id = order.get("client_order_id")
                if not isinstance(client_order_id, str) or not client_order_id.strip():
                    raise RuntimeError(
                        "Coinbase order history omitted client_order_id"
                    )
                orders.append(order)

            has_next = payload.get("has_next")
            if not isinstance(has_next, bool):
                raise RuntimeError(
                    "Coinbase List Orders response has invalid has_next"
                )
            if not has_next:
                return orders
            next_cursor = payload.get("cursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                raise RuntimeError(
                    "Coinbase List Orders indicated another page without a cursor"
                )
            if next_cursor in seen_cursors:
                raise RuntimeError(
                    "Coinbase List Orders pagination repeated a cursor"
                )
            seen_cursors.add(next_cursor)
            cursor = next_cursor

    @staticmethod
    def _accepted_exchange_order_id(
        attempt: StealthPlacementAttempt,
        matches: Sequence[Mapping[str, Any]],
    ) -> str:
        placement_client_order_id = attempt.placement_client_order_id
        if len(matches) != 1:
            qualifier = "no" if not matches else "duplicate"
            raise RuntimeError(
                f"Coinbase order history contains {qualifier} evidence for "
                f"client_order_id={placement_client_order_id}"
            )
        order = matches[0]
        exchange_order_id = order.get("order_id")
        if not isinstance(exchange_order_id, str) or not exchange_order_id.strip():
            raise RuntimeError(
                "Coinbase order history omitted exchange order_id for "
                f"client_order_id={placement_client_order_id}"
            )
        if order.get("product_id") != attempt.product_id:
            raise RuntimeError(
                "Coinbase order history product identity conflicts for "
                f"client_order_id={placement_client_order_id}"
            )
        if order.get("side") != attempt.side.value:
            raise RuntimeError(
                "Coinbase order history side identity conflicts for "
                f"client_order_id={placement_client_order_id}"
            )
        configuration = order.get("order_configuration")
        if not isinstance(configuration, Mapping):
            raise RuntimeError(
                "Coinbase order history omitted order_configuration for "
                f"client_order_id={placement_client_order_id}"
            )
        limit_configuration = configuration.get("limit_limit_gtc")
        if not isinstance(limit_configuration, Mapping):
            raise RuntimeError(
                "Coinbase order history is not a limit_limit_gtc order for "
                f"client_order_id={placement_client_order_id}"
            )
        history_size = _history_decimal(
            limit_configuration.get("base_size"),
            "base_size",
            placement_client_order_id=placement_client_order_id,
        )
        history_price = _history_decimal(
            limit_configuration.get("limit_price"),
            "limit_price",
            placement_client_order_id=placement_client_order_id,
        )
        history_post_only = limit_configuration.get("post_only")
        if not isinstance(history_post_only, bool):
            raise RuntimeError(
                "Coinbase order history has invalid post_only for "
                f"client_order_id={placement_client_order_id}"
            )
        if (
            history_size != attempt.size
            or history_price != attempt.limit_price
            or history_post_only is not attempt.post_only
        ):
            raise RuntimeError(
                "Coinbase order history economic intent conflicts for "
                f"client_order_id={placement_client_order_id}"
            )
        return exchange_order_id.strip()

    def _quarantine(
        self,
        attempts: Sequence[StealthPlacementAttempt],
        reason: str,
    ) -> None:
        quarantine_errors: List[str] = []
        for attempt in attempts:
            try:
                self._persistence.quarantine_stealth_placement_attempt(
                    placement_client_order_id=(
                        attempt.placement_client_order_id
                    ),
                    failure_reason=reason,
                )
            except Exception as error:
                quarantine_errors.append(
                    f"{attempt.placement_client_order_id}: {error}"
                )
        if quarantine_errors:
            raise RuntimeError(
                f"{reason}; quarantine persistence also failed: "
                + "; ".join(quarantine_errors)
            )

    def recover_startup(self) -> int:
        """Resolve exact matches and fail startup when any truth is incomplete."""

        attempts = list(
            self._persistence.list_unresolved_stealth_placement_attempts()
        )
        if not attempts:
            return 0

        try:
            history = self._list_complete_order_history()
        except Exception as error:
            reason = f"complete Coinbase order history unavailable: {error}"
            self._quarantine(attempts, reason)
            raise RuntimeError(reason) from error

        history_by_client_order_id: Dict[str, List[Mapping[str, Any]]] = {}
        for order in history:
            client_order_id = str(order["client_order_id"]).strip()
            history_by_client_order_id.setdefault(client_order_id, []).append(order)

        evidence: Dict[str, str] = {}
        evidence_errors: Dict[str, str] = {}
        for attempt in attempts:
            try:
                evidence[attempt.placement_client_order_id] = (
                    self._accepted_exchange_order_id(
                        attempt,
                        history_by_client_order_id.get(
                            attempt.placement_client_order_id,
                            [],
                        ),
                    )
                )
            except Exception as error:
                evidence_errors[attempt.placement_client_order_id] = str(error)

        exchange_to_attempts: Dict[str, List[str]] = {}
        for client_order_id, exchange_order_id in evidence.items():
            exchange_to_attempts.setdefault(exchange_order_id, []).append(
                client_order_id
            )
        for exchange_order_id, client_order_ids in exchange_to_attempts.items():
            if len(client_order_ids) <= 1:
                continue
            for client_order_id in client_order_ids:
                evidence_errors[client_order_id] = (
                    "Coinbase order history reuses exchange order_id "
                    f"{exchange_order_id} across placement attempts"
                )
                evidence.pop(client_order_id, None)

        if evidence_errors:
            failed_attempts = [
                attempt
                for attempt in attempts
                if attempt.placement_client_order_id in evidence_errors
            ]
            reason = "; ".join(
                evidence_errors[attempt.placement_client_order_id]
                for attempt in failed_attempts
            )
            self._quarantine(failed_attempts, reason)

        finalized = 0
        finalization_errors: List[str] = []
        for attempt in attempts:
            exchange_order_id = evidence.get(
                attempt.placement_client_order_id
            )
            if exchange_order_id is None:
                continue
            try:
                self._persistence.recover_accepted_stealth_placement_attempt(
                    placement_client_order_id=(
                        attempt.placement_client_order_id
                    ),
                    exchange_order_id=exchange_order_id,
                )
                finalized += 1
            except Exception as error:
                finalization_errors.append(
                    f"{attempt.placement_client_order_id}: {error}"
                )

        if evidence_errors or finalization_errors:
            details = [
                *evidence_errors.values(),
                *finalization_errors,
            ]
            raise RuntimeError(
                "Stealth placement startup recovery failed closed: "
                + "; ".join(details)
            )

        self._logger.info(
            "Recovered %s durable stealth placement attempt(s)",
            finalized,
        )
        return finalized
