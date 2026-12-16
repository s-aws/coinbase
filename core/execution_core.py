"""Transport-neutral application boundary for execution commands and queries.

The facade deliberately owns no lifecycle state. It exposes narrow typed
capabilities, atomically admits operator-originated work, and delegates to the
existing runtime and stealth lifecycle owners supplied by the composition root.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import threading
from types import MappingProxyType
import uuid
from typing import (
    Any,
    Callable,
    Collection,
    Dict,
    Generic,
    Mapping,
    Optional,
    Protocol,
    TypeVar,
)

from business.stealth_creation_policy import validate_stealth_creation_policies
from core.enums import (
    AdmissionInterlockReason,
    EngineState,
    FollowUpRevealDirection,
    OrderSide,
    RevealPricingPolicy,
    StealthMoveReason,
    StealthOrderStatus,
    TargetMovementType,
)
from core.execution_ports import StealthLifecycleDeliveryControl
from core.models import (
    ExecutionQuarantineResolution,
    ExecutionQuarantineReview,
    StealthLifecycleRequeueResult,
    StealthMovePlan,
    StealthMoveResult,
)
from core.runtime_controller import (
    INFLIGHT_APPLICATION_COMMAND,
    INFLIGHT_APPLICATION_MAINTENANCE,
    INFLIGHT_APPLICATION_WIND_DOWN,
    INFLIGHT_EXECUTION_RECOVERY,
    EngineNotAdmittingError,
    validate_drain_timeout_seconds,
)


StealthOrderSnapshot = Dict[str, Dict[str, Any]]
T = TypeVar("T")


class RuntimeLifecyclePort(Protocol):
    """Runtime lifecycle capability used by the application boundary."""

    def lifecycle_snapshot(self) -> tuple[EngineState, bool, bool]:
        """Return coherent state, admission, and stopping values."""
        ...

    def admission_interlocks_snapshot(
        self,
    ) -> tuple[AdmissionInterlockReason, ...]:
        """Return active typed origination interlocks."""
        ...

    def request_pause(self) -> bool:
        """Request a soft pause and report whether it was accepted."""
        ...

    def resume(self) -> bool:
        """Resume a paused runtime and report whether it changed state."""
        ...

    def startup_pause_pending(self) -> bool:
        """Return whether startup will publish PAUSED."""
        ...

    def inflight_snapshot(self) -> Dict[str, int]:
        """Return detached in-flight category counters."""
        ...

    def total_inflight(self) -> int:
        """Return the total registered in-flight operation count."""
        ...

    def begin_shutdown_drain(self, timeout_seconds: float) -> EngineState:
        """Close admission and start the runtime-owned drain worker."""
        ...

    def track_admitted_inflight(
        self,
        category: str,
    ) -> AbstractContextManager[None]:
        """Atomically admit and register one originating operation."""
        ...

    def track_maintenance_inflight(
        self,
        category: str,
    ) -> AbstractContextManager[None]:
        """Atomically admit one RUNNING-or-PAUSED strategy mutation."""
        ...

    def track_paused_maintenance_inflight(
        self,
        category: str,
    ) -> AbstractContextManager[None]:
        """Atomically require PAUSED and register one recovery operation."""
        ...

    def track_inflight(
        self,
        category: str,
    ) -> AbstractContextManager[None]:
        """Register one wind-down operation until it completes."""
        ...


class StealthOrderQueryPort(Protocol):
    """Detached active-state query capability owned by the stealth bridge."""

    def get_stealth_orders(
        self,
        status: Optional[StealthOrderStatus] = None,
    ) -> StealthOrderSnapshot:
        """Return caller-owned logical orders, optionally filtered by status."""
        ...

    def get_stealth_order_projection(self) -> StealthOrderSnapshot:
        """Return caller-owned orders enriched for operator presentation."""
        ...

    def plan_stealth_order_span(
        self,
        span_request: Mapping[str, Any],
    ) -> Dict[str, Any]:
        """Return a detached deterministic span plan without writing state."""
        ...


class StealthOrderCommandPort(Protocol):
    """Strategy mutation capabilities owned by the stealth bridge."""

    def create_stealth_order(
        self,
        stealth_order_id: Optional[str] = None,
        *,
        product_id: str,
        side: str,
        total_size: float,
        limit_price: float,
        reveal_condition: Dict[str, Any],
        reveal_pricing_policy: Optional[str],
        sizing_strategy: Dict[str, Any],
        parent_order_id: Optional[str],
        follow_up_reveal_direction: str,
        notes: str,
        max_order_replacements: Optional[int],
        target_movement: float,
        target_movement_type: str,
        anchor_repricing_policy: Optional[Dict[str, Any]],
        enable_hotpoint_replication: bool,
    ) -> str:
        """Create one managed logical order."""
        ...


    def create_stealth_order_span(
        self,
        span_request: Mapping[str, Any],
    ) -> Dict[str, Any]:
        """Create or resume one deterministic span."""
        ...

    def rehide_stealth_order(self, stealth_order_id: str) -> bool:
        """Request return of one revealed order to hidden state."""
        ...

    def reprice_stealth_order_now(self, stealth_order_id: str) -> int:
        """Run one operator-requested anchor reprice."""
        ...

    def move_revealed_stealth_order(
        self,
        stealth_order_id: str,
        new_limit_price: float,
        *,
        new_target_movement: Optional[float] = None,
        new_target_movement_type: Optional[str] = None,
        reason: Optional[StealthMoveReason] = None,
        notes: Optional[str] = None,
    ) -> tuple[StealthMovePlan, StealthMoveResult]:
        """Build and execute one manual revealed-order move."""
        ...

    def cancel_stealth_order_for_operator(
        self,
        stealth_order_id: str,
        reason: str,
    ) -> Dict[str, Any]:
        """Stop automation and return committed exposure evidence."""
        ...

    def clear_all_stealth_orders(self) -> Dict[str, Any]:
        """Cancel active orders and clear only settled durable state."""
        ...

    def update_price_condition(
        self,
        stealth_order_id: str,
        *,
        price_threshold: float,
        hold_duration_seconds: Optional[int] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Persist a root condition and return affected materializations."""
        ...

    def update_root_target_movement(
        self,
        stealth_order_id: str,
        *,
        target_movement: float,
        target_movement_type: TargetMovementType,
    ) -> Dict[str, Any]:
        """Persist one root-owned target strategy edit."""
        ...

    def update_root_replacement_limit(
        self,
        stealth_order_id: str,
        *,
        max_order_replacements: int,
    ) -> Dict[str, Any]:
        """Persist one root-owned replacement-ceiling edit."""
        ...


