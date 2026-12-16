"""Typed outbound capabilities consumed by execution lifecycle owners.

The concrete dashboard and hook registries live outside ``core``.  These
structural protocols let ``main.py`` compose those adapters without making
``OrderEngine`` or ``StealthOrderManager`` import operator/integration modules.
The no-op implementations support isolated tests and unsupported embedded
construction; the canonical runtime always installs the real adapters.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from threading import Event
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, Sequence

from core.enums import (
    OrderPlacementOutcome,
    OrderStatus,
    StealthLifecycleDeliveryStatus,
    StealthOrderStatus,
    TerminalFollowUpDecision,
)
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


OrderPayload = Dict[str, Any]
OrderCallback = Callable[[OrderPayload], None]
FillCallback = Callable[[OrderPayload, str], None]
PlacementCallback = Callable[[OrderPayload, Any], None]
WebSocketOpenCallback = Callable[[], None]
WebSocketMessageCallback = Callable[[str], None]


class WebSocketClient(Protocol):
    """One engine-owned exchange WebSocket connection."""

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


class WebSocketClientBuilder(Protocol):
    """Build one fresh authenticated client for the private-feed owner."""

    def __call__(
        self,
        *,
        on_open: WebSocketOpenCallback,
        on_message: WebSocketMessageCallback,
    ) -> WebSocketClient: ...


class WebSocketConnectionRunner(Protocol):
    """Run the shared mechanical lifecycle for one WebSocket connection."""

    def __call__(
        self,
        *,
        client_builder: WebSocketClientBuilder,
        products: Sequence[str],
        channels: Sequence[str],
        on_open: WebSocketOpenCallback,
        on_message: WebSocketMessageCallback,
        shutdown_event: Event,
        reconnect_event: Optional[Event] = None,
        reconnect_on_close: bool = False,
        on_connection_closed: Optional[Callable[[Exception], None]] = None,
        on_disconnect_failed: Optional[Callable[[Exception], None]] = None,
    ) -> bool: ...


class SpanParentOrderReader(Protocol):
    """Canonical parent-row lookup needed to verify deterministic span retries."""

    def get_parent_order(
        self,
        client_order_id: str,
    ) -> Optional[Mapping[str, Any]]: ...


class EngineParentPersistence(Protocol):
    """Parent-row and flat-lineage persistence consumed by ``OrderEngine``."""

    def get_parent_order(
        self,
        client_order_id: str,
    ) -> Optional[Mapping[str, Any]]: ...

    def get_parent_orders(self) -> List[Dict[str, Any]]: ...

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
    ) -> Optional[int]: ...

    def increment_order_parent_replacement_count(
        self,
        client_order_id: str,
    ) -> Optional[int]: ...

    def update_order_parent_execution_statuses(
        self,
        placement_client_order_id: str,
        placement_status: str,
        *,
        logical_status: Optional[str] = None,
        expected_execution_owner_client_order_id: Optional[str] = None,
    ) -> Mapping[str, Any]: ...


class HotpointPersistence(Protocol):
    """Persistence owned by Hotpoint placement, hydration, and decay."""

    def list_recent_hotpoint_placements(
        self,
        window_seconds: int,
    ) -> Sequence[HotpointPlacementHistory]: ...

    def list_open_hotpoint_decay_candidates(
        self,
    ) -> Sequence[HotpointDecayCandidate]: ...

    def commit_accepted_hotpoint_placement(
        self,
        placement: HotpointAcceptedPlacement,
    ) -> bool: ...


class TerminalFollowUpPersistence(Protocol):
    """Durable source-decision and atomic child-origination capability."""

    def get_terminal_follow_up_decision(
        self,
        origin: TerminalFollowUpOrigin,
    ) -> Optional[TerminalFollowUpCommitResult]: ...

    def record_terminal_follow_up_decision(
        self,
        origin: TerminalFollowUpOrigin,
        decision: TerminalFollowUpDecision,
        *,
        context: Mapping[str, Any],
    ) -> TerminalFollowUpCommitResult: ...

    def commit_terminal_follow_up_creation(
        self,
        origin: TerminalFollowUpOrigin,
        child: TerminalFollowUpChildIntent,
        transition: StealthLifecycleTransition,
    ) -> TerminalFollowUpCommitResult: ...


class StealthOrderPersistence(Protocol):
    """Persistence capability consumed by the stealth lifecycle owner."""

    def ensure_stealth_order_storage(self) -> None: ...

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
    ) -> bool: ...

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
    ) -> bool: ...

    def commit_stealth_order_state(
        self,
        state: StealthOrderStateSnapshot,
        *,
        expected_status: StealthOrderStatus,
        transitions: Sequence[StealthLifecycleTransition],
    ) -> bool: ...

    def commit_stealth_order_execution_state(
        self,
        state: StealthOrderStateSnapshot,
        *,
        expected_status: StealthOrderStatus,
        transitions: Sequence[StealthLifecycleTransition],
        placement_client_order_id: str,
        placement_status: OrderStatus,
        logical_status: OrderStatus,
    ) -> Mapping[str, Any]: ...

    def record_stealth_placement_block(
        self,
        transition: StealthLifecycleTransition,
    ) -> bool:
        """Persist one distinct block reason; return False for a duplicate."""
        ...

    def get_stealth_order(
        self,
        stealth_order_id: str,
    ) -> Optional[Mapping[str, Any]]: ...

    def list_stealth_orders(self) -> List[Dict[str, Any]]: ...

    def list_active_stealth_order_ids(self) -> List[str]: ...

    def clear_settled_stealth_orders(self) -> Mapping[str, Any]:
        """Delete all stealth rows only when durable exposure is settled."""
        ...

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
    ) -> bool: ...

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
    ) -> Optional[int]: ...

    def update_stealth_audit_exchange_order_id(
        self,
        *,
        stealth_order_id: str,
        placed_order_id: str,
        exchange_order_id: str,
    ) -> bool: ...


class StealthLifecycleDeliveryPersistence(Protocol):
    """Durable lease, projection, recovery, and health capability."""

    def claim_stealth_lifecycle_outbox(
        self,
        *,
        lease_owner: str,
        now: datetime,
        limit: int,
        lease_seconds: int,
    ) -> Sequence[StealthLifecycleOutboxRecord]: ...

    def deliver_stealth_lifecycle_outbox(
        self,
        *,
        outbox_id: int,
        event_id: str,
        lease_owner: str,
        now: datetime,
    ) -> bool: ...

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
    ) -> StealthLifecycleDeliveryStatus: ...

    def get_stealth_lifecycle_delivery_health(
        self,
        *,
        quarantine_limit: int = 20,
    ) -> Mapping[str, Any]: ...

    def requeue_stealth_lifecycle_outbox(
        self,
        event_id: str,
        *,
        now: datetime,
    ) -> StealthLifecycleRequeueResult: ...


class StealthLifecycleDeliveryControl(Protocol):
    """Application-facing lifecycle delivery health and recovery commands."""

    def snapshot_health(self) -> Mapping[str, Any]: ...

    def requeue_quarantined(
        self,
        event_id: str,
    ) -> StealthLifecycleRequeueResult: ...


class StealthParentPersistence(Protocol):
    """Parent-row persistence used by the stealth lifecycle owner."""

    def get_parent_order(
        self,
        client_order_id: str,
    ) -> Optional[Mapping[str, Any]]: ...

    def get_parent_orders_by_client_ids(
        self,
        client_order_ids: Sequence[str],
    ) -> List[Mapping[str, Any]]: ...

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
    ) -> Optional[int]: ...

    def update_order_parent_price(
        self,
        client_order_id: str,
        price: float,
    ) -> bool: ...

    def update_order_parent_status(
        self,
        client_order_id: str,
        status: str,
    ) -> int: ...

    def update_root_target_movement(
        self,
        client_order_id: str,
        target_movement: float,
        target_movement_type: str,
    ) -> bool:
        """Update only the original root strategy's profit target."""
        ...

    def update_root_replacement_limit(
        self,
        client_order_id: str,
        max_order_replacements: int,
    ) -> bool:
        """Update only the root strategy's future replacement ceiling."""
        ...

    def update_order_parent_execution_statuses(
        self,
        placement_client_order_id: str,
        placement_status: str,
        *,
        logical_status: Optional[str] = None,
        expected_execution_owner_client_order_id: Optional[str] = None,
    ) -> Mapping[str, Any]: ...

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
    ) -> bool: ...

    def request_execution_reconciliation(
        self,
        client_order_id: str,
        *,
        reason: str,
    ) -> bool: ...


