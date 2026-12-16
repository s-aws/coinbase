"""Data models - Core dataclasses for orders, positions, products."""

import copy
import math
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType
from typing import List, Optional, Dict, Any, Mapping, Tuple, TypedDict
from datetime import datetime, timezone

from core.enums import (
    ExecutionEffectStatus,
    ExecutionObservationSource,
    ExecutionReconciliationReason,
    ExecutionSyncStatus,
    FollowUpKind,
    ManualMoveCommitOutcome,
    OrderSide,
    OrderStatus,
    ProductType,
    RepricingDistanceType,
    RepricingReferenceSource,
    RepricingUpdateMode,
    StealthLifecycleEvent,
    StealthLifecycleDeliveryStatus,
    StealthOrderStatus,
    StealthPlacementAttemptKind,
    StealthPlacementAttemptStatus,
    TargetMovementType,
    TerminalFollowUpDecision,
)


STEALTH_LIFECYCLE_TRANSITION_CONTRACT_VERSION = 3
SUPPORTED_STEALTH_LIFECYCLE_TRANSITION_CONTRACT_VERSIONS = frozenset({1, 2, 3})
STEALTH_LIFECYCLE_STATE_CONTEXT_KEYS = frozenset({
    "product_id",
    "side",
    "status",
    "size",
    "total_size",
    "revealed_size",
    "remaining_size",
    "executed_size",
    "limit_price",
    "reveal_condition",
    "condition_first_met_at",
    "condition_confirmed_at",
    "market_price",
    "market_bid",
    "market_ask",
    "market_spread",
    "market_volume_1m",
    "market_source",
})


def stealth_placement_lifecycle_event_id(
    attempt_id: str,
    event: StealthLifecycleEvent,
) -> str:
    """Derive one stable lifecycle occurrence identity from an attempt."""

    if not isinstance(event, StealthLifecycleEvent):
        raise TypeError("event must be a StealthLifecycleEvent")
    try:
        attempt_namespace = uuid.UUID(str(attempt_id))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("attempt_id must be a canonical UUID") from exc
    return str(uuid.uuid5(attempt_namespace, event.value))


@dataclass(frozen=True, slots=True)
class OrderObservationMetadata:
    """Immutable authenticated-envelope identity retained with one order row."""

    source: ExecutionObservationSource
    generation: Optional[int]
    sequence_num: Optional[int]
    exchange_timestamp: Optional[str]
    wire_event_type: Optional[str]


@dataclass(frozen=True, slots=True)
class OrderExecutionObservation:
    """One provisional cumulative exchange-order observation."""

    client_order_id: str
    exchange_order_id: str
    root_client_order_id: str
    product_id: str
    side: OrderSide
    status: OrderStatus
    intended_size: Decimal
    cumulative_filled_size: Decimal
    filled_value: Decimal
    total_fees: Decimal
    number_of_fills: int
    completion_percentage: Decimal
    outstanding_hold_amount: Decimal
    metadata: OrderObservationMetadata
    raw_payload: Mapping[str, Any]
    accepted_limit_price: Optional[Decimal] = None


@dataclass(frozen=True, slots=True)
class ExecutionObservationCommit:
    """Result of atomically merging one provisional observation."""

    observation_revision: int
    reconciliation_required: bool
    reason: Optional[ExecutionReconciliationReason]


@dataclass(frozen=True, slots=True)
class AuthoritativeFill:
    """One immutable Coinbase REST historical-fill entry."""

    exchange_entry_id: str
    exchange_trade_id: str
    exchange_order_id: str
    client_order_id: str
    root_client_order_id: str
    product_id: str
    side: OrderSide
    price: Decimal
    size: Decimal
    commission: Decimal
    trade_time: datetime
    sequence_timestamp: Optional[datetime]
    liquidity_indicator: Optional[str]
    size_in_quote: bool
    raw_payload: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class AuthoritativeExecutionSummary:
    """Stable exact order-and-fill evidence used by strategy consumers."""

    client_order_id: str
    root_client_order_id: str
    exchange_order_id: str
    product_id: str
    side: OrderSide
    status: OrderStatus
    intended_size: Decimal
    filled_size: Decimal
    remaining_size: Decimal
    fill_count: int
    weighted_average_price: Decimal
    total_commission: Decimal
    outstanding_hold_amount: Decimal
    settled: Optional[bool]
    fill_set_digest: str
    fills: Tuple[AuthoritativeFill, ...]
    accepted_limit_price: Optional[Decimal] = None


@dataclass(frozen=True, slots=True)
class ReconciliationPassCommit:
    """Durable outcome of recording one complete REST reconciliation pass."""

    sync_status: ExecutionSyncStatus
    effect_status: ExecutionEffectStatus
    stable_pass_count: int
    newly_inserted_fills: Tuple[AuthoritativeFill, ...]
    converged_summary: Optional[AuthoritativeExecutionSummary]
    stale_observation: bool = False


@dataclass(frozen=True, slots=True)
class ExecutionWorkItem:
    """Typed durable work selected for one exact reconciliation attempt."""

    client_order_id: str
    root_client_order_id: str
    exchange_order_id: str
    product_id: str
    side: OrderSide
    intended_size: Decimal
    observation_revision: int
    provisional_status: Optional[OrderStatus]
    sync_status: ExecutionSyncStatus
    effect_status: ExecutionEffectStatus
    last_complete_signature: Optional[str]
    stable_pass_count: int
    last_complete_pass_at: Optional[datetime]
    venue_accepted_size: Optional[Decimal] = None
    venue_accepted_price: Optional[Decimal] = None
    venue_revision: int = 0
    externally_created: bool = False
    sync_reason: Optional[ExecutionReconciliationReason] = None
    quarantine_reason: Optional[str] = None
    effect_applied_at: Optional[datetime] = None


@dataclass(frozen=True, slots=True)
class ExecutionQuarantineContext:
    """Durable local evidence around one exact-execution quarantine."""

    work_item: ExecutionWorkItem
    parent_status: OrderStatus
    parent_size: Decimal
    parent_price: Decimal
    execution_owner_client_order_id: Optional[str]
    stealth_order_id: Optional[str]
    stealth_status: Optional[StealthOrderStatus]
    stealth_total_size: Optional[Decimal]
    stealth_revealed_size: Optional[Decimal]
    stealth_remaining_size: Optional[Decimal]
    stealth_executed_size: Optional[Decimal]
    stealth_limit_price: Optional[Decimal]
    active_placement_client_order_id: Optional[str]
    active_exchange_order_id: Optional[str]
    active_exchange_price: Optional[Decimal]
    pending_rearm: bool
    operator_cancel_requested: bool
    local_fill_count: int
    venue_revision_audit_count: int
    filled_follow_up_decision: Optional[TerminalFollowUpDecision]
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ExecutionQuarantineReview:
    """Fresh local plus bracketed Coinbase evidence awaiting confirmation."""

    context: ExecutionQuarantineContext
    summary: AuthoritativeExecutionSummary
    replace_accept_timestamp: datetime
    venue_evidence_digest: str
    raw_revision: Mapping[str, Any]
    review_digest: str
    reviewed_at: datetime

    def __post_init__(self) -> None:
        for field_name, digest in (
            ("venue_evidence_digest", self.venue_evidence_digest),
            ("review_digest", self.review_digest),
        ):
            if (
                not isinstance(digest, str)
                or len(digest) != 64
                or any(
                    character not in "0123456789abcdef"
                    for character in digest
                )
            ):
                raise ValueError(
                    f"{field_name} must be a lowercase SHA-256 digest"
                )
        if not isinstance(self.raw_revision, Mapping):
            raise TypeError("raw_revision must be a mapping")
        object.__setattr__(
            self,
            "raw_revision",
            MappingProxyType(copy.deepcopy(dict(self.raw_revision))),
        )
        for field_name, value in (
            ("replace_accept_timestamp", self.replace_accept_timestamp),
            ("reviewed_at", self.reviewed_at),
        ):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{field_name} must include a UTC offset")
            object.__setattr__(self, field_name, value.astimezone(timezone.utc))


