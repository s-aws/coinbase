"""Concrete persistence adapters composed into execution consumers.

The adapter deliberately delegates to the canonical helpers in
``database.order``.  It owns no SQL and adds no transaction boundary: every
operation retains the helper's existing cursor-lock and commit/rollback scope.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence

from core.enums import (
    OrderPlacementOutcome,
    OrderStatus,
    OrderSide,
    StealthLifecycleDeliveryStatus,
    StealthOrderStatus,
    TerminalFollowUpDecision,
)
from core.exceptions import DatabaseTransactionError
from core.models import (
    AuthoritativeExecutionSummary,
    ExecutionObservationCommit,
    ExecutionQuarantineContext,
    ExecutionQuarantineResolution,
    ExecutionQuarantineReview,
    ExecutionWorkItem,
    HotpointAcceptedPlacement,
    HotpointDecayCandidate,
    HotpointPlacementHistory,
    ManualMoveCommitResult,
    OrderExecutionObservation,
    ReconciliationPassCommit,
    StealthAcceptedPlacementState,
    StealthPlacementAdmission,
    StealthPlacementAttempt,
    StealthPlacementAttemptIntent,
    StealthPlacementFinalization,
    StealthLifecycleOutboxRecord,
    StealthLifecycleRequeueResult,
    StealthLifecycleTransition,
    StealthOrderStateSnapshot,
    TerminalFollowUpChildIntent,
    TerminalFollowUpCommitResult,
    TerminalFollowUpOrigin,
)
from database import order as order_db
from database.database import PostgresDB


logger = logging.getLogger(__name__)


class StealthLifecycleWakeNotifier(Protocol):
    """Consumer-owned best-effort post-commit notification capability."""

    def notify_lifecycle_delivery(self) -> None: ...


def _required_hotpoint_text(
    row: Mapping[str, Any],
    key: str,
    *,
    client_order_id: Optional[str] = None,
) -> str:
    value = row.get(key)
    text = "" if value is None else str(value).strip()
    if not text:
        raise DatabaseTransactionError(
            f"Hotpoint persistence row has no {key}",
            client_order_id=client_order_id,
        )
    return text


def _hotpoint_price(
    row: Mapping[str, Any],
    *,
    client_order_id: str,
) -> Decimal:
    try:
        price = Decimal(str(row.get("price")))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise DatabaseTransactionError(
            "Hotpoint persistence row has an invalid price",
            client_order_id=client_order_id,
        ) from exc
    if not price.is_finite() or price <= 0:
        raise DatabaseTransactionError(
            "Hotpoint persistence row price must be finite and positive",
            client_order_id=client_order_id,
        )
    return price


def _hotpoint_side(
    row: Mapping[str, Any],
    *,
    client_order_id: str,
) -> OrderSide:
    try:
        return OrderSide(
            _required_hotpoint_text(
                row,
                "side",
                client_order_id=client_order_id,
            ).upper()
        )
    except ValueError as exc:
        raise DatabaseTransactionError(
            "Hotpoint persistence row has an invalid side",
            client_order_id=client_order_id,
        ) from exc


class DatabaseOrderPersistenceAdapter:
    """Structural adapter for narrow execution-owned persistence protocols."""

    def __init__(
        self,
        db_client: PostgresDB,
        *,
        lifecycle_wake_notifier: Optional[
            StealthLifecycleWakeNotifier
        ] = None,
    ) -> None:
        if db_client is None:
            raise ValueError(
                "DatabaseOrderPersistenceAdapter requires an explicit db_client"
            )
        self._db_client = db_client
        self._lifecycle_wake_notifier = lifecycle_wake_notifier

    def _notify_lifecycle_delivery(self) -> None:
        """Wake delivery after commit without changing producer truth."""

        notifier = self._lifecycle_wake_notifier
        if notifier is None:
            return
        try:
            notifier.notify_lifecycle_delivery()
        except Exception:
            logger.exception(
                "Stealth lifecycle wake notification failed after commit"
            )

    def get_parent_order(
        self,
        client_order_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Read one canonical parent row for deterministic span validation."""

        return order_db.get_parent_order(
            client_order_id,
            db_client=self._db_client,
        )

    def get_parent_orders(self) -> List[Dict[str, Any]]:
        """Read every flat parent/lineage row through the composed client."""

        return order_db.get_parent_orders(db_client=self._db_client)

    def list_reconciliation_order_statuses(self) -> Dict[str, str]:
        """Read the narrow local status view used by drift reconciliation."""

        return order_db.list_reconciliation_order_statuses(
            db_client=self._db_client
        )

    def get_parent_orders_by_client_ids(
        self,
        client_order_ids: Sequence[str],
    ) -> List[Dict[str, Any]]:
        """Read a bounded parent set through the composed database client."""

        return order_db.get_parent_orders_by_client_ids(
            client_order_ids,
            db_client=self._db_client,
        )

    def insert_order_parent(
        self,
        *,
        client_order_id: str,
        product_id: str,
        side: str,
        size: float,
        price: float,
        target_movement: float,
        target_movement_type: str = "P",
        max_order_replacement: int = 0,
        current_order_replacement: int = 0,
        status: str,
        parent_order_id: Optional[str] = None,
        execution_owner_client_order_id: Optional[str] = None,
        enable_hotpoint_replication: bool = False,
        auto_placed_by_hotpoint: bool = False,
        reject_existing: bool = False,
        externally_created: bool = False,
    ) -> Optional[int]:
        return order_db.insert_order_parent(
            client_order_id=client_order_id,
            product_id=product_id,
            side=side,
            size=size,
            price=price,
            target_movement=target_movement,
            target_movement_type=target_movement_type,
            max_order_replacement=max_order_replacement,
            current_order_replacement=current_order_replacement,
            status=status,
            parent_order_id=parent_order_id,
            execution_owner_client_order_id=execution_owner_client_order_id,
            enable_hotpoint_replication=enable_hotpoint_replication,
            auto_placed_by_hotpoint=auto_placed_by_hotpoint,
            reject_existing=reject_existing,
            externally_created=externally_created,
            db_client=self._db_client,
        )

    def update_order_parent_price(
        self,
        client_order_id: str,
        price: float,
    ) -> bool:
        return order_db.update_order_parent_price(
            client_order_id,
            price,
            db_client=self._db_client,
        )

    def update_order_parent_status(
        self,
        client_order_id: str,
        status: str,
    ) -> int:
        return order_db.update_order_parent_status(
            client_order_id,
            status,
            db_client=self._db_client,
        )

    def update_root_target_movement(
        self,
        client_order_id: str,
        target_movement: float,
        target_movement_type: str,
    ) -> bool:
        return order_db.update_parent_order_target_movement(
            parent_order_id=client_order_id,
            target_movement=target_movement,
            target_movement_type=target_movement_type,
            db_client=self._db_client,
        )

    def update_root_replacement_limit(
        self,
        client_order_id: str,
        max_order_replacements: int,
    ) -> bool:
        return bool(order_db.update_root_order_replacement_limit(
            client_order_id,
            max_order_replacements,
            db_client=self._db_client,
        ))

    def update_order_parent_execution_statuses(
        self,
        placement_client_order_id: str,
        placement_status: str,
        *,
        logical_status: Optional[str] = None,
        expected_execution_owner_client_order_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        return order_db.update_order_parent_execution_statuses(
            placement_client_order_id,
            placement_status,
            logical_status=logical_status,
            expected_execution_owner_client_order_id=(
                expected_execution_owner_client_order_id
            ),
            db_client=self._db_client,
        )

    def increment_order_parent_replacement_count(
        self,
        client_order_id: str,
    ) -> Optional[int]:
        return order_db.increment_order_parent_replacement_count(
            client_order_id,
            db_client=self._db_client,
        )

    def get_terminal_follow_up_decision(
        self,
        origin: TerminalFollowUpOrigin,
    ) -> Optional[TerminalFollowUpCommitResult]:
        return order_db.get_terminal_follow_up_decision(
            origin,
            db_client=self._db_client,
        )

    def record_terminal_follow_up_decision(
        self,
        origin: TerminalFollowUpOrigin,
        decision: TerminalFollowUpDecision,
        *,
        context: Mapping[str, Any],
    ) -> TerminalFollowUpCommitResult:
        return order_db.record_terminal_follow_up_decision(
            origin,
            decision,
            context=dict(context),
            db_client=self._db_client,
        )

    def commit_terminal_follow_up_creation(
        self,
        origin: TerminalFollowUpOrigin,
        child: TerminalFollowUpChildIntent,
        transition: StealthLifecycleTransition,
    ) -> TerminalFollowUpCommitResult:
        result = order_db.commit_terminal_follow_up_creation(
            origin,
            child,
            transition,
            db_client=self._db_client,
        )
        if (
            result.decision is TerminalFollowUpDecision.CHILD_CREATED
            and not result.replayed
        ):
            self._notify_lifecycle_delivery()
        return result

    def ensure_stealth_order_storage(self) -> None:
        order_db.create_stealth_orders_table(db_client=self._db_client)

    def claim_stealth_lifecycle_outbox(
        self,
        *,
        lease_owner: str,
        now: datetime,
        limit: int,
        lease_seconds: int,
    ) -> Sequence[StealthLifecycleOutboxRecord]:
        return order_db.claim_stealth_lifecycle_outbox(
            lease_owner=lease_owner,
            now=now,
            limit=limit,
            lease_seconds=lease_seconds,
            db_client=self._db_client,
        )

    def deliver_stealth_lifecycle_outbox(
        self,
        *,
        outbox_id: int,
        event_id: str,
        lease_owner: str,
        now: datetime,
    ) -> bool:
        return order_db.deliver_stealth_lifecycle_outbox(
            outbox_id=outbox_id,
            event_id=event_id,
            lease_owner=lease_owner,
            now=now,
            db_client=self._db_client,
        )

    def mark_stealth_lifecycle_delivery_failed(
        self,
        *,
        outbox_id: int,
        event_id: str,
        lease_owner: str,
        error: str,
        now: datetime,
        next_attempt_at: datetime,
        max_attempts: int,
    ) -> StealthLifecycleDeliveryStatus:
        return order_db.mark_stealth_lifecycle_delivery_failed(
            outbox_id=outbox_id,
            event_id=event_id,
            lease_owner=lease_owner,
            error=error,
            now=now,
            next_attempt_at=next_attempt_at,
            max_attempts=max_attempts,
            db_client=self._db_client,
        )

    def get_stealth_lifecycle_delivery_health(
        self,
        *,
        quarantine_limit: int = 20,
    ) -> Mapping[str, Any]:
        return order_db.get_stealth_lifecycle_delivery_health(
            quarantine_limit=quarantine_limit,
            db_client=self._db_client,
        )

    def requeue_stealth_lifecycle_outbox(
        self,
        event_id: str,
        *,
        now: datetime,
    ) -> StealthLifecycleRequeueResult:
        return order_db.requeue_stealth_lifecycle_outbox(
            event_id,
            now=now,
            db_client=self._db_client,
        )

    def insert_stealth_order(
        self,
        *,
        stealth_order_id: str,
        product_id: str,
        side: str,
        total_size: float,
        remaining_size: float,
        limit_price: float,
        status: str,
        reveal_condition_type: str,
        reveal_condition_json: str,
        reveal_pricing_policy: str,
        follow_up_reveal_direction: str,
        sizing_strategy_json: str,
        reason: str,
        notes: str,
        parent_order_id: Optional[str],
        anchor_repricing_policy_json: str,
        anchor_repricing_state_json: str,
        failure_reason: Optional[str],
    ) -> bool:
        return order_db.insert_stealth_order(
            stealth_order_id=stealth_order_id,
            product_id=product_id,
            side=side,
            total_size=total_size,
            remaining_size=remaining_size,
            limit_price=limit_price,
            status=status,
            reveal_condition_type=reveal_condition_type,
            reveal_condition_json=reveal_condition_json,
            reveal_pricing_policy=reveal_pricing_policy,
            follow_up_reveal_direction=follow_up_reveal_direction,
            sizing_strategy_json=sizing_strategy_json,
            reason=reason,
            notes=notes,
            parent_order_id=parent_order_id,
            anchor_repricing_policy_json=anchor_repricing_policy_json,
            anchor_repricing_state_json=anchor_repricing_state_json,
            failure_reason=failure_reason,
            db_client=self._db_client,
        )

    def update_stealth_order(
        self,
        *,
        stealth_order_id: str,
        status: str,
        revealed_size: float,
        remaining_size: float,
        executed_size: float,
        visibility_score: float,
        revealed_orders_json: str,
        last_placement_at: Any,
        write_limit_price: bool,
        limit_price: Optional[float],
        reveal_condition_json: str,
        write_reveal_pricing_policy: bool,
        reveal_pricing_policy: Optional[str],
        anchor_repricing_policy_json: str,
        anchor_repricing_state_json: str,
        condition_first_met_at: Any,
        condition_confirmed_at: Any,
        write_failure_reason: bool,
        failure_reason: Optional[str],
    ) -> bool:
        return order_db.update_stealth_order(
            stealth_order_id=stealth_order_id,
            status=status,
            revealed_size=revealed_size,
            remaining_size=remaining_size,
            executed_size=executed_size,
            visibility_score=visibility_score,
            revealed_orders_json=revealed_orders_json,
            last_placement_at=last_placement_at,
            write_limit_price=write_limit_price,
            limit_price=limit_price,
            reveal_condition_json=reveal_condition_json,
            write_reveal_pricing_policy=write_reveal_pricing_policy,
            reveal_pricing_policy=reveal_pricing_policy,
            anchor_repricing_policy_json=anchor_repricing_policy_json,
            anchor_repricing_state_json=anchor_repricing_state_json,
            condition_first_met_at=condition_first_met_at,
            condition_confirmed_at=condition_confirmed_at,
            write_failure_reason=write_failure_reason,
            failure_reason=failure_reason,
            db_client=self._db_client,
        )

    def commit_stealth_order_state(
        self,
        state: StealthOrderStateSnapshot,
        *,
        expected_status: StealthOrderStatus,
        transitions: Sequence[StealthLifecycleTransition],
    ) -> bool:
        result = order_db.commit_stealth_order_state(
            state,
            expected_status=expected_status,
            transitions=transitions,
            db_client=self._db_client,
        )
        if result and transitions:
            self._notify_lifecycle_delivery()
        return result

    def record_stealth_placement_block(
        self,
        transition: StealthLifecycleTransition,
    ) -> bool:
        changed = order_db.record_stealth_placement_block(
            transition,
            db_client=self._db_client,
        )
        if changed:
            self._notify_lifecycle_delivery()
        return changed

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
        result = order_db.commit_stealth_order_execution_state(
            state,
            expected_status=expected_status,
            transitions=transitions,
            placement_client_order_id=placement_client_order_id,
            placement_status=placement_status,
            logical_status=logical_status,
            db_client=self._db_client,
        )
        if transitions:
            self._notify_lifecycle_delivery()
        return result

    def get_stealth_order(
        self,
        stealth_order_id: str,
    ) -> Optional[Dict[str, Any]]:
        return order_db.get_stealth_order_by_id(
            stealth_order_id,
            db_client=self._db_client,
        )

    def list_stealth_orders(self) -> List[Dict[str, Any]]:
        return order_db.get_all_stealth_orders(db_client=self._db_client)

    def list_active_stealth_order_ids(self) -> List[str]:
        return order_db.get_active_stealth_order_ids(db_client=self._db_client)

    def clear_settled_stealth_orders(self) -> Mapping[str, Any]:
        return order_db.clear_all_stealth_orders(db_client=self._db_client)

    def upsert_stealth_reveal_event(
        self,
        *,
        stealth_order_id: str,
        reveal_number: int,
        revealed_size: float,
        placement_price: Optional[float],
        placed_order_id: Optional[str],
        exchange_order_id: Optional[str],
        market_price: Optional[float],
        market_bid: Optional[float],
        market_ask: Optional[float],
        market_spread: Optional[float],
        market_volume_1m: Optional[float],
        reveal_trigger_reason: str,
        reveal_trigger_data: str,
        placement_client_order_id: Optional[str],
        placement_status: Optional[str],
        placement_success: Optional[bool],
        cancelled_for_reprice: Optional[bool],
        reprice_reason: Optional[str],
        reveal_event_type: str,
        anchor_target_price: Optional[float],
        anchor_max_price: Optional[float],
        reference_price_source: Optional[str],
        reference_price: Optional[float],
        reference_bid: Optional[float],
        reference_ask: Optional[float],
        market_source: Optional[str],
    ) -> bool:
        return order_db.upsert_stealth_order_reveal_event(
            stealth_order_id=stealth_order_id,
            reveal_number=reveal_number,
            revealed_size=revealed_size,
            placement_price=placement_price,
            placed_order_id=placed_order_id,
            exchange_order_id=exchange_order_id,
            market_price=market_price,
            market_bid=market_bid,
            market_ask=market_ask,
            market_spread=market_spread,
            market_volume_1m=market_volume_1m,
            reveal_trigger_reason=reveal_trigger_reason,
            reveal_trigger_data=reveal_trigger_data,
            placement_client_order_id=placement_client_order_id,
            placement_status=placement_status,
            placement_success=placement_success,
            cancelled_for_reprice=cancelled_for_reprice,
            reprice_reason=reprice_reason,
            reveal_event_type=reveal_event_type,
            anchor_target_price=anchor_target_price,
            anchor_max_price=anchor_max_price,
            reference_price_source=reference_price_source,
            reference_price=reference_price,
            reference_bid=reference_bid,
            reference_ask=reference_ask,
            market_source=market_source,
            db_client=self._db_client,
        )

    def insert_stealth_order_move(
        self,
        *,
        stealth_order_id: str,
        old_placement_client_order_id: Optional[str] = None,
        old_exchange_order_id: Optional[str] = None,
        old_submitted_price: Optional[float] = None,
        new_placement_client_order_id: Optional[str] = None,
        new_exchange_order_id: Optional[str] = None,
        new_submitted_price: Optional[float] = None,
        reason: Optional[str] = None,
        notes: Optional[str] = None,
        status: str,
        error_message: Optional[str] = None,
        market_bid: Optional[float] = None,
        market_ask: Optional[float] = None,
    ) -> Optional[int]:
        return order_db.insert_stealth_order_move(
            stealth_order_id=stealth_order_id,
            old_placement_client_order_id=old_placement_client_order_id,
            old_exchange_order_id=old_exchange_order_id,
            old_submitted_price=old_submitted_price,
            new_placement_client_order_id=new_placement_client_order_id,
            new_exchange_order_id=new_exchange_order_id,
            new_submitted_price=new_submitted_price,
            reason=reason,
            notes=notes,
            status=status,
            error_message=error_message,
            market_bid=market_bid,
            market_ask=market_ask,
            db_client=self._db_client,
        )

    def update_stealth_audit_exchange_order_id(
        self,
        *,
        stealth_order_id: str,
        placed_order_id: str,
        exchange_order_id: str,
    ) -> bool:
        return order_db.update_stealth_audit_exchange_order_id(
            stealth_order_id=stealth_order_id,
            placed_order_id=placed_order_id,
            exchange_order_id=exchange_order_id,
            db_client=self._db_client,
        )

    def create_manual_order_move(
        self,
        *,
        manual_move_command_id: str,
        manual_move_command_fingerprint: str,
        original_parent_client_order_id: str,
        new_parent_client_order_id: str,
        product_id: str,
        side: str,
        size: float,
        price: float,
        target_movement: float,
        target_movement_type: str,
        max_order_replacement: int,
        status: str,
        reason: str,
        notes: Optional[str],
    ) -> Optional[ManualMoveCommitResult]:
        return order_db.create_manual_order_move(
            manual_move_command_id=manual_move_command_id,
            manual_move_command_fingerprint=manual_move_command_fingerprint,
            original_parent_client_order_id=original_parent_client_order_id,
            new_parent_client_order_id=new_parent_client_order_id,
            product_id=product_id,
            side=side,
            size=size,
            price=price,
            target_movement=target_movement,
            target_movement_type=target_movement_type,
            max_order_replacement=max_order_replacement,
            status=status,
            reason=reason,
            notes=notes,
            db_client=self._db_client,
        )

    def get_order_move(
        self,
        original_parent_client_order_id: str,
    ) -> Optional[Dict[str, Any]]:
        return order_db.get_order_move(
            original_parent_client_order_id,
            db_client=self._db_client,
        )

    def list_order_moves_by_new_parent(
        self,
        new_parent_client_order_id: str,
    ) -> List[Dict[str, Any]]:
        return order_db.get_order_moves_by_new_parent(
            new_parent_client_order_id,
            db_client=self._db_client,
        )

    def get_pending_move(
        self,
        original_parent_client_order_id: str,
    ) -> Optional[Dict[str, Any]]:
        return order_db.get_pending_move(
            original_parent_client_order_id,
            db_client=self._db_client,
        )

    def has_pending_move(
        self,
        original_parent_client_order_id: str,
    ) -> bool:
        return order_db.has_pending_move(
            original_parent_client_order_id,
            db_client=self._db_client,
        )

    def create_pending_move(
        self,
        *,
        original_parent_client_order_id: str,
        new_order_details: Dict[str, Any],
        reason: str,
        notes: Optional[str],
    ) -> Optional[int]:
        return order_db.create_pending_move(
            original_parent_client_order_id=original_parent_client_order_id,
            new_order_details=new_order_details,
            reason=reason,
            notes=notes,
            db_client=self._db_client,
        )

    def finalize_pending_move(
        self,
        *,
        pending_move_id: int,
        original_parent_client_order_id: str,
        new_parent_client_order_id: str,
        product_id: str,
        side: str,
        size: float,
        price: float,
        target_movement: float,
        target_movement_type: str,
        max_order_replacement: int,
        status: str,
    ) -> Optional[int]:
        return order_db.finalize_pending_move(
            pending_move_id=pending_move_id,
            original_parent_client_order_id=original_parent_client_order_id,
            new_parent_client_order_id=new_parent_client_order_id,
            product_id=product_id,
            side=side,
            size=size,
            price=price,
            target_movement=target_movement,
            target_movement_type=target_movement_type,
            max_order_replacement=max_order_replacement,
            status=status,
            db_client=self._db_client,
        )

    def ensure_event_stream_storage(self) -> None:
        """Preserve the event publisher's established startup DDL sequence."""

        order_db.create_order_event_stream_table(db_client=self._db_client)
        order_db.create_stealth_order_lifecycle_history_table(
            db_client=self._db_client
        )
        order_db.create_stealth_order_reveal_history_table(
            db_client=self._db_client
        )
        order_db.create_stealth_order_snapshots_table(db_client=self._db_client)

    def append_order_event(
        self,
        *,
        event_id: str,
        event_type: str,
        source_channel: str,
        event_time_exchange: Any,
        product_id: Optional[str],
        client_order_id: Optional[str],
        order_id: Optional[str],
        parent_client_order_id: Optional[str],
        stealth_order_id: Optional[str],
        event_status_from: Optional[str],
        event_status_to: Optional[str],
        side: Optional[str],
        price: Optional[float],
        size: Optional[float],
        cumulative_filled_size: Optional[float],
        leaves_size: Optional[float],
        fee: Optional[float],
        fee_currency: Optional[str],
        trigger_type: Optional[str],
        trigger_payload_json: Optional[Dict[str, Any]],
        raw_payload_json: Optional[Dict[str, Any]],
        idempotency_key: Optional[str],
    ) -> Optional[int]:
        return order_db.insert_order_event(
            event_id=event_id,
            event_type=event_type,
            source_channel=source_channel,
            event_time_exchange=event_time_exchange,
            product_id=product_id,
            client_order_id=client_order_id,
            order_id=order_id,
            parent_client_order_id=parent_client_order_id,
            stealth_order_id=stealth_order_id,
            event_status_from=event_status_from,
            event_status_to=event_status_to,
            side=side,
            price=price,
            size=size,
            cumulative_filled_size=cumulative_filled_size,
            leaves_size=leaves_size,
            fee=fee,
            fee_currency=fee_currency,
            trigger_type=trigger_type,
            trigger_payload_json=trigger_payload_json,
            raw_payload_json=raw_payload_json,
            idempotency_key=idempotency_key,
            db_client=self._db_client,
        )

    def ensure_fill_ledger(self) -> None:
        order_db.create_fill_ledger_table(db_client=self._db_client)

    def record_accepted_execution(
        self,
        *,
        client_order_id: str,
        root_client_order_id: str,
        exchange_order_id: str,
        product_id: str,
        side: str,
        intended_size: Any,
        accepted_price: Any = None,
    ) -> bool:
        return order_db.record_accepted_execution(
            client_order_id=client_order_id,
            root_client_order_id=root_client_order_id,
            exchange_order_id=exchange_order_id,
            product_id=product_id,
            side=side,
            intended_size=intended_size,
            accepted_price=accepted_price,
            db_client=self._db_client,
        )

    def prepare_stealth_placement_attempt(
        self,
        intent: StealthPlacementAttemptIntent,
        transition: StealthLifecycleTransition,
    ) -> StealthPlacementAdmission:
        result = order_db.prepare_stealth_placement_attempt(
            intent,
            transition,
            db_client=self._db_client,
        )
        if not result.replayed:
            self._notify_lifecycle_delivery()
        return result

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
        result = order_db.finalize_stealth_placement_attempt(
            placement_client_order_id=placement_client_order_id,
            outcome=outcome,
            exchange_order_id=exchange_order_id,
            failure_reason=failure_reason,
            accepted_state=accepted_state,
            failed_state=failed_state,
            transition=transition,
            db_client=self._db_client,
        )
        if not result.replayed and (
            outcome is OrderPlacementOutcome.ACCEPTED
            or transition is not None
        ):
            self._notify_lifecycle_delivery()
        return result

    def abort_stealth_placement_attempt(
        self,
        *,
        placement_client_order_id: str,
        failure_reason: str,
    ) -> StealthPlacementFinalization:
        return order_db.abort_stealth_placement_attempt(
            placement_client_order_id=placement_client_order_id,
            failure_reason=failure_reason,
            db_client=self._db_client,
        )

    def list_unresolved_stealth_placement_attempts(
        self,
    ) -> Sequence[StealthPlacementAttempt]:
        return order_db.list_unresolved_stealth_placement_attempts(
            db_client=self._db_client,
        )

    def quarantine_stealth_placement_attempt(
        self,
        *,
        placement_client_order_id: str,
        failure_reason: str,
    ) -> StealthPlacementFinalization:
        return order_db.quarantine_stealth_placement_attempt(
            placement_client_order_id=placement_client_order_id,
            failure_reason=failure_reason,
            db_client=self._db_client,
        )

    def recover_accepted_stealth_placement_attempt(
        self,
        *,
        placement_client_order_id: str,
        exchange_order_id: str,
    ) -> StealthPlacementFinalization:
        result = order_db.recover_accepted_stealth_placement_attempt(
            placement_client_order_id=placement_client_order_id,
            exchange_order_id=exchange_order_id,
            db_client=self._db_client,
        )
        if not result.replayed:
            self._notify_lifecycle_delivery()
        return result

    def list_recent_hotpoint_placements(
        self,
        window_seconds: int,
    ) -> Sequence[HotpointPlacementHistory]:
        rows = order_db.get_recent_auto_placed_hotpoint_rows(
            window_seconds,
            db_client=self._db_client,
        )
        placements: List[HotpointPlacementHistory] = []
        for raw_row in rows:
            if not isinstance(raw_row, Mapping):
                raise DatabaseTransactionError(
                    "Hotpoint placement history contains a non-mapping row"
                )
            client_order_id = _required_hotpoint_text(
                raw_row,
                "client_order_id",
            )
            try:
                epoch_seconds = float(raw_row.get("epoch_seconds"))
            except (TypeError, ValueError) as exc:
                raise DatabaseTransactionError(
                    "Hotpoint placement history has an invalid timestamp",
                    client_order_id=client_order_id,
                ) from exc
            if not math.isfinite(epoch_seconds) or epoch_seconds <= 0:
                raise DatabaseTransactionError(
                    "Hotpoint placement history timestamp must be finite and positive",
                    client_order_id=client_order_id,
                )
            placements.append(
                HotpointPlacementHistory(
                    client_order_id=client_order_id,
                    product_id=_required_hotpoint_text(
                        raw_row,
                        "product_id",
                        client_order_id=client_order_id,
                    ),
                    side=_hotpoint_side(
                        raw_row,
                        client_order_id=client_order_id,
                    ),
                    price=_hotpoint_price(
                        raw_row,
                        client_order_id=client_order_id,
                    ),
                    epoch_seconds=epoch_seconds,
                )
            )
        return placements

    def list_open_hotpoint_decay_candidates(
        self,
    ) -> Sequence[HotpointDecayCandidate]:
        rows = order_db.get_open_auto_placed_hotpoint_rows(
            db_client=self._db_client,
        )
        candidates: List[HotpointDecayCandidate] = []
        for raw_row in rows:
            if not isinstance(raw_row, Mapping):
                raise DatabaseTransactionError(
                    "Hotpoint decay selection contains a non-mapping row"
                )
            client_order_id = _required_hotpoint_text(
                raw_row,
                "client_order_id",
            )
            candidates.append(
                HotpointDecayCandidate(
                    client_order_id=client_order_id,
                    exchange_order_id=_required_hotpoint_text(
                        raw_row,
                        "exchange_order_id",
                        client_order_id=client_order_id,
                    ),
                    product_id=_required_hotpoint_text(
                        raw_row,
                        "product_id",
                        client_order_id=client_order_id,
                    ),
                    side=_hotpoint_side(
                        raw_row,
                        client_order_id=client_order_id,
                    ),
                    price=_hotpoint_price(
                        raw_row,
                        client_order_id=client_order_id,
                    ),
                )
            )
        return candidates

    def commit_accepted_hotpoint_placement(
        self,
        placement: HotpointAcceptedPlacement,
    ) -> bool:
        return order_db.commit_accepted_hotpoint_placement(
            placement,
            db_client=self._db_client,
        )

    def merge_order_execution_observation(
        self,
        observation: OrderExecutionObservation,
    ) -> ExecutionObservationCommit:
        return order_db.merge_order_execution_observation(
            observation,
            db_client=self._db_client,
        )

    def record_external_venue_order_revision(self, **kwargs: Any) -> bool:
        return order_db.record_external_venue_order_revision(
            **kwargs,
            db_client=self._db_client,
        )

    def request_execution_reconciliation(
        self,
        client_order_id: str,
        *,
        reason: str,
    ) -> bool:
        return order_db.request_execution_reconciliation(
            client_order_id,
            reason=reason,
            db_client=self._db_client,
        )

    def get_execution_work_item(
        self,
        client_order_id: str,
    ) -> Optional[ExecutionWorkItem]:
        return order_db.get_execution_work_item(
            client_order_id,
            db_client=self._db_client,
        )

    def get_execution_quarantine_context(
        self,
        client_order_id: str,
    ) -> Optional[ExecutionQuarantineContext]:
        return order_db.get_execution_quarantine_context(
            client_order_id,
            db_client=self._db_client,
        )

    def list_execution_recovery_contexts(
        self,
    ) -> Sequence[ExecutionQuarantineContext]:
        return order_db.list_execution_recovery_contexts(
            db_client=self._db_client,
        )

    def get_execution_quarantine_resolution(
        self,
        client_order_id: str,
        *,
        review_digest: str,
    ) -> Optional[ExecutionQuarantineResolution]:
        return order_db.get_execution_quarantine_resolution(
            client_order_id,
            review_digest=review_digest,
            db_client=self._db_client,
        )

    def record_reviewed_internal_venue_order_revision(
        self,
        review: ExecutionQuarantineReview,
    ) -> ExecutionQuarantineResolution:
        return order_db.record_reviewed_internal_venue_order_revision(
            review,
            db_client=self._db_client,
        )

    def list_strict_startup_execution_work(
        self,
        exchange_open_client_order_ids: Sequence[str],
    ) -> List[ExecutionWorkItem]:
        return order_db.list_strict_startup_execution_work(
            exchange_open_client_order_ids,
            db_client=self._db_client,
        )

    def list_due_execution_work(
        self,
        *,
        now: datetime,
        limit: int,
    ) -> List[ExecutionWorkItem]:
        return order_db.list_due_execution_work(
            now=now,
            limit=limit,
            db_client=self._db_client,
        )

    def find_client_order_id_by_exchange_order_id(
        self,
        exchange_order_id: str,
    ) -> Optional[str]:
        return order_db.find_client_order_id_by_exchange_order_id(
            exchange_order_id,
            db_client=self._db_client,
        )

    def record_execution_reconciliation_pass(
        self,
        *,
        work_item: ExecutionWorkItem,
        summary: AuthoritativeExecutionSummary,
        complete_signature: str,
        observed_at: datetime,
        minimum_stable_seconds: float,
    ) -> ReconciliationPassCommit:
        return order_db.record_execution_reconciliation_pass(
            work_item=work_item,
            summary=summary,
            complete_signature=complete_signature,
            observed_at=observed_at,
            minimum_stable_seconds=minimum_stable_seconds,
            db_client=self._db_client,
        )

    def mark_execution_reconciliation_retry(
        self,
        client_order_id: str,
        *,
        error: str,
        next_attempt_at: datetime,
    ) -> bool:
        return order_db.mark_execution_reconciliation_retry(
            client_order_id,
            error=error,
            next_attempt_at=next_attempt_at,
            db_client=self._db_client,
        )

    def mark_execution_quarantined(
        self,
        client_order_id: str,
        *,
        reason: str,
    ) -> bool:
        return order_db.mark_execution_quarantined(
            client_order_id,
            reason=reason,
            db_client=self._db_client,
        )

    def mark_execution_effect_applied(
        self,
        client_order_id: str,
        *,
        fill_set_digest: str,
    ) -> bool:
        return order_db.mark_execution_effect_applied(
            client_order_id,
            fill_set_digest=fill_set_digest,
            db_client=self._db_client,
        )

    def list_fills_by_instrument(
        self,
        instrument: str,
        side: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        return order_db.get_fills_by_instrument(
            instrument,
            side=side,
            db_client=self._db_client,
        )

    def find_fill_by_exchange_entry_id(
        self,
        exchange_entry_id: str,
    ) -> Optional[Dict[str, Any]]:
        return order_db.get_fill_by_exchange_entry_id(
            exchange_entry_id,
            db_client=self._db_client,
        )

    def list_fills_by_order(
        self,
        client_order_id: str,
    ) -> List[Dict[str, Any]]:
        return order_db.get_fills_by_order(
            client_order_id,
            db_client=self._db_client,
        )

    def list_fills_since(
        self,
        instrument: str,
        since: Any,
    ) -> List[Dict[str, Any]]:
        return order_db.get_fills_since(
            instrument,
            since,
            db_client=self._db_client,
        )
