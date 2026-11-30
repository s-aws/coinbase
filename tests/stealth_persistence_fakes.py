"""Explicit inert persistence capabilities for isolated stealth-manager tests."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Dict, List, Mapping, Optional, Sequence

from core.enums import (
    FollowUpKind,
    OrderPlacementOutcome,
    OrderStatus,
    StealthOrderStatus,
    StealthPlacementAttemptStatus,
    TerminalFollowUpDecision,
)
from core.models import (
    StealthAcceptedPlacementState,
    StealthPlacementAdmission,
    StealthPlacementAttempt,
    StealthPlacementAttemptIntent,
    StealthPlacementFinalization,
    StealthLifecycleTransition,
    StealthOrderStateSnapshot,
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
        self._placement_attempts: Dict[str, StealthPlacementAttempt] = {}
        self.accepted_stealth_states: Dict[
            str, StealthAcceptedPlacementState
        ] = {}
        self.lifecycle_transitions: List[StealthLifecycleTransition] = []
        self.committed_stealth_states: List[StealthOrderStateSnapshot] = []
        self.placement_parent_statuses: List[tuple[str, str]] = []
        self._placement_block_reasons: Dict[str, Optional[str]] = {}

    def ensure_stealth_order_storage(self) -> None:
        return None

    def insert_stealth_order(self, **_kwargs: Any) -> bool:
        return True

    def update_stealth_order(self, **_kwargs: Any) -> bool:
        return True

    def commit_stealth_order_state(
        self,
        state: StealthOrderStateSnapshot,
        *,
        expected_status: StealthOrderStatus,
        transitions: Sequence[StealthLifecycleTransition],
    ) -> bool:
        del expected_status
        self.committed_stealth_states.append(state)
        self.lifecycle_transitions.extend(transitions)
        return True

    def commit_stealth_order_execution_state(
        self,
        state: StealthOrderStateSnapshot,
        *,
        expected_status: StealthOrderStatus,
        transitions: Sequence[StealthLifecycleTransition],
        placement_client_order_id: str,
        placement_status: OrderStatus,
        logical_status: OrderStatus,
    ) -> Mapping[str, Any]:
        del expected_status
        result = self.update_order_parent_execution_statuses(
            placement_client_order_id,
            placement_status.value,
            logical_status=logical_status.value,
            expected_execution_owner_client_order_id=state.client_order_id,
        )
        if not (
            result.get("placement_updated")
            and result.get("execution_owner_updated")
        ):
            return result
        self.committed_stealth_states.append(state)
        self.lifecycle_transitions.extend(transitions)
        return result

    def record_stealth_placement_block(
        self,
        transition: StealthLifecycleTransition,
    ) -> bool:
        previous = self._placement_block_reasons.get(
            transition.client_order_id
        )
        self._placement_block_reasons[
            transition.client_order_id
        ] = transition.failure_reason
        if previous == transition.failure_reason:
            return False
        self.lifecycle_transitions.append(transition)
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

    def prepare_stealth_placement_attempt(
        self,
        intent: StealthPlacementAttemptIntent,
        transition: StealthLifecycleTransition,
    ) -> StealthPlacementAdmission:
        existing = self._placement_attempts.get(
            intent.placement_client_order_id
        )
        if existing is not None:
            return StealthPlacementAdmission(attempt=existing, replayed=True)
        if intent.placement_client_order_id == intent.stealth_order_id:
            if not self.update_order_parent_price(
                intent.placement_client_order_id,
                float(intent.limit_price),
            ):
                raise RuntimeError("order_parent price update did not complete")
        else:
            parent_id = self.insert_order_parent(
                client_order_id=intent.placement_client_order_id,
                product_id=intent.product_id,
                side=intent.side.value,
                size=float(intent.size),
                price=float(intent.limit_price),
                target_movement=float(intent.target_movement),
                target_movement_type=intent.target_movement_type.value,
                max_order_replacement=intent.max_order_replacement,
                current_order_replacement=0,
                status="PENDING",
                parent_order_id=intent.root_client_order_id,
                execution_owner_client_order_id=intent.stealth_order_id,
            )
            if parent_id is None:
                raise RuntimeError("order_parent insert returned no row id")
        attempt = StealthPlacementAttempt(
            attempt_id=intent.attempt_id,
            placement_client_order_id=intent.placement_client_order_id,
            stealth_order_id=intent.stealth_order_id,
            root_client_order_id=intent.root_client_order_id,
            kind=intent.kind,
            status=StealthPlacementAttemptStatus.PREPARED,
            product_id=intent.product_id,
            side=intent.side,
            size=intent.size,
            limit_price=intent.limit_price,
            post_only=intent.post_only,
            target_movement=intent.target_movement,
            target_movement_type=intent.target_movement_type,
            max_order_replacement=intent.max_order_replacement,
            context=dict(intent.context),
        )
        self._placement_attempts[intent.placement_client_order_id] = attempt
        self.lifecycle_transitions.append(transition)
        return StealthPlacementAdmission(attempt=attempt)

    def finalize_stealth_placement_attempt(
        self,
        *,
        placement_client_order_id: str,
        outcome: OrderPlacementOutcome,
        exchange_order_id: Optional[str],
        failure_reason: Optional[str],
        accepted_state: Optional[StealthAcceptedPlacementState] = None,
        failed_state: Optional[StealthOrderStateSnapshot] = None,
        transition: Optional[StealthLifecycleTransition] = None,
    ) -> StealthPlacementFinalization:
        del failed_state
        attempt = self._placement_attempts[placement_client_order_id]
        if outcome is not OrderPlacementOutcome.ACCEPTED:
            self.placement_parent_statuses.append(
                (placement_client_order_id, OrderStatus.FAILED.value)
            )
        status = {
            OrderPlacementOutcome.ACCEPTED: (
                StealthPlacementAttemptStatus.ACCEPTED
            ),
            OrderPlacementOutcome.REJECTED: (
                StealthPlacementAttemptStatus.REJECTED
            ),
            OrderPlacementOutcome.INDETERMINATE: (
                StealthPlacementAttemptStatus.INDETERMINATE
            ),
        }[outcome]
        if attempt.status is status:
            return StealthPlacementFinalization(
                attempt=attempt,
                replayed=True,
            )
        if outcome is OrderPlacementOutcome.ACCEPTED:
            if not self.record_accepted_execution(
                client_order_id=attempt.placement_client_order_id,
                root_client_order_id=attempt.root_client_order_id,
                exchange_order_id=str(exchange_order_id),
                product_id=attempt.product_id,
                side=attempt.side.value,
                intended_size=attempt.size,
            ):
                raise RuntimeError("accepted execution identity was not persisted")
        else:
            self.update_order_parent_status(
                placement_client_order_id,
                "FAILED",
            )
        finalized = replace(
            attempt,
            status=status,
            exchange_order_id=exchange_order_id,
            failure_reason=failure_reason,
        )
        self._placement_attempts[placement_client_order_id] = finalized
        if accepted_state is not None:
            self.accepted_stealth_states[
                placement_client_order_id
            ] = accepted_state
        if transition is not None:
            self.lifecycle_transitions.append(transition)
        return StealthPlacementFinalization(attempt=finalized)

    def abort_stealth_placement_attempt(
        self,
        *,
        placement_client_order_id: str,
        failure_reason: str,
    ) -> StealthPlacementFinalization:
        attempt = replace(
            self._placement_attempts[placement_client_order_id],
            status=StealthPlacementAttemptStatus.ABORTED,
            failure_reason=failure_reason,
        )
        self._placement_attempts[placement_client_order_id] = attempt
        return StealthPlacementFinalization(attempt=attempt)

    def list_unresolved_stealth_placement_attempts(
        self,
    ) -> List[StealthPlacementAttempt]:
        return [
            attempt
            for attempt in self._placement_attempts.values()
            if attempt.status in {
                StealthPlacementAttemptStatus.PREPARED,
                StealthPlacementAttemptStatus.INDETERMINATE,
                StealthPlacementAttemptStatus.QUARANTINED,
            }
        ]

    def quarantine_stealth_placement_attempt(
        self,
        *,
        placement_client_order_id: str,
        failure_reason: str,
    ) -> StealthPlacementFinalization:
        attempt = replace(
            self._placement_attempts[placement_client_order_id],
            status=StealthPlacementAttemptStatus.QUARANTINED,
            failure_reason=failure_reason,
            recovery_attempt_count=(
                self._placement_attempts[
                    placement_client_order_id
                ].recovery_attempt_count + 1
            ),
        )
        self._placement_attempts[placement_client_order_id] = attempt
        return StealthPlacementFinalization(attempt=attempt)

    def recover_accepted_stealth_placement_attempt(
        self,
        *,
        placement_client_order_id: str,
        exchange_order_id: str,
    ) -> StealthPlacementFinalization:
        attempt = replace(
            self._placement_attempts[placement_client_order_id],
            status=StealthPlacementAttemptStatus.ACCEPTED,
            exchange_order_id=exchange_order_id,
            failure_reason=None,
        )
        self._placement_attempts[placement_client_order_id] = attempt
        return StealthPlacementFinalization(attempt=attempt)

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
            "execution_owner_valid": True,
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
        transition: StealthLifecycleTransition,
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
        self.lifecycle_transitions.append(transition)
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