@dataclass(frozen=True, slots=True)
class ExecutionQuarantineResolution:
    """Idempotent result of accepting one reviewed internal price edit."""

    client_order_id: str
    review_digest: str
    changed: bool
    sync_status: ExecutionSyncStatus
    effect_status: ExecutionEffectStatus
    venue_revision: int
    reconciliation_queued: bool = False


@dataclass(frozen=True, slots=True)
class HotpointAcceptedPlacement:
    """Accepted Hotpoint placement committed to local ownership atomically."""

    client_order_id: str
    exchange_order_id: str
    product_id: str
    side: OrderSide
    size: Decimal
    price: Decimal


@dataclass(frozen=True, slots=True)
class HotpointPlacementHistory:
    """One persisted Hotpoint placement used to rebuild the rate limiter."""

    client_order_id: str
    product_id: str
    side: OrderSide
    price: Decimal
    epoch_seconds: float


@dataclass(frozen=True, slots=True)
class HotpointDecayCandidate:
    """One resting Hotpoint order eligible for cooled-bucket evaluation."""

    client_order_id: str
    exchange_order_id: str
    product_id: str
    side: OrderSide
    price: Decimal


@dataclass(frozen=True, slots=True)
class StealthLifecycleTransition:
    """Immutable versioned evidence for one logical stealth transition.

    Runtime producers commit this envelope atomically with canonical state;
    the owned dispatcher later projects it to audit surfaces. Internal identity
    is always expressed with ``client_order_id``; Coinbase's ``order_id`` is
    optional corroborating exchange evidence only.
    """

    event_id: str
    client_order_id: str
    root_client_order_id: str
    event: StealthLifecycleEvent
    status_from: Optional[StealthOrderStatus]
    status_to: StealthOrderStatus
    occurred_at: datetime
    context: Mapping[str, Any] = field(default_factory=dict)
    placement_client_order_id: Optional[str] = None
    exchange_order_id: Optional[str] = None
    failure_reason: Optional[str] = None
    contract_version: int = STEALTH_LIFECYCLE_TRANSITION_CONTRACT_VERSION

    def __post_init__(self) -> None:
        """Normalize stable fields and reject an ambiguous outbox envelope."""

        try:
            normalized_event_id = str(uuid.UUID(str(self.event_id)))
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError("event_id must be a canonical UUID") from exc
        object.__setattr__(self, "event_id", normalized_event_id)

        for field_name, value in (
            ("client_order_id", self.client_order_id),
            ("root_client_order_id", self.root_client_order_id),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a non-empty string")
            normalized = value.strip()
            if len(normalized) > 64:
                raise ValueError(f"{field_name} cannot exceed 64 characters")
            object.__setattr__(self, field_name, normalized)

        for field_name, value in (
            (
                "placement_client_order_id",
                self.placement_client_order_id,
            ),
            ("exchange_order_id", self.exchange_order_id),
        ):
            if value is None:
                continue
            if not isinstance(value, str) or not value.strip():
                raise ValueError(
                    f"{field_name} must be None or a non-empty string"
                )
            normalized = value.strip()
            if len(normalized) > 64:
                raise ValueError(f"{field_name} cannot exceed 64 characters")
            object.__setattr__(self, field_name, normalized)

        if not isinstance(self.event, StealthLifecycleEvent):
            raise TypeError("event must be a StealthLifecycleEvent")
        if self.status_from is not None and not isinstance(
            self.status_from,
            StealthOrderStatus,
        ):
            raise TypeError("status_from must be None or a StealthOrderStatus")
        if not isinstance(self.status_to, StealthOrderStatus):
            raise TypeError("status_to must be a StealthOrderStatus")

        if not isinstance(self.occurred_at, datetime):
            raise TypeError("occurred_at must be a datetime")
        if (
            self.occurred_at.tzinfo is None
            or self.occurred_at.utcoffset() is None
        ):
            raise ValueError("occurred_at must include a UTC offset")
        object.__setattr__(
            self,
            "occurred_at",
            self.occurred_at.astimezone(timezone.utc),
        )

        if not isinstance(self.context, Mapping):
            raise TypeError("context must be a mapping")
        object.__setattr__(
            self,
            "context",
            MappingProxyType(copy.deepcopy(dict(self.context))),
        )

        if self.failure_reason is not None:
            if not isinstance(self.failure_reason, str):
                raise TypeError("failure_reason must be None or a string")
            if len(self.failure_reason) > 512:
                raise ValueError("failure_reason cannot exceed 512 characters")

        if self.contract_version not in (
            SUPPORTED_STEALTH_LIFECYCLE_TRANSITION_CONTRACT_VERSIONS
        ):
            raise ValueError(
                "Unsupported stealth lifecycle transition contract version"
            )
        if (
            self.event is StealthLifecycleEvent.ERROR
            and self.contract_version < 2
        ):
            raise ValueError(
                "Stealth lifecycle ERROR requires contract version 2 or later"
            )
        if self.contract_version >= 3:
            missing_context = (
                STEALTH_LIFECYCLE_STATE_CONTEXT_KEYS - self.context.keys()
            )
            if missing_context:
                raise ValueError(
                    "Stealth lifecycle contract version 3 requires complete "
                    "event-time context: "
                    + ", ".join(sorted(missing_context))
                )
            if self.context.get("status") != self.status_to.value:
                raise ValueError(
                    "Stealth lifecycle context status must match status_to"
                )


@dataclass(frozen=True, slots=True)
class StealthLifecycleOutboxRecord:
    """One claimed immutable transition plus mutable delivery metadata."""

    outbox_id: int
    transition: StealthLifecycleTransition
    delivery_status: StealthLifecycleDeliveryStatus
    attempt_count: int
    next_attempt_at: datetime
    enqueued_at: datetime
    lease_owner: Optional[str] = None
    lease_expires_at: Optional[datetime] = None
    last_error: Optional[str] = None
    delivered_at: Optional[datetime] = None
    quarantined_at: Optional[datetime] = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.outbox_id, int)
            or isinstance(self.outbox_id, bool)
            or self.outbox_id <= 0
        ):
            raise ValueError("outbox_id must be a positive integer")
        if not isinstance(self.transition, StealthLifecycleTransition):
            raise TypeError("transition must be a StealthLifecycleTransition")
        if not isinstance(
            self.delivery_status,
            StealthLifecycleDeliveryStatus,
        ):
            raise TypeError(
                "delivery_status must be a StealthLifecycleDeliveryStatus"
            )
        if (
            not isinstance(self.attempt_count, int)
            or isinstance(self.attempt_count, bool)
            or self.attempt_count < 0
        ):
            raise ValueError("attempt_count must be a non-negative integer")
        if not isinstance(self.next_attempt_at, datetime):
            raise TypeError("next_attempt_at must be a datetime")
        if not isinstance(self.enqueued_at, datetime):
            raise TypeError("enqueued_at must be a datetime")