class StealthPlacementPersistence(Protocol):
    """Atomic placement admission, outcome, and restart-recovery journal."""

    def prepare_stealth_placement_attempt(
        self,
        intent: StealthPlacementAttemptIntent,
        transition: StealthLifecycleTransition,
    ) -> StealthPlacementAdmission: ...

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
    ) -> StealthPlacementFinalization: ...

    def abort_stealth_placement_attempt(
        self,
        *,
        placement_client_order_id: str,
        failure_reason: str,
    ) -> StealthPlacementFinalization: ...

    def list_unresolved_stealth_placement_attempts(
        self,
    ) -> Sequence[StealthPlacementAttempt]: ...

    def quarantine_stealth_placement_attempt(
        self,
        *,
        placement_client_order_id: str,
        failure_reason: str,
    ) -> StealthPlacementFinalization: ...

    def recover_accepted_stealth_placement_attempt(
        self,
        *,
        placement_client_order_id: str,
        exchange_order_id: str,
    ) -> StealthPlacementFinalization: ...


class CancelledOrderMovePersistence(Protocol):
    """Persistence capability owned by the cancelled-parent move workflow."""

    def get_parent_order(
        self,
        client_order_id: str,
    ) -> Optional[Mapping[str, Any]]: ...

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
    ) -> Optional[ManualMoveCommitResult]: ...

    def get_order_move(
        self,
        original_parent_client_order_id: str,
    ) -> Optional[Mapping[str, Any]]: ...

    def list_order_moves_by_new_parent(
        self,
        new_parent_client_order_id: str,
    ) -> List[Dict[str, Any]]: ...

    def get_pending_move(
        self,
        original_parent_client_order_id: str,
    ) -> Optional[Mapping[str, Any]]: ...

    def has_pending_move(
        self,
        original_parent_client_order_id: str,
    ) -> bool: ...

    def create_pending_move(
        self,
        *,
        original_parent_client_order_id: str,
        new_order_details: Dict[str, Any],
        reason: str,
        notes: Optional[str],
    ) -> Optional[int]: ...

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
    ) -> Optional[int]: ...


