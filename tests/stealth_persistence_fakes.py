"""Explicit inert persistence capabilities for isolated stealth-manager tests."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Dict, List, Mapping, Optional

from core.enums import FollowUpKind, TerminalFollowUpDecision
from core.models import (
    TerminalFollowUpChildIntent,
    TerminalFollowUpCommitResult,
    TerminalFollowUpOrigin,
)


class InertStealthPersistence:
    """Implement the manager's three persistence ports without side effects."""

    def __init__(self) -> None:
        self._terminal_decisions: Dict[
            tuple[str, str], TerminalFollowUpCommitResult
        ] = {}

    def ensure_stealth_order_storage(self) -> None:
        return None

    def insert_stealth_order(self, **_kwargs: Any) -> bool:
        return True

    def update_stealth_order(self, **_kwargs: Any) -> bool:
        return True

    def get_stealth_order(
        self,
        stealth_order_id: str,
    ) -> Optional[Mapping[str, Any]]:
        del stealth_order_id
        return None

    def list_stealth_orders(self) -> List[Dict[str, Any]]:
        return []

    def list_active_stealth_order_ids(self) -> List[str]:
        return []

    def clear_settled_stealth_orders(self) -> Mapping[str, Any]:
        return {
            "success": True,
            "rows_deleted": 0,
            "message": "Cleared",
        }

    def upsert_stealth_reveal_event(self, **_kwargs: Any) -> bool:
        return True

    def insert_stealth_order_move(self, **_kwargs: Any) -> Optional[int]:
        return 1

    def update_stealth_audit_exchange_order_id(self, **_kwargs: Any) -> bool:
        return True

    def get_parent_order(
        self,
        client_order_id: str,
    ) -> Optional[Mapping[str, Any]]:
        del client_order_id
        return None

    def get_parent_orders_by_client_ids(
        self,
        client_order_ids: List[str],
    ) -> List[Mapping[str, Any]]:
        del client_order_ids
        return []

    def insert_order_parent(self, **_kwargs: Any) -> Optional[int]:
        return 1

    def update_order_parent_price(
        self,
        client_order_id: str,
        price: float,
    ) -> bool:
        del client_order_id, price
        return True

    def update_order_parent_status(
        self,
        client_order_id: str,
        status: str,
    ) -> int:
        del client_order_id, status
        return 1

    def update_root_target_movement(
        self,
        client_order_id: str,
        target_movement: float,
        target_movement_type: str,
    ) -> bool:
        del client_order_id, target_movement, target_movement_type
        return True

    def update_root_replacement_limit(
        self,
        client_order_id: str,
        max_order_replacements: int,
    ) -> bool:
        del client_order_id, max_order_replacements
        return True

    def request_execution_reconciliation(
        self,
        client_order_id: str,
        *,
        reason: str,
    ) -> bool:
        del client_order_id, reason
        return True

    def record_accepted_execution(self, **_kwargs: Any) -> bool:
        return True

    def update_order_parent_execution_statuses(
        self,
        placement_client_order_id: str,
        placement_status: str,
        *,
        logical_status: Optional[str] = None,
        expected_execution_owner_client_order_id: Optional[str] = None,
    ) -> Mapping[str, Any]:
        del (
            placement_client_order_id,
            placement_status,
            logical_status,
            expected_execution_owner_client_order_id,
        )
        return {
            "placement_updated": True,
            "execution_owner_updated": True,
        }

    @staticmethod
    def _terminal_key(
        origin: TerminalFollowUpOrigin,
    ) -> tuple[str, str]:
        return (
            origin.source_client_order_id,
            origin.follow_up_kind.value,
        )

    def get_terminal_follow_up_decision(
        self,
        origin: TerminalFollowUpOrigin,
    ) -> Optional[TerminalFollowUpCommitResult]:
        result = self._terminal_decisions.get(self._terminal_key(origin))
        return replace(result, replayed=True) if result is not None else None

    def record_terminal_follow_up_decision(
        self,
        origin: TerminalFollowUpOrigin,
        decision: TerminalFollowUpDecision,
        *,
        context: Mapping[str, Any],
    ) -> TerminalFollowUpCommitResult:
        del context
        existing = self.get_terminal_follow_up_decision(origin)
        if existing is not None:
            return existing
        result = TerminalFollowUpCommitResult(
            decision=decision,
            source_client_order_id=origin.source_client_order_id,
            follow_up_kind=origin.follow_up_kind,
            root_client_order_id=origin.root_client_order_id,
        )
        self._terminal_decisions[self._terminal_key(origin)] = result
        return result

    def commit_terminal_follow_up_creation(
        self,
        origin: TerminalFollowUpOrigin,
        child: TerminalFollowUpChildIntent,
    ) -> TerminalFollowUpCommitResult:
        existing = self.get_terminal_follow_up_decision(origin)
        if existing is not None:
            return existing
        result = TerminalFollowUpCommitResult(
            decision=TerminalFollowUpDecision.CHILD_CREATED,
            source_client_order_id=origin.source_client_order_id,
            follow_up_kind=origin.follow_up_kind,
            root_client_order_id=origin.root_client_order_id,
            follow_up_client_order_id=child.child_client_order_id,
        )
        self._terminal_decisions[self._terminal_key(origin)] = result
        return result


def inert_stealth_persistence() -> InertStealthPersistence:
    """Return one object suitable for both manager persistence capabilities."""

    return InertStealthPersistence()


def terminal_follow_up_origin(
    *,
    source_stealth_order_id: str,
    root_client_order_id: str,
    source_client_order_id: Optional[str] = None,
    kind: FollowUpKind = FollowUpKind.FILLED,
) -> TerminalFollowUpOrigin:
    """Build a deterministic terminal source identity for isolated tests."""

    return TerminalFollowUpOrigin(
        source_client_order_id=(
            source_client_order_id
            or f"{source_stealth_order_id}-placement"
        ),
        follow_up_kind=kind,
        source_exchange_order_id=None,
        source_stealth_order_id=source_stealth_order_id,
        root_client_order_id=root_client_order_id,
    )


def terminal_child_commit_from_create_kwargs(
    **kwargs: Any,
) -> TerminalFollowUpCommitResult:
    """Return the typed result expected from a mocked creation boundary."""

    origin = kwargs["_terminal_follow_up_origin"]
    return TerminalFollowUpCommitResult(
        decision=TerminalFollowUpDecision.CHILD_CREATED,
        source_client_order_id=origin.source_client_order_id,
        follow_up_kind=origin.follow_up_kind,
        root_client_order_id=origin.root_client_order_id,
        follow_up_client_order_id=kwargs["stealth_order_id"],
    )