@dataclass(frozen=True, slots=True)
class StealthLifecycleRequeueResult:
    """Idempotent result of one exact quarantined-event requeue request."""

    event_id: str
    delivery_status: StealthLifecycleDeliveryStatus
    changed: bool
    client_order_id: Optional[str] = None


@dataclass(frozen=True, slots=True)
class StealthOrderStateSnapshot:
    """Complete canonical stealth state committed with lifecycle evidence."""

    client_order_id: str
    status: StealthOrderStatus
    revealed_size: Decimal
    remaining_size: Decimal
    executed_size: Decimal
    visibility_score: Decimal
    revealed_orders: Tuple[Mapping[str, Any], ...]
    last_placement_at: Optional[datetime]
    limit_price: Decimal
    reveal_condition: Mapping[str, Any]
    reveal_pricing_policy: str
    anchor_repricing_policy: Mapping[str, Any]
    anchor_repricing_state: Mapping[str, Any]
    condition_first_met_at: Optional[datetime]
    condition_confirmed_at: Optional[datetime]
    failure_reason: Optional[str]

    def __post_init__(self) -> None:
        client_order_id = str(self.client_order_id).strip()
        if not client_order_id or len(client_order_id) > 64:
            raise ValueError("client_order_id must be a non-empty internal ID")
        object.__setattr__(self, "client_order_id", client_order_id)
        if not isinstance(self.status, StealthOrderStatus):
            raise TypeError("status must be a StealthOrderStatus")
        for field_name, value in (
            ("revealed_size", self.revealed_size),
            ("remaining_size", self.remaining_size),
            ("executed_size", self.executed_size),
            ("visibility_score", self.visibility_score),
            ("limit_price", self.limit_price),
        ):
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{field_name} must be a finite Decimal")
        if self.limit_price <= 0:
            raise ValueError("limit_price must be positive")
        if min(
            self.revealed_size,
            self.remaining_size,
            self.executed_size,
            self.visibility_score,
        ) < 0:
            raise ValueError("stealth state quantities cannot be negative")
        object.__setattr__(
            self,
            "revealed_orders",
            tuple(
                MappingProxyType(copy.deepcopy(dict(event)))
                for event in self.revealed_orders
            ),
        )
        for field_name, value in (
            ("reveal_condition", self.reveal_condition),
            ("anchor_repricing_policy", self.anchor_repricing_policy),
            ("anchor_repricing_state", self.anchor_repricing_state),
        ):
            if not isinstance(value, Mapping):
                raise TypeError(f"{field_name} must be a mapping")
            object.__setattr__(
                self,
                field_name,
                MappingProxyType(copy.deepcopy(dict(value))),
            )
        if not isinstance(self.reveal_pricing_policy, str):
            raise TypeError("reveal_pricing_policy must be a string")
        if self.failure_reason is not None:
            if not isinstance(self.failure_reason, str):
                raise TypeError("failure_reason must be None or a string")
            if len(self.failure_reason) > 512:
                raise ValueError("failure_reason cannot exceed 512 characters")


@dataclass(frozen=True, slots=True)
class StealthPlacementAttemptIntent:
    """Immutable admission data written before one Coinbase placement call."""

    attempt_id: str
    placement_client_order_id: str
    stealth_order_id: str
    root_client_order_id: str
    kind: StealthPlacementAttemptKind
    product_id: str
    side: OrderSide
    size: Decimal
    limit_price: Decimal
    post_only: bool
    target_movement: Decimal
    target_movement_type: TargetMovementType
    max_order_replacement: int
    context: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class StealthPlacementAttempt:
    """One persisted stealth placement-attempt journal entry."""

    attempt_id: str
    placement_client_order_id: str
    stealth_order_id: str
    root_client_order_id: str
    kind: StealthPlacementAttemptKind
    status: StealthPlacementAttemptStatus
    product_id: str
    side: OrderSide
    size: Decimal
    limit_price: Decimal
    post_only: bool
    target_movement: Decimal
    target_movement_type: TargetMovementType
    max_order_replacement: int
    context: Mapping[str, Any]
    exchange_order_id: Optional[str] = None
    failure_reason: Optional[str] = None
    recovery_attempt_count: int = 0
    prepared_at: Optional[datetime] = None
    finalized_at: Optional[datetime] = None
    quarantined_at: Optional[datetime] = None


@dataclass(frozen=True, slots=True)
class StealthPlacementAdmission:
    """Result of atomic placement-parent and attempt preparation."""

    attempt: StealthPlacementAttempt
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class StealthAcceptedPlacementState:
    """Canonical stealth state committed with accepted placement identity."""

    status: StealthOrderStatus
    revealed_size: Decimal
    remaining_size: Decimal
    visibility_score: Decimal
    revealed_orders: Tuple[Mapping[str, Any], ...]
    limit_price: Decimal
    anchor_repricing_state: Mapping[str, Any]
    last_placement_at: datetime


@dataclass(frozen=True, slots=True)
class StealthPlacementFinalization:
    """Typed result of an idempotent placement outcome commit."""

    attempt: StealthPlacementAttempt
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class ManualMoveCommitResult:
    """Result of the atomic manual cancelled-parent move transaction."""

    outcome: ManualMoveCommitOutcome
    move_id: Optional[int] = None
    new_parent_client_order_id: Optional[str] = None


@dataclass(frozen=True, slots=True)
class TerminalFollowUpOrigin:
    """Durable identity and corroborating ownership for one terminal event."""

    source_client_order_id: str
    follow_up_kind: FollowUpKind
    source_exchange_order_id: Optional[str]
    source_stealth_order_id: Optional[str]
    root_client_order_id: str


@dataclass(frozen=True, slots=True)
class TerminalFollowUpChildIntent:
    """Normalized hidden child data committed by terminal origination."""

    child_client_order_id: str
    product_id: str
    side: str
    total_size: float
    remaining_size: float
    limit_price: float
    reveal_condition_type: str
    reveal_condition_json: str
    reveal_pricing_policy: str
    follow_up_reveal_direction: str
    sizing_strategy_json: str
    reason: str
    notes: str
    parent_order_id: str
    anchor_repricing_policy_json: str
    anchor_repricing_state_json: str
    target_movement: float
    target_movement_type: str
    decision_context: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TerminalFollowUpCommitResult:
    """Typed result of creating, suppressing, or replaying a terminal child."""

    decision: TerminalFollowUpDecision
    source_client_order_id: str
    follow_up_kind: FollowUpKind
    root_client_order_id: str
    follow_up_client_order_id: Optional[str] = None
    root_replacement_count: Optional[int] = None
    replayed: bool = False
    identity_conflict: bool = False