class ExecutionReconciliationPersistence(Protocol):
    """Atomic exact-execution state, fill, and recovery persistence."""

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
    ) -> bool: ...

    def merge_order_execution_observation(
        self,
        observation: OrderExecutionObservation,
    ) -> ExecutionObservationCommit: ...

    def record_external_venue_order_revision(
        self,
        *,
        client_order_id: str,
        exchange_order_id: str,
        expected_venue_revision: int,
        expected_size: Decimal,
        expected_price: Decimal,
        accepted_size: Decimal,
        accepted_price: Decimal,
        replace_accept_timestamp: datetime,
        evidence_digest: str,
        raw_revision: Mapping[str, Any],
    ) -> bool: ...

    def request_execution_reconciliation(
        self,
        client_order_id: str,
        *,
        reason: str,
    ) -> bool: ...

    def get_execution_work_item(
        self,
        client_order_id: str,
    ) -> Optional[ExecutionWorkItem]: ...

    def get_execution_quarantine_context(
        self,
        client_order_id: str,
    ) -> Optional[ExecutionQuarantineContext]: ...

    def list_execution_recovery_contexts(
        self,
    ) -> Sequence[ExecutionQuarantineContext]: ...

    def get_execution_quarantine_resolution(
        self,
        client_order_id: str,
        *,
        review_digest: str,
    ) -> Optional[ExecutionQuarantineResolution]: ...

    def record_reviewed_internal_venue_order_revision(
        self,
        review: ExecutionQuarantineReview,
    ) -> ExecutionQuarantineResolution: ...

    def list_strict_startup_execution_work(
        self,
        exchange_open_client_order_ids: Sequence[str],
    ) -> List[ExecutionWorkItem]: ...

    def list_due_execution_work(
        self,
        *,
        now: datetime,
        limit: int,
    ) -> List[ExecutionWorkItem]: ...

    def find_client_order_id_by_exchange_order_id(
        self,
        exchange_order_id: str,
    ) -> Optional[str]: ...

    def find_fill_by_exchange_entry_id(
        self,
        exchange_entry_id: str,
    ) -> Optional[Dict[str, Any]]: ...

    def record_execution_reconciliation_pass(
        self,
        *,
        work_item: ExecutionWorkItem,
        summary: AuthoritativeExecutionSummary,
        complete_signature: str,
        observed_at: datetime,
        minimum_stable_seconds: float,
    ) -> ReconciliationPassCommit: ...

    def mark_execution_reconciliation_retry(
        self,
        client_order_id: str,
        *,
        error: str,
        next_attempt_at: datetime,
    ) -> bool: ...

    def mark_execution_quarantined(
        self,
        client_order_id: str,
        *,
        reason: str,
    ) -> bool: ...

    def mark_execution_effect_applied(
        self,
        client_order_id: str,
        *,
        fill_set_digest: str,
    ) -> bool: ...