class ExecutionQuarantineRecoveryControl(Protocol):
    """Exact reviewed recovery capability owned by the order engine."""

    def snapshot_execution_recovery_health(self) -> Mapping[str, Any]: ...

    def review_execution_quarantine(
        self,
        client_order_id: str,
    ) -> ExecutionQuarantineReview: ...

    def resolve_execution_quarantine(
        self,
        client_order_id: str,
        review_digest: str,
    ) -> ExecutionQuarantineResolution: ...


class ExecutionRecoveryBinding:
    """Bind the cyclic order-engine recovery capability exactly once."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._control: Optional[ExecutionQuarantineRecoveryControl] = None

    def bind(self, control: ExecutionQuarantineRecoveryControl) -> None:
        if control is None:
            raise ValueError("execution recovery control is required")
        with self._lock:
            if self._control is not None:
                raise RuntimeError("execution recovery control is already bound")
            self._control = control

    def _bound(self) -> ExecutionQuarantineRecoveryControl:
        with self._lock:
            control = self._control
        if control is None:
            raise RuntimeError("execution recovery control is not bound")
        return control

    def snapshot_execution_recovery_health(self) -> Mapping[str, Any]:
        with self._lock:
            control = self._control
        if control is None:
            return {
                "storage_available": False,
                "blocking_count": 0,
                "quarantines": [],
                "last_error": "execution recovery control is not bound",
                "captured_at": datetime.now(timezone.utc).isoformat(),
            }
        return control.snapshot_execution_recovery_health()

    def review_execution_quarantine(
        self,
        client_order_id: str,
    ) -> ExecutionQuarantineReview:
        return self._bound().review_execution_quarantine(client_order_id)

    def resolve_execution_quarantine(
        self,
        client_order_id: str,
        review_digest: str,
    ) -> ExecutionQuarantineResolution:
        return self._bound().resolve_execution_quarantine(
            client_order_id,
            review_digest,
        )


@dataclass(frozen=True, slots=True)
class RuntimeStatusSnapshot:
    """Immutable view of the runtime lifecycle boundary."""

    state: EngineState
    is_admitting: bool
    is_stopping: bool
    startup_pause_pending: bool
    inflight: Mapping[str, int]
    total_inflight: int
    lifecycle_delivery: Mapping[str, Any]
    execution_reconciliation: Mapping[str, Any]
    captured_at: datetime
    admission_interlocks: tuple[AdmissionInterlockReason, ...] = ()


@dataclass(frozen=True, slots=True)
class RuntimeTransitionResult:
    """Typed result for one pause or resume request."""

    accepted: bool
    runtime: RuntimeStatusSnapshot


@dataclass(frozen=True, slots=True)
class ShutdownRuntimeRequest:
    """Validated operator-selected drain timeout."""

    timeout_seconds: float = 30.0


@dataclass(frozen=True, slots=True)
class RuntimeShutdownResult:
    """Acknowledgement that admission closed and runtime drain started."""

    accepted: bool
    timeout_seconds: float
    state_before: EngineState


@dataclass(frozen=True, slots=True)
class ReviewExecutionQuarantineRequest:
    """One exact quarantined execution selected for evidence review."""

    client_order_id: str


@dataclass(frozen=True, slots=True)
class ResolveExecutionQuarantineRequest:
    """Frozen review identity selected for guarded resolution."""

    client_order_id: str
    review_digest: str


@dataclass(frozen=True, slots=True)
class AdmissionRejection:
    """Expected refusal when a lifecycle transition wins admission."""

    state: EngineState
    category: str


@dataclass(frozen=True, slots=True)
class OriginatingCommandResult(Generic[T]):
    """Typed admission outcome for one originating application command."""

    value: Optional[T] = None
    rejection: Optional[AdmissionRejection] = None

    @property
    def admitted(self) -> bool:
        return self.rejection is None


@dataclass(frozen=True, slots=True)
class ManagedCommandResult(Generic[T]):
    """Typed outcome for maintenance and wind-down application commands."""

    value: Optional[T] = None
    rejection: Optional[AdmissionRejection] = None

    @property
    def admitted(self) -> bool:
        return self.rejection is None


@dataclass(frozen=True, slots=True)
class CreateStealthOrderRequest:
    """Transport-neutral inputs for one managed logical order."""

    product_id: str
    side: OrderSide
    total_size: float
    limit_price: float
    reveal_condition: Mapping[str, Any]
    client_order_id: Optional[str] = None
    reveal_pricing_policy: Optional[RevealPricingPolicy] = None
    sizing_strategy: Optional[Mapping[str, Any]] = None
    parent_client_order_id: Optional[str] = None
    follow_up_reveal_direction: FollowUpRevealDirection = (
        FollowUpRevealDirection.OPPOSITE
    )
    notes: str = ""
    max_order_replacements: Optional[int] = None
    target_movement: float = 0.002
    target_movement_type: TargetMovementType = TargetMovementType.PERCENTAGE
    anchor_repricing_policy: Optional[Mapping[str, Any]] = None
    enable_hotpoint_replication: bool = False


@dataclass(frozen=True, slots=True)
class CreateStealthOrderSpanRequest:
    """Transport-neutral deterministic span request."""

    span: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class PlanStealthOrderSpanRequest:
    """Transport-neutral, read-only deterministic span request."""

    span: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class RehideStealthOrderRequest:
    """Identity of one revealed order to return to hidden state."""

    client_order_id: str


@dataclass(frozen=True, slots=True)
class RepriceStealthOrderRequest:
    """Identity of one order requiring an immediate anchor reprice."""

    client_order_id: str


@dataclass(frozen=True, slots=True)
class MoveRevealedStealthOrderRequest:
    """Operator-selected replacement price and optional strategy overrides."""

    client_order_id: str
    new_limit_price: float
    new_target_movement: Optional[float] = None
    new_target_movement_type: Optional[TargetMovementType] = None
    reason: Optional[StealthMoveReason] = None
    notes: Optional[str] = None


@dataclass(frozen=True, slots=True)
class MoveRevealedStealthOrderResult:
    """Lifecycle plan evidence plus the completed replacement identifiers."""

    plan: StealthMovePlan
    result: StealthMoveResult


@dataclass(frozen=True, slots=True)
class CancelStealthOrderRequest:
    """Identity and audit reason for one operator cancellation."""

    client_order_id: str
    reason: str = "user_cancelled"


@dataclass(frozen=True, slots=True)
class CancelStealthOrderResult:
    """Committed local stop plus remaining exchange-exposure evidence."""

    client_order_id: str
    accepted: bool
    exchange_cancel_pending: bool
    order: Optional[Dict[str, Any]]
    message: str
    error: Optional[str] = None


@dataclass(frozen=True, slots=True)
class UpdatePriceConditionRequest:
    """Root price-condition values materialized onto eligible children."""

    client_order_id: str
    price_threshold: float
    hold_duration_seconds: Optional[int] = None


@dataclass(frozen=True, slots=True)
class UpdatePriceConditionResult:
    """Persisted root condition and affected execution materializations."""

    client_order_id: str
    price_threshold: float
    hold_duration_seconds: Optional[int]
    affected_conditions: Mapping[str, Mapping[str, Any]]


@dataclass(frozen=True, slots=True)
class UpdateRootTargetRequest:
    """Future target strategy owned by one original root."""

    parent_client_order_id: str
    target_movement: float
    target_movement_type: TargetMovementType


@dataclass(frozen=True, slots=True)
class UpdateRootTargetResult:
    """Persisted future target strategy values."""

    parent_client_order_id: str
    target_movement: float
    target_movement_type: TargetMovementType


@dataclass(frozen=True, slots=True)
class UpdateRootReplacementLimitRequest:
    """Future replacement ceiling owned by one original root."""

    parent_client_order_id: str
    max_order_replacements: int


@dataclass(frozen=True, slots=True)
class UpdateRootReplacementLimitResult:
    """Persisted replacement ceiling without execution-counter mutation."""

    parent_client_order_id: str
    max_order_replacements: int


@dataclass(frozen=True, slots=True)
class ClearStealthOrdersResult:
    """Guarded destructive-cleanup outcome."""

    success: bool
    blocked: bool
    rows_deleted: int
    in_memory_cancelled: int
    in_memory_cancel_failures: int
    exchange_cancel_pending: bool
    message: str
    error: Optional[str] = None


@dataclass(frozen=True, slots=True)
class ImportStealthOrdersRequest:
    """Validated root orders imported under one admission registration."""

    orders: tuple[CreateStealthOrderRequest, ...]


@dataclass(frozen=True, slots=True)
class ImportedStealthOrderResult:
    """Per-order outcome within an admitted import batch."""

    requested_client_order_id: Optional[str]
    client_order_id: Optional[str]
    product_id: str
    side: OrderSide
    error: Optional[str] = None

    @property
    def succeeded(self) -> bool:
        return self.error is None and self.client_order_id is not None


@dataclass(frozen=True, slots=True)
class ImportStealthOrdersResult:
    """Ordered outcomes for one import batch."""

    orders: tuple[ImportedStealthOrderResult, ...]

    @property
    def imported_count(self) -> int:
        return sum(result.succeeded for result in self.orders)


class ExecutionCore:
    """Small in-process application facade over existing execution owners."""

    def __init__(
        self,
        *,
        runtime_controller: RuntimeLifecyclePort,
        stealth_commands: StealthOrderCommandPort,
        stealth_queries: StealthOrderQueryPort,
        stealth_lifecycle_delivery: StealthLifecycleDeliveryControl,
        execution_recovery: ExecutionQuarantineRecoveryControl,
        execution_product_ids: Collection[str],
    ) -> None:
        self._runtime_controller = runtime_controller
        self._stealth_commands = stealth_commands
        self._stealth_queries = stealth_queries
        self._stealth_lifecycle_delivery = stealth_lifecycle_delivery
        self._execution_recovery = execution_recovery
        self._execution_product_ids = frozenset(execution_product_ids)

    def _snapshot_execution_recovery_health(self) -> Mapping[str, Any]:
        """Return detached health and fail closed on owner failure."""

        try:
            health = dict(
                self._execution_recovery
                .snapshot_execution_recovery_health()
            )
        except Exception as exc:
            health = {
                "storage_available": False,
                "blocking_count": 0,
                "quarantines": [],
                "last_error": f"{type(exc).__name__}: {exc}"[:512],
                "captured_at": datetime.now(timezone.utc).isoformat(),
            }
        return MappingProxyType(deepcopy(health))

    def _require_execution_product_id(self, product_id: Any) -> str:
        """Reject public source aliases and unconfigured execution products."""

        if not isinstance(product_id, str) or product_id not in (
            self._execution_product_ids
        ):
            raise ValueError(
                f"product_id is not configured for execution: {product_id!r}"
            )
        return product_id

    def runtime_status(self) -> RuntimeStatusSnapshot:
        """Return one coherent lifecycle snapshot from the runtime owner."""

        state, is_admitting, is_stopping = (
            self._runtime_controller.lifecycle_snapshot()
        )
        inflight = self._runtime_controller.inflight_snapshot()
        return RuntimeStatusSnapshot(
            state=state,
            is_admitting=is_admitting,
            is_stopping=is_stopping,
            startup_pause_pending=(
                self._runtime_controller.startup_pause_pending()
            ),
            inflight=MappingProxyType(dict(inflight)),
            total_inflight=sum(inflight.values()),
            lifecycle_delivery=MappingProxyType(
                dict(self._stealth_lifecycle_delivery.snapshot_health())
            ),
            execution_reconciliation=(
                self._snapshot_execution_recovery_health()
            ),
            captured_at=datetime.now(timezone.utc),
            admission_interlocks=(
                self._runtime_controller.admission_interlocks_snapshot()
            ),
        )

    def requeue_stealth_lifecycle_event(
        self,
        event_id: str,
    ) -> StealthLifecycleRequeueResult:
        """Requeue one exact quarantined audit event without trading admission."""

        try:
            normalized_event_id = str(uuid.UUID(str(event_id)))
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError("event_id must be a canonical UUID") from exc
        return self._stealth_lifecycle_delivery.requeue_quarantined(
            normalized_event_id
        )

    def pause_runtime(self) -> RuntimeTransitionResult:
        """Request a soft pause without originating trading work."""

        accepted = self._runtime_controller.request_pause()
        return RuntimeTransitionResult(
            accepted=accepted,
            runtime=self.runtime_status(),
        )

    def resume_runtime(self) -> RuntimeTransitionResult:
        """Request admission to reopen without originating trading work."""

        state, _is_admitting, _is_stopping = (
            self._runtime_controller.lifecycle_snapshot()
        )
        if state is EngineState.PAUSED:
            recovery = self._snapshot_execution_recovery_health()
            if not recovery.get("storage_available"):
                raise ValueError(
                    "Execution recovery state is unavailable; runtime "
                    "remains paused"
                )
            if int(recovery.get("blocking_count") or 0) > 0:
                raise ValueError(
                    "Execution recovery is unresolved; runtime remains paused"
                )

        accepted = self._runtime_controller.resume()
        return RuntimeTransitionResult(
            accepted=accepted,
            runtime=self.runtime_status(),
        )

    def shutdown_runtime(
        self,
        request: ShutdownRuntimeRequest,
    ) -> RuntimeShutdownResult:
        """Validate, close admission, and start the runtime-owned drain."""

        timeout = validate_drain_timeout_seconds(request.timeout_seconds)
        state_before = self._runtime_controller.begin_shutdown_drain(timeout)
        return RuntimeShutdownResult(
            accepted=True,
            timeout_seconds=timeout,
            state_before=state_before,
        )

    def snapshot_stealth_orders(
        self,
        status: Optional[StealthOrderStatus] = None,
    ) -> StealthOrderSnapshot:
        """Return detached logical orders keyed by root ``client_order_id``.

        The managed stealth root ID is also the root client order ID. Exchange
        ``order_id`` values are supplemental evidence and never become keys at
        this application boundary.
        """

        if status is not None and not isinstance(status, StealthOrderStatus):
            raise TypeError("status must be a StealthOrderStatus or None")
        return self._stealth_queries.get_stealth_orders(status=status)

    def snapshot_stealth_order_projection(self) -> StealthOrderSnapshot:
        """Return fresh persistence-enriched logical orders for operators."""

        return deepcopy(
            self._stealth_queries.get_stealth_order_projection()
        )

    def plan_stealth_order_span(
        self,
        request: PlanStealthOrderSpanRequest,
    ) -> Dict[str, Any]:
        """Plan one span without runtime admission or durable mutation."""

        self._require_execution_product_id(request.span.get("product_id"))
        return deepcopy(
            self._stealth_queries.plan_stealth_order_span(
                deepcopy(dict(request.span))
            )
        )

    def _run_originating(
        self,
        operation: Callable[[], T],
    ) -> OriginatingCommandResult[T]:
        """Cross the single atomic application admission boundary."""

        try:
            with self._runtime_controller.track_admitted_inflight(
                INFLIGHT_APPLICATION_COMMAND
            ):
                return OriginatingCommandResult(value=operation())
        except EngineNotAdmittingError as exc:
            return OriginatingCommandResult(
                rejection=AdmissionRejection(
                    state=exc.state,
                    category=exc.category,
                )
            )

    def _run_managed(
        self,
        operation: Callable[[], T],
        *,
        category: str,
        guard: Callable[[str], AbstractContextManager[None]],
    ) -> ManagedCommandResult[T]:
        """Cross one runtime-owned guard and retain typed rejection evidence."""

        try:
            with guard(category):
                return ManagedCommandResult(value=operation())
        except EngineNotAdmittingError as exc:
            return ManagedCommandResult(
                rejection=AdmissionRejection(
                    state=exc.state,
                    category=exc.category,
                )
            )

    def _run_maintenance(
        self,
        operation: Callable[[], T],
    ) -> ManagedCommandResult[T]:
        return self._run_managed(
            operation,
            category=INFLIGHT_APPLICATION_MAINTENANCE,
            guard=self._runtime_controller.track_maintenance_inflight,
        )

    def _run_paused_recovery(
        self,
        operation: Callable[[], T],
    ) -> ManagedCommandResult[T]:
        return self._run_managed(
            operation,
            category=INFLIGHT_EXECUTION_RECOVERY,
            guard=(
                self._runtime_controller.track_paused_maintenance_inflight
            ),
        )

    def _run_wind_down(
        self,
        operation: Callable[[], T],
    ) -> ManagedCommandResult[T]:
        return self._run_managed(
            operation,
            category=INFLIGHT_APPLICATION_WIND_DOWN,
            guard=self._runtime_controller.track_inflight,
        )

    def review_execution_quarantine(
        self,
        request: ReviewExecutionQuarantineRequest,
    ) -> ManagedCommandResult[ExecutionQuarantineReview]:
        """Review exact Coinbase evidence while admission remains closed."""

        return self._run_paused_recovery(
            lambda: self._execution_recovery.review_execution_quarantine(
                request.client_order_id
            )
        )

    def resolve_execution_quarantine(
        self,
        request: ResolveExecutionQuarantineRequest,
    ) -> ManagedCommandResult[ExecutionQuarantineResolution]:
        """Commit one digest-bound recovery while admission remains closed."""

        return self._run_paused_recovery(
            lambda: self._execution_recovery.resolve_execution_quarantine(
                request.client_order_id,
                request.review_digest,
            )
        )

    def _create_stealth_order(
        self,
        request: CreateStealthOrderRequest,
    ) -> str:
        self._require_execution_product_id(request.product_id)
        policies = validate_stealth_creation_policies(
            reveal_condition=request.reveal_condition,
            sizing_strategy=request.sizing_strategy,
            anchor_repricing_policy=request.anchor_repricing_policy,
        )
        return self._stealth_commands.create_stealth_order(
            stealth_order_id=request.client_order_id,
            product_id=request.product_id,
            side=request.side.value,
            total_size=request.total_size,
            limit_price=request.limit_price,
            reveal_condition=policies.reveal_condition,
            reveal_pricing_policy=(
                request.reveal_pricing_policy.value
                if request.reveal_pricing_policy is not None
                else None
            ),
            sizing_strategy=policies.sizing_strategy,
            parent_order_id=request.parent_client_order_id,
            follow_up_reveal_direction=request.follow_up_reveal_direction.value,
            notes=request.notes,
            max_order_replacements=request.max_order_replacements,
            target_movement=request.target_movement,
            target_movement_type=request.target_movement_type.value,
            anchor_repricing_policy=policies.anchor_repricing_policy,
            enable_hotpoint_replication=request.enable_hotpoint_replication,
        )

    def create_stealth_order(
        self,
        request: CreateStealthOrderRequest,
    ) -> OriginatingCommandResult[str]:
        """Atomically admit and create one managed logical order."""

        return self._run_originating(lambda: self._create_stealth_order(request))

    def create_stealth_order_span(
        self,
        request: CreateStealthOrderSpanRequest,
    ) -> OriginatingCommandResult[Dict[str, Any]]:
        """Atomically admit one deterministic, resumable span operation."""

        def create_span() -> Dict[str, Any]:
            self._require_execution_product_id(request.span.get("product_id"))
            return self._stealth_commands.create_stealth_order_span(
                deepcopy(dict(request.span))
            )

        return self._run_originating(create_span)

    def import_stealth_orders(
        self,
        request: ImportStealthOrdersRequest,
    ) -> OriginatingCommandResult[ImportStealthOrdersResult]:
        """Import validated roots under one admission/in-flight registration."""

        def import_orders() -> ImportStealthOrdersResult:
            results = []
            for order in request.orders:
                try:
                    client_order_id = self._create_stealth_order(order)
                    results.append(
                        ImportedStealthOrderResult(
                            requested_client_order_id=order.client_order_id,
                            client_order_id=str(client_order_id),
                            product_id=order.product_id,
                            side=order.side,
                        )
                    )
                except Exception as exc:
                    results.append(
                        ImportedStealthOrderResult(
                            requested_client_order_id=order.client_order_id,
                            client_order_id=None,
                            product_id=order.product_id,
                            side=order.side,
                            error=str(exc),
                        )
                    )
            return ImportStealthOrdersResult(orders=tuple(results))

        return self._run_originating(import_orders)

    def rehide_stealth_order(
        self,
        request: RehideStealthOrderRequest,
    ) -> OriginatingCommandResult[bool]:
        """Atomically admit a manual return-to-hidden request."""

        return self._run_originating(
            lambda: self._stealth_commands.rehide_stealth_order(
                request.client_order_id
            )
        )

    def reprice_stealth_order_now(
        self,
        request: RepriceStealthOrderRequest,
    ) -> OriginatingCommandResult[int]:
        """Atomically admit one manual anchor reprice."""

        return self._run_originating(
            lambda: self._stealth_commands.reprice_stealth_order_now(
                request.client_order_id
            )
        )

    def move_revealed_stealth_order(
        self,
        request: MoveRevealedStealthOrderRequest,
    ) -> OriginatingCommandResult[MoveRevealedStealthOrderResult]:
        """Atomically admit one cancel-and-replace move."""

        def move() -> MoveRevealedStealthOrderResult:
            plan, result = self._stealth_commands.move_revealed_stealth_order(
                request.client_order_id,
                request.new_limit_price,
                new_target_movement=request.new_target_movement,
                new_target_movement_type=(
                    request.new_target_movement_type.value
                    if request.new_target_movement_type is not None
                    else None
                ),
                reason=request.reason,
                notes=request.notes,
            )
            return MoveRevealedStealthOrderResult(plan=plan, result=result)

        return self._run_originating(move)

    def cancel_stealth_order(
        self,
        request: CancelStealthOrderRequest,
    ) -> ManagedCommandResult[CancelStealthOrderResult]:
        """Track one wind-down cancellation through committed local truth."""

        def cancel() -> CancelStealthOrderResult:
            raw = self._stealth_commands.cancel_stealth_order_for_operator(
                request.client_order_id,
                request.reason,
            )
            return CancelStealthOrderResult(
                client_order_id=str(raw["client_order_id"]),
                accepted=bool(raw["accepted"]),
                exchange_cancel_pending=bool(
                    raw["exchange_cancel_pending"]
                ),
                order=(
                    deepcopy(dict(raw["order"]))
                    if isinstance(raw.get("order"), Mapping)
                    else None
                ),
                message=str(raw["message"]),
                error=(
                    str(raw["error"])
                    if raw.get("error") is not None
                    else None
                ),
            )

        return self._run_wind_down(cancel)

    def clear_stealth_orders(
        self,
    ) -> ManagedCommandResult[ClearStealthOrdersResult]:
        """Track guarded cancellation and destructive settled-state cleanup."""

        def clear() -> ClearStealthOrdersResult:
            raw = self._stealth_commands.clear_all_stealth_orders()
            success = bool(raw.get("success"))
            error = (
                str(raw["error"])
                if raw.get("error") is not None
                else None
            )
            return ClearStealthOrdersResult(
                success=success,
                blocked=bool(raw.get("blocked")),
                rows_deleted=int(raw.get("rows_deleted") or 0),
                in_memory_cancelled=int(
                    raw.get("in_memory_cancelled") or 0
                ),
                in_memory_cancel_failures=int(
                    raw.get("in_memory_cancel_failures") or 0
                ),
                exchange_cancel_pending=bool(
                    raw.get("exchange_cancel_pending")
                ),
                message=str(
                    raw.get("message")
                    or error
                    or "Stealth-order cleanup completed"
                ),
                error=error,
            )

        return self._run_wind_down(clear)

    def update_price_condition(
        self,
        request: UpdatePriceConditionRequest,
    ) -> ManagedCommandResult[UpdatePriceConditionResult]:
        """Atomically admit one root-owned price-condition strategy edit."""

        def update() -> UpdatePriceConditionResult:
            conditions = self._stealth_commands.update_price_condition(
                request.client_order_id,
                price_threshold=request.price_threshold,
                hold_duration_seconds=request.hold_duration_seconds,
            )
            detached = {
                str(client_order_id): deepcopy(dict(condition))
                for client_order_id, condition in conditions.items()
            }
            return UpdatePriceConditionResult(
                client_order_id=request.client_order_id,
                price_threshold=float(request.price_threshold),
                hold_duration_seconds=request.hold_duration_seconds,
                affected_conditions=MappingProxyType(detached),
            )

        return self._run_maintenance(update)

    def update_root_target(
        self,
        request: UpdateRootTargetRequest,
    ) -> ManagedCommandResult[UpdateRootTargetResult]:
        """Atomically admit one original-root target strategy edit."""

        def update() -> UpdateRootTargetResult:
            raw = self._stealth_commands.update_root_target_movement(
                request.parent_client_order_id,
                target_movement=request.target_movement,
                target_movement_type=request.target_movement_type,
            )
            return UpdateRootTargetResult(
                parent_client_order_id=str(
                    raw["parent_client_order_id"]
                ),
                target_movement=float(raw["target_movement"]),
                target_movement_type=TargetMovementType(
                    raw["target_movement_type"]
                ),
            )

        return self._run_maintenance(update)

    def update_root_replacement_limit(
        self,
        request: UpdateRootReplacementLimitRequest,
    ) -> ManagedCommandResult[UpdateRootReplacementLimitResult]:
        """Atomically admit one original-root replacement-ceiling edit."""

        def update() -> UpdateRootReplacementLimitResult:
            raw = self._stealth_commands.update_root_replacement_limit(
                request.parent_client_order_id,
                max_order_replacements=request.max_order_replacements,
            )
            return UpdateRootReplacementLimitResult(
                parent_client_order_id=str(
                    raw["parent_client_order_id"]
                ),
                max_order_replacements=int(
                    raw["max_order_replacements"]
                ),
            )

        return self._run_maintenance(update)