class MarketData(TypedDict, total=False):
    """Snapshot of recent market data for a single product.

    Populated by ``StealthOrderBridge`` from the engine's market-data feed
    and consumed throughout the stealth path (condition evaluation,
    repricing reference resolution, reveal pricing, audit logging).

    All fields are optional (``total=False``) because the cache may hold
    a placeholder when no feed event has arrived yet — see
    ``StealthOrderManager._get_current_market_data``. Use ``safe_float``
    or explicit ``.get(..., default)`` at every read site; do not assume a
    field is present.

    Field semantics:
        product_id:    Coinbase product symbol (e.g. ``BTC-USDC``).
        price:         Last trade price.
        bid / ask:     Best bid / ask from the order book or ticker.
        volume_1m:     Volume signal used by the repricing guardrail. The
                       ticker bridge estimates it as 24h volume / 1440;
                       it is not a measured rolling 60-second total.
        market_spread: Pre-computed ``ask - bid`` when available.
        time:          UTC-normalized Coinbase event time, with host UTC fallback.
        source:        Provenance tag — one of ``ticker``, ``snapshot``,
                       ``unavailable``, ``synthetic_follow_up_seed``.
                       Audit/log only; never used for control flow.
    """
    product_id: str
    price: float
    bid: float
    ask: float
    volume_1m: float
    market_spread: float
    time: datetime
    source: str


class PendingRearmState(TypedDict, total=False):
    """Persisted intent to cancel one revealed placement safely.

    The placement ``client_order_id`` is the idempotency/ownership key. The
    exchange ID is snapshotted beside it for exact status recovery and remains
    API-only identity rather than internal lifecycle identity.
    """

    placement_client_order_id: str
    exchange_order_id: str
    placement_size: float
    desired_limit_price: float
    reprice_reason: str
    requested_at: str
    return_to_hidden: bool


class RepricingState(TypedDict, total=False):
    """Per-stealth-order anchor-repricing runtime state.

    Persisted as ``stealth_orders.anchor_repricing_state_json`` (JSONB).
    Holds the in-flight placement context plus the scheduling fields the
    repricing loop needs to decide *when* to act next.

    Pairs with :class:`RepricingPolicy`: the policy is the immutable
    config, the state is the mutable per-order ledger. Both are stored
    side-by-side on the stealth order row.

    All fields are optional (``total=False``) because state is built
    incrementally — a brand-new order has only ``reprice_history=[]``
    until the first reprice or placement event populates the rest.

    Field semantics:
        active_placement_client_order_id / active_exchange_order_id:
            IDs of the order currently resting on the exchange. Cleared
            when the order is cancelled or fills.
        active_exchange_price:        Limit price actually submitted to
                                      the exchange (may differ from the
                                      logical target if clamped).
        current_logical_limit_price:  The unclamped target price the
                                      policy resolved for this round.
        last_reprice_at / next_reprice_at: ISO-8601 strings (JSONB-safe).
                                      ``next_reprice_at`` is the
                                      scheduling deadline; the loop checks
                                      it on every tick.
        reprice_reason:               Tag for the most recent reprice
                                      (``adaptive``, ``slide_step``,
                                      ``blocked_unprofitable``, ...).
        reprice_history:              Append-only list of ISO timestamps,
                                      one per successful reprice for lifecycle
                                      diagnostics and future analytics.
        last_profitability_block_reason:
            Set when the reveal-time profitability gate blocks a reprice.
            Cleared on the next successful reprice.
        reveal_condition_price_offsets:
            Absolute offsets keyed by condition field path (root
            ``price_threshold`` or nested ``conditions.0.price_threshold``).
            Captured lazily and invalidated on manual threshold edits so
            each reveal threshold tracks the limit independently. See
            ``_apply_reveal_condition_price_tracking``.
        pending_rearm:
            Durable intent written before cancelling a revealed placement.
            Cleared only after matching authenticated terminal truth is
            consumed. An explicit cancel-request rejection retains the intent
            for exact reconciliation. ``return_to_hidden`` defaults to true
            when absent for legacy intents; false keeps terminal local state
            instead of starting another hidden cycle.
            ``reprice_reason=StealthMutationKind.REHIDE.value`` selects manual
            rehide: preserve configured price/conditions and repricing metrics.
            It uses the same cancellation/recovery/acknowledgement path.
        operator_cancel_requested_at:
            Durable project/operator stop time. Unlike exchange CANCELLED,
            this forbids new follow-ups and survives cancellation completion
            or a racing fill. Stored before REST alongside terminal intent.
        reveal_armed_at:
            Start of the current hidden time-delay cycle. Absent for legacy
            and never-rearmed orders, which continue to use ``created_at``.
            Also requires fresh placement IDs on later reveals, even when
            automatic repricing is disabled.
    """
    active_placement_client_order_id: Optional[str]
    active_exchange_order_id: Optional[str]
    active_exchange_price: Optional[float]
    current_logical_limit_price: Optional[float]
    last_reprice_at: str
    next_reprice_at: str
    reprice_reason: str
    reprice_history: List[str]
    last_profitability_block_reason: str
    reveal_condition_price_offsets: Dict[str, float]
    pending_rearm: PendingRearmState
    operator_cancel_requested_at: str
    reveal_armed_at: str


def _required_str(data: Dict[str, Any], key: str, owner: str) -> str:
    """Boundary validator: pull a required string from an API/DB payload.

    Pre-strict-mode, missing keys silently became ``None`` and bound to a
    non-Optional ``str`` field, deferring the failure to the first attribute
    access. Strict typing surfaces this as a real risk; this helper turns it
    into an explicit error at the boundary so the offending payload is in
    the traceback.
    """
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(
            f"{owner}.from_dict: missing required string field {key!r} "
            f"(got {value!r})"
        )
    return value


@dataclass
class Product:
    """Trading product metadata."""
    product_id: str
    product_type: ProductType
    base_increment: str
    quote_increment: str
    price_increment: str
    base_min_size: str = "0"
    trading_disabled: bool = False
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Product':
        """Create Product from API response dict."""
        return cls(
            product_id=_required_str(data, 'product_id', 'Product'),
            product_type=ProductType(str(data.get('product_type', 'SPOT')).upper()),
            base_increment=str(data.get('base_increment', '0')),
            quote_increment=str(data.get('quote_increment', '0')),
            price_increment=str(data.get('price_increment', '0')),
            base_min_size=str(data.get('base_min_size', '0')),
            trading_disabled=bool(data.get('trading_disabled', False)),
        )


@dataclass
class Position:
    """Futures position - contract holdings."""
    product_id: str
    side: str  # 'LONG' or 'SHORT'
    number_of_contracts: str
    current_price: Optional[str] = None
    entry_price: Optional[str] = None
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Position':
        """Create Position from API response dict."""
        return cls(
            product_id=_required_str(data, 'product_id', 'Position'),
            side=_required_str(data, 'side', 'Position'),
            number_of_contracts=str(data.get('number_of_contracts', '0')),
            current_price=data.get('current_price'),
            entry_price=data.get('entry_price'),
        )


@dataclass
class Wallet:
    """Account wallet - currency balance."""
    currency: str
    available_balance: str
    total_balance: str
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    deleted_at: Optional[str] = None
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Wallet':
        """Create Wallet from API response dict."""
        return cls(
            currency=_required_str(data, 'currency', 'Wallet'),
            available_balance=str(data.get('available_balance', '0')),
            total_balance=str(data.get('total_balance', '0')),
            created_at=data.get('created_at'),
            updated_at=data.get('updated_at'),
            deleted_at=data.get('deleted_at'),
        )