class FillLedgerReader(Protocol):
    """Read-only exact-fill capability consumed by lot reconstruction."""

    def ensure_fill_ledger(self) -> None: ...

    def list_fills_by_instrument(
        self,
        instrument: str,
        side: Optional[str] = None,
    ) -> List[Dict[str, Any]]: ...

    def find_fill_by_exchange_entry_id(
        self,
        exchange_entry_id: str,
    ) -> Optional[Dict[str, Any]]: ...

    def list_fills_by_order(
        self,
        client_order_id: str,
    ) -> List[Dict[str, Any]]: ...

    def list_fills_since(
        self,
        instrument: str,
        since: Any,
    ) -> List[Dict[str, Any]]: ...


class OrderEventStreamPersistence(Protocol):
    """Best-effort audit persistence consumed by the event-stream publisher."""

    def ensure_event_stream_storage(self) -> None: ...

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
    ) -> Optional[int]: ...


class ExecutionProjectionSink(Protocol):
    """Bounded, synchronous projection capability used by ``OrderEngine``."""

    def publish_order_update(
        self,
        client_order_id: str,
        order_data: Dict[str, Any],
    ) -> None: ...

    def publish_position_update(
        self,
        product_id: str,
        position_data: Dict[str, Any],
    ) -> None: ...

    def publish_engine_status(self, status_data: Dict[str, Any]) -> None: ...

    def publish_log_entry(
        self,
        level: str,
        message: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> None: ...


class WebSocketHooks(Protocol):
    """Ordered WebSocket normalization and status-observer capability."""

    def register_post_order_status(
        self,
        status: str | OrderStatus,
        callback: OrderCallback,
    ) -> None: ...

    def call_pre_snapshot(self, snapshot: Dict[str, Any]) -> None: ...

    def call_snapshot_normalizers(self, snapshot: Dict[str, Any]) -> None: ...

    def call_post_snapshot(self, snapshot: Dict[str, Any]) -> None: ...

    def call_pre_order_status(
        self,
        status: str | OrderStatus,
        order: OrderPayload,
    ) -> None: ...

    def call_order_normalizers(self, order: OrderPayload) -> None: ...

    def call_post_order_status(
        self,
        status: str | OrderStatus,
        order: OrderPayload,
    ) -> None: ...


class FillEventHooks(Protocol):
    """Ordered post-commit exact-fill observer capability."""

    def register_post_fill(self, callback: FillCallback) -> None: ...

    def call_post_fill_hooks(
        self,
        fill_data: OrderPayload,
        trade_id: str,
    ) -> None: ...


class OrderPlacementHooks(Protocol):
    """Ordered pre/post exchange-submission callback capability."""

    def register_pre_submission(self, callback: OrderCallback) -> None: ...

    def register_post_submission(
        self,
        callback: PlacementCallback,
    ) -> None: ...

    def call_pre_submission_hooks(self, order: OrderPayload) -> None: ...

    def call_post_submission_hooks(
        self,
        order: OrderPayload,
        result: Any,
    ) -> list[Exception]: ...


class NoOpExecutionProjectionSink:
    """Discard projections for deliberately headless construction."""

    def publish_order_update(
        self,
        client_order_id: str,
        order_data: Dict[str, Any],
    ) -> None:
        del client_order_id, order_data

    def publish_position_update(
        self,
        product_id: str,
        position_data: Dict[str, Any],
    ) -> None:
        del product_id, position_data

    def publish_engine_status(self, status_data: Dict[str, Any]) -> None:
        del status_data

    def publish_log_entry(
        self,
        level: str,
        message: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> None:
        del level, message, context


class NoOpWebSocketHooks:
    """Discard WebSocket hook registration and dispatch."""

    def register_post_order_status(
        self,
        status: str | OrderStatus,
        callback: OrderCallback,
    ) -> None:
        del status, callback

    def call_pre_snapshot(self, snapshot: Dict[str, Any]) -> None:
        del snapshot

    def call_snapshot_normalizers(self, snapshot: Dict[str, Any]) -> None:
        del snapshot

    def call_post_snapshot(self, snapshot: Dict[str, Any]) -> None:
        del snapshot

    def call_pre_order_status(
        self,
        status: str | OrderStatus,
        order: OrderPayload,
    ) -> None:
        del status, order

    def call_order_normalizers(self, order: OrderPayload) -> None:
        del order

    def call_post_order_status(
        self,
        status: str | OrderStatus,
        order: OrderPayload,
    ) -> None:
        del status, order


class NoOpFillEventHooks:
    """Discard fill-hook registration and dispatch."""

    def register_post_fill(self, callback: FillCallback) -> None:
        del callback

    def call_post_fill_hooks(
        self,
        fill_data: OrderPayload,
        trade_id: str,
    ) -> None:
        del fill_data, trade_id


class NoOpOrderPlacementHooks:
    """Allow placement while discarding extension registration and dispatch."""

    def register_pre_submission(self, callback: OrderCallback) -> None:
        del callback

    def register_post_submission(
        self,
        callback: PlacementCallback,
    ) -> None:
        del callback

    def call_pre_submission_hooks(self, order: OrderPayload) -> None:
        del order

    def call_post_submission_hooks(
        self,
        order: OrderPayload,
        result: Any,
    ) -> list[Exception]:
        del order, result
        return []


NO_OP_EXECUTION_PROJECTION_SINK = NoOpExecutionProjectionSink()
NO_OP_WEBSOCKET_HOOKS = NoOpWebSocketHooks()
NO_OP_FILL_EVENT_HOOKS = NoOpFillEventHooks()
NO_OP_ORDER_PLACEMENT_HOOKS = NoOpOrderPlacementHooks()