@dataclass
class Order:
    """Trading order - spot or futures."""
    client_order_id: str
    product_id: str
    order_side: OrderSide
    status: OrderStatus
    size: float = 0.0
    price: float = 0.0
    filled_size: float = 0.0
    limit_price: Optional[float] = None
    avg_price: Optional[float] = None
    order_id: Optional[str] = None
    product_type: ProductType = ProductType.SPOT
    created_at: Optional[datetime] = None
    custom_metadata: Dict[str, Any] = field(default_factory=dict)
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Order':
        """Create Order from API response dict."""
        from calculation.resolver import safe_float, normalize_product_type

        side_raw = data.get('order_side') or data.get('side')
        if isinstance(side_raw, OrderSide):
            order_side = side_raw
        elif isinstance(side_raw, str):
            order_side = OrderSide(side_raw)
        else:
            raise ValueError(
                f"Order.from_dict: missing or invalid 'order_side'/'side' "
                f"(got {side_raw!r})"
            )
        status_str = str(data.get('status', 'OPEN')).upper()

        return cls(
            client_order_id=_required_str(data, 'client_order_id', 'Order'),
            product_id=_required_str(data, 'product_id', 'Order'),
            order_side=order_side,
            status=OrderStatus(status_str) if status_str in [e.value for e in OrderStatus] else OrderStatus.OPEN,
            size=safe_float(data.get('size'), 0.0),
            price=safe_float(data.get('price'), 0.0),
            filled_size=safe_float(data.get('filled_size'), 0.0),
            limit_price=safe_float(data.get('limit_price'), default=None),
            avg_price=safe_float(data.get('avg_price'), default=None),
            order_id=data.get('order_id'),
            product_type=ProductType(normalize_product_type(data)),
            created_at=data.get('created_at'),
            custom_metadata=data,
        )


@dataclass
class FollowUpOrderTemplate:
    """Template for creating a follow-up order after fill/cancellation."""
    product_id: str
    side: OrderSide
    order_base_size: str
    start_price: str
    order_price_difference: str
    profit_move_pct: float
    mandatory_fee: float = 0.0
    current_contract_count: str = "N/A"
    position_update: Optional[Dict[str, Any]] = None
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dict for API placement."""
        return {
            'product_id': self.product_id,
            'side': self.side.value,
            'order_base_size': self.order_base_size,
            'start_price': self.start_price,
            'order_price_difference': self.order_price_difference,
            'profit_move_pct': self.profit_move_pct,
            'mandatory_fee': self.mandatory_fee,
            'current_contract_count': self.current_contract_count,
            'position_update': self.position_update,
        }


@dataclass
class RevealExecutionPlan:
    """Plan for revealing a stealth order - captures pricing intent and market context.
    
    Encapsulates all information needed to execute a stealth order reveal, including
    what price to submit, why that price was chosen, and current market context.
    Used for:
    - Pre-reveal planning and validation
    - Reveal-time price resolution
    - Post-reveal profitability revalidation
    - Audit trail of reveal decisions
    
    Attributes:
        configured_limit_price: Original limit price from stealth order creation
        submitted_limit_price: Actual limit price that will be submitted to exchange
        reveal_pricing_policy: Policy that determined the price (enum value as string)
        reveal_price_source: How the price was sourced (RevealPriceSource enum value, e.g. ticker_best_ask)
        fallback_used: Whether configured limit was used as fallback (market data unavailable)
        market_source: Source of market data (ticker, snapshot, unavailable)
        market_bid: Best bid price at reveal time
        market_ask: Best ask price at reveal time
        target_movement: Profit target (decimal, e.g. 0.003 for 0.3%) resolved
            from the canonical ``order_parent`` row. Used by the reveal-time
            profitability gate. ``None`` when no target is configured.
        target_movement_type: ``'P'`` (percentage) or ``'A'`` (absolute);
            paired with ``target_movement``. ``None`` when target is missing.
        target_movement_source: Where ``target_movement`` was resolved from
            (e.g. ``'order_parent'``, ``'stealth_order'``, ``'unavailable'``).
            Recorded for audit so silent skips of the profitability gate are
            traceable.
        post_only: Whether the placement must submit with ``post_only=True``.
            Derived from the reveal policy (see
            :meth:`core.enums.RevealPricingPolicy.implies_post_only`):
            ``CONFIGURED_LIMIT`` → ``False`` (taker), ``TOP_OF_BOOK`` and
            ``MIDPOINT`` → ``True`` (maker). Drives both the fee tier used
            in profitability validation (maker vs taker) and the actual
            ``post_only`` flag passed to ``REST_CLIENT.place_limit_order``.
    """
    configured_limit_price: float
    submitted_limit_price: float
    reveal_pricing_policy: str  # RevealPricingPolicy enum value as string
    reveal_price_source: str  # RevealPriceSource enum value as string
    fallback_used: bool
    market_source: Optional[str] = None
    market_bid: Optional[float] = None
    market_ask: Optional[float] = None
    target_movement: Optional[float] = None
    target_movement_type: Optional[str] = None
    target_movement_source: Optional[str] = None
    post_only: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dict for persistence/serialization."""
        return {
            'configured_limit_price': self.configured_limit_price,
            'submitted_limit_price': self.submitted_limit_price,
            'reveal_pricing_policy': self.reveal_pricing_policy,
            'reveal_price_source': self.reveal_price_source,
            'fallback_used': self.fallback_used,
            'market_source': self.market_source,
            'market_bid': self.market_bid,
            'market_ask': self.market_ask,
            'target_movement': self.target_movement,
            'target_movement_type': self.target_movement_type,
            'target_movement_source': self.target_movement_source,
            'post_only': self.post_only,
        }


@dataclass
class StealthMovePlan:
    """Plan for "moving" a REVEALED stealth order — i.e. cancel-and-replace
    on the exchange while keeping the same internal ``stealth_order_id``.

    Coinbase exposes no order-edit endpoint, so a move is implemented as
    cancel + place. This dataclass captures every decision needed to
    execute the move atomically, in the same integrated-by-design shape
    as :class:`RevealExecutionPlan`:

    - **Single source of truth** — built once via
      ``StealthOrderManager.build_stealth_move_plan(...)``.
    - **Composes RevealExecutionPlan** — pricing/policy/market context for
      the *new* placement is delegated to the existing reveal path so
      there is one canonical pricing decision in the system.
    - **Audit-friendly** — every field is persisted alongside the move
      audit row.

    v1 scope (pinned by ``tests/regression/test_stealth_move_revealed.py``):
    - Order must be ``REVEALED`` with ``executed_size == 0`` (no partial
      fills); reject at build time otherwise.
    - Move always resets per-order anchor repricing state and
      ``revealed_orders[]`` history; the new placement starts fresh.
    - Flat hierarchy preserved: ``root_parent_client_order_id`` is
      resolved via :func:`resolve_stealth_chain_root` and reused for the
      new placement's parent linkage.

    Attributes:
        stealth_order_id: Internal id of the stealth order being moved.
            Persisted across the move; the new exchange placement is
            recorded against the same stealth order.
        root_parent_client_order_id: Original parent client_order_id
            (flat hierarchy: never re-parented to a child).
        old_exchange_order_id: Coinbase order id of the placement being
            cancelled. Required for the cancel call.
        old_submitted_price: Limit price of the placement being cancelled,
            captured for the audit snapshot.
        new_configured_limit_price: New target limit price the user is
            moving the order to. Becomes the order's persisted
            ``limit_price`` and the input to the new reveal plan.
        new_target_movement: Optional override of the parent's profit
            target. ``None`` means inherit unchanged.
        new_target_movement_type: ``'P'`` (percent) or ``'A'`` (absolute);
            paired with ``new_target_movement``. ``None`` when no override.
        reveal_plan: The composed :class:`RevealExecutionPlan` describing
            the *new* placement. Drives ``submitted_limit_price`` so we
            never duplicate pricing logic.
        reset_repricing_state: Always ``True`` in v1. Field exists so
            future variants (e.g. preserve-cooldown moves) are explicit.
        reset_reveal_counters: Always ``True`` in v1. Same rationale.
        reason: Why the move was triggered (audit field).
        notes: Optional human-readable note for the audit row.
        market_bid: Best bid at plan-build time (audit snapshot).
        market_ask: Best ask at plan-build time (audit snapshot).
    """

    stealth_order_id: str
    root_parent_client_order_id: str
    old_exchange_order_id: str
    old_submitted_price: float
    new_configured_limit_price: float
    reveal_plan: "RevealExecutionPlan"
    reason: "StealthMoveReason"
    new_target_movement: Optional[float] = None
    new_target_movement_type: Optional[str] = None
    reset_repricing_state: bool = True
    reset_reveal_counters: bool = True
    notes: Optional[str] = None
    market_bid: Optional[float] = None
    market_ask: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        """Serialize for persistence in the move audit row."""
        return {
            'stealth_order_id': self.stealth_order_id,
            'root_parent_client_order_id': self.root_parent_client_order_id,
            'old_exchange_order_id': self.old_exchange_order_id,
            'old_submitted_price': self.old_submitted_price,
            'new_configured_limit_price': self.new_configured_limit_price,
            'new_target_movement': self.new_target_movement,
            'new_target_movement_type': self.new_target_movement_type,
            'reveal_plan': self.reveal_plan.to_dict() if self.reveal_plan else None,
            'reset_repricing_state': self.reset_repricing_state,
            'reset_reveal_counters': self.reset_reveal_counters,
            'reason': self.reason.value if self.reason is not None else None,
            'notes': self.notes,
            'market_bid': self.market_bid,
            'market_ask': self.market_ask,
        }


@dataclass
class StealthMoveResult:
    """Outcome of a successful :meth:`StealthOrderManager.execute_stealth_move`.

    Both ids are returned — internal (``new_placement_client_order_id``)
    AND exchange (``new_exchange_order_id``) — because:

    - The internal id is what every downstream system uses to track the
      placement (per AGENTS.md: ``client_order_id`` for internal tracking).
    - The exchange id is what the operator types into the Coinbase UI to
      look up the live order, and what the WS payload surfaces inline so
      the dashboard doesn't need to round-trip through the audit table.

    Returning a structured result instead of a bare string also makes
    future additions (submitted_price, status snapshot, ...) backwards
    compatible without breaking call-site signatures.
    """

    new_placement_client_order_id: str
    new_exchange_order_id: Optional[str]
    new_submitted_price: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            'new_placement_client_order_id': self.new_placement_client_order_id,
            'new_exchange_order_id': self.new_exchange_order_id,
            'new_submitted_price': self.new_submitted_price,
        }


@dataclass
class RepricingPolicy:
    """Anchor-repricing policy for a stealth order.

    Single source of truth for every field stored in
    ``stealth_orders.anchor_repricing_policy_json``. Built once via
    :meth:`from_dict` (the canonical normalizer) and consumed at every read
    site via attribute access — no more ``policy.get("x")`` magic-string
    duplication scattered across the manager and the dashboard.

    On-disk shape is preserved by :meth:`to_dict`: enum fields serialize as
    their string ``.value`` so existing JSONB rows load without migration.

    Build helpers:
    - ``from_dict(raw)`` — normalize a raw dict (clamps, default fill-in,
      enum coercion). Disabled policy returns a minimal ``enabled=False``
      instance.
    - ``coerce(policy_or_dict)`` — accept either a dict or an existing
      ``RepricingPolicy`` and return a ``RepricingPolicy``. Used by every
      internal helper so callers don't have to wrap.

    Behavior helpers (encapsulate per-site decisions so the rule lives
    here, not at every caller):
    - ``compute_distance_bands(side, reference_price)``
    - ``clamp_to_step(current_price, desired_price)``
    - ``should_reprice_revealed`` (property)
    - ``post_only`` (property)

    Defaults match the historical behavior of
    ``StealthOrderManager._normalize_anchor_repricing_policy`` and are
    pinned by tests in ``tests/integration/test_anchor_repricing_phase2.py``
    and ``tests/regression/test_repricing_policy.py``.
    """

    enabled: bool = False
    reference_price_source: RepricingReferenceSource = RepricingReferenceSource.MIDPOINT
    distance_type: RepricingDistanceType = RepricingDistanceType.PERCENT
    target_distance: float = 0.0
    max_distance: float = 0.0
    update_mode: RepricingUpdateMode = RepricingUpdateMode.ADAPTIVE
    fixed_interval_seconds: int = 60
    allow_revealed_reprice: bool = True
    min_price_change: float = 0.01
    hysteresis_bps: float = 5.0
    min_reprice_interval_seconds: int = 30
    max_reprices_per_hour: int = 20
    post_only_required: bool = True
    converge_to_target: bool = True
    inherit_to_follow_ups: bool = True
    slide_mode: bool = False
    max_step_per_reprice: float = 0.0
    # Phase 2 guardrails
    volatility_sensitivity: float = 1.0
    max_reprice_window_seconds: int = 600
    require_minimum_volume: float = 0.0
    enable_spread_monitoring: bool = False
    max_spread_bps: float = 50.0

    # ---- post-fill follow-up fingerprint-hiding ----
    # Always RETREAT direction (away from the price that just got hit /
    # away from the price the caller would otherwise post at). Always
    # PERCENT-based (scale-invariant fingerprint regardless of the
    # product's price magnitude).
    #
    # Defaults are non-zero (opt-OUT, not opt-in): every follow-up gets a
    # small retreat so the fill -> follow-up correlation isn't an exact
    # multiple of ``target_movement``. Set to 0.0 to disable.
    #
    # The goal is fingerprint-hiding (reaction-magnitude signal), NOT
    # inventory-hiding. The fact that a follow-up exists already discloses
    # inventory; this just blurs how predictable your post-fill price is.
    follow_up_retreat_distance: float = 0.0005  # 5 bps default
    follow_up_retreat_jitter:   float = 0.5     # +/-50% of distance

    # ---- builders ----

    @classmethod
    def disabled(cls) -> 'RepricingPolicy':
        """Canonical \"no repricing\" instance. Equivalent to ``{\"enabled\": False}``."""
        return cls(enabled=False)

    @classmethod
    def validate_storage_input(cls, raw: Any) -> None:
        """Validate a caller-supplied policy before normalizing it for storage.

        This is intentionally stricter than :meth:`from_dict`. Hydration must
        remain tolerant of legacy rows, but a new order must not silently turn
        an unknown absolute/percentage selector into ``PERCENT``. Missing
        fields remain valid and receive the same documented defaults as before.

        Raises:
            ValueError: If the enabled raw policy has an invalid distance type,
                a supplied non-finite numeric value, a negative unit-bearing
                value, or ``max_distance < target_distance``.
        """
        if raw is None:
            return
        if not isinstance(raw, Mapping):
            raise ValueError("policy must be an object")
        if not bool(raw.get('enabled')):
            return

        distance_type_raw = raw.get('distance_type')
        if distance_type_raw not in (None, ''):
            normalized_distance_type = str(distance_type_raw).strip().upper()
            try:
                RepricingDistanceType(normalized_distance_type)
            except ValueError as exc:
                raise ValueError(
                    "distance_type must be 'P' (percentage) or 'A' (absolute)"
                ) from exc

        numeric_fields = (
            'target_distance',
            'max_distance',
            'fixed_interval_seconds',
            'min_price_change',
            'hysteresis_bps',
            'min_reprice_interval_seconds',
            'max_reprices_per_hour',
            'max_step_per_reprice',
            'volatility_sensitivity',
            'max_reprice_window_seconds',
            'require_minimum_volume',
            'max_spread_bps',
            'follow_up_retreat_distance',
            'follow_up_retreat_jitter',
        )
        parsed: Dict[str, float] = {}
        for field_name in numeric_fields:
            value = raw.get(field_name)
            if value in (None, ''):
                continue
            try:
                parsed_value = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{field_name} must be a finite number") from exc
            if not math.isfinite(parsed_value):
                raise ValueError(f"{field_name} must be a finite number")
            parsed[field_name] = parsed_value

        nonnegative_fields = (
            'target_distance',
            'max_distance',
            'min_price_change',
            'hysteresis_bps',
            'max_step_per_reprice',
            'follow_up_retreat_distance',
        )
        for field_name in nonnegative_fields:
            if parsed.get(field_name, 0.0) < 0:
                raise ValueError(f"{field_name} must be zero or greater")

        target_distance = parsed.get('target_distance', 0.0)
        max_distance = parsed.get('max_distance', target_distance)
        if max_distance < target_distance:
            raise ValueError(
                "max_distance must be greater than or equal to target_distance"
            )

    @classmethod
    def from_dict(cls, raw: Optional[Dict[str, Any]]) -> 'RepricingPolicy':
        """Field-by-field normalizer for an arbitrary dict.

        Lenient: missing fields fall back to documented defaults; only the
        ``enabled`` flag short-circuits to a fully-disabled instance. The
        "meaningless config" gate (e.g. ``target_distance <= 0`` → disable)
        belongs to the *storage* path — see
        :meth:`StealthOrderManager._normalize_anchor_repricing_policy` —
        because consumers that read already-stored policies shouldn't have
        their config silently collapsed by a re-read.
        """
        from calculation.formatter import safe_float

        policy = dict(raw or {})
        if not bool(policy.get('enabled')):
            return cls.disabled()

        # Reference source (enum, fallback to MIDPOINT)
        ref_raw = str(
            policy.get('reference_price_source')
            or RepricingReferenceSource.MIDPOINT.value
        ).strip().lower()
        try:
            reference_price_source = RepricingReferenceSource(ref_raw)
        except ValueError:
            reference_price_source = RepricingReferenceSource.MIDPOINT

        # Distance type (enum, fallback to PERCENT)
        dist_raw = str(
            policy.get('distance_type') or RepricingDistanceType.PERCENT.value
        ).strip().upper()
        try:
            distance_type = RepricingDistanceType(dist_raw)
        except ValueError:
            distance_type = RepricingDistanceType.PERCENT

        # Distances. Note: ``target_distance`` may be 0 here — the gate that
        # collapses such a policy to ``disabled`` lives in the storage path,
        # not here, so consumers that pass partial dicts (e.g. tests
        # exercising a single guardrail) keep all the field overrides they
        # set.
        target_distance = max(safe_float(policy.get('target_distance'), default=0.0), 0.0)
        max_distance = safe_float(policy.get('max_distance'), default=target_distance)
        if max_distance < target_distance:
            max_distance = target_distance

        # Update mode (enum, fallback to ADAPTIVE)
        mode_raw = str(
            policy.get('update_mode') or RepricingUpdateMode.ADAPTIVE.value
        ).strip().lower()
        try:
            update_mode = RepricingUpdateMode(mode_raw)
        except ValueError:
            update_mode = RepricingUpdateMode.ADAPTIVE

        fixed_interval_seconds = int(
            safe_float(policy.get('fixed_interval_seconds'), default=60.0)
        )
        if fixed_interval_seconds <= 0:
            fixed_interval_seconds = 60

        min_price_change = max(
            safe_float(policy.get('min_price_change'), default=0.01), 0.0
        )
        hysteresis_bps = max(
            safe_float(policy.get('hysteresis_bps'), default=5.0), 0.0
        )

        # Slide-mode coupling: sub-tick gates would suppress slide steps,
        # so force them to zero when slide mode is active. Pacing is
        # controlled by the throttles instead.
        slide_mode = bool(policy.get('slide_mode', False))
        max_step_per_reprice = max(
            safe_float(policy.get('max_step_per_reprice'), default=0.0), 0.0
        )
        if slide_mode and max_step_per_reprice > 0:
            min_price_change = 0.0
            hysteresis_bps = 0.0

        min_reprice_interval_seconds = max(
            int(safe_float(policy.get('min_reprice_interval_seconds'), default=30.0)),
            0,
        )
        max_reprices_per_hour = max(
            int(safe_float(policy.get('max_reprices_per_hour'), default=20.0)),
            1,
        )

        # Phase 2 guardrails
        volatility_sensitivity = max(
            min(safe_float(policy.get('volatility_sensitivity'), default=1.0), 2.0),
            0.1,
        )
        max_reprice_window_seconds = max(
            int(safe_float(policy.get('max_reprice_window_seconds'), default=600.0)),
            min_reprice_interval_seconds,
        )
        require_minimum_volume = max(
            safe_float(policy.get('require_minimum_volume'), default=0.0), 0.0
        )
        enable_spread_monitoring = bool(policy.get('enable_spread_monitoring', False))
        max_spread_bps = max(
            safe_float(policy.get('max_spread_bps'), default=50.0), 0.0
        )

        # Follow-up retreat (fingerprint-hiding). Both clamped to >= 0;
        # jitter additionally clamped to <= 1.0 so the effective step
        # cannot flip sign and become a chase. Defaults match the
        # dataclass defaults (opt-out: 5bps / 0.5 jitter) so loading a
        # legacy policy that omits these fields gets the new behavior.
        follow_up_retreat_distance = max(
            safe_float(policy.get('follow_up_retreat_distance'), default=0.0005), 0.0
        )
        follow_up_retreat_jitter = max(
            min(safe_float(policy.get('follow_up_retreat_jitter'), default=0.5), 1.0),
            0.0,
        )

        return cls(
            enabled=True,
            reference_price_source=reference_price_source,
            distance_type=distance_type,
            target_distance=target_distance,
            max_distance=max_distance,
            update_mode=update_mode,
            fixed_interval_seconds=fixed_interval_seconds,
            allow_revealed_reprice=bool(policy.get('allow_revealed_reprice', True)),
            min_price_change=min_price_change,
            hysteresis_bps=hysteresis_bps,
            min_reprice_interval_seconds=min_reprice_interval_seconds,
            max_reprices_per_hour=max_reprices_per_hour,
            post_only_required=bool(policy.get('post_only_required', True)),
            converge_to_target=bool(policy.get('converge_to_target', True)),
            inherit_to_follow_ups=bool(policy.get('inherit_to_follow_ups', True)),
            slide_mode=slide_mode,
            max_step_per_reprice=max_step_per_reprice,
            volatility_sensitivity=volatility_sensitivity,
            max_reprice_window_seconds=max_reprice_window_seconds,
            require_minimum_volume=require_minimum_volume,
            enable_spread_monitoring=enable_spread_monitoring,
            max_spread_bps=max_spread_bps,
            follow_up_retreat_distance=follow_up_retreat_distance,
            follow_up_retreat_jitter=follow_up_retreat_jitter,
        )

    @classmethod
    def coerce(cls, value: Any) -> 'RepricingPolicy':
        """Accept a dict, ``None``, or an existing ``RepricingPolicy``.

        Lets internal helpers be called from both refactored sites and
        legacy dict callers (incl. tests) without forcing wrapping at every
        call site.
        """
        if isinstance(value, cls):
            return value
        return cls.from_dict(value if isinstance(value, dict) else None)

    # ---- serialization ----

    def to_dict(self) -> Dict[str, Any]:
        """JSONB-compatible dict; preserves the historical on-disk shape.

        Disabled policies serialize to ``{\"enabled\": False}`` only —
        matches what the previous normalizer wrote so persistence is a
        bit-for-bit no-op.
        """
        if not self.enabled:
            return {'enabled': False}
        return {
            'enabled': True,
            'reference_price_source': self.reference_price_source.value,
            'distance_type': self.distance_type.value,
            'target_distance': self.target_distance,
            'max_distance': self.max_distance,
            'update_mode': self.update_mode.value,
            'fixed_interval_seconds': self.fixed_interval_seconds,
            'allow_revealed_reprice': self.allow_revealed_reprice,
            'min_price_change': self.min_price_change,
            'hysteresis_bps': self.hysteresis_bps,
            'min_reprice_interval_seconds': self.min_reprice_interval_seconds,
            'max_reprices_per_hour': self.max_reprices_per_hour,
            'post_only_required': self.post_only_required,
            'converge_to_target': self.converge_to_target,
            'inherit_to_follow_ups': self.inherit_to_follow_ups,
            'slide_mode': self.slide_mode,
            'max_step_per_reprice': self.max_step_per_reprice,
            'volatility_sensitivity': self.volatility_sensitivity,
            'max_reprice_window_seconds': self.max_reprice_window_seconds,
            'require_minimum_volume': self.require_minimum_volume,
            'enable_spread_monitoring': self.enable_spread_monitoring,
            'max_spread_bps': self.max_spread_bps,
            'follow_up_retreat_distance': self.follow_up_retreat_distance,
            'follow_up_retreat_jitter': self.follow_up_retreat_jitter,
        }

    # ---- behavior helpers ----

    def compute_distance_bands(
        self, side: str, reference_price: float
    ) -> Dict[str, float]:
        """Resolve target/max prices around ``reference_price`` for ``side``.

        Encapsulates the percent-vs-absolute branch so callers don't have
        to inspect ``distance_type`` themselves.
        """
        if self.distance_type is RepricingDistanceType.ABSOLUTE:
            target = self.target_distance
            maximum = self.max_distance
        else:
            target = reference_price * self.target_distance
            maximum = reference_price * self.max_distance

        normalized_side = str(side or '').upper()
        if normalized_side == OrderSide.BUY.value:
            target_price = reference_price - target
            max_boundary_price = reference_price - maximum
        else:
            target_price = reference_price + target
            max_boundary_price = reference_price + maximum
        return {
            'target_price': float(target_price),
            'max_boundary_price': float(max_boundary_price),
            'target_distance_amount': float(target),
            'max_distance_amount': float(maximum),
        }

    def clamp_to_step(
        self, current_price: float, desired_price: float
    ) -> tuple[float, bool]:
        """Cap a reprice to ``max_step_per_reprice`` when slide mode is on.

        Returns ``(price, clamped)`` where ``clamped`` is True if the move
        was reduced. No-op when slide mode is off or step is non-positive.
        """
        if not self.slide_mode or self.max_step_per_reprice <= 0:
            return float(desired_price), False
        delta = float(desired_price) - float(current_price)
        if abs(delta) <= self.max_step_per_reprice:
            return float(desired_price), False
        direction = 1.0 if delta > 0 else -1.0
        return float(current_price) + direction * float(self.max_step_per_reprice), True

    def compute_follow_up_price(
        self,
        *,
        anchor_price: float,
        side: str,
        follow_up_client_order_id: str,
    ) -> float:
        """Resolve the price for a post-fill follow-up order.

        ``anchor_price`` is the price the caller would otherwise post at
        (typically already derived upstream from
        ``fill_price + target_movement``). RETREAT moves it slightly in
        the patient direction: BUY -> lower bid, SELL -> higher offer.
        The point is to break the exact-multiple-of-target_movement
        fingerprint that a counterparty could otherwise lock onto.

        Always percent-based (scale-invariant). Always retreat (never
        chase — chase is the loud option and is not configurable).

        Jitter is DETERMINISTIC from ``follow_up_client_order_id`` (sha256
        derived, same approach as ``calculation/price_camouflage.py``):
        replayable for audit, no float-RNG in money paths. Effective
        retreat lands in ``[d * (1 - jitter), d * (1 + jitter)]``.

        Returns ``anchor_price`` unchanged when
        ``follow_up_retreat_distance`` is 0 — the documented opt-out path.

        NOTE: this method does NOT tick-align the result. The caller
        (typically the follow-up creation path) must run the price
        through ``calculation.formatter.quantize_to_increment`` with the
        product's ``price_increment`` before placement.
        """
        # A disabled policy is fully inert: no anchor repricing AND no
        # retreat. The defaults on the dataclass are the enabled-policy values
        # that take effect once a policy is enabled and omits the retreat
        # fields; they are NOT meant to leak into a fully-disabled policy.
        if not self.enabled:
            return float(anchor_price)
        if self.follow_up_retreat_distance <= 0:
            return float(anchor_price)

        # Deterministic jitter in [-1, +1] from the follow-up's coid.
        # Keeps audit-replayable and never injects RNG into pricing.
        jitter_fraction = 0.0
        if self.follow_up_retreat_jitter > 0 and follow_up_client_order_id:
            import hashlib

            digest = hashlib.sha256(
                follow_up_client_order_id.encode('utf-8')
            ).digest()
            # Use 8 bytes -> uint64 -> [0, 1) -> [-1, +1)
            raw = int.from_bytes(digest[:8], 'big') / float(1 << 64)
            unit = (raw * 2.0) - 1.0
            jitter_fraction = unit * self.follow_up_retreat_jitter

        # Effective retreat fraction. Clamp >= 0 as a belt-and-suspenders
        # check so jitter can never flip retreat into chase even if
        # ``follow_up_retreat_jitter`` somehow exceeded 1.0 at runtime.
        effective_distance = max(
            self.follow_up_retreat_distance * (1.0 + jitter_fraction),
            0.0,
        )
        retreat_amount = float(anchor_price) * effective_distance

        normalized_side = str(side or '').upper()
        if normalized_side == OrderSide.BUY.value:
            # Buying: retreat means post LOWER than the anchor.
            return float(anchor_price) - retreat_amount
        # Selling (or unknown): retreat means post HIGHER than the anchor.
        return float(anchor_price) + retreat_amount

    @property
    def should_reprice_revealed(self) -> bool:
        """True iff repricing applies to already-revealed orders."""
        return self.enabled and self.allow_revealed_reprice

    @property
    def is_fixed_interval(self) -> bool:
        return self.update_mode is RepricingUpdateMode.FIXED
