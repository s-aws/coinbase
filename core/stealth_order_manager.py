"""StealthOrderManager - unified order creation and reveal lifecycle control.

This module is the authoritative order creation path for both immediate and
condition-based execution. Orders are persisted, tracked in memory, evaluated
against reveal conditions, and then submitted as exchange limit orders.

Current feature set:
- Unified create_stealth_order() flow for parent and child/follow-up orders.
- Reveal condition support via evaluator factory:
    - time_delay (including immediate delay_seconds=0)
    - price threshold conditions
    - other evaluators provided by business.stealth_condition_evaluator
- Condition state tracking (first met, confirmed, status transitions).
- Adaptive slice sizing with per-order sizing strategy metadata.
- Pre/post submission hook pipeline for policy enforcement and enrichment.
- In-memory cache plus database persistence for restart resilience.
- Parent-child integration through order_parent table writes.
- O(1) revealed-order reverse lookup with _placed_order_index.

Critical ID semantics:
- stealth_order_id is used as client_order_id for internal lifecycle linkage.
- revealed_orders keeps both client_order_id and exchange order_id context.
- Internal lookups and follow-up orchestration should key off client_order_id.

Extension points:
- Add or customize reveal types in business.stealth_condition_evaluator.
- Register order_placement_hooks for pre-submission validation or post-submit
    side effects.
- Extend sizing_strategy handling for advanced execution profiles.

Example: immediate reveal order
    >>> order_id = manager.create_stealth_order(
    ...     product_id='BTC-USDC',
    ...     side='BUY',
    ...     total_size=0.25,
    ...     limit_price=42000.0,
    ...     reveal_condition={'type': 'time_delay', 'delay_seconds': 0},
    ... )

Example: price-triggered reveal order
    >>> order_id = manager.create_stealth_order(
    ...     product_id='BTC-USDC',
    ...     side='SELL',
    ...     total_size=0.25,
    ...     limit_price=42500.0,
    ...     reveal_condition={
    ...         'type': 'price_threshold',
    ...         'price_threshold': 42400.0,
    ...         'direction': 'above',
    ...         'hold_duration_seconds': 2,
    ...     },
    ...     follow_up_reveal_direction='opposite',
    ... )

Example: evaluate and reveal from scheduler loop
    >>> should_reveal, reason = manager.should_trigger_reveal(order_id)
    >>> if should_reveal:
    ...     client_order_id = manager.reveal_order_slice(order_id)
    ...     assert isinstance(client_order_id, str)
"""


import uuid
import json
import math
import time
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from threading import RLock
from typing import Callable, Dict, Any, Iterable, Iterator, Mapping, Optional, Protocol, Tuple, List

from calculation.formatter import safe_bid_ask_spread, safe_float
from calculation.price_validation import normalize_price_for_product
from business.cancellation_response import classify_cancel_response
from business.placement_response import classify_placement_response
from core.constants import DEFAULT_MAX_ORDER_REPLACEMENT
from core.enums import (
    CancelRequestOutcome,
    Direction,
    ExecutionReconciliationReason,
    FollowUpRevealDirection,
    TerminalFollowUpDecision,
    OrderPlacementOutcome,
    OrderSide,
    OrderStatus,
    PriceRoundingPolicy,
    RepricingReferenceSource,
    RevealConditionType,
    RevealPricingPolicy,
    RevealPriceSource,
    StealthLifecycleEvent,
    StealthMutationKind,
    StealthOrderStatus,
    StealthPlacementAttemptKind,
    TargetMovementType,
)
from core.exceptions import (
    OrderCreationError,
    RevealPricingError,
    RevealConditionEvaluationError,
    RevealOrderSliceError,
    StealthOrderNotFoundError,
    StealthOrderPersistenceError,
)
from core.execution_ports import (
    NO_OP_ORDER_PLACEMENT_HOOKS,
    OrderPlacementHooks,
    StealthOrderPersistence,
    StealthParentPersistence,
    StealthPlacementPersistence,
    TerminalFollowUpPersistence,
)
from business.stealth_condition_evaluator import get_evaluator
from core.models import (
    MarketData,
    PendingRearmState,
    RepricingPolicy,
    RepricingState,
    StealthAcceptedPlacementState,
    StealthLifecycleTransition,
    StealthOrderStateSnapshot,
    StealthPlacementAttemptIntent,
    TerminalFollowUpChildIntent,
    TerminalFollowUpCommitResult,
    TerminalFollowUpOrigin,
    stealth_placement_lifecycle_event_id,
)
from core.runtime_controller import INFLIGHT_REST_PLACE, get_runtime_controller
from logging_service import get_logger


# ---------------------------------------------------------------------------
# Reveal-condition price-tracking helpers
# ---------------------------------------------------------------------------
# Per condition type, the JSON keys that represent ABSOLUTE price levels and
# therefore should track 1:1 with ``order["limit_price"]`` whenever anchor
# repricing moves the limit. Spread / ratio / time-delay fields are
# intentionally absent — they are not absolute prices.
_REVEAL_CONDITION_PRICE_FIELDS_BY_TYPE: Dict[str, Tuple[str, ...]] = {
    RevealConditionType.PRICE_THRESHOLD.value: ("price_threshold",),
    RevealConditionType.CUMULATIVE_VOLUME.value: ("price_level",),
}


class StealthRestClient(Protocol):
    """Exchange capabilities required by the stealth lifecycle owner."""

    def cancel_orders(self, *, order_ids: list[str]) -> Any: ...

    def place_limit_order(self, **kwargs) -> Any: ...

# A follow-up condition is an execution-specific materialization of its root
# strategy, not a new strategy definition.  Persist the minimum derivation
# context inside the existing condition JSON so a later root-threshold edit can
# immediately recompute hidden descendants without introducing another table or
# violating the flat parent/child hierarchy.
_FOLLOW_UP_REVEAL_DERIVATION_KEY = "_follow_up_reveal_derivation"
_DERIVATION_BASIS_TARGET_KEY = "basis_target_price"
_DERIVATION_GENERATION_KEY = "generation"


def _parse_json_container(value: Any, default: Any) -> Any:
    """Decode a JSON field while preserving its expected container type."""
    if value is None:
        return default
    parsed = value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError, json.JSONDecodeError):
            return default
    return parsed if isinstance(parsed, type(default)) else default


def _parse_revealed_orders(value: Any) -> List[Dict[str, Any]]:
    """Decode persisted reveal history and require JSON-object entries."""

    if value is None:
        return []
    parsed = value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            raise StealthOrderPersistenceError(
                "Persisted revealed_orders is not valid JSON"
            ) from error
    if not isinstance(parsed, list):
        raise StealthOrderPersistenceError(
            "Persisted revealed_orders must be a JSON array"
        )

    revealed_orders: List[Dict[str, Any]] = []
    for index, event in enumerate(parsed):
        if not isinstance(event, Mapping):
            raise StealthOrderPersistenceError(
                "Persisted revealed_orders entry "
                f"{index} must be a JSON object"
            )
        revealed_orders.append(dict(event))
    return revealed_orders


def _iter_reveal_condition_price_fields(
    condition: Any,
    path_prefix: str = "",
) -> Iterator[Tuple[Dict[str, Any], str, str]]:
    """Yield ``(parent_dict, key, path)`` for absolute prices in a condition tree.

    Recurses into ``COMPOSITE`` conditions via the ``conditions`` list. Order
    types with no absolute price field (TIME_DELAY, SPREAD, PRODUCT_RATIO)
    yield nothing. Non-numeric values are skipped. Paths distinguish fields
    in composite children; root paths retain the legacy field-only keys.
    """
    if not isinstance(condition, dict):
        return
    cond_type = str(condition.get("type") or "").lower()
    for field in _REVEAL_CONDITION_PRICE_FIELDS_BY_TYPE.get(cond_type, ()):
        if isinstance(condition.get(field), (int, float)):
            yield condition, field, f"{path_prefix}{field}"
    for index, sub in enumerate(condition.get("conditions") or ()):
        yield from _iter_reveal_condition_price_fields(
            sub, f"{path_prefix}conditions.{index}."
        )


def resolve_stealth_chain_root(stealth_order: Dict[str, Any]) -> str:
    """Return the chain-ROOT client_order_id for a stealth order.

    Flat hierarchy rule (``agent.md``): every child links to the original root,
    never to an intermediate slice. There are NO grandchildren in either the
    in-memory orderbook or the ``order_parent`` table.

    A stealth order is itself the root when ``parent_order_id`` is None.
    A follow-up stealth order carries ``parent_order_id`` pointing at the root
    set up by ``create_stealth_order`` — which is what every placement uuid,
    every ``insert_order_parent`` row, and every ``register_child_order`` call
    must use as the parent.

    This is the SINGLE source of truth for that resolution. Any code that needs
    the root of a stealth chain MUST call this function instead of open-coding
    ``stealth.get("parent_order_id") or stealth["stealth_order_id"]``.
    ``tests/regression/test_flat_hierarchy_stealth_placement.py`` guards
    against callers inlining the resolver.

    Raises:
        KeyError: if ``stealth_order["stealth_order_id"]`` is missing — that
            indicates a malformed dict and should fail loudly at the boundary.
    """

    return stealth_order.get("parent_order_id") or stealth_order["stealth_order_id"]


class StealthOrderManager:
    """Unified order creation manager with condition-driven reveal lifecycle.

    All parent and follow-up orders are created through this class and begin in
    hidden/pending lifecycle states until reveal conditions are satisfied.

    Runtime responsibilities:
    - Persist order intent and lifecycle metadata.
    - Evaluate reveal conditions via evaluator factory.
    - Submit revealed slices to exchange through placement flow.
    - Track revealed/remaining/executed quantities.
    - Maintain parent-child linkage metadata for downstream order engine logic.
    - Expose hook points for pre/post order placement business rules.

    Integration guidance:
    - Use this manager to create both immediate and delayed orders.
    - Prefer client_order_id (stealth_order_id) for internal orchestration.
    - Add new reveal behaviors by extending evaluator types, not by branching
        parallel creation paths.

    Example: extending evaluator types
        >>> # In business/stealth_condition_evaluator.py
        >>> class LiquidityWallEvaluator(ConditionEvaluator):
        ...     def evaluate(self, market_data, condition_config, order_data):
        ...         wall_size = condition_config.get('wall_size', 0)
        ...         bid_size = market_data.get('best_bid_size', 0)
        ...         return (bid_size >= wall_size, f'bid_size={bid_size}, wall_size={wall_size}')
        >>>
        >>> # Register in get_evaluator()
        >>> # evaluators['liquidity_wall'] = LiquidityWallEvaluator
        >>>
        >>> # Then use the new condition type when creating an order
        >>> order_id = manager.create_stealth_order(
        ...     product_id='BTC-USDC',
        ...     side='BUY',
        ...     total_size=0.5,
        ...     limit_price=42000.0,
        ...     reveal_condition={
        ...         'type': 'liquidity_wall',
        ...         'wall_size': 25.0,
        ...     },
        ... )
    """
    
    def __init__(
        self,
        *,
        stealth_order_persistence: StealthOrderPersistence,
        stealth_parent_persistence: StealthParentPersistence,
        stealth_placement_persistence: StealthPlacementPersistence,
        terminal_follow_up_persistence: TerminalFollowUpPersistence,
        log_callback=None,
        order_placement_hooks: Optional[OrderPlacementHooks] = None,
        profit_validator=None,
        rest_client: Optional[StealthRestClient] = None,
        product_metadata_reader: Optional[
            Callable[[str], Mapping[str, Any]]
        ] = None,
    ):
        """
        Initialize StealthOrderManager.
        
        Args:
            stealth_order_persistence: Authoritative stealth-state and audit storage.
            stealth_parent_persistence: Flat parent/placement row storage.
            stealth_placement_persistence: Atomic placement-attempt journal.
            terminal_follow_up_persistence: Atomic terminal-child persistence.
            log_callback: Optional logging callback (log_type, message). Defaults to proper logging_service.
            order_placement_hooks: Ordered pre/post submission hooks.
            profit_validator: Optional ProfitValidator for reveal-time profitability revalidation.
        """
        self._stealth_order_persistence = stealth_order_persistence
        self._stealth_parent_persistence = stealth_parent_persistence
        self._stealth_placement_persistence = stealth_placement_persistence
        self._terminal_follow_up_persistence = terminal_follow_up_persistence
        self.logger = get_logger("StealthOrderManager")
        self.log_callback = log_callback or self._default_log
        self.in_memory_orders = {}  # For caching/quick access
        self._creation_lock = RLock()
        # Protect only structural access to ``in_memory_orders``.  This lock is
        # deliberately separate from the creation transaction lock so a slow
        # database write cannot stall every websocket condition decision.
        self._orders_cache_lock = RLock()
        # Market snapshots are published by the ticker worker and consumed by
        # the stealth decision thread.  Keep this lock independent from
        # ``_creation_lock`` so a market publication never waits on database
        # persistence performed during order creation.
        self._market_cache_lock = RLock()
        self._market_cache: Dict[str, MarketData] = {}  # product_id -> latest market snapshot
        self._placed_order_index = {}  # Index: placed_order_id -> stealth_order (O(1) lookup)
        # ``load_all_active_orders_from_db`` keeps its integer return
        # for callers, while this flag lets startup distinguish an empty table
        # from a failed or partial hydration.
        self._last_hydration_complete = False
        # Optional bridge-owned callback.  It is invoked only after a local
        # order mutation has been persisted successfully, allowing the
        # disposable scheduler heap to invalidate/rebuild derived deadlines
        # without becoming another source of lifecycle truth.
        self._schedule_invalidation_callback: Optional[Callable[[str], None]] = None
        self.profit_validator = profit_validator
        self.rest_client = rest_client
        self._product_metadata_reader = product_metadata_reader
        # Throttle map for the "reveal returned size=0" diagnostic. Keyed
        # by stealth_order_id, value is the unix-timestamp of the last
        # emitted log line. See ``_maybe_log_no_slice``.
        self._no_slice_log_emitted_at: Dict[str, float] = {}
        
        # The canonical runtime injects both adapters from ``main.py``.
        # Isolated managers default to explicit no-op capabilities without
        # reaching into process-global integration state.
        self.order_placement_hooks = (
            order_placement_hooks
            if order_placement_hooks is not None
            else NO_OP_ORDER_PLACEMENT_HOOKS
        )
        # Mutation claim ledger.  Serialises in-flight mutations against
        # a single stealth order so the manual "move REVEALED" path and
        # the ticker-driven anchor reprice loop cannot both cancel /
        # replace the same exchange order at the same time.  Keyed on
        # :class:`core.enums.StealthMutationKind` (MOVE / REPRICE).
        # Stealth mutations are repeatable, so callers must use
        # :meth:`release_mutation` in both success and failure paths;
        # there is no terminal ``done`` state and intentionally no
        # ``complete_mutation`` method.
        from core.enums import StealthMutationKind
        from core.orderbook import ClaimLedger

        self._mutation_claims = ClaimLedger(StealthMutationKind)

        # Ensure database schema is up to date with all migrations
        self._ensure_schema_migrations()

    def get_product_metadata(self, product_id: str) -> dict[str, Any]:
        """Return a detached product-metadata snapshot for ``product_id``."""

        if self._product_metadata_reader is None:
            return {}
        return dict(self._product_metadata_reader(product_id) or {})

    # Compatibility delegate for internal call sites that predate the public
    # detached metadata reader.
    def _get_product_metadata(self, product_id: str) -> dict[str, Any]:
        return self.get_product_metadata(product_id)

    def _require_rest_client(self) -> StealthRestClient:
        if self.rest_client is None:
            raise RuntimeError("StealthOrderManager REST client is not configured")
        return self.rest_client
    
    def _ensure_schema_migrations(self):
        """Ensure stealth_orders table has all required columns including recent migrations.
        
        This runs the migration that adds anchor_repricing_policy_json and other new columns
        if they don't already exist. Safe to call multiple times (uses IF NOT EXISTS).
        """
        try:
            self._stealth_order_persistence.ensure_stealth_order_storage()
            self.logger.debug("✓ Stealth order schema migration completed")
        except Exception as e:
            self.logger.warning(f"✗ Failed to run schema migration: {type(e).__name__}: {e}")
    
    def _default_log(self, log_type: str, message: str):
        """Log using proper logging_service with timestamps."""
        if isinstance(message, (dict, list)):
            message = json.dumps(message, sort_keys=True, default=str)
        
        log_type_lower = log_type.lower()
        if log_type_lower in ('debug',):
            self.logger.debug(message)
        elif log_type_lower in ('info',):
            self.logger.info(message)
        elif log_type_lower in ('warning',):
            self.logger.warning(message)
        elif log_type_lower in ('error',):
            self.logger.error(message)
        else:
            self.logger.info(message)

    def _get_creation_lock(self) -> Any:
        """Return the creation/strategy transaction lock, lazily for recovery."""

        lock = getattr(self, "_creation_lock", None)
        if lock is None:
            lock = RLock()
            self._creation_lock = lock
        return lock

    # ------------------------------------------------------------------
    # Scheduler integration and market snapshot ownership
    # ------------------------------------------------------------------

    def set_schedule_invalidation_callback(
        self,
        callback: Optional[Callable[[str], None]],
    ) -> None:
        """Register the bridge callback for persisted order-state changes.

        The manager remains authoritative for lifecycle state.  The callback
        carries only the logical stealth ``client_order_id`` and must not
        perform database or exchange work inline.
        """

        self._schedule_invalidation_callback = callback

    def _notify_schedule_invalidated(self, stealth_order_id: str) -> None:
        """Notify the disposable scheduler after persistence succeeds."""

        callback = getattr(self, "_schedule_invalidation_callback", None)
        if callback is None:
            return
        try:
            callback(str(stealth_order_id))
        except Exception as exc:
            # Scheduler notification must never turn a committed database
            # mutation into an apparent failure at its caller.
            self.logger.warning(
                "stealth schedule invalidation failed for %s: %s",
                stealth_order_id,
                exc,
            )

    def _get_market_cache_lock(self) -> RLock:
        """Return the cache lock, lazily supporting bare test instances."""

        lock = getattr(self, "_market_cache_lock", None)
        if lock is None:
            lock = RLock()
            self._market_cache_lock = lock
        return lock

    def _get_orders_cache_lock(self) -> RLock:
        """Return the short-held structural lock for the order cache."""

        lock = getattr(self, "_orders_cache_lock", None)
        if lock is None:
            lock = RLock()
            self._orders_cache_lock = lock
        return lock

    def publish_market_data(
        self,
        product_id: str,
        market_data: Mapping[str, Any],
    ) -> MarketData:
        """Atomically replace and return one immutable-style market snapshot."""

        snapshot: MarketData = dict(market_data)
        with self._get_market_cache_lock():
            market_cache = getattr(self, "_market_cache", None)
            if market_cache is None:
                market_cache = {}
                self._market_cache = market_cache
            market_cache[product_id] = snapshot
        return dict(snapshot)

    def snapshot_active_stealth_orders(
        self,
        product_id: Optional[str] = None,
    ) -> List[str]:
        """Return a stable snapshot of active logical stealth order IDs."""

        active_statuses = {
            StealthOrderStatus.HIDDEN.value,
            StealthOrderStatus.PENDING.value,
            StealthOrderStatus.TRIGGERED.value,
            StealthOrderStatus.REVEALED.value,
        }
        with self._get_orders_cache_lock():
            return [
                sid
                for sid, order in self.in_memory_orders.items()
                if order.get("status") in active_statuses
                and (product_id is None or order.get("product_id") == product_id)
            ]

    def snapshot_stealth_orders(self) -> Dict[str, Dict[str, Any]]:
        """Return a fully detached copy of the logical order cache.

        Cache membership is captured under the short structural lock.  Nested
        lifecycle fields can change concurrently, so this is intentionally not
        a transactional multi-order view; its contract is that callers cannot
        mutate authoritative in-memory state through the returned objects.
        """

        with self._get_orders_cache_lock():
            order_references = dict(self.in_memory_orders)
        return deepcopy(order_references)

    def snapshot_stealth_order(
        self,
        stealth_order_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Return one caller-owned logical-order snapshot from the cache."""

        with self._get_orders_cache_lock():
            order = self.in_memory_orders.get(stealth_order_id)
            return deepcopy(order) if order is not None else None

    def clear_in_memory_orders(self) -> None:
        """Clear the structural order cache under its dedicated short lock."""

        with self._get_orders_cache_lock():
            self.in_memory_orders.clear()

    def clear_settled_stealth_orders(
        self,
        *,
        cancel_failures: int = 0,
    ) -> Dict[str, Any]:
        """Delete settled durable state and then publish an empty cache.

        The creation lock makes the final in-memory eligibility check,
        persistence guard, and cache publication one manager-owned strategy
        boundary.  PostgreSQL repeats the unresolved-exposure check under its
        table lock; local terminal status alone is never deletion authority.
        """

        with self._get_creation_lock():
            current = self.snapshot_stealth_orders()
            exchange_cancel_pending = any(
                self.has_pending_exchange_cancellation(order)
                for order in current.values()
            )
            terminal_statuses = {
                StealthOrderStatus.CANCELLED.value,
                StealthOrderStatus.EXECUTED.value,
                StealthOrderStatus.ERROR.value,
            }
            active = any(
                order.get("status") not in terminal_statuses
                for order in current.values()
            )
            if cancel_failures or exchange_cancel_pending or active:
                return {
                    "success": False,
                    "blocked": True,
                    "rows_deleted": 0,
                    "exchange_cancel_pending": exchange_cancel_pending,
                    "error": (
                        "Resolve outstanding cancellations, then retry "
                        "Clear All."
                    ),
                }

            result = dict(
                self._stealth_order_persistence
                .clear_settled_stealth_orders()
            )
            result.setdefault("blocked", False)
            result.setdefault(
                "exchange_cancel_pending",
                exchange_cancel_pending,
            )
            if not result.get("success"):
                return result

            with self._get_orders_cache_lock():
                self.in_memory_orders.clear()
                self._placed_order_index.clear()
            return result

    # ------------------------------------------------------------------
    # Mutation claim API
    # ------------------------------------------------------------------
    #
    # Thin wrappers around :attr:`_mutation_claims` so the call sites
    # (the manual move executor and the ticker-driven anchor reprice
    # loop) read clearly and so a new caller cannot accidentally pass an
    # un-validated ``kind`` string \u2014 the underlying ledger validates
    # against :class:`core.enums.StealthMutationKind` at the boundary.
    #
    # No ``complete_mutation`` exists by design: stealth mutations are
    # repeatable.  Both success and failure paths must call
    # :meth:`release_mutation`.

    def try_claim_mutation(self, kind, stealth_order_id: str) -> bool:
        """Atomically claim mutation rights for one stealth order.

        Returns ``True`` if the caller now owns the claim and must call
        :meth:`release_mutation` once finished (success *or* failure).
        Returns ``False`` if any other in-flight mutation \u2014 of *any*
        :class:`StealthMutationKind` \u2014 is already held against the same
        stealth order.

        Cross-kind exclusion is enforced here at the wrapper layer (rather
        than inside :class:`ClaimLedger`) so the ledger stays a generic
        per-(kind, key) primitive that the follow-up FILLED / CANCELLED
        case can keep using as independent namespaces. Stealth mutations
        require **mutual exclusion** because MOVE, REPRICE, and REHIDE
        can withdraw the same exchange placement; running them
        concurrently would double-cancel, leak phantom placements, and
        violate the ``order_parent`` FK guard.
        """
        from core.enums import StealthMutationKind

        # Lazy lock: callers that build the manager via __new__ (e.g. the
        # regression-test bare-instance pattern) get a default lock without
        # having to mirror full __init__ wiring.
        lock = getattr(self, "_mutation_check_lock", None)
        if lock is None:
            import threading
            lock = threading.RLock()
            self._mutation_check_lock = lock

        with lock:
            for other in StealthMutationKind:
                if other == kind:
                    continue
                if self._mutation_claims.state(other, stealth_order_id) == "processing":
                    return False
            return self._mutation_claims.try_claim(kind, stealth_order_id)

    def release_mutation(self, kind, stealth_order_id: str) -> None:
        """Release a previously-acquired mutation claim.

        No-op if the slot is absent or already released.  Stealth
        mutations are repeatable, so the slot returns to the *absent*
        state and the next mutation of the same kind may proceed.
        """

        self._mutation_claims.release(kind, stealth_order_id)

    def _normalize_reveal_pricing_policy(
        self,
        reveal_pricing_policy: Optional[str],
        reveal_condition: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Resolve effective reveal pricing policy with validation.

        Precedence:
        1) explicit reveal_pricing_policy argument
        2) reveal_condition["reveal_pricing_policy"]
        3) default "configured_limit"
        
        Returns:
            Validated policy string (configured_limit, top_of_book, or midpoint)
        """
        candidate = reveal_pricing_policy
        if candidate is None and isinstance(reveal_condition, dict):
            candidate = reveal_condition.get("reveal_pricing_policy")
        
        if candidate is None:
            candidate = "configured_limit"
        
        candidate_value = str(candidate).strip().lower()
        allowed_values = {"configured_limit", "top_of_book", "midpoint"}
        
        if candidate_value not in allowed_values:
            self.logger.warning(
                f"Invalid reveal_pricing_policy: {candidate}. Using configured_limit. "
                f"Allowed: {sorted(allowed_values)}"
            )
            return "configured_limit"
        
        return candidate_value

    def _resolve_post_only_from_policy(
        self,
        reveal_pricing_policy: Optional[str],
        reveal_condition: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Canonical helper: derive post_only intent from a reveal pricing policy.

        TOP_OF_BOOK / MIDPOINT rest as makers (post_only=True);
        CONFIGURED_LIMIT submits as taker (post_only=False, conservative).
        Unknown / missing policies fall back to CONFIGURED_LIMIT.

        Single source of truth for ``post_only`` derivation from a reveal
        pricing policy across pre-flight, follow-up pre-check and reveal-time
        planning. Hidden anchor reprices still use this rule because they only
        change the eventual reveal price; already-revealed replacements use
        ``RepricingPolicy.post_only_required``.
        """
        from core.enums import RevealPricingPolicy

        normalized = self._normalize_reveal_pricing_policy(
            reveal_pricing_policy=reveal_pricing_policy,
            reveal_condition=reveal_condition,
        )
        try:
            policy_enum = RevealPricingPolicy(normalized)
        except ValueError:
            policy_enum = RevealPricingPolicy.CONFIGURED_LIMIT
        return policy_enum.implies_post_only()

    def _resolve_reveal_limit_price(
        self,
        side: str,
        configured_limit_price: float,
        market_data: Dict[str, Any],
        reveal_pricing_policy: str,
    ) -> Tuple[float, str, bool]:
        """Resolve reveal limit price based on policy.

        Returns:
            (submitted_limit_price, reveal_price_source, fallback_used)
        """
        reveal_price_source = RevealPriceSource.CONFIGURED_LIMIT.value
        fallback_used = False
        
        market_source = market_data.get("source")
        market_bid = market_data.get("bid")
        market_ask = market_data.get("ask")
        normalized_side = str(side or "").upper()
        
        if reveal_pricing_policy == "configured_limit":
            return configured_limit_price, reveal_price_source, fallback_used
        
        if reveal_pricing_policy == RevealPricingPolicy.TOP_OF_BOOK.value:
            if market_source == "ticker":
                try:
                    if normalized_side == OrderSide.BUY.value and market_bid is not None and float(market_bid) > 0:
                        return float(market_bid), RevealPriceSource.TICKER_BEST_BID.value, False
                    if normalized_side == OrderSide.SELL.value and market_ask is not None and float(market_ask) > 0:
                        return float(market_ask), RevealPriceSource.TICKER_BEST_ASK.value, False
                except (TypeError, ValueError):
                    pass
            return configured_limit_price, RevealPriceSource.CONFIGURED_LIMIT.value, True
        
        if reveal_pricing_policy == "midpoint":
            if market_source == "ticker":
                try:
                    if (market_bid is not None and market_ask is not None and 
                        float(market_bid) > 0 and float(market_ask) > 0):
                        midpoint = (float(market_bid) + float(market_ask)) / 2.0
                        return midpoint, RevealPriceSource.TICKER_MIDPOINT.value, False
                except (TypeError, ValueError):
                    pass
            return configured_limit_price, RevealPriceSource.CONFIGURED_LIMIT.value, True
        
        return configured_limit_price, RevealPriceSource.CONFIGURED_LIMIT.value, True

    def _normalize_anchor_repricing_policy(
        self,
        anchor_repricing_policy: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Normalize anchor-repricing policy for storage.

        Three-step canonicalisation:
        1. :meth:`RepricingPolicy.validate_storage_input` rejects ambiguous or
           malformed caller input without changing lenient legacy hydration.
        2. :meth:`RepricingPolicy.from_dict` does field-by-field clamping,
           enum coercion, and slide-mode coupling.
        3. The storage gate below collapses semantically meaningless
           configurations (``enabled=True`` but no ``target_distance``) to
           a disabled policy so downstream code can rely on the
           ``enabled`` flag alone.

        Returns a dict (JSONB-compatible, on-disk shape preserved).
        Consumers that read an already-stored policy should use
        :meth:`RepricingPolicy.coerce` directly — they don't need this
        gate because storage already enforced it.
        """
        try:
            RepricingPolicy.validate_storage_input(anchor_repricing_policy)
        except ValueError as exc:
            raise OrderCreationError(
                f"Invalid anchor repricing policy: {exc}"
            ) from exc

        policy = RepricingPolicy.from_dict(anchor_repricing_policy)
        if policy.enabled and policy.target_distance <= 0:
            policy = RepricingPolicy.disabled()
        return policy.to_dict()

    @staticmethod
    def _parse_runtime_datetime(value: Any) -> Optional[datetime]:
        parsed = value if isinstance(value, datetime) else None
        if parsed is None and isinstance(value, str) and value:
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return None
        if parsed is None:
            return None
        if parsed.utcoffset() is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed

    def _normalize_anchor_repricing_state(
        self,
        anchor_repricing_state: Optional[Dict[str, Any]],
    ) -> RepricingState:
        state: RepricingState = dict(anchor_repricing_state or {})  # type: ignore[assignment]
        state.setdefault("reprice_history", [])
        return state

    def _resolve_root_strategy_order(
        self,
        order: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Return the root strategy definition for one execution unit.

        Children own lifecycle and placement state, but strategy definitions
        are read from the flat-hierarchy root.  A missing root falls back to
        the supplied order for legacy/orphan recovery; it never reparents the
        child or invents an intermediate hierarchy level.
        """

        root_id = resolve_stealth_chain_root(order)
        if root_id == order.get("stealth_order_id"):
            return order
        root_order = self._get_stealth_order(root_id)
        if root_order:
            return root_order
        self.log_callback(
            "warning",
            {
                "event": "stealth_root_strategy_fallback",
                "stealth_order_id": order.get("stealth_order_id"),
                "root_stealth_order_id": root_id,
            },
        )
        return order

    @staticmethod
    def _flip_price_direction(direction: str) -> str:
        return (
            Direction.ABOVE.value
            if direction == Direction.BELOW.value
            else Direction.BELOW.value
        )

    @staticmethod
    def _coerce_follow_up_direction(value: Any) -> FollowUpRevealDirection:
        try:
            return FollowUpRevealDirection(str(value))
        except (TypeError, ValueError):
            return FollowUpRevealDirection.OPPOSITE

    @staticmethod
    def _threshold_at_percentage_distance(
        target_price: float,
        distance: float,
        direction: str,
    ) -> float:
        multiplier = (
            1.0 + distance
            if direction == Direction.ABOVE.value
            else 1.0 - distance
        )
        threshold = target_price * multiplier
        if not math.isfinite(threshold) or threshold <= 0:
            raise ValueError(
                "Derived price threshold must be finite and greater than zero"
            )
        return threshold

    def _derive_follow_up_reveal_condition(
        self,
        *,
        source_order: Dict[str, Any],
        strategy_order: Dict[str, Any],
        final_target_price: float,
        direction_choice: FollowUpRevealDirection,
    ) -> Dict[str, Any]:
        """Materialize one child condition from root strategy + source execution.

        Price conditions preserve the source execution unit's percentage
        distance from threshold, mirror the direction when configured, and use
        the follow-up's *final normalized* target.  Other condition types are
        copied from the current root strategy without child-specific changes.
        """

        strategy_condition = deepcopy(
            strategy_order.get("reveal_condition_json") or {}
        )
        source_condition = source_order.get("reveal_condition_json") or {}
        if (
            strategy_condition.get("type")
            != RevealConditionType.PRICE_THRESHOLD.value
            or source_condition.get("type")
            != RevealConditionType.PRICE_THRESHOLD.value
        ):
            return strategy_condition

        source_target = safe_float(source_order.get("limit_price"), default=None)
        source_threshold = safe_float(
            source_condition.get("price_threshold"), default=None
        )
        if (
            source_target is None
            or source_target <= 0
            or source_threshold is None
            or source_threshold <= 0
        ):
            raise ValueError(
                "Price follow-up requires positive source target and threshold"
            )

        distance = abs((source_threshold / source_target) - 1.0)
        source_direction = str(
            source_condition.get("direction") or Direction.BELOW.value
        )
        if source_direction not in {
            Direction.ABOVE.value,
            Direction.BELOW.value,
        }:
            raise ValueError(
                f"Unsupported source price direction: {source_direction!r}"
            )
        derived_direction = source_direction
        if direction_choice is FollowUpRevealDirection.OPPOSITE:
            derived_direction = self._flip_price_direction(source_direction)

        final_target = float(final_target_price)
        strategy_condition["direction"] = derived_direction
        strategy_condition["price_threshold"] = (
            self._threshold_at_percentage_distance(
                final_target,
                distance,
                derived_direction,
            )
        )

        previous_derivation = source_condition.get(
            _FOLLOW_UP_REVEAL_DERIVATION_KEY
        )
        if not isinstance(previous_derivation, Mapping):
            previous_derivation = {}
        basis_target = safe_float(
            previous_derivation.get(_DERIVATION_BASIS_TARGET_KEY),
            default=source_target,
        )
        previous_generation = int(
            previous_derivation.get(_DERIVATION_GENERATION_KEY, 0) or 0
        )
        strategy_condition[_FOLLOW_UP_REVEAL_DERIVATION_KEY] = {
            _DERIVATION_BASIS_TARGET_KEY: float(basis_target),
            _DERIVATION_GENERATION_KEY: previous_generation + 1,
        }
        return strategy_condition

    def _materialize_child_price_condition(
        self,
        *,
        root_order: Dict[str, Any],
        child_order: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Recompute a hidden child's condition after a root strategy edit."""

        root_condition = deepcopy(root_order.get("reveal_condition_json") or {})
        if (
            root_condition.get("type")
            != RevealConditionType.PRICE_THRESHOLD.value
        ):
            return None

        child_condition = child_order.get("reveal_condition_json") or {}
        derivation = child_condition.get(_FOLLOW_UP_REVEAL_DERIVATION_KEY)
        if not isinstance(derivation, Mapping):
            if child_order.get("reason") == "follow_up_replacement":
                # Legacy follow-ups predate durable derivation context.  Their
                # source target cannot be reconstructed safely from flat root
                # linkage, so preserve them instead of guessing.
                self.log_callback(
                    "warning",
                    {
                        "event": "legacy_follow_up_strategy_edit_not_propagated",
                        "stealth_order_id": child_order.get("stealth_order_id"),
                        "root_stealth_order_id": root_order.get(
                            "stealth_order_id"
                        ),
                    },
                )
                return None
            # An initial Parent+Children span member shares the root's absolute
            # condition by design.
            return root_condition

        basis_target = safe_float(
            derivation.get(_DERIVATION_BASIS_TARGET_KEY), default=None
        )
        child_target = safe_float(child_order.get("limit_price"), default=None)
        root_threshold = safe_float(
            root_condition.get("price_threshold"), default=None
        )
        generation = int(
            derivation.get(_DERIVATION_GENERATION_KEY, 0) or 0
        )
        if (
            basis_target is None
            or basis_target <= 0
            or child_target is None
            or child_target <= 0
            or root_threshold is None
            or root_threshold <= 0
            or generation <= 0
        ):
            raise ValueError("Invalid persisted follow-up reveal derivation")

        distance = abs((root_threshold / basis_target) - 1.0)
        direction = str(
            root_condition.get("direction") or Direction.BELOW.value
        )
        if direction not in {Direction.ABOVE.value, Direction.BELOW.value}:
            raise ValueError(
                f"Unsupported root price direction: {direction!r}"
            )
        direction_choice = self._coerce_follow_up_direction(
            root_order.get("follow_up_reveal_direction")
        )
        if (
            direction_choice is FollowUpRevealDirection.OPPOSITE
            and generation % 2 == 1
        ):
            direction = self._flip_price_direction(direction)

        root_condition["direction"] = direction
        root_condition["price_threshold"] = (
            self._threshold_at_percentage_distance(
                float(child_target),
                distance,
                direction,
            )
        )
        root_condition[_FOLLOW_UP_REVEAL_DERIVATION_KEY] = dict(derivation)
        return root_condition

    def strategy_condition_order_ids(
        self,
        root_stealth_order_id: str,
    ) -> Tuple[str, ...]:
        """Snapshot root plus editable hidden descendants for lock ordering."""

        root_order = self._get_stealth_order(root_stealth_order_id)
        if not root_order or root_order.get("parent_order_id"):
            return ()
        editable_statuses = {
            StealthOrderStatus.HIDDEN.value,
            StealthOrderStatus.PENDING.value,
        }
        with self._get_orders_cache_lock():
            child_ids = [
                str(order_id)
                for order_id, order in self.in_memory_orders.items()
                if order.get("parent_order_id") == root_stealth_order_id
                and order.get("status") in editable_statuses
            ]
        return tuple(sorted({str(root_stealth_order_id), *child_ids}))

    @staticmethod
    def has_pending_exchange_cancellation(order: Mapping[str, Any]) -> bool:
        """Return whether live identity or cancellation intent remains."""

        state = order.get("anchor_repricing_state_json") or {}
        return bool(
            isinstance(state, Mapping)
            and (
                isinstance(state.get("pending_rearm"), Mapping)
                or state.get("active_placement_client_order_id")
                or state.get("active_exchange_order_id")
            )
        )

    @staticmethod
    def has_unresolved_exchange_exposure(order: Mapping[str, Any]) -> bool:
        """Return whether local evidence still permits live exchange risk."""

        return bool(
            StealthOrderManager.has_pending_exchange_cancellation(order)
            or safe_float(order.get("revealed_size"), default=0.0)
            > safe_float(order.get("executed_size"), default=0.0)
        )

    @staticmethod
    def is_operator_cancel_requested(order: Mapping[str, Any]) -> bool:
        """Whether this logical order was intentionally stopped by the project.

        Exchange CANCELLED alone is not stop intent: an external cancellation
        can still generate a replacement. Preserve this decision across fills,
        cancellation acknowledgements, and restart, after pending work is gone.
        Older explicit cancellations have positive evidence in the reveal ledger
        or a terminal pending intent; never infer intent from free-text notes.
        """
        if not isinstance(order, Mapping):
            return False
        state = order.get("anchor_repricing_state_json") or {}
        if isinstance(state, Mapping):
            if state.get("operator_cancel_requested_at"):
                return True
            pending = state.get("pending_rearm")
            if (
                order.get("status") == StealthOrderStatus.CANCELLED.value
                and isinstance(pending, Mapping)
                and pending.get("return_to_hidden") is False
            ):
                return True
        return any(
            isinstance(event, Mapping)
            and (
                event.get("operator_cancel_supersession") is True
                or event.get("operator_cancel_consumed") is True
            )
            for event in order.get("revealed_orders") or ()
        )

    def _apply_reveal_condition_price_tracking(
        self,
        order: Dict[str, Any],
        state: Dict[str, Any],
        new_limit_price: float,
    ) -> bool:
        """Update reveal_condition price thresholds in lock-step with a reprice.

        Preserves each absolute-price field's offset from ``order["limit_price"]``.
        Offsets are captured lazily using the pre-reprice limit and persisted
        by condition path in ``state["reveal_condition_price_offsets"]``.
        A manual threshold edit invalidates them so its new offset is captured
        on the next reprice. Legacy composite field-only keys are ambiguous;
        missing paths are initialized from the current configured thresholds.

        Args:
            order:           The stealth order dict (mutated in place).
            state:           The (already normalized) anchor_repricing_state dict
                             — also mutated to persist offsets.
            new_limit_price: The new ``limit_price`` that will be applied.

        Returns:
            True when at least one threshold field was updated, False otherwise
            (no price-bearing fields, missing baseline, etc.).
        """
        reveal_condition = order.get("reveal_condition_json")
        if not isinstance(reveal_condition, dict):
            return False

        baseline_limit = safe_float(order.get("limit_price"), default=None)
        new_limit = safe_float(new_limit_price, default=None)
        if baseline_limit is None or new_limit is None:
            return False

        fields = list(_iter_reveal_condition_price_fields(reveal_condition))
        previous_offsets = state.get("reveal_condition_price_offsets")
        if not isinstance(previous_offsets, dict):
            previous_offsets = {}
        # Retain known paths, initialize new ones, and drop obsolete/ambiguous
        # legacy keys. Root fields keep their existing field-only identity.
        offsets = {
            path: previous_offsets.get(path, float(parent[key]) - baseline_limit)
            for parent, key, path in fields
        }
        state["reveal_condition_price_offsets"] = offsets

        if not offsets:
            return False

        updated = False
        for parent, key, path in fields:
            offset = offsets.get(path)
            if offset is None:
                continue
            new_value = new_limit + float(offset)
            if parent[key] != new_value:
                parent[key] = new_value
                updated = True

        if updated:
            order["reveal_condition_json"] = reveal_condition
        return updated

    def _resolve_reference_price(
        self,
        side: str,
        market_data: Dict[str, Any],
        policy: Any,
    ) -> Tuple[Optional[float], str]:
        policy = RepricingPolicy.coerce(policy)
        price = safe_float(market_data.get("price"), default=None)
        bid = safe_float(market_data.get("bid"), default=None)
        ask = safe_float(market_data.get("ask"), default=None)
        normalized_side = str(side or "").upper()

        ref = policy.reference_price_source
        if ref is RepricingReferenceSource.LAST_TRADE and price and price > 0:
            return price, "ticker_last_trade"

        if ref is RepricingReferenceSource.MIDPOINT and bid and ask and bid > 0 and ask > 0:
            return (bid + ask) / 2.0, "ticker_midpoint"

        if ref is RepricingReferenceSource.TOP_OF_BOOK:
            if normalized_side == "BUY" and bid and bid > 0:
                return bid, "ticker_best_bid"
            if normalized_side == "SELL" and ask and ask > 0:
                return ask, "ticker_best_ask"

        if price and price > 0:
            return price, "ticker_last_trade"
        if bid and ask and bid > 0 and ask > 0:
            return (bid + ask) / 2.0, "ticker_midpoint"
        if bid and bid > 0:
            return bid, "ticker_best_bid"
        if ask and ask > 0:
            return ask, "ticker_best_ask"
        return None, "unavailable"

    def _compute_reference_target_prices(
        self,
        side: str,
        reference_price: float,
        policy: Any,
    ) -> Dict[str, float]:
        return RepricingPolicy.coerce(policy).compute_distance_bands(side, reference_price)

    @staticmethod
    def _apply_slide_step_clamp(
        current_price: float,
        desired_price: float,
        policy: Any,
    ) -> tuple[float, bool]:
        """Cap reprice movement to ``max_step_per_reprice`` when slide_mode is on."""
        return RepricingPolicy.coerce(policy).clamp_to_step(current_price, desired_price)

    def _quantize_reprice_price(
        self,
        product_id: str,
        side: str,
        price: float,
        *,
        boundary_enforced: bool = False,
    ) -> float:
        """Snap repricing price to product-specific minimum price increment.

        For normal repricing, we use nearest tick to preserve intent.
        For boundary-enforced repricing, use directional quantization so BUY
        does not drift below boundary and SELL does not drift above boundary.
        """
        normalized_side = str(side or "").upper()
        rounding_policy = PriceRoundingPolicy.NEAREST
        if boundary_enforced:
            if normalized_side == OrderSide.BUY.value:
                rounding_policy = PriceRoundingPolicy.UP
            elif normalized_side == OrderSide.SELL.value:
                rounding_policy = PriceRoundingPolicy.DOWN

        result = normalize_price_for_product(
            price,
            product_id=str(product_id or ""),
            side=normalized_side,
            policy=rounding_policy,
            metadata_reader=self._get_product_metadata,
        )
        if not result.ok or result.effective_price is None:
            raise ValueError(result.reason or "price normalization failed")
        return float(result.effective_price)

    # Maximum post-only retries per placement. Industry-standard repricing
    # ladder: original attempt + 2 retries, repricing 1 tick safer (away
    # from the touch) on each rejection. Surfacing on exhaustion is
    # intentional: silently demoting to taker would betray the
    # post-only intent of TOP_OF_BOOK / MIDPOINT reveals and charge the
    # operator the wrong fee tier.
    POST_ONLY_MAX_ATTEMPTS = 3
    PLACEMENT_FINALIZATION_MAX_ATTEMPTS = 3

    def _get_price_increment(self, product_id: str) -> Optional[str]:
        """Return the current authoritative price increment, when available."""
        metadata = self._get_product_metadata(str(product_id or ""))
        increment = metadata.get("price_increment")
        return str(increment) if increment else None

    def _next_safer_tick(self, price: float, side: str, product_id: str) -> float:
        """Return ``price`` moved one ``increment`` AWAY from the opposing
        touch, so a re-submitted post-only order will not cross the
        spread.

        - ``BUY``: subtract one tick (retreat from the ask).
        - ``SELL``: add one tick (retreat from the bid).

        This is the OPPOSITE direction from price aggression
        (bid-up / ask-down). A ``POST_ONLY`` rejection means the order
        would have crossed; the only safe response is to step back, not
        forward.
        """
        normalized = normalize_price_for_product(
            price,
            product_id=product_id,
            side=side,
            policy=PriceRoundingPolicy.NEAREST,
            metadata_reader=self._get_product_metadata,
        )
        if (
            not normalized.ok
            or normalized.effective_price is None
            or normalized.increment is None
        ):
            raise ValueError(normalized.reason or "price normalization failed")

        new_price = Decimal(str(normalized.effective_price))
        tick = Decimal(normalized.increment)
        normalized_side = str(side or "").upper()
        if normalized_side == OrderSide.BUY.value:
            candidate = new_price - tick
        elif normalized_side == OrderSide.SELL.value:
            candidate = new_price + tick
        else:
            raise ValueError(f"unsupported order side: {side!r}")

        result = normalize_price_for_product(
            candidate,
            product_id=product_id,
            side=side,
            policy=PriceRoundingPolicy.NEAREST,
            metadata_reader=self._get_product_metadata,
        )
        if not result.ok or result.effective_price is None:
            raise ValueError(result.reason or "price normalization failed")
        return float(result.effective_price)

    @staticmethod
    def _is_post_only_rejection(order_result: Any) -> bool:
        """Return True if a Coinbase ``place_limit_order`` response shape
        indicates a POST_ONLY rejection.

        Coinbase surfaces post-only crossings as ``failure_reason ==
        "POST_ONLY"`` (or nested under ``error_response.error``). We
        match on the canonical token, case-insensitively, so SDK
        wording drift does not silently disable the retry path.
        """
        if not isinstance(order_result, dict):
            return False
        if order_result.get("success"):
            return False
        token = "POST_ONLY"
        error_response = order_result.get("error_response")
        candidates = [order_result.get("failure_reason")]
        if isinstance(error_response, Mapping):
            candidates.extend((
                error_response.get("error"),
                error_response.get("message"),
                error_response.get("preview_failure_reason"),
            ))
        else:
            candidates.append(error_response)
        for value in candidates:
            if value and token in str(value).upper():
                return True
        return False

    def _mark_placement_parent_failed(
        self,
        placement_client_order_id: Optional[str],
        *,
        stealth_order_id: str,
    ) -> None:
        """Best-effort terminal status for a placement audit row.

        The order-parent row may have been created by the stealth root,
        pre-inserted immediately before REST, or won by the websocket writer.
        In every case an unaccepted placement must not remain PENDING/OPEN.
        """
        if not placement_client_order_id:
            return
        try:
            self._stealth_parent_persistence.update_order_parent_status(
                placement_client_order_id,
                OrderStatus.FAILED.value,
            )
        except Exception as status_error:
            self.log_callback(
                "warning",
                {
                    "event": "placement_parent_failed_status_update_failed",
                    "stealth_order_id": stealth_order_id,
                    "placement_client_order_id": placement_client_order_id,
                    "error": str(status_error),
                },
            )

    def _index_accepted_placement(
        self,
        order: Dict[str, Any],
        placement_client_order_id: Any,
        *,
        source: str,
    ) -> bool:
        """Index one proven accepted placement without ownership overwrite."""
        placement_id = (
            placement_client_order_id.strip()
            if isinstance(placement_client_order_id, str)
            else ""
        )
        if not placement_id:
            self.log_callback("error", {
                "event": "accepted_placement_index_invalid_id",
                "stealth_order_id": order.get("stealth_order_id"),
                "index_source": source,
            })
            return False

        existing_owner = self._placed_order_index.get(placement_id)
        if existing_owner is not None and existing_owner is not order:
            reason = (
                f"placement client_order_id {placement_id!r} is already owned "
                f"by stealth order {existing_owner.get('stealth_order_id')!r}"
            )
            order["placement_index_error"] = reason
            self.log_callback("error", {
                "event": "accepted_placement_index_owner_conflict",
                "stealth_order_id": order.get("stealth_order_id"),
                "existing_stealth_order_id": existing_owner.get(
                    "stealth_order_id"
                ),
                "placement_client_order_id": placement_id,
                "index_source": source,
                "error": reason,
            })
            return False

        self._placed_order_index[placement_id] = order
        return True

    def _restore_hydrated_placement_index(
        self,
        order: Dict[str, Any],
    ) -> int:
        """Restore only locally persisted, explicitly accepted placements."""
        restored = 0
        for reveal_event in order.get("revealed_orders") or []:
            if not isinstance(reveal_event, dict):
                continue
            if reveal_event.get("placement_success") is not True:
                continue
            exchange_order_id = reveal_event.get("exchange_order_id")
            if not (
                isinstance(exchange_order_id, str)
                and exchange_order_id.strip()
            ):
                continue
            placement_id = (
                reveal_event.get("placement_client_order_id")
                or reveal_event.get("placed_order_id")
            )
            if self._index_accepted_placement(
                order,
                placement_id,
                source="database_hydration",
            ):
                restored += 1
        return restored

    def _record_accepted_local_finalization_error(
        self,
        order: Dict[str, Any],
        *,
        placement_client_order_id: str,
        exchange_order_id: str,
        stage: str,
        error: Exception,
        reveal_event: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Report bookkeeping failure after exchange acceptance.

        Once acceptance has been classified, a hook, persistence, or audit
        failure is never a placement failure and must never invite a retry.
        Keep that distinction in one path shared by reveal, anchor reprice,
        and manual move finalization.
        """
        error_text = f"{stage}: {error}"[:512]
        if reveal_event is not None:
            existing_error = reveal_event.get("placement_error")
            reveal_event["placement_error"] = (
                f"{existing_error}; {error_text}"
                if existing_error
                else error_text
            )
            reveal_event["local_finalization_error"] = error_text

        event_name = {
            "reveal": "stealth_order_slice_local_finalization_error",
            "anchor_reprice": "stealth_anchor_reprice_local_finalization_error",
            "move": "stealth_move_local_finalization_error",
        }.get(stage.split(".", 1)[0], "stealth_placement_local_finalization_error")
        self.log_callback(
            "error",
            {
                "event": event_name,
                "stealth_order_id": order.get("stealth_order_id"),
                "placement_client_order_id": placement_client_order_id,
                "exchange_order_id": exchange_order_id,
                "finalization_stage": stage,
                "error": str(error),
                "note": (
                    "Exchange acceptance is confirmed. "
                    "Order IS LIVE on the exchange; do not resubmit."
                ),
            },
        )
        return error_text

    def _run_accepted_local_finalization_step(
        self,
        order: Dict[str, Any],
        *,
        placement_client_order_id: str,
        exchange_order_id: str,
        stage: str,
        operation: Callable[[], Any],
        incomplete_message: str,
        reveal_event: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Run one local step without changing accepted placement truth."""
        try:
            result = operation()
        except Exception as error:
            self._record_accepted_local_finalization_error(
                order,
                placement_client_order_id=placement_client_order_id,
                exchange_order_id=exchange_order_id,
                stage=stage,
                error=error,
                reveal_event=reveal_event,
            )
            return False
        if result is False:
            self._record_accepted_local_finalization_error(
                order,
                placement_client_order_id=placement_client_order_id,
                exchange_order_id=exchange_order_id,
                stage=stage,
                error=RuntimeError(incomplete_message),
                reveal_event=reveal_event,
            )
            return False
        return True

    def _run_terminal_failure_persistence_step(
        self,
        order: Dict[str, Any],
        *,
        placement_client_order_id: Optional[str],
        outcome: OrderPlacementOutcome,
        stage: str,
        operation: Callable[[], Any],
    ) -> bool:
        """Persist terminal placement failure without hiding DB failure."""
        try:
            result = operation()
            if result is not False:
                return True
            error: Exception = RuntimeError("database operation did not complete")
        except Exception as operation_error:
            error = operation_error
        self.log_callback(
            "error",
            {
                "event": "terminal_placement_failure_persistence_failed",
                "stealth_order_id": order.get("stealth_order_id"),
                "placement_client_order_id": placement_client_order_id,
                "placement_outcome": outcome.value,
                "persistence_stage": stage,
                "error": str(error),
                "note": (
                    "Placement remains terminal in memory and will not be retried; "
                    "the local failure record was not fully persisted."
                ),
            },
        )
        return False

    def _prepare_durable_placement_attempt(
        self,
        order: Dict[str, Any],
        intent: StealthPlacementAttemptIntent,
    ) -> bool:
        """Commit admission before REST; a replay is potentially already sent."""

        current_status = StealthOrderStatus(str(order["status"]))
        transition = self._build_lifecycle_transition(
            order=order,
            event=StealthLifecycleEvent.REVEAL_ATTEMPTED,
            status_from=current_status,
            status_to=current_status,
            event_id=stealth_placement_lifecycle_event_id(
                intent.attempt_id,
                StealthLifecycleEvent.REVEAL_ATTEMPTED,
            ),
            placement_client_order_id=intent.placement_client_order_id,
            extra={
                **dict(intent.context),
                "size": float(intent.size),
                "submitted_limit_price": float(intent.limit_price),
                "placement_attempt_kind": intent.kind.value,
                "placement_attempt_id": intent.attempt_id,
                "post_only": intent.post_only,
            },
        )
        try:
            admission = (
                self._stealth_placement_persistence
                .prepare_stealth_placement_attempt(intent, transition)
            )
        except Exception as error:
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_placement_admission_failed",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placement_client_order_id": (
                        intent.placement_client_order_id
                    ),
                    "error": str(error),
                    "note": "No Coinbase placement request was made.",
                },
            )
            return False
        if admission.replayed:
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_placement_admission_replayed",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placement_client_order_id": (
                        intent.placement_client_order_id
                    ),
                    "attempt_status": admission.attempt.status.value,
                    "note": (
                        "The durable attempt may already have been sent; "
                        "Coinbase placement was not repeated."
                    ),
                },
            )
            return False
        return True

    def _retry_placement_journal_write(
        self,
        order: Dict[str, Any],
        *,
        placement_client_order_id: str,
        stage: str,
        operation: Callable[[], Any],
    ) -> bool:
        """Retry only the local journal write, never the exchange request."""

        last_error: Optional[Exception] = None
        for attempt_number in range(
            1,
            self.PLACEMENT_FINALIZATION_MAX_ATTEMPTS + 1,
        ):
            try:
                result = operation()
                if result is not False and result is not None:
                    return True
                last_error = RuntimeError(
                    "placement journal operation did not complete"
                )
            except Exception as error:
                last_error = error
            get_runtime_controller().request_pause()
            if attempt_number < self.PLACEMENT_FINALIZATION_MAX_ATTEMPTS:
                time.sleep(0.05 * attempt_number)

        self.log_callback(
            "error",
            {
                "event": "stealth_placement_journal_write_failed",
                "stealth_order_id": order.get("stealth_order_id"),
                "placement_client_order_id": placement_client_order_id,
                "stage": stage,
                "attempts": self.PLACEMENT_FINALIZATION_MAX_ATTEMPTS,
                "error": str(last_error),
                "note": (
                    "No exchange request was repeated; the prepared attempt "
                    "must be resolved by startup recovery."
                ),
            },
        )
        return False

    def _finalize_durable_placement_attempt(
        self,
        order: Dict[str, Any],
        *,
        placement_client_order_id: str,
        outcome: OrderPlacementOutcome,
        exchange_order_id: Optional[str],
        failure_reason: Optional[str],
        accepted_state: Optional[StealthAcceptedPlacementState] = None,
        failed_state: Optional[StealthOrderStateSnapshot] = None,
        transition: Optional[StealthLifecycleTransition] = None,
    ) -> bool:
        return self._retry_placement_journal_write(
            order,
            placement_client_order_id=placement_client_order_id,
            stage=f"finalize_{outcome.value.lower()}",
            operation=lambda: (
                self._stealth_placement_persistence
                .finalize_stealth_placement_attempt(
                    placement_client_order_id=placement_client_order_id,
                    outcome=outcome,
                    exchange_order_id=exchange_order_id,
                    failure_reason=failure_reason,
                    accepted_state=accepted_state,
                    failed_state=failed_state,
                    transition=transition,
                )
            ),
        )

    def _abort_durable_placement_attempt(
        self,
        order: Dict[str, Any],
        *,
        placement_client_order_id: str,
        failure_reason: str,
    ) -> bool:
        return self._retry_placement_journal_write(
            order,
            placement_client_order_id=placement_client_order_id,
            stage="abort_before_rest",
            operation=lambda: (
                self._stealth_placement_persistence
                .abort_stealth_placement_attempt(
                    placement_client_order_id=placement_client_order_id,
                    failure_reason=failure_reason,
                )
            ),
        )

    def _record_terminal_placement_failure(
        self,
        order: Dict[str, Any],
        *,
        attempt_id: str,
        placement_client_order_id: Optional[str],
        exchange_order_id: Optional[str],
        submitted_price: float,
        failure_reason: str,
        outcome: OrderPlacementOutcome,
        attempted_size: float,
        market_data: Optional[Dict[str, Any]] = None,
        audit_fields: Optional[Dict[str, Any]] = None,
        clear_active_placement: bool = False,
    ) -> Dict[str, Any]:
        """Persist one failed/indeterminate placement without consuming size.

        This is the single failure path shared by reveal, move, and anchor
        replacement.  It deliberately does not update reveal counters, index
        the client id, invoke success hooks, or retain a new active exchange
        pointer.
        """
        stealth_order_id = str(order["stealth_order_id"])
        if not placement_client_order_id:
            raise StealthOrderPersistenceError(
                "Terminal placement failure requires client_order_id evidence"
            )
        previous_order = deepcopy(order)
        previous_status = StealthOrderStatus(str(order["status"]))
        bounded_reason = str(failure_reason or "placement was not accepted")[:512]
        market_data = market_data or {}
        market_bid = market_data.get("bid")
        market_ask = market_data.get("ask")
        market_spread = safe_bid_ask_spread(market_bid, market_ask)

        reveal_event: Dict[str, Any] = {
            "reveal_number": len(order.get("revealed_orders") or []) + 1,
            "revealed_size": 0.0,
            "placement_price": float(submitted_price),
            "placed_order_id": placement_client_order_id,
            "placement_client_order_id": placement_client_order_id,
            "exchange_order_id": exchange_order_id,
            "placement_success": False,
            "placement_status": outcome.value.lower(),
            "placement_error": bounded_reason,
            "reveal_time": datetime.utcnow(),
            "market_price": market_data.get("price"),
            "market_bid": market_bid,
            "market_ask": market_ask,
            "market_spread": market_spread,
            "market_volume_1m": market_data.get("volume_1m"),
            "market_source": market_data.get("source"),
        }
        if audit_fields:
            reveal_event.update(audit_fields)

        order.setdefault("revealed_orders", []).append(reveal_event)
        order["status"] = StealthOrderStatus.ERROR.value
        order["failure_reason"] = bounded_reason
        order["updated_at"] = datetime.utcnow()

        if clear_active_placement:
            anchor_state = self._normalize_anchor_repricing_state(
                order.get("anchor_repricing_state_json")
            )
            anchor_state["active_placement_client_order_id"] = None
            anchor_state["active_exchange_order_id"] = None
            anchor_state["active_exchange_price"] = None
            order["anchor_repricing_state_json"] = anchor_state
        lifecycle_extra = {
            "failure_reason": bounded_reason,
            "size": float(attempted_size),
            "placed_order_id": placement_client_order_id,
            "exchange_order_id": exchange_order_id,
            "placement_outcome": outcome.value,
            **self._lifecycle_market_evidence(
                market_data,
                event_time=reveal_event["reveal_time"],
            ),
        }
        if audit_fields:
            lifecycle_extra.update(audit_fields)
        transition = self._build_lifecycle_transition(
            order=order,
            event=StealthLifecycleEvent.REVEAL_FAILED,
            status_from=previous_status,
            status_to=StealthOrderStatus.ERROR,
            event_id=stealth_placement_lifecycle_event_id(
                attempt_id,
                StealthLifecycleEvent.REVEAL_FAILED,
            ),
            placement_client_order_id=placement_client_order_id,
            exchange_order_id=exchange_order_id,
            extra=lifecycle_extra,
            occurred_at=reveal_event["reveal_time"],
        )
        persisted = self._finalize_durable_placement_attempt(
            order,
            placement_client_order_id=placement_client_order_id,
            outcome=outcome,
            exchange_order_id=exchange_order_id,
            failure_reason=bounded_reason,
            failed_state=self._state_snapshot(order),
            transition=transition,
        )
        if not persisted:
            order.clear()
            order.update(previous_order)
            get_runtime_controller().request_pause()
            return reveal_event
        self._run_terminal_failure_persistence_step(
            order,
            placement_client_order_id=placement_client_order_id,
            outcome=outcome,
            stage="reveal_history",
            operation=lambda: self._record_reveal_event(order, reveal_event),
        )
        return reveal_event

    def _should_skip_anchor_reprice(
        self,
        state: Dict[str, Any],
        policy: Any,
        desired_price: float,
        current_price: float,
        force_due: bool,
        market_data: Optional[Dict[str, Any]] = None,
    ) -> bool:
        policy = RepricingPolicy.coerce(policy)
        price_delta = abs(float(desired_price) - float(current_price))
        hysteresis_abs = abs(float(current_price)) * (policy.hysteresis_bps / 10000.0)
        if price_delta == 0 or price_delta < max(
            policy.min_price_change, hysteresis_abs
        ):
            return True

        last_reprice_at = self._parse_runtime_datetime(state.get("last_reprice_at"))
        if not force_due and last_reprice_at is not None:
            elapsed = (datetime.utcnow() - last_reprice_at).total_seconds()
            if elapsed < policy.min_reprice_interval_seconds:
                return True

        history = list(state.get("reprice_history") or [])
        cutoff = datetime.utcnow() - timedelta(hours=1)
        recent = [
            ts for ts in history
            if self._parse_runtime_datetime(ts) and self._parse_runtime_datetime(ts) >= cutoff
        ]
        state["reprice_history"] = [
            ts.isoformat() if isinstance(ts, datetime) else ts for ts in recent
        ]
        if len(recent) >= policy.max_reprices_per_hour:
            return True

        # Spread monitoring guardrail
        if policy.enable_spread_monitoring and market_data:
            bid = safe_float(market_data.get("bid"), default=None)
            ask = safe_float(market_data.get("ask"), default=None)
            if bid and ask and bid > 0 and ask > 0:
                spread_bps = ((ask - bid) / ((bid + ask) / 2.0)) * 10000.0
                if spread_bps > policy.max_spread_bps:
                    return True

        # Volume requirement guardrail
        if policy.require_minimum_volume > 0 and market_data:
            volume_1m = safe_float(market_data.get("volume_1m"), default=0.0)
            if volume_1m < policy.require_minimum_volume:
                return True

        return False

    def _next_anchor_reprice_seconds(
        self,
        policy: Any,
        current_price: float,
        target_price: float,
        max_boundary_price: float,
        market_data: Optional[Dict[str, Any]] = None,
    ) -> int:
        """Calculate next repricing interval, with volatility adjustment."""
        policy = RepricingPolicy.coerce(policy)
        if policy.is_fixed_interval:
            return policy.fixed_interval_seconds

        # Adaptive timing based on price gaps
        target_gap = abs(current_price - target_price)
        max_gap = abs(current_price - max_boundary_price)
        if max_gap <= 0:
            interval = 60
        elif target_gap <= max(0.01, abs(target_price) * 0.0005):
            interval = 300
        elif target_gap < max_gap:
            interval = 120
        else:
            interval = 60

        # Volatility-based adjustment
        if market_data:
            bid = safe_float(market_data.get("bid"), default=None)
            ask = safe_float(market_data.get("ask"), default=None)
            if bid and ask and bid > 0 and ask > 0:
                spread_pct = ((ask - bid) / ((bid + ask) / 2.0)) * 10000.0
                if spread_pct > 50:  # High volatility (>50 bps)
                    interval = int(interval * policy.volatility_sensitivity)

        # Hard cap from max_reprice_window_seconds
        return min(interval, policy.max_reprice_window_seconds)

    def _validate_anchor_reprice_profitability(
        self,
        order: Dict[str, Any],
        candidate_entry_price: float,
        repricing_policy: Any,
    ) -> Tuple[bool, Optional[str]]:
        """Validate that repricing to candidate entry price remains profitable.

        Uses the same ProfitValidator target-movement derivation used by reveal
        revalidation, but evaluates a candidate repriced entry before applying it.

        Returns:
            (is_profitable, reason_if_blocked)
        """
        if not self.profit_validator:
            return True, None

        try:
            side_raw = str(order.get("side") or "").upper()
            try:
                parent_side = OrderSide(side_raw)
            except ValueError:
                return True, None

            target_movement = safe_float(order.get("target_movement"), default=0.0)
            target_movement_type = order.get("target_movement_type")
            if target_movement <= 0:
                return True, None

            order_size = safe_float(order.get("remaining_size"), default=0.0)
            if order_size <= 0:
                order_size = safe_float(order.get("total_size"), default=0.0)

            entry_price = safe_float(candidate_entry_price, default=0.0)
            if order_size <= 0 or entry_price <= 0:
                return True, None

            if not hasattr(self.profit_validator, "derive_follow_up_price_from_target"):
                return True, None

            follow_up_price = self.profit_validator.derive_follow_up_price_from_target(
                parent_filled_price=entry_price,
                parent_side=parent_side.value,
                target_movement=target_movement,
                target_movement_type=target_movement_type,
            )
            if follow_up_price is None or follow_up_price <= 0:
                return True, None

            # Validator auto-resolves product_type, contract_size, and position_side
            # from product_id via its injected orderbook (single source of truth).
            product_id = order.get("product_id", "")

            # Anchor repricing updates a logical hidden target. Revealed orders
            # first rearm to HIDDEN and later return through the same canonical
            # reveal path, so its pricing policy owns the eventual fee tier for
            # every status.
            will_be_post_only = self._resolve_post_only_from_policy(
                reveal_pricing_policy=order.get("reveal_pricing_policy"),
                reveal_condition=order.get("reveal_condition_json"),
            )

            validation = self.profit_validator.validate_order_profitability(
                parent_filled_price=entry_price,
                parent_side=parent_side.value,
                follow_up_price=follow_up_price,
                order_size=order_size,
                min_margin_pct=0.0,
                product_id=product_id,
                post_only=will_be_post_only,
            )

            is_profitable = bool(validation.get("is_profitable", False))
            if is_profitable:
                return True, None

            net_profit = safe_float(validation.get("net_profit"), default=0.0)
            return False, (
                f"blocked_unprofitable: projected net profit {net_profit:.8f} "
                f"at entry {entry_price}"
            )
        except Exception as exc:
            # Validation issues should never break repricing loop.
            self.logger.warning(
                f"Anchor repricing profitability validation failed for "
                f"{order.get('stealth_order_id')}: {exc}"
            )
            return True, None

    def _placement_client_order_id_for_order(self, order: Dict[str, Any]) -> str:
        policy = RepricingPolicy.coerce(order.get("anchor_repricing_policy_json"))
        state = self._normalize_anchor_repricing_state(
            order.get("anchor_repricing_state_json")
        )
        # A confirmed rehide retired the old placement ID even when automatic
        # repricing is disabled. Future reveals still use the same stealth root.
        if policy.should_reprice_revealed or state.get("reveal_armed_at"):
            return str(uuid.uuid4())
        return order["stealth_order_id"]

    @staticmethod
    def _find_reveal_event_for_placement(
        order: Dict[str, Any],
        placed_order_id: Optional[str],
    ) -> Optional[Dict[str, Any]]:
        """Return the accepted reveal event owned by ``placed_order_id``."""

        if not placed_order_id:
            return None
        for reveal_event in reversed(order.get("revealed_orders") or []):
            if not isinstance(reveal_event, dict):
                continue
            if reveal_event.get("placed_order_id") == placed_order_id:
                return reveal_event
        return None

    def is_anchor_rearm_placement_tombstoned(
        self,
        placement_client_order_id: str,
        *,
        exchange_order_id: Optional[str] = None,
    ) -> bool:
        """Return whether authenticated cancellation retired one placement.

        ``rearm_cancel_consumed`` is written only after terminal exchange truth
        has been consumed.  ``cancelled_for_reprice`` is intentionally not
        sufficient: the legacy move path can set that audit field before a
        terminal acknowledgement has been authenticated.

        The placement client order ID remains the ownership key.  When both
        sides also provide an exchange ID, a mismatch is a corrupt replay: stop
        originating work and still treat the retired client order ID as
        tombstoned so the conflicting row cannot resurrect it.
        """

        order = self.find_stealth_order_by_placed_order_id(
            placement_client_order_id
        )
        if order is None:
            return False
        reveal_event = self._find_reveal_event_for_placement(
            order,
            placement_client_order_id,
        )
        if (
            reveal_event is None
            or reveal_event.get("rearm_cancel_consumed") is not True
        ):
            return False

        expected_exchange_order_id = reveal_event.get("exchange_order_id")
        if (
            exchange_order_id
            and expected_exchange_order_id
            and str(exchange_order_id) != str(expected_exchange_order_id)
        ):
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_tombstone_exchange_mismatch",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placement_client_order_id": placement_client_order_id,
                    "reported_exchange_order_id": exchange_order_id,
                    "expected_exchange_order_id": expected_exchange_order_id,
                    "note": "Conflicting nonterminal replay suppressed.",
                },
            )
        return True

    def _prepare_active_terminal_cancel_intent(
        self,
        order: Dict[str, Any],
        state: Dict[str, Any],
        *,
        reprice_reason: str,
        requested_at: datetime,
        identity_invalid_event: str,
        filled_placement_client_order_id: Optional[str],
    ) -> bool:
        """Prepare one fail-closed cancel intent for the active placement.

        The caller owns the event-specific terminal transition and persistence.
        This helper only proves the active client/exchange identity against the
        reveal ledger and any existing intent, then replaces that intent with
        the shared ``return_to_hidden=False`` cancellation shape.
        """

        active_placement_id = state.get(
            "active_placement_client_order_id"
        )
        active_reveal_event = self._find_reveal_event_for_placement(
            order,
            str(active_placement_id) if active_placement_id else None,
        )
        active_exchange_order_id = state.get("active_exchange_order_id")
        reveal_exchange_order_id = (
            active_reveal_event.get("exchange_order_id")
            if active_reveal_event is not None
            else None
        )
        existing_pending = state.get("pending_rearm")
        pending_matches_active = (
            not isinstance(existing_pending, Mapping)
            or (
                str(
                    existing_pending.get("placement_client_order_id") or ""
                )
                == str(active_placement_id or "")
                and (
                    not existing_pending.get("exchange_order_id")
                    or str(existing_pending.get("exchange_order_id"))
                    == str(active_exchange_order_id or "")
                )
            )
        )
        active_identity_is_safe = bool(
            active_reveal_event is not None
            and active_exchange_order_id
            and pending_matches_active
            and (
                not reveal_exchange_order_id
                or str(reveal_exchange_order_id)
                == str(active_exchange_order_id)
            )
        )
        if not active_identity_is_safe:
            self.log_callback(
                "error",
                {
                    "event": identity_invalid_event,
                    "stealth_order_id": order.get("stealth_order_id"),
                    "filled_placement_client_order_id": (
                        filled_placement_client_order_id
                    ),
                    "active_placement_client_order_id": active_placement_id,
                    "active_exchange_order_id": active_exchange_order_id,
                    "reveal_exchange_order_id": reveal_exchange_order_id,
                },
            )
            return False

        terminal_cancel_intent: PendingRearmState = (
            dict(existing_pending)
            if isinstance(existing_pending, Mapping)
            else {}
        )
        terminal_cancel_intent.update(
            {
                "placement_client_order_id": str(active_placement_id),
                "exchange_order_id": str(active_exchange_order_id),
                "placement_size": safe_float(
                    active_reveal_event.get("revealed_size"),
                    default=0.0,
                ),
                "desired_limit_price": safe_float(
                    state.get("active_exchange_price"),
                    default=safe_float(
                        order.get("limit_price"),
                        default=0.0,
                    ),
                ),
                "reprice_reason": reprice_reason,
                "requested_at": requested_at.isoformat(),
                "return_to_hidden": False,
            }
        )
        state["pending_rearm"] = terminal_cancel_intent
        return True

    def _mark_reveal_event_cancelled_for_reprice(
        self,
        order: Dict[str, Any],
        placed_order_id: Optional[str],
        reprice_reason: str,
    ) -> Optional[Dict[str, Any]]:
        reveal_event = self._find_reveal_event_for_placement(
            order,
            placed_order_id,
        )
        if reveal_event is not None:
            reveal_event["cancelled_for_reprice"] = (
                reprice_reason != StealthMutationKind.REHIDE.value
            )
            reveal_event["reprice_reason"] = reprice_reason
        return reveal_event

    @staticmethod
    def _cancel_request_was_explicitly_rejected(
        cancel_result: Any,
        exchange_order_id: str,
    ) -> bool:
        """Return true only when Coinbase explicitly rejected this cancel.

        Empty, malformed, or transport-ambiguous responses remain pending. An
        authenticated terminal event or reconciliation must establish exchange
        truth before local state can become hidden.
        """

        return classify_cancel_response(
            cancel_result,
            exchange_order_id=exchange_order_id,
        ) is CancelRequestOutcome.REJECTED

    def _request_pending_anchor_rearm_cancel(
        self,
        order: Dict[str, Any],
        state: Dict[str, Any],
    ) -> Optional[bool]:
        """Request cancellation for the single persisted rearm intent.

        ``None`` is transport-indeterminate, ``False`` is an explicit venue
        rejection, and ``True`` means the request was not rejected. Every
        non-terminal outcome retains the intent; exact authenticated status,
        not the cancel response, decides the lifecycle transition.
        """

        pending_rearm = state.get("pending_rearm")
        if not isinstance(pending_rearm, Mapping):
            return False
        placement_client_order_id = pending_rearm.get(
            "placement_client_order_id"
        )
        active_placement_client_order_id = state.get(
            "active_placement_client_order_id"
        )
        if (
            not placement_client_order_id
            or str(placement_client_order_id)
            != str(active_placement_client_order_id or "")
        ):
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_placement_state_mismatch",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "pending_placement_client_order_id": (
                        placement_client_order_id
                    ),
                    "active_placement_client_order_id": (
                        active_placement_client_order_id
                    ),
                },
            )
            return False
        pending_exchange_order_id = pending_rearm.get("exchange_order_id")
        active_exchange_order_id = state.get("active_exchange_order_id")
        if (
            pending_exchange_order_id
            and active_exchange_order_id
            and str(pending_exchange_order_id)
            != str(active_exchange_order_id)
        ):
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_exchange_state_mismatch",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "pending_exchange_order_id": pending_exchange_order_id,
                    "active_exchange_order_id": active_exchange_order_id,
                },
            )
            return False
        exchange_order_id = (
            pending_exchange_order_id or active_exchange_order_id
        )
        if not exchange_order_id:
            return False
        reveal_event = self._find_reveal_event_for_placement(
            order,
            str(placement_client_order_id),
        )
        reveal_exchange_order_id = (
            reveal_event.get("exchange_order_id")
            if reveal_event is not None
            else None
        )
        if (
            reveal_exchange_order_id
            and str(reveal_exchange_order_id) != str(exchange_order_id)
        ):
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_reveal_exchange_mismatch",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placement_client_order_id": placement_client_order_id,
                    "reveal_exchange_order_id": reveal_exchange_order_id,
                    "active_exchange_order_id": active_exchange_order_id,
                    "pending_exchange_order_id": pending_exchange_order_id,
                },
            )
            return False

        try:
            reconciliation_requested = (
                self._stealth_parent_persistence
                .request_execution_reconciliation(
                    str(placement_client_order_id),
                    reason=(
                        ExecutionReconciliationReason.PENDING_REARM.value
                    ),
                )
            )
        except Exception as exc:
            reconciliation_requested = False
            reconciliation_error = str(exc)
        else:
            reconciliation_error = None
        if not reconciliation_requested:
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_reconciliation_request_failed",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placement_client_order_id": placement_client_order_id,
                    "exchange_order_id": exchange_order_id,
                    "error": reconciliation_error,
                    "note": (
                        "Pending intent retained; cancel was not sent because "
                        "durable exact recovery could not be armed."
                    ),
                },
            )
            return False

        rest_client = self._require_rest_client()
        try:
            with get_runtime_controller().track_inflight(INFLIGHT_REST_PLACE):
                cancel_result = rest_client.cancel_orders(
                    order_ids=[exchange_order_id]
                )
        except Exception as cancel_exception:
            self.log_callback(
                "warning",
                {
                    "event": "stealth_anchor_rearm_cancel_indeterminate",
                    "stealth_order_id": order["stealth_order_id"],
                    "placement_client_order_id": placement_client_order_id,
                    "exchange_order_id": exchange_order_id,
                    "error": str(cancel_exception),
                    "note": (
                        "Pending intent retained until authenticated exchange "
                        "truth or reconciliation resolves the cancel."
                    ),
                },
            )
            return None

        if not self._cancel_request_was_explicitly_rejected(
            cancel_result,
            str(exchange_order_id),
        ):
            return True

        self.log_callback(
            "warning",
            {
                "event": "stealth_anchor_rearm_cancel_rejected",
                "stealth_order_id": order["stealth_order_id"],
                "placement_client_order_id": placement_client_order_id,
                "exchange_order_id": exchange_order_id,
                "pending_retained": True,
                "note": (
                    "Pending intent retained for exact status reconciliation."
                ),
            },
        )
        return False

    def retry_pending_anchor_rearm_cancel(
        self,
        stealth_order_id: str,
    ) -> bool:
        """Safely reissue cancellation after exact reconciliation finds OPEN."""

        order = self._get_stealth_order(stealth_order_id)
        if order is None:
            return False
        state = self._normalize_anchor_repricing_state(
            order.get("anchor_repricing_state_json")
        )
        if not isinstance(state.get("pending_rearm"), Mapping):
            return False
        outcome = self._request_pending_anchor_rearm_cancel(
            order,
            state,
        )
        if outcome is True:
            self.log_callback(
                "debug",
                {
                    "event": "stealth_anchor_rearm_cancel_reissued",
                    "stealth_order_id": stealth_order_id,
                    "placement_client_order_id": state["pending_rearm"].get(
                        "placement_client_order_id"
                    ),
                    "exchange_order_id": state.get("active_exchange_order_id"),
                },
            )
        return outcome is not False

    def rehide_revealed_order(self, stealth_order_id: str) -> bool:
        """Request same-order rehide, not a replacement or terminal cancel.

        The bridge owns the per-SID action lock and runtime admission. True
        acknowledges a durable intent, not exchange cancellation completion.
        """
        if not self.try_claim_mutation(StealthMutationKind.REHIDE, stealth_order_id):
            raise ValueError("Another move, reprice, or rehide is in progress")
        try:
            order = self._get_stealth_order(stealth_order_id)
            if not order or order.get("status") != StealthOrderStatus.REVEALED.value:
                raise ValueError("Only an existing REVEALED order can be rehidden")
            state = self._normalize_anchor_repricing_state(
                order.get("anchor_repricing_state_json")
            )
            if isinstance(state.get("pending_rearm"), Mapping):
                raise ValueError("A cancellation is already pending; await confirmation")
            requested = self._request_revealed_rearm(
                order,
                state,
                safe_float(order.get("limit_price"), default=0.0),
                StealthMutationKind.REHIDE.value,
            )
            # Even an explicit REST rejection keeps the committed intent for
            # exact status recovery. Do not invite a second independent request.
            return requested or isinstance(state.get("pending_rearm"), Mapping)
        finally:
            self.release_mutation(StealthMutationKind.REHIDE, stealth_order_id)

    def _apply_revealed_anchor_reprice(
        self,
        order: Dict[str, Any],
        policy: Any,
        state: Dict[str, Any],
        market_data: Dict[str, Any],
        desired_price: float,
        target_price: float,
        max_boundary_price: float,
        reprice_reason: str,
    ) -> bool:
        """Apply pricing guards, then use the shared revealed-to-hidden path."""
        if isinstance(state.get("pending_rearm"), Mapping):
            return False
        current_price = safe_float(
            state.get("active_exchange_price"), default=order.get("limit_price")
        )
        if current_price is None:
            return False
        force_due = reprice_reason == "outside_max_boundary"
        if self._should_skip_anchor_reprice(
            state, policy, desired_price, current_price, force_due, market_data
        ):
            return False
        policy = RepricingPolicy.coerce(policy)
        try:
            desired_price = self._quantize_reprice_price(
                order["product_id"], order["side"], desired_price,
                boundary_enforced=force_due,
            )
        except ValueError as normalization_error:
            self.log_callback("error", {
                "event": "stealth_anchor_reprice_price_invalid",
                "stealth_order_id": order["stealth_order_id"],
                "product_id": order["product_id"],
                "requested_price": desired_price,
                "error": str(normalization_error),
                "note": "Existing exchange order was left unchanged.",
            })
            return False
        next_reprice_at = (
            datetime.utcnow() + timedelta(seconds=self._next_anchor_reprice_seconds(
                policy, desired_price, target_price, max_boundary_price, market_data,
            ))
        ).isoformat()
        return self._request_revealed_rearm(
            order, state, desired_price, reprice_reason,
            next_reprice_at=next_reprice_at,
        )

    def _request_revealed_rearm(
        self,
        order: Dict[str, Any],
        state: Dict[str, Any],
        desired_price: float,
        reprice_reason: str,
        *,
        next_reprice_at: Optional[str] = None,
    ) -> bool:
        """Persist and request one revealed-placement rearm.

        Repricing and manual rehide do not place a replacement here. The
        matching authenticated ``CANCELLED`` event completes the transition
        back to ``HIDDEN``; the existing reveal path then owns every future
        placement.
        """

        if isinstance(state.get("pending_rearm"), Mapping):
            return False
        if order.get("status") != StealthOrderStatus.REVEALED.value:
            return False
        executed_size = safe_float(order.get("executed_size"), default=None)
        if (
            executed_size is None
            or not Decimal(str(executed_size)).is_finite()
            or executed_size != 0
        ):
            return False
        if not Decimal(str(desired_price)).is_finite() or desired_price <= 0:
            return False

        placement_client_order_id = state.get(
            "active_placement_client_order_id"
        )
        exchange_order_id = state.get("active_exchange_order_id")
        current_price = safe_float(
            state.get("active_exchange_price"),
            default=order.get("limit_price"),
        )
        reveal_event = self._find_reveal_event_for_placement(
            order,
            placement_client_order_id,
        )
        reveal_exchange_order_id = (
            reveal_event.get("exchange_order_id")
            if reveal_event is not None
            else None
        )
        placement_size = safe_float(
            reveal_event.get("revealed_size") if reveal_event else None,
            default=0.0,
        )
        current_revealed_size = safe_float(
            order.get("revealed_size"),
            default=0.0,
        )
        if (
            not placement_client_order_id
            or not exchange_order_id
            or (
                reveal_exchange_order_id
                and str(reveal_exchange_order_id) != str(exchange_order_id)
            )
            or current_price is None
            or not Decimal(str(placement_size)).is_finite()
            or not Decimal(str(current_revealed_size)).is_finite()
            or placement_size <= 0
            or Decimal(str(current_revealed_size))
            != Decimal(str(placement_size))
        ):
            self.log_callback(
                "warning",
                {
                    "event": "stealth_anchor_rearm_missing_active_truth",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placement_client_order_id": placement_client_order_id,
                    "exchange_order_id": exchange_order_id,
                    "reveal_exchange_order_id": reveal_exchange_order_id,
                    "placement_size": placement_size,
                    "revealed_size": current_revealed_size,
                    "note": "Existing exchange order was left unchanged.",
                },
            )
            return False

        # Do not cancel a live placement if persisted condition-offset state
        # cannot be applied after the acknowledgement. Validate the exact
        # mutation on copies while the order is still safely REVEALED.
        try:
            if reprice_reason != StealthMutationKind.REHIDE.value:
                self._apply_reveal_condition_price_tracking(
                    deepcopy(order), deepcopy(state), desired_price,
                )
        except (TypeError, ValueError, OverflowError) as condition_error:
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_condition_state_invalid",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "error": str(condition_error),
                    "note": "Existing exchange order was left unchanged.",
                },
            )
            return False

        now = datetime.utcnow()
        had_next_reprice_at = "next_reprice_at" in state
        previous_next_reprice_at = state.get("next_reprice_at")
        if next_reprice_at is not None:
            state["next_reprice_at"] = next_reprice_at
        pending_rearm: PendingRearmState = {
            "placement_client_order_id": str(placement_client_order_id),
            "exchange_order_id": str(exchange_order_id),
            "placement_size": placement_size,
            "desired_limit_price": float(desired_price),
            "reprice_reason": reprice_reason,
            "requested_at": now.isoformat(),
        }
        state["pending_rearm"] = pending_rearm
        order["anchor_repricing_state_json"] = state
        try:
            intent_persisted = self._update_stealth_order(order)
        except Exception:
            intent_persisted = False
        if not intent_persisted:
            state.pop("pending_rearm", None)
            if had_next_reprice_at:
                state["next_reprice_at"] = previous_next_reprice_at
            else:
                state.pop("next_reprice_at", None)
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_intent_persistence_failed",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placement_client_order_id": placement_client_order_id,
                    "note": "Cancel was not requested; runtime paused.",
                },
            )
            return False
        self._notify_schedule_invalidated(order["stealth_order_id"])

        cancel_outcome = self._request_pending_anchor_rearm_cancel(
            order,
            state,
        )
        if cancel_outcome is None:
            return True
        if cancel_outcome is False:
            return False

        self.log_callback(
            "debug",
            {
                "event": "stealth_anchor_rearm_cancel_requested",
                "stealth_order_id": order["stealth_order_id"],
                "product_id": order["product_id"],
                "side": order["side"],
                "placement_client_order_id": placement_client_order_id,
                "exchange_order_id": exchange_order_id,
                "previous_price": current_price,
                "desired_price": desired_price,
                "reprice_reason": reprice_reason,
                "reference_price_source": state.get("last_reference_source"),
                "reference_price": state.get("last_reference_price"),
            },
        )
        return True

    def consume_anchor_rearm_cancellation(
        self,
        placement_client_order_id: str,
        *,
        exchange_order_id: Optional[str] = None,
        cumulative_filled_size: float = 0.0,
        number_of_fills: int = 0,
    ) -> Optional[StealthOrderStatus]:
        """Consume one authenticated cancel for a pending revealed rearm.

        ``None`` means the placement is unrelated to the persisted cancellation
        protocol. Any returned status means this path fully consumed the event:
        HIDDEN rearms the same order; a terminal result never creates a cancel
        replacement. Only unrequested exchange cancellations use generic handling.
        """

        order = self.find_stealth_order_by_placed_order_id(
            placement_client_order_id
        )
        if order is None:
            return None

        state = self._normalize_anchor_repricing_state(
            order.get("anchor_repricing_state_json")
        )
        reveal_event = self._find_reveal_event_for_placement(
            order,
            placement_client_order_id,
        )
        pending = state.get("pending_rearm")
        pending_placement_id = (
            pending.get("placement_client_order_id")
            if isinstance(pending, Mapping)
            else None
        )
        reported_filled_size = safe_float(
            cumulative_filled_size,
            default=0.0,
        )
        observed_filled_size = max(
            reported_filled_size,
            safe_float(order.get("executed_size"), default=0.0),
        )
        observed_number_of_fills = max(int(number_of_fills or 0), 0)

        if pending_placement_id != placement_client_order_id:
            is_consumed_rearm = bool(
                reveal_event
                and reveal_event.get("rearm_cancel_consumed") is True
            )
            if not is_consumed_rearm:
                return None

            try:
                current_status = StealthOrderStatus(order.get("status"))
            except (TypeError, ValueError):
                current_status = StealthOrderStatus.HIDDEN

            reveal_exchange_order_id = reveal_event.get("exchange_order_id")
            if (
                exchange_order_id
                and reveal_exchange_order_id
                and str(exchange_order_id)
                != str(reveal_exchange_order_id)
            ):
                get_runtime_controller().request_pause()
                self.log_callback(
                    "error",
                    {
                        "event": "stealth_anchor_rearm_consumed_exchange_mismatch",
                        "stealth_order_id": order.get("stealth_order_id"),
                        "placement_client_order_id": placement_client_order_id,
                        "cancelled_exchange_order_id": exchange_order_id,
                        "reveal_exchange_order_id": reveal_exchange_order_id,
                        "note": "Cancellation consumed; runtime paused for reconciliation.",
                    },
                )
                return current_status

            has_late_fill_evidence = (
                reported_filled_size > 0 or observed_number_of_fills > 0
            )
            if (
                has_late_fill_evidence
                and reveal_event.get("rearm_aborted_for_fill") is True
            ):
                # This placement never returned to hidden inventory: its fill
                # already won the original cancel race. A corrected cumulative
                # quantity may advance monotonically, but must not reclassify
                # the already-terminal outcome as a newly discovered late fill.
                persisted_executed_size = safe_float(
                    order.get("executed_size"),
                    default=0.0,
                )
                if reported_filled_size > persisted_executed_size:
                    previous_order = deepcopy(order)
                    order["executed_size"] = reported_filled_size
                    order["updated_at"] = datetime.utcnow()
                    fill_transition = self._build_lifecycle_transition(
                        order=order,
                        event=StealthLifecycleEvent.FILL_RECEIVED,
                        status_from=current_status,
                        status_to=current_status,
                        placement_client_order_id=placement_client_order_id,
                        exchange_order_id=reveal_exchange_order_id,
                        extra={
                            "size": (
                                reported_filled_size
                                - persisted_executed_size
                            ),
                            "cumulative_executed_size": reported_filled_size,
                            "late_fill_correction": True,
                        },
                    )
                    try:
                        persisted = self._commit_lifecycle_state(
                            order,
                            expected_status=current_status,
                            transitions=(fill_transition,),
                        )
                    except Exception:
                        persisted = False
                    if not persisted:
                        order.clear()
                        order.update(previous_order)
                        get_runtime_controller().request_pause()
                return current_status

            late_fill_requires_containment = (
                has_late_fill_evidence
                and (
                    reveal_event.get("late_fill_contained") is not True
                    or reported_filled_size
                    > safe_float(order.get("executed_size"), default=0.0)
                )
            )
            if (
                late_fill_requires_containment
            ):
                # A corrected terminal replay arrived after this placement's
                # cancellation was already consumed. Persist a fail-closed
                # terminal state before doing anything to a newer placement.
                previous_order = deepcopy(order)
                now = datetime.utcnow()
                active_placement_id = state.get(
                    "active_placement_client_order_id"
                )
                newer_placement_is_live = bool(
                    active_placement_id
                    and str(active_placement_id)
                    != str(placement_client_order_id)
                )
                containment_cancel_ready = False

                if newer_placement_is_live:
                    containment_cancel_ready = (
                        self._prepare_active_terminal_cancel_intent(
                            order,
                            state,
                            reprice_reason="late_rearm_fill_containment",
                            requested_at=now,
                            identity_invalid_event=(
                                "stealth_anchor_rearm_late_fill_"
                                "containment_identity_invalid"
                            ),
                            filled_placement_client_order_id=(
                                placement_client_order_id
                            ),
                        )
                    )
                    terminal_status = StealthOrderStatus.ERROR
                else:
                    terminal_status = StealthOrderStatus.CANCELLED
                    if active_placement_id == placement_client_order_id:
                        state["active_placement_client_order_id"] = None
                        state["active_exchange_order_id"] = None
                        state["active_exchange_price"] = None
                    order["revealed_size"] = 0.0
                    order["remaining_size"] = 0.0
                    order["visibility_score"] = 0.0

                order["executed_size"] = max(
                    safe_float(order.get("executed_size"), default=0.0),
                    reported_filled_size,
                )
                order["status"] = terminal_status.value
                order["failure_reason"] = (
                    "Late fill evidence arrived after a revealed placement "
                    "cancellation was already consumed"
                )
                order["anchor_repricing_state_json"] = state
                order["updated_at"] = now
                reveal_event["late_fill_contained"] = True
                reveal_event["late_fill_size"] = reported_filled_size
                reveal_event["late_fill_number_of_fills"] = (
                    observed_number_of_fills
                )
                fill_delta = max(
                    0.0,
                    safe_float(order.get("executed_size"), default=0.0)
                    - safe_float(
                        previous_order.get("executed_size"),
                        default=0.0,
                    ),
                )
                transition_extra = {
                    "size": fill_delta,
                    "cumulative_executed_size": order.get("executed_size"),
                    "reason": order["failure_reason"],
                    "failure_reason": order["failure_reason"],
                    "late_fill_containment": True,
                }
                transitions: List[StealthLifecycleTransition] = []
                if fill_delta > 0:
                    fill_order = dict(order)
                    fill_order["status"] = current_status.value
                    transitions.append(
                        self._build_lifecycle_transition(
                            order=fill_order,
                            event=StealthLifecycleEvent.FILL_RECEIVED,
                            status_from=current_status,
                            status_to=current_status,
                            placement_client_order_id=(
                                placement_client_order_id
                            ),
                            exchange_order_id=reveal_exchange_order_id,
                            extra=transition_extra,
                        )
                    )
                terminal_event = (
                    StealthLifecycleEvent.ERROR
                    if terminal_status is StealthOrderStatus.ERROR
                    else StealthLifecycleEvent.CANCELLED
                )
                if terminal_status is not current_status:
                    transitions.append(
                        self._build_lifecycle_transition(
                            order=order,
                            event=terminal_event,
                            status_from=current_status,
                            status_to=terminal_status,
                            placement_client_order_id=(
                                placement_client_order_id
                            ),
                            exchange_order_id=reveal_exchange_order_id,
                            extra=transition_extra,
                        )
                    )
                try:
                    persisted = self._commit_lifecycle_state(
                        order,
                        expected_status=current_status,
                        transitions=transitions,
                        placement_client_order_id=placement_client_order_id,
                        placement_status=OrderStatus.CANCELLED,
                        logical_status=OrderStatus.CANCELLED,
                    )
                except Exception:
                    persisted = False
                if not persisted:
                    order.clear()
                    order.update(previous_order)
                    get_runtime_controller().request_pause()
                    return current_status

                get_runtime_controller().request_pause()
                self.log_callback(
                    "error",
                    {
                        "event": "stealth_anchor_rearm_late_fill_evidence",
                        "stealth_order_id": order.get("stealth_order_id"),
                        "placement_client_order_id": placement_client_order_id,
                        "cumulative_filled_size": reported_filled_size,
                        "number_of_fills": observed_number_of_fills,
                        "newer_active_placement_client_order_id": (
                            active_placement_id
                            if newer_placement_is_live
                            else None
                        ),
                        "containment_cancel_persisted": (
                            containment_cancel_ready
                        ),
                        "note": "Runtime paused after durable fail-closed transition.",
                    },
                )
                self._notify_schedule_invalidated(order["stealth_order_id"])
                if containment_cancel_ready:
                    self._request_pending_anchor_rearm_cancel(order, state)
                return terminal_status

            if has_late_fill_evidence:
                return current_status
            return current_status

        previous_order = deepcopy(order)
        raw_return_to_hidden = pending.get("return_to_hidden", True)
        if not isinstance(raw_return_to_hidden, bool):
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_invalid_return_mode",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placement_client_order_id": placement_client_order_id,
                    "return_to_hidden": raw_return_to_hidden,
                    "note": "Cancellation consumed; intent retained.",
                },
            )
            try:
                return StealthOrderStatus(order.get("status"))
            except (TypeError, ValueError):
                return StealthOrderStatus.REVEALED
        return_to_hidden = raw_return_to_hidden
        try:
            current_status = StealthOrderStatus(order.get("status"))
        except (TypeError, ValueError):
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_invalid_local_status",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "status": order.get("status"),
                    "note": "Cancellation consumed; runtime paused.",
                },
            )
            return StealthOrderStatus.REVEALED
        if (
            current_status is not StealthOrderStatus.REVEALED
            and return_to_hidden
        ):
            # Terminal/local truth always wins over a stale persisted intent;
            # never resurrect it into HIDDEN on a later cancel replay.
            if reveal_event is None:
                get_runtime_controller().request_pause()
                return current_status
            state.pop("pending_rearm", None)
            order["anchor_repricing_state_json"] = state
            reveal_event["rearm_cancel_consumed"] = True
            reveal_event["rearm_aborted_for_terminal_state"] = True
            try:
                persisted = self._update_stealth_order(order)
            except Exception:
                persisted = False
            if not persisted:
                order.clear()
                order.update(previous_order)
                get_runtime_controller().request_pause()
            return current_status

        active_placement_id = state.get("active_placement_client_order_id")
        if active_placement_id != placement_client_order_id:
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_active_placement_mismatch",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "pending_placement_client_order_id": placement_client_order_id,
                    "active_placement_client_order_id": active_placement_id,
                    "note": "Cancellation consumed; runtime paused for reconciliation.",
                },
            )
            try:
                return StealthOrderStatus(order.get("status"))
            except ValueError:
                return StealthOrderStatus.REVEALED

        active_exchange_order_id = state.get("active_exchange_order_id")
        pending_exchange_order_id = pending.get("exchange_order_id")
        reveal_exchange_order_id = (
            reveal_event.get("exchange_order_id")
            if reveal_event is not None
            else None
        )
        expected_exchange_order_id = (
            pending_exchange_order_id or active_exchange_order_id
        )
        if (
            (
                pending_exchange_order_id
                and active_exchange_order_id
                and str(pending_exchange_order_id)
                != str(active_exchange_order_id)
            )
            or (
                reveal_exchange_order_id
                and expected_exchange_order_id
                and str(reveal_exchange_order_id)
                != str(expected_exchange_order_id)
            )
            or (
                exchange_order_id
                and expected_exchange_order_id
                and str(exchange_order_id)
                != str(expected_exchange_order_id)
            )
        ):
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_exchange_order_mismatch",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placement_client_order_id": placement_client_order_id,
                    "cancelled_exchange_order_id": exchange_order_id,
                    "pending_exchange_order_id": pending_exchange_order_id,
                    "active_exchange_order_id": active_exchange_order_id,
                    "reveal_exchange_order_id": reveal_exchange_order_id,
                    "note": "Cancellation consumed; runtime paused for reconciliation.",
                },
            )
            try:
                return StealthOrderStatus(order.get("status"))
            except ValueError:
                return StealthOrderStatus.REVEALED

        now = datetime.utcnow()

        is_operator_cancel = (
            not return_to_hidden
            and current_status is StealthOrderStatus.CANCELLED
        )
        apply_cancel_fill_guard = return_to_hidden or is_operator_cancel
        cancel_fill_size = (
            reported_filled_size
            if is_operator_cancel
            else observed_filled_size
        )
        if (
            apply_cancel_fill_guard
            and observed_number_of_fills > 0
            and cancel_fill_size <= 0
        ):
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_fill_size_unavailable",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placement_client_order_id": placement_client_order_id,
                    "number_of_fills": observed_number_of_fills,
                    "note": "Rearm retained for exact fill reconciliation.",
                },
            )
            return current_status

        if apply_cancel_fill_guard and cancel_fill_size > 0:
            state.pop("pending_rearm", None)
            state["active_placement_client_order_id"] = None
            state["active_exchange_order_id"] = None
            state["active_exchange_price"] = None
            order["anchor_repricing_state_json"] = state
            order["executed_size"] = max(
                safe_float(order.get("executed_size"), default=0.0),
                cancel_fill_size,
            )
            order["revealed_size"] = 0.0
            order["remaining_size"] = 0.0
            order["visibility_score"] = 0.0
            order["status"] = StealthOrderStatus.CANCELLED.value
            order["failure_reason"] = (
                "Anchor rearm aborted because the placement filled while "
                "cancellation was pending"
            )
            order["updated_at"] = now
            if reveal_event is not None:
                reveal_event["cancelled_for_reprice"] = (
                    pending.get("reprice_reason") != StealthMutationKind.REHIDE.value
                )
                reveal_event["rearm_cancel_consumed"] = True
                reveal_event["rearm_aborted_for_fill"] = True
                reveal_event["reprice_reason"] = pending.get("reprice_reason")
                if is_operator_cancel:
                    reveal_event["operator_cancel_supersession"] = True
                    reveal_event["operator_cancel_consumed"] = True
            fill_delta = max(
                0.0,
                safe_float(order.get("executed_size"), default=0.0)
                - safe_float(
                    previous_order.get("executed_size"),
                    default=0.0,
                ),
            )
            transition_extra = {
                "size": fill_delta,
                "cumulative_executed_size": order.get("executed_size"),
                "placed_order_id": placement_client_order_id,
                "exchange_order_id": expected_exchange_order_id,
                "reason": order["failure_reason"],
                "failure_reason": order["failure_reason"],
            }
            transitions: List[StealthLifecycleTransition] = []
            if fill_delta > 0:
                fill_order = dict(order)
                fill_order["status"] = current_status.value
                transitions.append(
                    self._build_lifecycle_transition(
                        order=fill_order,
                        event=StealthLifecycleEvent.FILL_RECEIVED,
                        status_from=current_status,
                        status_to=current_status,
                        placement_client_order_id=placement_client_order_id,
                        exchange_order_id=expected_exchange_order_id,
                        extra=transition_extra,
                    )
                )
            if current_status is not StealthOrderStatus.CANCELLED:
                transitions.append(
                    self._build_lifecycle_transition(
                        order=order,
                        event=StealthLifecycleEvent.CANCELLED,
                        status_from=current_status,
                        status_to=StealthOrderStatus.CANCELLED,
                        placement_client_order_id=placement_client_order_id,
                        exchange_order_id=expected_exchange_order_id,
                        extra=transition_extra,
                    )
                )
            try:
                persisted = self._commit_lifecycle_state(
                    order,
                    expected_status=current_status,
                    transitions=transitions,
                    placement_client_order_id=placement_client_order_id,
                    placement_status=OrderStatus.CANCELLED,
                    logical_status=OrderStatus.CANCELLED,
                )
            except Exception as persistence_error:
                persisted = False
                self.log_callback(
                    "error",
                    {
                        "event": "stealth_anchor_rearm_fill_persistence_error",
                        "stealth_order_id": order.get("stealth_order_id"),
                        "placement_client_order_id": placement_client_order_id,
                        "error": str(persistence_error),
                    },
                )
            if not persisted:
                order.clear()
                order.update(previous_order)
                get_runtime_controller().request_pause()
                return current_status
            get_runtime_controller().request_pause()
            if reveal_event is not None:
                self._record_reveal_event(order, reveal_event)
            self._notify_schedule_invalidated(order["stealth_order_id"])
            return StealthOrderStatus.CANCELLED

        if not return_to_hidden:
            if current_status not in {
                StealthOrderStatus.CANCELLED,
                StealthOrderStatus.EXECUTED,
                StealthOrderStatus.ERROR,
            }:
                get_runtime_controller().request_pause()
                self.log_callback(
                    "error",
                    {
                        "event": "stealth_terminal_cancel_invalid_status",
                        "stealth_order_id": order.get("stealth_order_id"),
                        "placement_client_order_id": placement_client_order_id,
                        "status": current_status.value,
                    },
                )
                return current_status

            logical_status = (
                OrderStatus.FILLED
                if current_status is StealthOrderStatus.EXECUTED
                else OrderStatus.CANCELLED
            )
            terminal_cancel_has_fill_evidence = (
                reported_filled_size > 0 or observed_number_of_fills > 0
            )
            state.pop("pending_rearm", None)
            state["active_placement_client_order_id"] = None
            state["active_exchange_order_id"] = None
            state["active_exchange_price"] = None
            order["anchor_repricing_state_json"] = state
            order["revealed_size"] = 0.0
            order["remaining_size"] = 0.0
            order["visibility_score"] = 0.0
            order["updated_at"] = now
            if reveal_event is not None:
                reveal_event["rearm_cancel_consumed"] = True
                reveal_event["rearm_aborted_for_terminal_state"] = True
                if is_operator_cancel:
                    reveal_event["operator_cancel_supersession"] = True
                    reveal_event["operator_cancel_consumed"] = True
                if terminal_cancel_has_fill_evidence:
                    # The placement-scoped fill ledger was ingested before
                    # this cancellation was consumed. Preserve that source
                    # fact here without guessing how two placements should be
                    # combined into the logical stealth-order aggregate.
                    reveal_event[
                        "terminal_cancel_cumulative_filled_size"
                    ] = reported_filled_size
                    reveal_event["terminal_cancel_number_of_fills"] = (
                        observed_number_of_fills
                    )
            try:
                persisted = self._commit_lifecycle_state(
                    order,
                    expected_status=current_status,
                    transitions=(),
                    placement_client_order_id=placement_client_order_id,
                    placement_status=OrderStatus.CANCELLED,
                    logical_status=logical_status,
                )
            except Exception:
                persisted = False
            if not persisted:
                order.clear()
                order.update(previous_order)
                get_runtime_controller().request_pause()
                return current_status

            if terminal_cancel_has_fill_evidence:
                get_runtime_controller().request_pause()
                self.log_callback(
                    "error",
                    {
                        "event": "stealth_terminal_cancel_fill_evidence",
                        "stealth_order_id": order.get("stealth_order_id"),
                        "placement_client_order_id": (
                            placement_client_order_id
                        ),
                        "cumulative_filled_size": reported_filled_size,
                        "number_of_fills": observed_number_of_fills,
                        "terminal_status": current_status.value,
                        "note": (
                            "Placement-scoped fill evidence preserved; "
                            "aggregate execution was not recomputed."
                        ),
                    },
                )
            self._notify_schedule_invalidated(order["stealth_order_id"])
            # Intentional and safety cancellations are fully consumed. Neither
            # may fall through to the external-cancellation replacement policy.
            return current_status

        placement_size = safe_float(
            pending.get("placement_size"),
            default=safe_float(
                reveal_event.get("revealed_size") if reveal_event else None,
                default=0.0,
            ),
        )
        desired_price = safe_float(
            pending.get("desired_limit_price"),
            default=0.0,
        )
        reveal_event_size = safe_float(
            reveal_event.get("revealed_size") if reveal_event else None,
            default=0.0,
        )
        current_revealed_size = safe_float(
            order.get("revealed_size"),
            default=0.0,
        )
        placement_size_decimal = Decimal(str(placement_size))
        reveal_event_size_decimal = Decimal(str(reveal_event_size))
        current_revealed_size_decimal = Decimal(str(current_revealed_size))
        desired_price_decimal = Decimal(str(desired_price))
        inventory_is_single_live_placement = (
            placement_size_decimal.is_finite()
            and reveal_event_size_decimal.is_finite()
            and current_revealed_size_decimal.is_finite()
            and placement_size_decimal > 0
            and placement_size_decimal == reveal_event_size_decimal
            and placement_size_decimal == current_revealed_size_decimal
        )
        desired_price_is_valid = (
            desired_price_decimal.is_finite() and desired_price_decimal > 0
        )
        if not inventory_is_single_live_placement or not desired_price_is_valid:
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_invalid_persisted_intent",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placement_client_order_id": placement_client_order_id,
                    "placement_size": placement_size,
                    "reveal_event_size": reveal_event_size,
                    "current_revealed_size": current_revealed_size,
                    "desired_price": desired_price,
                },
            )
            return StealthOrderStatus.REVEALED

        # Preserve the original condition/limit baseline until the authenticated
        # cancel makes the new hidden intent authoritative.
        is_manual_rehide = pending.get("reprice_reason") == StealthMutationKind.REHIDE.value
        try:
            if not is_manual_rehide:
                self._apply_reveal_condition_price_tracking(
                    order, state, desired_price,
                )
        except (TypeError, ValueError, OverflowError) as condition_error:
            order.clear()
            order.update(previous_order)
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_condition_apply_failed",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placement_client_order_id": placement_client_order_id,
                    "error": str(condition_error),
                },
            )
            return StealthOrderStatus.REVEALED
        reveal_event = self._mark_reveal_event_cancelled_for_reprice(
            order,
            placement_client_order_id,
            str(pending.get("reprice_reason") or "anchor_rearm"),
        )
        if reveal_event is not None:
            reveal_event["rearm_cancel_consumed"] = True
            reveal_event["reference_price_source"] = state.get(
                "last_reference_source"
            )
            reveal_event["reference_price"] = state.get("last_reference_price")
            reveal_event["reference_bid"] = state.get("last_reference_bid")
            reveal_event["reference_ask"] = state.get("last_reference_ask")

        total_size = safe_float(order.get("total_size"), default=0.0)
        revealed_size = max(
            0.0,
            safe_float(order.get("revealed_size"), default=0.0)
            - placement_size,
        )
        order["revealed_size"] = revealed_size
        order["remaining_size"] = max(0.0, total_size - revealed_size)
        order["visibility_score"] = (
            revealed_size / total_size if total_size > 0 else 0.0
        )
        order["limit_price"] = desired_price
        order["condition_first_met_at"] = None
        order["condition_confirmed_at"] = None
        order["status"] = StealthOrderStatus.HIDDEN.value
        order["failure_reason"] = None
        order["updated_at"] = now

        state.pop("pending_rearm", None)
        state["active_placement_client_order_id"] = None
        state["active_exchange_order_id"] = None
        state["active_exchange_price"] = None
        state["current_logical_limit_price"] = desired_price
        state["reveal_armed_at"] = now.isoformat()
        if not is_manual_rehide:
            state["last_reprice_at"] = now.isoformat()
            state["reprice_reason"] = pending.get("reprice_reason")
            state.pop("last_profitability_block_reason", None)
            history = state.get("reprice_history")
            if not isinstance(history, list):
                history = []
                state["reprice_history"] = history
            history.append(now.isoformat())
        order["anchor_repricing_state_json"] = state
        reset_reason = (
            "Manual rehide returned revealed placement to hidden"
            if is_manual_rehide
            else "Anchor reprice returned revealed placement to hidden"
        )
        reset_transition = self._build_lifecycle_transition(
            order=order,
            event=StealthLifecycleEvent.CONDITION_RESET,
            status_from=current_status,
            status_to=StealthOrderStatus.HIDDEN,
            placement_client_order_id=placement_client_order_id,
            occurred_at=now,
            extra={
                "reason": reset_reason,
                "new_limit_price": desired_price,
            },
        )

        try:
            persisted = self._commit_lifecycle_state(
                order,
                expected_status=current_status,
                transitions=(reset_transition,),
                placement_client_order_id=placement_client_order_id,
                placement_status=OrderStatus.CANCELLED,
                logical_status=OrderStatus.PENDING,
            )
        except Exception as persistence_error:
            persisted = False
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_completion_persistence_error",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placement_client_order_id": placement_client_order_id,
                    "error": str(persistence_error),
                },
            )
        if not persisted:
            order.clear()
            order.update(previous_order)
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_completion_persistence_failed",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placement_client_order_id": placement_client_order_id,
                    "note": "Runtime paused; persisted pending intent retained.",
                },
            )
            return StealthOrderStatus.REVEALED

        if reveal_event is not None:
            self._record_reveal_event(order, reveal_event)
        self.log_callback(
            "info",
            {
                "event": "stealth_anchor_rearm_completed",
                "stealth_order_id": order["stealth_order_id"],
                "placement_client_order_id": placement_client_order_id,
                "hidden_size": order["remaining_size"],
                "new_limit_price": desired_price,
            },
        )
        self._notify_schedule_invalidated(order["stealth_order_id"])
        return StealthOrderStatus.HIDDEN

    def _persist_anchor_rearm_parent_statuses(
        self,
        order: Dict[str, Any],
        placement_client_order_id: str,
        *,
        logical_status: OrderStatus,
        placement_status: OrderStatus = OrderStatus.CANCELLED,
    ) -> bool:
        """Persist placement and logical execution truth before rearming."""

        logical_client_order_id = None
        try:
            logical_client_order_id = str(order["stealth_order_id"])
            update_result = self._stealth_parent_persistence.update_order_parent_execution_statuses(
                placement_client_order_id,
                placement_status.value,
                logical_status=logical_status.value,
                expected_execution_owner_client_order_id=(
                    logical_client_order_id
                ),
            )
            placement_updated = bool(
                update_result.get("placement_updated")
            )
            logical_updated = bool(
                update_result.get("execution_owner_updated")
            )
        except Exception as error:
            placement_updated = False
            logical_updated = False
            update_result = None
            self.log_callback(
                "error",
                {
                    "event": "stealth_anchor_rearm_parent_status_failed",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placement_client_order_id": placement_client_order_id,
                    "logical_client_order_id": logical_client_order_id,
                    "error": str(error),
                },
            )
        if placement_updated and logical_updated:
            return True

        get_runtime_controller().request_pause()
        self.log_callback(
            "error",
            {
                "event": "stealth_anchor_rearm_parent_status_incomplete",
                "stealth_order_id": order.get("stealth_order_id"),
                "placement_client_order_id": placement_client_order_id,
                "logical_client_order_id": logical_client_order_id,
                "placement_rows_updated": placement_updated,
                "logical_rows_updated": logical_updated,
                "guard_result": update_result,
                "note": "Runtime paused before reveal scheduling.",
            },
        )
        return False

    # ------------------------------------------------------------------
    # Move REVEALED stealth order (cancel-and-replace at new price)
    # ------------------------------------------------------------------
    #
    # Coinbase exposes no order-edit endpoint, so an operator "move" remains
    # a direct cancel-and-replace: cancel the existing exchange order, place a
    # fresh one at the new price, and reset per-order reveal/repricing state.
    # Automatic anchor repricing is deliberately different: it cancels back
    # to HIDDEN and lets the existing reveal policy own any later placement.
    #
    # Concurrency: both ``build_stealth_move_plan`` and
    # ``execute_stealth_move`` are designed to be invoked from the
    # dashboard websocket thread, while the ticker-driven reprice loop
    # runs in the user-event thread. ``execute_stealth_move`` claims the
    # MOVE mutation slot before any exchange call; the reprice loop
    # claims the REPRICE slot for each iteration. The wrapper layer
    # enforces cross-kind exclusion per stealth order id (see
    # :meth:`try_claim_mutation`).
    #
    # v1 scope (pinned by tests/regression/test_stealth_move_revealed.py):
    # - Order must be REVEALED with executed_size == 0.
    # - Move resets ``anchor_repricing_state_json`` to defaults.
    # - Flat hierarchy preserved via ``resolve_stealth_chain_root``.
    # - Failure after cancel succeeds → stealth order set to CANCELLED.

    def build_stealth_move_plan(
        self,
        stealth_order_id: str,
        new_limit_price: float,
        *,
        new_target_movement: Optional[float] = None,
        new_target_movement_type: Optional[str] = None,
        reason: Optional[Any] = None,
        notes: Optional[str] = None,
    ) -> "StealthMovePlan":
        """Build an immutable plan for moving a REVEALED stealth order.

        Validates eligibility (REVEALED status, no partial fill, valid
        price, active exchange order id), captures the old placement's
        identity and price for the audit row, and composes a
        :class:`RevealExecutionPlan` describing the *new* placement using
        ``CONFIGURED_LIMIT`` policy — the user is choosing the new price
        explicitly, so no policy-based price discovery happens at move
        time. The stealth order's persisted ``reveal_pricing_policy``
        stays untouched and continues to govern any future automatic
        repricing on the new placement.

        Raises:
            StealthMoveError: validation failed; nothing has been mutated.
        """
        from core.enums import (
            RevealPriceSource,
            RevealPricingPolicy,
            StealthMoveReason,
            StealthOrderStatus,
        )
        from core.exceptions import StealthMoveError
        from core.models import RevealExecutionPlan, StealthMovePlan

        order = self._get_stealth_order(stealth_order_id)
        if order is None:
            raise StealthMoveError(
                f"stealth order {stealth_order_id!r} not found",
                stealth_order_id=stealth_order_id,
                stage="validate",
            )

        status = str(order.get("status") or "")
        if status != StealthOrderStatus.REVEALED.value:
            raise StealthMoveError(
                f"cannot move stealth order {stealth_order_id!r}: "
                f"status is {status!r}, expected REVEALED",
                stealth_order_id=stealth_order_id,
                stage="validate",
            )

        executed_size = safe_float(order.get("executed_size"), default=0.0)
        if executed_size > 0:
            raise StealthMoveError(
                f"cannot move stealth order {stealth_order_id!r}: "
                f"executed_size={executed_size} (v1 supports zero-fill moves only; "
                f"partial-fill / reduce-only moves are out of scope)",
                stealth_order_id=stealth_order_id,
                stage="validate",
            )

        new_price = safe_float(new_limit_price, default=0.0)
        if new_price <= 0:
            raise StealthMoveError(
                f"new_limit_price must be > 0, got {new_limit_price!r}",
                stealth_order_id=stealth_order_id,
                stage="validate",
            )

        price_check = normalize_price_for_product(
            new_price,
            product_id=str(order.get("product_id") or ""),
            side=order.get("side"),
            policy=PriceRoundingPolicy.SIDE_CONSERVATIVE,
            metadata_reader=self._get_product_metadata,
        )
        if not price_check.ok or price_check.effective_price is None:
            raise StealthMoveError(
                f"new_limit_price failed product boundary validation: "
                f"{price_check.reason}",
                stealth_order_id=stealth_order_id,
                stage="validate",
            )
        new_price = float(price_check.effective_price)

        state = self._normalize_anchor_repricing_state(
            order.get("anchor_repricing_state_json")
        )
        if isinstance(state.get("pending_rearm"), Mapping):
            raise StealthMoveError(
                f"cannot move stealth order {stealth_order_id!r}: "
                "an anchor rearm cancellation is pending",
                stealth_order_id=stealth_order_id,
                stage="validate",
            )
        old_exchange_order_id = state.get("active_exchange_order_id")
        if not old_exchange_order_id:
            raise StealthMoveError(
                f"cannot move stealth order {stealth_order_id!r}: "
                f"no active_exchange_order_id in repricing state "
                f"(was the order revealed?)",
                stealth_order_id=stealth_order_id,
                stage="validate",
            )
        old_submitted_price = safe_float(
            state.get("active_exchange_price"),
            default=safe_float(order.get("limit_price"), default=0.0),
        )

        market_data = self._get_current_market_data(order.get("product_id", "")) or {}

        # Compose a RevealExecutionPlan describing the *new* placement.
        # The user picked the price explicitly → CONFIGURED_LIMIT policy
        # with no fallback; this is symmetric with how parent moves
        # work today (operator chooses the new price).
        reveal_plan = RevealExecutionPlan(
            configured_limit_price=new_price,
            submitted_limit_price=new_price,
            reveal_pricing_policy=RevealPricingPolicy.CONFIGURED_LIMIT.value,
            reveal_price_source=RevealPriceSource.CONFIGURED_LIMIT.value,
            fallback_used=False,
            market_source=market_data.get("source"),
            market_bid=safe_float(market_data.get("bid"), default=None),
            market_ask=safe_float(market_data.get("ask"), default=None),
        )

        target_movement, target_movement_type, target_movement_source = \
            self._resolve_target_movement_for_plan(stealth_order_id, order)
        reveal_plan.target_movement = (
            new_target_movement if new_target_movement is not None else target_movement
        )
        reveal_plan.target_movement_type = (
            new_target_movement_type if new_target_movement_type is not None
            else target_movement_type
        )
        reveal_plan.target_movement_source = target_movement_source

        try:
            root_parent_for_placement = resolve_stealth_chain_root(order)
        except Exception:
            root_parent_for_placement = order.get("parent_order_id") or stealth_order_id

        return StealthMovePlan(
            stealth_order_id=stealth_order_id,
            root_parent_client_order_id=root_parent_for_placement,
            old_exchange_order_id=str(old_exchange_order_id),
            old_submitted_price=old_submitted_price,
            new_configured_limit_price=new_price,
            reveal_plan=reveal_plan,
            reason=reason or StealthMoveReason.MANUAL_USER_MOVE,
            new_target_movement=new_target_movement,
            new_target_movement_type=new_target_movement_type,
            reset_repricing_state=True,
            reset_reveal_counters=True,
            notes=notes,
            market_bid=safe_float(market_data.get("bid"), default=None),
            market_ask=safe_float(market_data.get("ask"), default=None),
        )

    def execute_stealth_move(self, plan: "StealthMovePlan") -> "StealthMoveResult":
        """Execute a previously-built :class:`StealthMovePlan`.

        Acquires the MOVE mutation claim, cancels the old exchange
        order, places a fresh one at ``plan.reveal_plan.submitted_limit_price``,
        resets per-order reveal/repricing state, and persists the
        stealth order plus a follow-on reveal-event audit record.

        Failure handling:
        - If the claim cannot be acquired, raise without side effects.
        - If the cancel call raises, raise without side effects.
        - If placement fails **after** cancellation succeeds, mark the
          stealth order ``ERROR`` and persist the placement failure.

        Returns:
            :class:`StealthMoveResult` with the new placement's internal
            client_order_id, the exchange order id (when present in the
            REST response), and the submitted limit price.

        Raises:
            StealthMoveError: see ``stage`` field for where it failed.
        """
        from core.enums import StealthMutationKind, StealthOrderStatus
        from core.exceptions import StealthMoveError

        sid = plan.stealth_order_id
        if not self.try_claim_mutation(StealthMutationKind.MOVE, sid):
            raise StealthMoveError(
                f"another mutation is in flight for stealth order {sid!r}",
                stealth_order_id=sid,
                stage="claim",
            )

        try:
            order = self._get_stealth_order(sid)
            if order is None:
                raise StealthMoveError(
                    f"stealth order {sid!r} disappeared between plan-build and execute",
                    stealth_order_id=sid,
                    stage="validate",
                )

            current_state = self._normalize_anchor_repricing_state(
                order.get("anchor_repricing_state_json")
            )
            if isinstance(current_state.get("pending_rearm"), Mapping):
                raise StealthMoveError(
                    f"cannot move stealth order {sid!r}: "
                    "an anchor rearm cancellation is pending",
                    stealth_order_id=sid,
                    stage="validate",
                )

            new_price = safe_float(
                plan.reveal_plan.submitted_limit_price,
                default=plan.new_configured_limit_price,
            )
            price_check = normalize_price_for_product(
                new_price,
                product_id=str(order.get("product_id") or ""),
                side=order.get("side"),
                policy=PriceRoundingPolicy.SIDE_CONSERVATIVE,
                metadata_reader=self._get_product_metadata,
            )
            if not price_check.ok or price_check.effective_price is None:
                raise StealthMoveError(
                    f"move price failed product boundary validation: "
                    f"{price_check.reason}",
                    stealth_order_id=sid,
                    stage="validate",
                )
            new_price = float(price_check.effective_price)
            old_placement_client_order_id = order.get(
                "anchor_repricing_state_json", {}
            ).get("active_placement_client_order_id")

            rest_client = self._require_rest_client()

            # Prepare the replacement identity before cancelling the live
            # order. If admission fails, neither exchange mutation occurs.
            placement_client_order_id = str(uuid.uuid4())
            placement_size = safe_float(
                order.get("remaining_size"),
                default=0.0,
            )
            try:
                inherited_tm, inherited_tm_type, _src = \
                    self._resolve_target_movement_for_plan(sid, order)
                effective_tm = (
                    plan.new_target_movement
                    if plan.new_target_movement is not None
                    else inherited_tm
                )
                effective_tm_type = (
                    plan.new_target_movement_type
                    if plan.new_target_movement_type is not None
                    else inherited_tm_type
                )
                move_intent = StealthPlacementAttemptIntent(
                    attempt_id=str(uuid.uuid4()),
                    placement_client_order_id=placement_client_order_id,
                    stealth_order_id=sid,
                    root_client_order_id=plan.root_parent_client_order_id,
                    kind=StealthPlacementAttemptKind.MOVE,
                    product_id=str(order["product_id"]),
                    side=OrderSide(str(order["side"]).upper()),
                    size=Decimal(str(placement_size)),
                    limit_price=Decimal(str(new_price)),
                    post_only=False,
                    target_movement=Decimal(str(effective_tm or 0)),
                    target_movement_type=TargetMovementType(
                        effective_tm_type
                        or TargetMovementType.PERCENTAGE.value
                    ),
                    max_order_replacement=int(
                        order.get("max_order_replacements") or 0
                    ),
                    context={
                        "move_reason": (
                            plan.reason.value
                            if plan.reason is not None
                            else None
                        ),
                        "move_notes": plan.notes,
                        "previous_exchange_order_id": (
                            plan.old_exchange_order_id
                        ),
                        "previous_submitted_price": (
                            plan.old_submitted_price
                        ),
                        "market_bid": plan.market_bid,
                        "market_ask": plan.market_ask,
                        "market_source": plan.reveal_plan.market_source,
                    },
                )
            except (TypeError, ValueError) as intent_error:
                get_runtime_controller().request_pause()
                raise StealthMoveError(
                    f"move placement intent is invalid: {intent_error}",
                    stealth_order_id=sid,
                    stage="prepare",
                ) from intent_error
            if not self._prepare_durable_placement_attempt(order, move_intent):
                raise StealthMoveError(
                    "move placement admission did not complete; runtime paused",
                    stealth_order_id=sid,
                    stage="prepare",
                )

            # === CANCEL ===
            try:
                with get_runtime_controller().track_inflight(INFLIGHT_REST_PLACE):
                    rest_client.cancel_orders(order_ids=[plan.old_exchange_order_id])
            except Exception as cancel_exc:
                self._abort_durable_placement_attempt(
                    order,
                    placement_client_order_id=placement_client_order_id,
                    failure_reason=f"old-order cancel failed: {cancel_exc}",
                )
                self.log_callback(
                    "error",
                    {
                        "event": "stealth_move_cancel_failed",
                        "stealth_order_id": sid,
                        "old_exchange_order_id": plan.old_exchange_order_id,
                        "error": str(cancel_exc),
                    },
                )
                try:
                    self._stealth_order_persistence.insert_stealth_order_move(
                        stealth_order_id=sid,
                        old_placement_client_order_id=old_placement_client_order_id,
                        old_exchange_order_id=plan.old_exchange_order_id,
                        old_submitted_price=plan.old_submitted_price,
                        new_submitted_price=new_price,
                        reason=plan.reason.value if plan.reason is not None else None,
                        notes=plan.notes,
                        status="cancel_failed",
                        error_message=str(cancel_exc),
                        market_bid=plan.market_bid,
                        market_ask=plan.market_ask,
                    )
                except Exception:
                    pass
                raise StealthMoveError(
                    f"cancel failed for {plan.old_exchange_order_id!r}: {cancel_exc}",
                    stealth_order_id=sid,
                    stage="cancel",
                ) from cancel_exc

            # Mark the existing reveal event as cancelled-for-move (audit).
            self._mark_reveal_event_cancelled_for_reprice(
                order,
                old_placement_client_order_id,
                f"move:{plan.reason.value if plan.reason is not None else 'unknown'}",
            )

            # === PLACE ===
            order_result = None
            try:
                with get_runtime_controller().track_inflight(INFLIGHT_REST_PLACE):
                    order_result = rest_client.place_limit_order(
                        product_id=order["product_id"],
                        side=order["side"],
                        limit_price=str(new_price),
                        base_size=str(placement_size),
                        client_order_id=placement_client_order_id,
                        post_only=False,
                    )
                classification = classify_placement_response(
                    order_result,
                    expected_client_order_id=placement_client_order_id,
                )
            except Exception as place_exception:
                classification = classify_placement_response(
                    expected_client_order_id=placement_client_order_id,
                    exception=place_exception,
                )

            if not classification.accepted:
                failure_reason = (
                    classification.failure_reason
                    or f"placement outcome {classification.outcome.value}"
                )
                self._record_terminal_placement_failure(
                    order,
                    attempt_id=move_intent.attempt_id,
                    placement_client_order_id=placement_client_order_id,
                    exchange_order_id=classification.exchange_order_id,
                    submitted_price=new_price,
                    failure_reason=failure_reason,
                    outcome=classification.outcome,
                    attempted_size=placement_size,
                    market_data={
                        "bid": plan.market_bid,
                        "ask": plan.market_ask,
                        "source": plan.reveal_plan.market_source,
                    },
                    audit_fields={
                        "move_reason": (
                            plan.reason.value if plan.reason is not None else None
                        ),
                        "move_notes": plan.notes,
                        "previous_exchange_order_id": plan.old_exchange_order_id,
                        "previous_submitted_price": plan.old_submitted_price,
                    },
                    clear_active_placement=True,
                )
                self.log_callback(
                    "error",
                    {
                        "event": "stealth_move_place_failed_after_cancel",
                        "stealth_order_id": sid,
                        "old_exchange_order_id": plan.old_exchange_order_id,
                        "new_placement_client_order_id": placement_client_order_id,
                        "placement_outcome": classification.outcome.value,
                        "failure_reason": failure_reason,
                    },
                )
                try:
                    self._stealth_order_persistence.insert_stealth_order_move(
                        stealth_order_id=sid,
                        old_placement_client_order_id=old_placement_client_order_id,
                        old_exchange_order_id=plan.old_exchange_order_id,
                        old_submitted_price=plan.old_submitted_price,
                        new_placement_client_order_id=placement_client_order_id,
                        new_exchange_order_id=classification.exchange_order_id,
                        new_submitted_price=new_price,
                        reason=plan.reason.value if plan.reason is not None else None,
                        notes=plan.notes,
                        status="place_failed_after_cancel",
                        error_message=failure_reason,
                        market_bid=plan.market_bid,
                        market_ask=plan.market_ask,
                    )
                except Exception:
                    pass
                raise StealthMoveError(
                    f"place failed AFTER cancel succeeded for {sid!r}: "
                    f"stealth order set to ERROR. {failure_reason}",
                    stealth_order_id=sid,
                    stage="place",
                )

            new_exchange_order_id = classification.exchange_order_id

            # === RESET STATE ===
            now = datetime.utcnow()
            if plan.reset_repricing_state:
                fresh_state = self._normalize_anchor_repricing_state(None)
            else:
                fresh_state = self._normalize_anchor_repricing_state(
                    order.get("anchor_repricing_state_json")
                )
            fresh_state["active_placement_client_order_id"] = placement_client_order_id
            fresh_state["active_exchange_order_id"] = new_exchange_order_id
            fresh_state["active_exchange_price"] = new_price
            fresh_state["current_logical_limit_price"] = new_price
            fresh_state["last_reprice_at"] = now.isoformat()
            fresh_state["reprice_reason"] = (
                f"move:{plan.reason.value if plan.reason is not None else 'unknown'}"
            )

            # Record a single reveal event for the new placement so the
            # audit history accounts for the move.
            move_reveal_event = {
                "reveal_number": 1,
                "revealed_size": placement_size,
                "placement_price": new_price,
                "placed_order_id": placement_client_order_id,
                "placement_client_order_id": placement_client_order_id,
                "exchange_order_id": new_exchange_order_id,
                "placement_success": True,
                "placement_status": "moved",
                "placement_error": None,
                "cancelled_for_reprice": False,
                "reveal_time": now,
                "market_bid": plan.market_bid,
                "market_ask": plan.market_ask,
                "market_source": plan.reveal_plan.market_source,
                "move_reason": (
                    plan.reason.value if plan.reason is not None else None
                ),
                "move_notes": plan.notes,
                "previous_exchange_order_id": plan.old_exchange_order_id,
                "previous_submitted_price": plan.old_submitted_price,
            }
            accepted_move_events = (
                [move_reveal_event]
                if plan.reset_reveal_counters
                else [
                    *order.get("revealed_orders", []),
                    move_reveal_event,
                ]
            )
            accepted_move_state = StealthAcceptedPlacementState(
                status=StealthOrderStatus.REVEALED,
                revealed_size=Decimal(str(order.get("revealed_size") or 0)),
                remaining_size=Decimal(str(order.get("remaining_size") or 0)),
                visibility_score=Decimal(
                    str(order.get("visibility_score") or 0)
                ),
                revealed_orders=tuple(accepted_move_events),
                limit_price=Decimal(str(new_price)),
                anchor_repricing_state=fresh_state,
                last_placement_at=now,
            )
            accepted_move_order = deepcopy(order)
            accepted_move_order["anchor_repricing_state_json"] = fresh_state
            accepted_move_order["revealed_orders"] = accepted_move_events
            accepted_move_order["limit_price"] = new_price
            accepted_move_order["status"] = StealthOrderStatus.REVEALED.value
            accepted_move_order["failure_reason"] = None
            accepted_move_order["updated_at"] = now
            accepted_move_order["last_placement_at"] = now
            accepted_move_transition = self._build_lifecycle_transition(
                order=accepted_move_order,
                event=StealthLifecycleEvent.REVEAL_SUCCEEDED,
                status_from=StealthOrderStatus(str(order["status"])),
                status_to=StealthOrderStatus.REVEALED,
                event_id=stealth_placement_lifecycle_event_id(
                    move_intent.attempt_id,
                    StealthLifecycleEvent.REVEAL_SUCCEEDED,
                ),
                placement_client_order_id=placement_client_order_id,
                exchange_order_id=new_exchange_order_id,
                occurred_at=now,
                extra={
                    "size": placement_size,
                    "move_reason": (
                        plan.reason.value if plan.reason is not None else None
                    ),
                    "move_notes": plan.notes,
                    "previous_exchange_order_id": plan.old_exchange_order_id,
                    "previous_submitted_price": plan.old_submitted_price,
                    "market_bid": plan.market_bid,
                    "market_ask": plan.market_ask,
                    "market_source": plan.reveal_plan.market_source,
                },
            )
            identity_persisted = self._finalize_durable_placement_attempt(
                order,
                placement_client_order_id=placement_client_order_id,
                outcome=OrderPlacementOutcome.ACCEPTED,
                exchange_order_id=new_exchange_order_id,
                failure_reason=None,
                accepted_state=accepted_move_state,
                transition=accepted_move_transition,
            )
            if not identity_persisted:
                get_runtime_controller().request_pause()

            order["anchor_repricing_state_json"] = fresh_state
            order["revealed_orders"] = accepted_move_events
            order["limit_price"] = new_price
            order["status"] = StealthOrderStatus.REVEALED.value
            if plan.new_target_movement is not None:
                order["target_movement"] = plan.new_target_movement
            if plan.new_target_movement_type is not None:
                order["target_movement_type"] = plan.new_target_movement_type
            order["updated_at"] = now
            order["last_placement_at"] = now

            index_succeeded = self._index_accepted_placement(
                order,
                placement_client_order_id,
                source="move_acceptance",
            )
            if not index_succeeded:
                self._record_accepted_local_finalization_error(
                    order,
                    placement_client_order_id=placement_client_order_id,
                    exchange_order_id=new_exchange_order_id,
                    stage="move.index_accepted_placement",
                    error=RuntimeError(
                        order.get("placement_index_error")
                        or "accepted placement could not be indexed"
                    ),
                    reveal_event=move_reveal_event,
                )

            self._run_accepted_local_finalization_step(
                order,
                placement_client_order_id=placement_client_order_id,
                exchange_order_id=new_exchange_order_id,
                stage="move.persist_reveal_event",
                operation=lambda: self._record_reveal_event(
                    order,
                    move_reveal_event,
                ),
                incomplete_message="reveal history database update did not complete",
                reveal_event=move_reveal_event,
            )

            self._run_accepted_local_finalization_step(
                order,
                placement_client_order_id=placement_client_order_id,
                exchange_order_id=new_exchange_order_id,
                stage="move.persist_move_audit",
                operation=lambda: self._stealth_order_persistence.insert_stealth_order_move(
                    stealth_order_id=sid,
                    old_placement_client_order_id=old_placement_client_order_id,
                    old_exchange_order_id=plan.old_exchange_order_id,
                    old_submitted_price=plan.old_submitted_price,
                    new_placement_client_order_id=placement_client_order_id,
                    new_exchange_order_id=new_exchange_order_id,
                    new_submitted_price=new_price,
                    reason=plan.reason.value if plan.reason is not None else None,
                    notes=plan.notes,
                    status="completed",
                    market_bid=plan.market_bid,
                    market_ask=plan.market_ask,
                ) is not None,
                incomplete_message="move audit database insert did not complete",
                reveal_event=move_reveal_event,
            )

            self.log_callback(
                "info",
                {
                    "event": "stealth_move_completed",
                    "stealth_order_id": sid,
                    "old_exchange_order_id": plan.old_exchange_order_id,
                    "new_exchange_order_id": new_exchange_order_id,
                    "new_placement_client_order_id": placement_client_order_id,
                    "old_price": plan.old_submitted_price,
                    "new_price": new_price,
                    "reason": (
                        plan.reason.value if plan.reason is not None else None
                    ),
                },
            )

            from core.models import StealthMoveResult
            return StealthMoveResult(
                new_placement_client_order_id=placement_client_order_id,
                new_exchange_order_id=new_exchange_order_id,
                new_submitted_price=new_price,
            )
        finally:
            # Mutations are repeatable: always release, never complete.
            self.release_mutation(StealthMutationKind.MOVE, sid)
            self._notify_schedule_invalidated(sid)

    def process_anchor_repricing_for_product(
        self,
        product_id: str,
        stealth_order_ids: Optional[Iterable[str]] = None,
        market_data: Optional[Mapping[str, Any]] = None,
    ) -> int:
        """Apply ticker-anchored repricing through the canonical manager path.

        ``stealth_order_ids`` lets the bridge scope work to due logical orders.
        ``market_data`` carries the live ticker snapshot that admitted the
        work.  Omitting either argument preserves the public compatibility path.
        """
        from core.enums import StealthMutationKind

        processed = 0
        market_snapshot = (
            dict(market_data)
            if market_data is not None
            else self._get_current_market_data(product_id)
        )
        if (market_snapshot or {}).get("source") != "ticker":
            return 0

        candidates = (
            list(stealth_order_ids)
            if stealth_order_ids is not None
            else self.snapshot_active_stealth_orders(product_id)
        )
        for stealth_order_id in candidates:
            order = self.in_memory_orders.get(stealth_order_id)
            if not order or order.get("product_id") != product_id:
                continue
            if order.get("status") not in {
                StealthOrderStatus.HIDDEN.value,
                StealthOrderStatus.PENDING.value,
                StealthOrderStatus.TRIGGERED.value,
                StealthOrderStatus.REVEALED.value,
            }:
                continue

            policy = RepricingPolicy.from_dict(order.get("anchor_repricing_policy_json"))
            if not policy.enabled:
                continue

            # Mutation claim: cross-kind exclusion at the wrapper layer
            # ensures we cannot run while a manual MOVE is in flight on
            # the same sid (and vice-versa). Fail-soft: if we can't claim,
            # the next ticker tick will retry.
            if not self.try_claim_mutation(StealthMutationKind.REPRICE, stealth_order_id):
                continue

            try:
                state = self._normalize_anchor_repricing_state(order.get("anchor_repricing_state_json"))
                if isinstance(state.get("pending_rearm"), Mapping):
                    continue
                next_reprice_at = self._parse_runtime_datetime(state.get("next_reprice_at"))
                if next_reprice_at and next_reprice_at > datetime.utcnow():
                    continue

                reference_price, reference_source = self._resolve_reference_price(
                    order.get("side"),
                    market_snapshot,
                    policy,
                )
                if reference_price is None or reference_price <= 0:
                    continue

                target_prices = self._compute_reference_target_prices(
                    order.get("side"),
                    reference_price,
                    policy,
                )

                current_price = safe_float(
                    state.get("active_exchange_price") if order.get("status") == StealthOrderStatus.REVEALED.value else order.get("limit_price"),
                    default=order.get("limit_price"),
                )
                desired_price = target_prices["target_price"]
                reprice_reason = "reference_price_updated"

                normalized_side = str(order.get("side") or "").upper()
                max_boundary_price = target_prices["max_boundary_price"]
                outside_max = (
                    normalized_side == "BUY" and current_price < max_boundary_price
                ) or (
                    normalized_side != "BUY" and current_price > max_boundary_price
                )
                if outside_max:
                    desired_price = max_boundary_price
                    reprice_reason = "outside_max_boundary"

                desired_price, slide_clamped = self._apply_slide_step_clamp(
                    current_price, desired_price, policy,
                )
                if slide_clamped:
                    reprice_reason = f"{reprice_reason}_slide_step"

                desired_price = self._quantize_reprice_price(
                    order.get("product_id"),
                    order.get("side"),
                    desired_price,
                    boundary_enforced=outside_max,
                )

                now = datetime.utcnow()
                state.update({
                    "last_reference_source": reference_source,
                    "last_reference_price": reference_price,
                    "last_reference_bid": safe_float(market_snapshot.get("bid"), default=None),
                    "last_reference_ask": safe_float(market_snapshot.get("ask"), default=None),
                    "last_reference_at": now.isoformat(),
                })

                profitable, profitability_reason = self._validate_anchor_reprice_profitability(
                    order,
                    desired_price,
                    policy,
                )
                if not profitable:
                    state["reprice_reason"] = "blocked_unprofitable"
                    state["last_profitability_block_reason"] = profitability_reason
                    state["next_reprice_at"] = (
                        now + timedelta(
                            seconds=self._next_anchor_reprice_seconds(
                                policy,
                                current_price,
                                target_prices["target_price"],
                                max_boundary_price,
                                market_snapshot,
                            )
                        )
                    ).isoformat()
                    order["anchor_repricing_state_json"] = state
                    self._update_stealth_order(order)
                    self.log_callback(
                        "info",
                        {
                            "event": "stealth_anchor_reprice_blocked_unprofitable",
                            "stealth_order_id": stealth_order_id,
                            "product_id": product_id,
                            "side": order.get("side"),
                            "current_price": current_price,
                            "desired_price": desired_price,
                            "anchor_target_price": target_prices["target_price"],
                            "anchor_max_price": max_boundary_price,
                            "reason": profitability_reason,
                            "reference_price_source": reference_source,
                            "reference_price": reference_price,
                        },
                    )
                    continue

                if order.get("status") in {StealthOrderStatus.HIDDEN.value, StealthOrderStatus.PENDING.value, StealthOrderStatus.TRIGGERED.value}:
                    condition_price_changed = False
                    if not self._should_skip_anchor_reprice(state, policy, desired_price, current_price, outside_max, market_snapshot):
                        # Track reveal_condition price thresholds before mutating limit_price
                        # so the helper can capture the pre-reprice baseline on first call.
                        condition_price_changed = (
                            self._apply_reveal_condition_price_tracking(
                                order,
                                state,
                                desired_price,
                            )
                        )
                        order["limit_price"] = desired_price
                        order["updated_at"] = now
                        state["current_logical_limit_price"] = desired_price
                        state["last_reprice_at"] = now.isoformat()
                        state["reprice_reason"] = reprice_reason
                        state.setdefault("reprice_history", []).append(now.isoformat())
                        processed += 1
                        self.log_callback(
                            "debug",
                            {
                                "event": "stealth_anchor_reprice_hidden_applied",
                                "stealth_order_id": stealth_order_id,
                                "product_id": product_id,
                                "side": order.get("side"),
                                "previous_price": current_price,
                                "new_price": desired_price,
                                "anchor_target_price": target_prices["target_price"],
                                "anchor_max_price": max_boundary_price,
                                "reprice_reason": reprice_reason,
                                "reference_price_source": reference_source,
                                "reference_price": reference_price,
                                "market_bid": market_snapshot.get("bid"),
                                "market_ask": market_snapshot.get("ask"),
                            },
                        )

                    state["next_reprice_at"] = (now + timedelta(seconds=self._next_anchor_reprice_seconds(policy, desired_price, target_prices["target_price"], max_boundary_price, market_snapshot))).isoformat()
                    order["anchor_repricing_state_json"] = state
                    reset_persisted = False
                    if condition_price_changed:
                        # A continuous hold cannot span two different absolute
                        # thresholds.  Reset through the same lifecycle path
                        # used by a false/unusable ticker, after the new price,
                        # condition, and anchor state are all coherent in memory.
                        reset_persisted = self.reset_continuous_condition(
                            stealth_order_id,
                            reason=(
                                "Anchor repricing changed the continuous "
                                "condition price"
                            ),
                            market_data=market_snapshot,
                            evaluation_time=market_snapshot.get("time"),
                        )
                    if not reset_persisted:
                        self._update_stealth_order(order)
                    continue

                if order.get("status") == StealthOrderStatus.REVEALED.value and policy.allow_revealed_reprice:
                    if self._apply_revealed_anchor_reprice(
                        order,
                        policy,
                        state,
                        market_snapshot,
                        desired_price,
                        target_prices["target_price"],
                        max_boundary_price,
                        reprice_reason,
                    ):
                        processed += 1
                    else:
                        state["next_reprice_at"] = (now + timedelta(seconds=self._next_anchor_reprice_seconds(policy, current_price, target_prices["target_price"], max_boundary_price, market_snapshot))).isoformat()
                        order["anchor_repricing_state_json"] = state
                        self._update_stealth_order(order)
            finally:
                self.release_mutation(StealthMutationKind.REPRICE, stealth_order_id)

        return processed

    def build_reveal_execution_plan(
        self,
        stealth_order_id: str,
        market_data: Optional[Dict[str, Any]] = None,
    ) -> Optional['RevealExecutionPlan']:
        """Build reveal execution plan for a stealth order.

        Determines the limit price that will be used when revealing the order
        based on the order's reveal_pricing_policy and current market conditions.
        
        Args:
            stealth_order_id: ID of stealth order to plan reveal for
            market_data: Optional override for market data (default: uses _market_cache)
            
        Returns:
            RevealExecutionPlan with pricing decision, or None if order not found
        """
        from core.models import RevealExecutionPlan
        from core.enums import OrderSide, RevealPriceSource, RevealPricingPolicy
        
        order = self._get_stealth_order(stealth_order_id)
        if not order:
            return None
        
        if market_data is None:
            market_data = self._get_current_market_data(order.get("product_id", ""))
        
        reveal_pricing_policy = self._normalize_reveal_pricing_policy(
            reveal_pricing_policy=order.get("reveal_pricing_policy"),
            reveal_condition=order.get("reveal_condition_json"),
        )
        
        configured_limit_price = float(order.get("limit_price", 0.0))
        
        submitted_limit_price, reveal_price_source, fallback_used = self._resolve_reveal_limit_price(
            side=order.get("side", ""),
            configured_limit_price=configured_limit_price,
            market_data=market_data,
            reveal_pricing_policy=reveal_pricing_policy,
        )

        # Track ``fallback_used`` semantically. The resolver's flag means
        # "market data unknown / unusable" (legit reason to demote
        # post_only because we never saw bid/ask). The GUARD below also
        # sets ``fallback_used=True`` for the wire model (back-compat
        # with dashboard + tests) but it fires when we DID see the
        # market and chose a price *more* maker-favourable than the
        # policy would have. Conflating the two demoted post_only on
        # every guard fire and over-rejected legitimate maker reveals.
        market_data_unknown = fallback_used

        # === GUARD: never submit a price worse than the configured target ===
        # When a pricing policy (e.g., top_of_book) would produce a price that erodes
        # the user's target margin (BUY higher / SELL lower than configured), fall back
        # to the configured limit price. This preserves the user's intent while still
        # allowing the policy to improve the price when market conditions are favourable.
        side_raw = str(order.get("side") or "").upper()
        if configured_limit_price > 0 and submitted_limit_price > 0:
            policy_price_is_worse = (
                (side_raw == OrderSide.BUY.value and submitted_limit_price > configured_limit_price)
                or (side_raw == OrderSide.SELL.value and submitted_limit_price < configured_limit_price)
            )
            if policy_price_is_worse:
                self.logger.debug(
                    f"Reveal pricing policy {reveal_pricing_policy} produced {submitted_limit_price} "
                    f"worse than configured {configured_limit_price} for {side_raw} "
                    f"({stealth_order_id}); falling back to configured limit price"
                )
                submitted_limit_price = configured_limit_price
                reveal_price_source = RevealPriceSource.CONFIGURED_LIMIT.value
                # Wire-level back-compat: the plan still reports fallback_used.
                # But ``market_data_unknown`` stays False — we KNOW the
                # market and just picked a more conservative price.
                fallback_used = True

        price_check = normalize_price_for_product(
            submitted_limit_price,
            product_id=str(order.get("product_id") or ""),
            side=side_raw,
            policy=PriceRoundingPolicy.SIDE_CONSERVATIVE,
            metadata_reader=self._get_product_metadata,
        )
        if not price_check.ok or price_check.effective_price is None:
            raise RevealPricingError(
                f"Reveal price rejected at product boundary: {price_check.reason}",
                configured_price=configured_limit_price,
                fallback_used=fallback_used,
                stealth_order_id=stealth_order_id,
            )
        submitted_limit_price = float(price_check.effective_price)

        # Resolve post_only from the policy (single source of truth in
        # ``RevealPricingPolicy.implies_post_only``). TOP_OF_BOOK / MIDPOINT
        # rest as makers; CONFIGURED_LIMIT submits as a taker because the
        # caller's price may cross the spread. ONLY demote post_only when
        # market data was unusable — the guard-driven fallback chooses a
        # price strictly inside the spread and is more maker-likely than
        # the policy's own choice would have been, so keep post_only=True.
        try:
            policy_enum = RevealPricingPolicy(reveal_pricing_policy)
        except ValueError:
            policy_enum = RevealPricingPolicy.CONFIGURED_LIMIT
        if market_data_unknown and reveal_price_source == RevealPriceSource.CONFIGURED_LIMIT.value:
            policy_enum = RevealPricingPolicy.CONFIGURED_LIMIT
        post_only_required = policy_enum.implies_post_only()

        plan = RevealExecutionPlan(
            configured_limit_price=configured_limit_price,
            submitted_limit_price=submitted_limit_price,
            reveal_pricing_policy=reveal_pricing_policy,
            reveal_price_source=reveal_price_source,
            fallback_used=fallback_used,
            market_source=market_data.get("source"),
            market_bid=market_data.get("bid"),
            market_ask=market_data.get("ask"),
            post_only=post_only_required,
        )

        # Resolve canonical profit target from order_parent (single source of truth).
        # The stealth_orders row may have NULL target_movement for root orders; the
        # authoritative value lives on order_parent.
        target_movement, target_movement_type, target_movement_source = \
            self._resolve_target_movement_for_plan(stealth_order_id, order)
        plan.target_movement = target_movement
        plan.target_movement_type = target_movement_type
        plan.target_movement_source = target_movement_source

        return plan

    def _resolve_target_movement_for_plan(
        self,
        stealth_order_id: str,
        order: Dict[str, Any],
    ) -> Tuple[Optional[float], Optional[str], str]:
        """Resolve canonical (target_movement, target_movement_type, source).

        Lookup precedence:
        1. Root ``order_parent`` row (canonical for the whole flat chain).
        2. Root in-memory stealth dict (fallback if DB lookup fails).
        3. Child row/dict only when the root itself is unavailable (legacy
           orphan recovery, never an override of a present root definition).
        4. ``unavailable`` — caller decides whether to skip the gate.
        """
        root_id = resolve_stealth_chain_root(order)
        try:
            parent_row = self._stealth_parent_persistence.get_parent_order(
                root_id
            )
        except Exception as exc:
            self.logger.warning(
                f"Failed to fetch order_parent for target_movement lookup "
                f"({root_id}): {exc}"
            )
            parent_row = None

        if parent_row is not None and not isinstance(parent_row, Mapping):
            parent_row = None

        if parent_row is not None:
            tm = safe_float(parent_row.get("target_movement"), default=0.0)
            tm_type = parent_row.get("target_movement_type")
            if tm > 0 and tm_type:
                return tm, str(tm_type), "order_parent"
            # A present root row with an empty target is authoritative.  Do not
            # resurrect a stale target copied onto a child at creation time.
            return None, None, "order_parent"

        root_order = self._get_stealth_order(root_id)
        if root_order is not None:
            tm = safe_float(root_order.get("target_movement"), default=0.0)
            tm_type = root_order.get("target_movement_type")
            if tm > 0 and tm_type:
                return tm, str(tm_type), "stealth_root"

        if root_id != stealth_order_id:
            try:
                legacy_child_row = self._stealth_parent_persistence.get_parent_order(
                    stealth_order_id
                )
            except Exception:
                legacy_child_row = None
            if legacy_child_row is not None and not isinstance(
                legacy_child_row, Mapping
            ):
                legacy_child_row = None
            if legacy_child_row is not None:
                tm = safe_float(
                    legacy_child_row.get("target_movement"), default=0.0
                )
                tm_type = legacy_child_row.get("target_movement_type")
                if tm > 0 and tm_type:
                    return tm, str(tm_type), "legacy_child_order_parent"

        # Final fallback for a legacy/orphan in-memory order.
        tm = safe_float(order.get("target_movement"), default=0.0)
        tm_type = order.get("target_movement_type")
        if tm > 0 and tm_type:
            return tm, str(tm_type), "stealth_order"

        return None, None, "unavailable"

    # ------------------------------------------------------------------
    # Profitability-failure log throttling (paired with reveal_order_slice)
    # ------------------------------------------------------------------
    #
    # The stealth bridge polls reveal candidacy every ~100 ms. If a stealth
    # order is economically stuck (e.g. configured target_movement is
    # structurally below the mandatory FUTURE fee floor), every poll re-runs
    # the same validation, raises the same exception, and would emit the
    # same WARN line. At ~10 Hz that's ~600 identical lines/minute per stuck
    # order — drowns the log and contributes nothing diagnostically.
    #
    # Strategy: treat each unique (submitted_price, target_movement,
    # target_movement_type) tuple as a distinct failure "signature". Emit
    # the WARN once per signature, then suppress repeats for
    # ``_PROFIT_FAILURE_LOG_COOLDOWN_SECONDS`` while the signature is
    # unchanged. When the price slides far enough to change the signature
    # (anchor repricing moves limit_price), the new signature emits its
    # own line so we still see the situation evolving. The suppressed-count
    # is included in the next emitted record so nothing is silently dropped.

    _PROFIT_FAILURE_LOG_COOLDOWN_SECONDS = 60.0

    def _should_emit_profitability_failure(
        self,
        stealth_order_id: str,
        order: Dict[str, Any],
        reveal_plan: 'RevealExecutionPlan',
    ) -> bool:
        """Return True iff the WARN log line should be emitted now.

        Signature is built from the inputs that drive the validation
        outcome. Anything that would change the math (price, target,
        target type) bumps the signature and re-emits.

        Side-effect on suppression: increments a counter on the order dict
        so the next emitted log can report how many silent retries
        occurred. State lives on the in-memory order dict (transient,
        not persisted) — exactly the right scope.
        """
        signature = (
            round(safe_float(reveal_plan.submitted_limit_price, default=0.0), 2),
            round(safe_float(reveal_plan.target_movement, default=0.0), 8),
            str(reveal_plan.target_movement_type or ""),
        )
        now = time.monotonic()
        last_signature = order.get("_profit_failure_signature")
        last_log_at = order.get("_profit_failure_last_log_at", 0.0)

        if (last_signature == signature
                and (now - last_log_at) < self._PROFIT_FAILURE_LOG_COOLDOWN_SECONDS):
            order["_profit_failure_suppressed_since_last_log"] = (
                order.get("_profit_failure_suppressed_since_last_log", 0) + 1
            )
            return False

        order["_profit_failure_signature"] = signature
        order["_profit_failure_last_log_at"] = now
        # Reset on emit; next suppression starts fresh from zero.
        order["_profit_failure_suppressed_since_last_log"] = 0
        return True

    def _compute_min_viable_target_movement(
        self,
        *,
        parent_filled_price: float,
        order_size: float,
        target_movement_type: Optional[str],
        total_fees: float,
        product_id: str,
    ) -> Optional[float]:
        """Estimate the minimum ``target_movement`` value (in the
        configured units) that would clear the current total-fee load.

        This is an APPROXIMATION using the current total_fees figure
        (which depends on the proposed follow-up price); for the
        diagnostic message it's accurate enough to point the operator at
        the right order of magnitude. Returns ``None`` when the math
        can't be computed (missing inputs, unknown product context).

        For FUTURE products the product-specific per-contract fee scales
        with contract count, so a percentage target that's viable at 1
        contract can be infeasible at 10. This helper makes that
        relationship visible in the failed-validation log.
        """
        if parent_filled_price <= 0 or order_size <= 0 or total_fees <= 0:
            return None

        # Resolve effective_size (units) from contracts when the product
        # has a contract_size. Use the validator's orderbook so we don't
        # duplicate the resolution logic.
        effective_size = order_size
        try:
            if (self.profit_validator is not None
                    and getattr(self.profit_validator, "orderbook", None) is not None
                    and product_id):
                ctx = self.profit_validator._resolve_product_context(product_id)
                contract_size = ctx.get("contract_size")
                if (ctx.get("product_type") == "FUTURE"
                        and contract_size and contract_size > 0):
                    effective_size = order_size * float(contract_size)
        except Exception:
            # Diagnostic helper: never let a context-resolution failure
            # break the log emission path. Fall back to raw order_size.
            pass

        type_label = str(target_movement_type or "P").upper()
        if type_label == "A":
            # Absolute price-points: gross_profit = move * effective_size
            # Need: move * effective_size > total_fees
            return total_fees / effective_size
        # Default: percentage of parent_filled_price
        # Need: move_pct * parent_filled_price * effective_size > total_fees
        denom = parent_filled_price * effective_size
        if denom <= 0:
            return None
        return total_fees / denom

    def _check_target_movement_feasibility(
        self,
        *,
        product_id: str,
        side: str,
        limit_price: float,
        order_size: float,
        target_movement: float,
        target_movement_type: Optional[str],
        reveal_pricing_policy: Optional[str] = None,
    ) -> Optional[str]:
        """Pre-flight: return a reason string if the configured target is
        provably below the round-trip fee floor at the configured price,
        else ``None``.

        Uses the same validator math the reveal path uses
        (``validate_order_profitability``), so a target that passes here
        can still fail at reveal if market drift moves the price
        materially. To absorb that drift the check uses a soft floor of
        ``95%`` of the strict min-viable: only reject when the target
        would be infeasible even after a generous price-drift cushion.

        ``reveal_pricing_policy`` controls which fee tier is charged in
        the math: maker rate when the policy implies ``post_only=True``
        (TOP_OF_BOOK / MIDPOINT), taker rate otherwise (CONFIGURED_LIMIT).
        Mirrors the resolution applied at reveal time so the two checks
        agree.

        Returns ``None`` (= feasible) on any computation failure so a
        diagnostic helper never blocks legitimate orders.
        """
        if self.profit_validator is None:
            return None
        if not hasattr(self.profit_validator, "derive_follow_up_price_from_target"):
            return None
        if not hasattr(self.profit_validator, "validate_order_profitability"):
            return None

        # Resolve post_only intent from the policy via the canonical helper.
        # Unknown / missing policy → CONFIGURED_LIMIT (taker), the
        # conservative assumption.
        will_be_post_only = self._resolve_post_only_from_policy(
            reveal_pricing_policy=reveal_pricing_policy,
        )

        try:
            try:
                parent_side = OrderSide(str(side or "").upper()).value
            except ValueError:
                return None

            follow_up_price = self.profit_validator.derive_follow_up_price_from_target(
                parent_filled_price=limit_price,
                parent_side=parent_side,
                target_movement=target_movement,
                target_movement_type=target_movement_type,
            )
            if not follow_up_price or follow_up_price <= 0:
                return None

            validation = self.profit_validator.validate_order_profitability(
                parent_filled_price=limit_price,
                parent_side=parent_side,
                follow_up_price=follow_up_price,
                order_size=order_size,
                min_margin_pct=0.0,
                product_id=product_id,
                post_only=will_be_post_only,
            )
            if bool(validation.get("is_profitable", False)):
                return None

            total_fees = safe_float(validation.get("total_fees"), default=0.0)
            min_viable = self._compute_min_viable_target_movement(
                parent_filled_price=limit_price,
                order_size=order_size,
                target_movement_type=target_movement_type,
                total_fees=total_fees,
                product_id=product_id,
            )
            if min_viable is None or min_viable <= 0:
                return None

            # Soft floor: only reject when the configured target is below
            # 95% of strict min-viable. Above that, accept and let the
            # reveal-time check make the final call (price may have moved
            # in our favour by then).
            soft_floor = min_viable * 0.95
            if target_movement >= soft_floor:
                return None

            type_label = (target_movement_type or "P").upper()
            if type_label == "P":
                return (
                    f"configured target_movement={target_movement:.6f} (P), "
                    f"minimum viable ~= {min_viable:.6f} (P) at limit_price={limit_price}. "
                    f"Round-trip fees ({total_fees:.4f}) exceed projected gross profit. "
                    f"Either raise target_movement or reduce order size to lower the "
                    f"per-contract mandatory-fee burden."
                )
            return (
                f"configured target_movement={target_movement:.4f} (A), "
                f"minimum viable ~= {min_viable:.4f} (A) at limit_price={limit_price}. "
                f"Round-trip fees ({total_fees:.4f}) exceed projected gross profit."
            )
        except Exception as exc:
            self.logger.debug(
                f"Pre-flight feasibility check skipped due to error: "
                f"{type(exc).__name__}: {exc}"
            )
            return None

    def _validate_reveal_profitability(
        self,
        stealth_order_id: str,
        reveal_execution_plan: 'RevealExecutionPlan',
    ) -> Tuple[bool, Optional[str]]:
        """Validate profitability at reveal time using updated market data.

        Checks if the order will still be profitable after fees using the
        submitted_limit_price from the reveal plan and current market conditions.
        
        Raises:
            RevealPricingError: If profitability validation fails (fallback_used=True)
        
        Returns:
            (is_profitable, failure_reason) - failure_reason is None if profitable
        """
        if not self.profit_validator:
            # No validator configured, assume profitable
            return True, None
        
        order = self._get_stealth_order(stealth_order_id)
        if not order:
            raise RevealPricingError(
                "Stealth order not found during profitability validation",
                stealth_order_id=stealth_order_id,
                fallback_used=False
            )
        
        try:
            parent_side_raw = str(order.get("side") or "").upper()
            try:
                parent_side = OrderSide(parent_side_raw)
            except ValueError:
                self.logger.warning(
                    "Skipping reveal profitability validation due to invalid side "
                    f"for {stealth_order_id}: side={parent_side_raw}"
                )
                return True, None

            order_size = safe_float(order.get("total_size"), default=0.0)
            parent_filled_price = safe_float(reveal_execution_plan.submitted_limit_price, default=0.0)
            # Use target resolved by the plan (canonical: order_parent row).
            target_movement = safe_float(reveal_execution_plan.target_movement, default=0.0)
            target_movement_type = reveal_execution_plan.target_movement_type

            if target_movement <= 0:
                # No explicit target configured, do not block reveal.
                self.logger.info(
                    "Skipping reveal profitability validation: no target_movement "
                    f"available for {stealth_order_id} "
                    f"(source={reveal_execution_plan.target_movement_source})"
                )
                return True, None

            if order_size <= 0 or parent_filled_price <= 0:
                # Invalid input should not block reveal; fail open and log for diagnosis.
                self.logger.warning(
                    "Skipping reveal profitability validation due to invalid input "
                    f"for {stealth_order_id}: side={parent_side.value}, size={order_size}, price={parent_filled_price}"
                )
                return True, None

            if not hasattr(self.profit_validator, "derive_follow_up_price_from_target"):
                self.logger.warning(
                    "Profit validator missing derive_follow_up_price_from_target; "
                    f"skipping reveal profitability validation for {stealth_order_id}"
                )
                return True, None

            follow_up_price = self.profit_validator.derive_follow_up_price_from_target(
                parent_filled_price=parent_filled_price,
                parent_side=parent_side.value,
                target_movement=target_movement,
                target_movement_type=target_movement_type,
            )
            if follow_up_price is None or follow_up_price <= 0:
                self.logger.warning(
                    "Skipping reveal profitability validation due to invalid derived follow-up price "
                    f"for {stealth_order_id}: side={parent_side.value}, price={parent_filled_price}, "
                    f"movement={target_movement}, movement_type={target_movement_type}"
                )
                return True, None

            # Validator auto-resolves product_type, contract_size, and position_side
            # from product_id via its injected orderbook (single source of truth).
            product_id = order.get("product_id", "")

            # Honour the plan's post_only intent so the fee tier matches
            # what the exchange will actually charge if the placement
            # succeeds. A TOP_OF_BOOK reveal that rests as a maker is
            # cheaper than the configured-limit (taker) case.
            will_be_post_only = bool(getattr(reveal_execution_plan, "post_only", False))

            validation = self.profit_validator.validate_order_profitability(
                parent_filled_price=parent_filled_price,
                parent_side=parent_side.value,
                follow_up_price=follow_up_price,
                order_size=order_size,
                min_margin_pct=0.0,
                product_id=product_id,
                post_only=will_be_post_only,
            )

            is_profitable = bool(validation.get("is_profitable", False))
            
            if not is_profitable:
                net_profit = safe_float(validation.get("net_profit"), default=0.0)
                gross_profit = safe_float(validation.get("gross_profit"), default=0.0)
                total_fees = safe_float(validation.get("total_fees"), default=0.0)
                percentage_fees = safe_float(validation.get("percentage_fees"), default=0.0)
                mandatory_fees = safe_float(validation.get("mandatory_fees"), default=0.0)

                # Build an actionable diagnostic so the operator sees WHY
                # the target is unreachable, not just THAT it is. The
                # mandatory FUTURE fee scales with contract count, not
                # notional, so a percentage target that worked at 1
                # contract can be structurally infeasible at 10.
                min_viable = self._compute_min_viable_target_movement(
                    parent_filled_price=parent_filled_price,
                    order_size=order_size,
                    target_movement_type=target_movement_type,
                    total_fees=total_fees,
                    product_id=product_id,
                )
                diag = (
                    f"gross={gross_profit:.4f} fees={total_fees:.4f} "
                    f"(pct={percentage_fees:.4f} mandatory={mandatory_fees:.4f})"
                )
                if min_viable is not None and target_movement is not None:
                    type_label = (target_movement_type or "P").upper()
                    if type_label == "P":
                        diag += (
                            f"; configured target_movement={target_movement:.6f} (P), "
                            f"minimum viable ~= {min_viable:.6f} (P)"
                        )
                    else:
                        diag += (
                            f"; configured target_movement={target_movement:.4f} (A), "
                            f"minimum viable ~= {min_viable:.4f} (A)"
                        )

                failure_msg = (
                    f"Reveal price {reveal_execution_plan.submitted_limit_price} "
                    f"would not meet profit target "
                    f"(projected net profit: {net_profit:.8f}; {diag})"
                )
                raise RevealPricingError(
                    failure_msg,
                    configured_price=reveal_execution_plan.configured_limit_price,
                    fallback_used=reveal_execution_plan.fallback_used,
                    stealth_order_id=stealth_order_id
                )
            
            return True, None
            
        except RevealPricingError:
            # Re-raise known exceptions
            raise
        except Exception as e:
            # Validation error - log but don't block reveal
            self.logger.warning(
                f"Profitability revalidation failed for {stealth_order_id}: {e}"
            )
            return True, None

    def _validate_reveal_execution_before_write(
        self,
        stealth_order_id: str,
        order: Dict[str, Any],
        reveal_execution_plan: 'RevealExecutionPlan',
        validation_stage: str,
    ) -> bool:
        """Gate one final execution tuple before local or exchange writes.

        Pre-submission hooks can change the exact ``(price, post_only)`` tuple
        after the initial reveal plan was validated. This helper applies the
        normal pre-placement block semantics to that final hook result. A
        rejected post-only attempt is already a placement failure, so its
        retry candidate uses the same profitability math but follows the
        terminal retry-abort path instead.
        """
        if not self.profit_validator:
            return True

        reveal_price = float(reveal_execution_plan.submitted_limit_price)
        post_only = bool(getattr(reveal_execution_plan, "post_only", False))
        try:
            is_profitable, profit_reason = self._validate_reveal_profitability(
                stealth_order_id=stealth_order_id,
                reveal_execution_plan=reveal_execution_plan,
            )
            if is_profitable:
                return True

            failure_reason = profit_reason or "Final placement is not profitable"
            self.log_callback("warning", {
                "event": "stealth_order_reveal_blocked_by_profitability",
                "stealth_order_id": stealth_order_id,
                "reason": failure_reason,
                "reveal_price": reveal_price,
                "configured_price": reveal_execution_plan.configured_limit_price,
                "post_only": post_only,
                "validation_stage": validation_stage,
            })
            self._record_placement_block(
                order,
                failure_reason=failure_reason,
                extra={
                    "block_category": "unprofitable_at_reveal",
                    "reveal_price": reveal_price,
                    "post_only": post_only,
                    "validation_stage": validation_stage,
                },
            )
            return False
        except RevealPricingError as error:
            if not self._should_emit_profitability_failure(
                stealth_order_id,
                order,
                reveal_execution_plan,
            ):
                return False

            suppressed_repeats = order.pop(
                "_profit_failure_suppressed_since_last_log",
                0,
            )
            self.log_callback("warning", {
                "event": "stealth_order_profitability_validation_failed",
                "stealth_order_id": stealth_order_id,
                "reason": str(error),
                "fallback_used": error.fallback_used,
                "suppressed_repeats": suppressed_repeats,
                "reveal_pricing_policy": (
                    reveal_execution_plan.reveal_pricing_policy
                ),
                "post_only": post_only,
                "validation_stage": validation_stage,
            })
            self._record_placement_block(
                order,
                failure_reason=str(error),
                extra={
                    "block_category": "unprofitable_at_reveal",
                    "fallback_used": error.fallback_used,
                    "suppressed_repeats": suppressed_repeats,
                    "reveal_price": reveal_price,
                    "post_only": post_only,
                    "validation_stage": validation_stage,
                },
            )
            return False

    @classmethod
    def _aware_utc(cls, value: Optional[Any] = None) -> datetime:
        parsed = cls._parse_runtime_datetime(value)
        if parsed is None:
            return datetime.now(timezone.utc)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    def _lifecycle_context(
        self,
        order: Mapping[str, Any],
        *,
        status: StealthOrderStatus,
        extra: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Freeze complete event-time state for delayed outbox projection."""

        from calculation.resolver import normalize_product_type

        additions = dict(extra or {})
        current_market = self._get_current_market_data(
            str(order.get("product_id") or "")
        )
        market_bid = additions.get("market_bid", current_market.get("bid"))
        market_ask = additions.get("market_ask", current_market.get("ask"))
        market_spread = additions.get("market_spread")
        if market_spread is None:
            market_spread = current_market.get("market_spread")
        if market_spread is None:
            market_spread = safe_bid_ask_spread(market_bid, market_ask)
        context: Dict[str, Any] = {
            "product_id": order.get("product_id", ""),
            "side": order.get("side", ""),
            "product_type": normalize_product_type(dict(order)),
            "status": status.value,
            "size": float(order.get("revealed_size", 0.0)),
            "total_size": float(order.get("total_size", 0.0)),
            "revealed_size": float(order.get("revealed_size", 0.0)),
            "remaining_size": float(order.get("remaining_size", 0.0)),
            "executed_size": float(order.get("executed_size", 0.0)),
            "limit_price": float(order.get("limit_price", 0.0)),
            "reason": order.get("reason", ""),
            "parent_order_id": order.get("parent_order_id"),
            "reveal_condition_type": order.get("reveal_condition_type"),
            "reveal_condition": deepcopy(
                order.get("reveal_condition_json") or {}
            ),
            "condition_first_met_at": order.get("condition_first_met_at"),
            "condition_confirmed_at": order.get("condition_confirmed_at"),
            "revealed_count": len(order.get("revealed_orders") or []),
            "market_price": additions.get(
                "market_price",
                current_market.get("price"),
            ),
            "market_bid": market_bid,
            "market_ask": market_ask,
            "market_spread": market_spread,
            "market_volume_1m": additions.get(
                "market_volume_1m",
                current_market.get("volume_1m"),
            ),
            "market_source": additions.get(
                "market_source",
                current_market.get("source"),
            ),
            "failure_reason": additions.get(
                "failure_reason",
                order.get("failure_reason"),
            ),
        }
        context.update(additions)
        context["status"] = status.value
        return context

    def _build_lifecycle_transition(
        self,
        *,
        order: Mapping[str, Any],
        event: StealthLifecycleEvent,
        status_from: Optional[StealthOrderStatus],
        status_to: StealthOrderStatus,
        extra: Optional[Mapping[str, Any]] = None,
        event_id: Optional[str] = None,
        placement_client_order_id: Optional[str] = None,
        exchange_order_id: Optional[str] = None,
        occurred_at: Optional[Any] = None,
    ) -> StealthLifecycleTransition:
        additions = dict(extra or {})
        occurrence_time = self._aware_utc(
            occurred_at or additions.pop("timestamp", None)
        )
        context = self._lifecycle_context(
            order,
            status=status_to,
            extra=additions,
        )
        return StealthLifecycleTransition(
            event_id=event_id or str(uuid.uuid4()),
            client_order_id=str(order["stealth_order_id"]),
            root_client_order_id=resolve_stealth_chain_root(dict(order)),
            placement_client_order_id=(
                placement_client_order_id
                or additions.get("placement_client_order_id")
                or additions.get("placed_order_id")
            ),
            exchange_order_id=(
                exchange_order_id or additions.get("exchange_order_id")
            ),
            event=event,
            status_from=status_from,
            status_to=status_to,
            occurred_at=occurrence_time,
            context=context,
            failure_reason=additions.get("failure_reason"),
        )

    def _state_snapshot(
        self,
        order: Mapping[str, Any],
    ) -> StealthOrderStateSnapshot:
        return StealthOrderStateSnapshot(
            client_order_id=str(order["stealth_order_id"]),
            status=StealthOrderStatus(str(order["status"])),
            revealed_size=Decimal(str(order.get("revealed_size", 0))),
            remaining_size=Decimal(str(order.get("remaining_size", 0))),
            executed_size=Decimal(str(order.get("executed_size", 0))),
            visibility_score=Decimal(str(order.get("visibility_score", 0))),
            revealed_orders=tuple(order.get("revealed_orders") or ()),
            last_placement_at=order.get("last_placement_at"),
            limit_price=Decimal(str(order["limit_price"])),
            reveal_condition=dict(order.get("reveal_condition_json") or {}),
            reveal_pricing_policy=self._normalize_reveal_pricing_policy(
                reveal_pricing_policy=order.get("reveal_pricing_policy"),
                reveal_condition=order.get("reveal_condition_json"),
            ),
            anchor_repricing_policy=dict(
                order.get("anchor_repricing_policy_json") or {}
            ),
            anchor_repricing_state=dict(
                order.get("anchor_repricing_state_json") or {}
            ),
            condition_first_met_at=order.get("condition_first_met_at"),
            condition_confirmed_at=order.get("condition_confirmed_at"),
            failure_reason=order.get("failure_reason"),
        )

    def _commit_lifecycle_state(
        self,
        order: Mapping[str, Any],
        *,
        expected_status: StealthOrderStatus,
        transitions: Iterable[StealthLifecycleTransition],
        placement_client_order_id: Optional[str] = None,
        placement_status: Optional[OrderStatus] = None,
        logical_status: Optional[OrderStatus] = None,
    ) -> bool:
        state = self._state_snapshot(order)
        transition_batch = tuple(transitions)
        if placement_client_order_id is None:
            return self._stealth_order_persistence.commit_stealth_order_state(
                state,
                expected_status=expected_status,
                transitions=transition_batch,
            )
        if placement_status is None or logical_status is None:
            raise ValueError(
                "Placement and logical statuses are required together"
            )
        result = (
            self._stealth_order_persistence
            .commit_stealth_order_execution_state(
                state,
                expected_status=expected_status,
                transitions=transition_batch,
                placement_client_order_id=placement_client_order_id,
                placement_status=placement_status,
                logical_status=logical_status,
            )
        )
        return bool(
            result.get("placement_updated")
            and result.get("execution_owner_updated")
        )

    def _record_placement_block(
        self,
        order: Dict[str, Any],
        *,
        failure_reason: str,
        extra: Optional[Mapping[str, Any]] = None,
    ) -> bool:
        """Commit one distinct pre-REST block and retain canonical dedup state."""

        bounded_reason = str(failure_reason)[:512]
        additions = {**dict(extra or {}), "failure_reason": bounded_reason}
        transition = self._build_lifecycle_transition(
            order=order,
            event=StealthLifecycleEvent.PLACEMENT_BLOCKED,
            status_from=StealthOrderStatus.TRIGGERED,
            status_to=StealthOrderStatus.TRIGGERED,
            extra=additions,
        )
        try:
            changed = self._stealth_order_persistence.record_stealth_placement_block(
                transition
            )
        except Exception as error:
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_placement_block_persistence_failed",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "failure_reason": bounded_reason,
                    "error": str(error),
                },
            )
            return False
        order["failure_reason"] = bounded_reason
        return bool(changed)

    @classmethod
    def _lifecycle_market_evidence(
        cls,
        market_data: Optional[Mapping[str, Any]],
        *,
        event_time: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Build audit fields from the immutable decision snapshot."""

        snapshot = dict(market_data or {})
        market_bid = snapshot.get("bid")
        market_ask = snapshot.get("ask")
        market_spread = snapshot.get("market_spread")
        if market_spread is None:
            market_spread = safe_bid_ask_spread(market_bid, market_ask)
        return {
            "market_price": snapshot.get("price"),
            "market_bid": market_bid,
            "market_ask": market_ask,
            "market_spread": market_spread,
            "market_volume_1m": snapshot.get("volume_1m"),
            "market_source": snapshot.get("source"),
            "timestamp": (
                cls._parse_runtime_datetime(event_time)
                or cls._parse_runtime_datetime(snapshot.get("time"))
                or datetime.utcnow()
            ),
        }

    
    def create_stealth_order(
        self,
        product_id: str,
        side: str,
        total_size: float,
        limit_price: float,
        reveal_condition: Dict[str, Any],
        sizing_strategy: Optional[Dict[str, Any]] = None,
        parent_order_id: Optional[str] = None,
        follow_up_reveal_direction: Optional[str] = None,
        reason: str = "normal_placement",
        notes: str = "",
        stealth_order_id: Optional[str] = None,
        max_order_replacements: Optional[int] = None,
        target_movement: float = 0.0,
        target_movement_type: str = "P",
        reveal_pricing_policy: Optional[str] = None,
        anchor_repricing_policy: Optional[Dict[str, Any]] = None,
        enable_hotpoint_replication: bool = False,
        _terminal_follow_up_origin: Optional[
            TerminalFollowUpOrigin
        ] = None,
        _terminal_follow_up_decision_context: Optional[
            Mapping[str, Any]
        ] = None,
    ) -> str | TerminalFollowUpCommitResult:
        """
        Create an order with automated reveal condition.
        
        ARCHITECTURE: This is the ONLY way orders are created. All orders start
        in HIDDEN state pending their reveal condition being met.
        
        Args:
            product_id: Product to trade (e.g., 'BTC-USDC')
            side: 'BUY' or 'SELL'
            total_size: Total amount to eventually buy/sell
            limit_price: Limit price for the order
            reveal_condition: Dict specifying when/how order transitions to exchange.
                             Examples:
                             - Immediate: {'type': 'time_delay', 'delay_seconds': 0}
                             - Time-based: {'type': 'time_delay', 'delay_seconds': 300}
                             - Price-based: {'type': 'price', 'price_threshold': 41000,
                                           'direction': 'below', 'hold_duration_seconds': 10}
            sizing_strategy: Dict specifying adaptive reveal sizing (default: fixed)
                            Example: {'type': 'volume_proportional', 'min_reveal': 0.1}
            parent_order_id: Client order ID if this is a child/follow-up order
            follow_up_reveal_direction: Direction for follow-up reveals (FollowUpRevealDirection.SAME or OPPOSITE).
                                       Accepts enum or string value. Defaults to OPPOSITE.
            reason: Reason for order (e.g., 'normal_placement', 'follow_up_replacement')
            notes: Additional notes for tracking
            stealth_order_id: Optional UUID provided by caller (UI or engine). 
                             If not provided, a new UUID is generated.
                             Used to enable deterministic order IDs from UI.
            max_order_replacements: Maximum number of follow-up orders allowed (default: from config)
            target_movement: Target profit/movement percentage (default: 0.0)
            target_movement_type: Type of target ('P' for percentage, 'A' for absolute, default 'P')
            reveal_pricing_policy: Per-order reveal pricing policy (configured_limit, top_of_book, midpoint).
                                  If None, defaults to configured_limit.
            _terminal_follow_up_origin: Internal durable source identity for
                terminal-originated children. Ordinary callers must omit it.
            
        Returns:
            A UUID string for ordinary creation, or a typed terminal commit
            result for an internally originated terminal follow-up.
            
        Example:
            >>> # Immediate reveal (traditional order)
            >>> order_id = manager.create_stealth_order(
            ...     product_id="BTC-USDC",
            ...     side="BUY",
            ...     total_size=5.0,
            ...     limit_price=41000.00,
            ...     reveal_condition={'type': 'time_delay', 'delay_seconds': 0}
            ... )
            
            >>> # Price-triggered reveal (stealth execution)
            >>> order_id = manager.create_stealth_order(
            ...     product_id="BTC-USDC",
            ...     side="BUY",
            ...     total_size=5.0,
            ...     limit_price=41000.00,
            ...     reveal_condition={
            ...         "type": "price",
            ...         "price_threshold": 41000.00,
            ...         "direction": "below",
            ...         "hold_duration_seconds": 2,
            ...     },
            ...     follow_up_reveal_direction="opposite"
            ... )
            
            >>> # UI-provided UUID (for deterministic order tracking)
            >>> order_id = manager.create_stealth_order(
            ...     product_id="BTC-USDC",
            ...     side="BUY",
            ...     total_size=5.0,
            ...     limit_price=41000.00,
            ...     reveal_condition={'type': 'time_delay', 'delay_seconds': 60},
            ...     stealth_order_id="550e8400-e29b-41d4-a716-446655440000"
            ... )
        """
        # ⚠️ CRITICAL: Use provided stealth_order_id or generate a new one
        # This ensures deterministic IDs when UI provides them, and proper generation for follow-ups
        if not stealth_order_id:
            stealth_order_id = str(uuid.uuid4())

        normalized_reveal_pricing_policy = self._normalize_reveal_pricing_policy(
            reveal_pricing_policy=reveal_pricing_policy,
            reveal_condition=reveal_condition,
        )

        price_check = normalize_price_for_product(
            limit_price,
            product_id=product_id,
            side=side,
            policy=PriceRoundingPolicy.SIDE_CONSERVATIVE,
            metadata_reader=self._get_product_metadata,
        )
        if not price_check.ok or price_check.effective_price is None:
            raise OrderCreationError(
                f"Stealth order rejected at price boundary: {price_check.reason}"
            )
        requested_limit_price = limit_price
        limit_price = float(price_check.effective_price)
        if price_check.adjusted:
            self.log_callback(
                "info",
                {
                    "event": "stealth_order_limit_price_normalized",
                    "stealth_order_id": stealth_order_id,
                    "product_id": product_id,
                    "side": str(side),
                    "requested_limit_price": requested_limit_price,
                    "effective_limit_price": limit_price,
                    "price_increment": price_check.increment,
                    "rounding_policy": price_check.policy.value,
                    "rounding_direction": price_check.rounding_direction.value,
                },
            )

        # Boundary validation: snap size to base_increment AND verify
        # base_min_size / quote_min_size before any DB write or in-memory
        # registration. Mirrors the price-quantize pattern used at reveal
        # time (_quantize_reprice_price) but for the size axis. Rejecting
        # here means an invalid size NEVER reaches the exchange and never
        # poisons the in-memory order map.
        from calculation.size_validation import validate_and_quantize_size
        size_check = validate_and_quantize_size(
            total_size,
            product_id=product_id,
            price=limit_price,
            metadata_reader=self._get_product_metadata,
        )
        if not size_check.ok:
            raise OrderCreationError(
                f"Stealth order rejected at boundary: {size_check.reason}"
            )
        total_size = size_check.size

        # Pre-flight profitability check (root orders only). Catches the
        # "target_movement below fee floor" misconfiguration at submission
        # rather than 30 minutes later when the reveal condition triggers
        # and produces an unfillable order. Children inherit the parent's
        # economics and don't carry their own target, so skip them.
        if parent_order_id is None and target_movement and target_movement > 0:
            infeasible_reason = self._check_target_movement_feasibility(
                product_id=product_id,
                side=side,
                limit_price=float(limit_price),
                order_size=float(total_size),
                target_movement=float(target_movement),
                target_movement_type=target_movement_type,
                reveal_pricing_policy=normalized_reveal_pricing_policy,
            )
            if infeasible_reason is not None:
                raise OrderCreationError(
                    f"Stealth order rejected: configured target_movement is below "
                    f"the round-trip fee floor at the configured limit price. "
                    f"{infeasible_reason}"
                )

        normalized_anchor_repricing_policy = self._normalize_anchor_repricing_policy(anchor_repricing_policy)

        order_data = {
            "stealth_order_id": stealth_order_id,
            "created_at": datetime.utcnow(),
            "updated_at": datetime.utcnow(),
            "product_id": product_id,
            "side": side,
            "total_size": float(total_size),
            "limit_price": float(limit_price),
            "revealed_size": 0.0,
            "remaining_size": float(total_size),
            "status": StealthOrderStatus.HIDDEN.value,
            "visibility_score": 0.0,
            "reveal_condition_type": reveal_condition.get("type", "time_delay"),
            "reveal_condition_json": reveal_condition,
            "reveal_pricing_policy": normalized_reveal_pricing_policy,
            "follow_up_reveal_direction": follow_up_reveal_direction or FollowUpRevealDirection.OPPOSITE.value,
            "sizing_strategy_json": sizing_strategy or {"type": "fixed"},
            "parent_order_id": parent_order_id,
            "reason": reason,
            "notes": notes,
            "revealed_orders": [],
            "executed_size": 0.0,
            "condition_first_met_at": None,
            "condition_confirmed_at": None,
            "anchor_repricing_policy_json": normalized_anchor_repricing_policy,
            "anchor_repricing_state_json": self._normalize_anchor_repricing_state(None),
        }
        
        # UNIFIED TRACKING: Insert into order_parent table (for both parent and child orders)
        # This ensures stealth orders are tracked in the same parent-child hierarchy as regular orders
        effective_max_replacements = (
            0
            if parent_order_id
            else (
                max_order_replacements
                if max_order_replacements is not None
                else DEFAULT_MAX_ORDER_REPLACEMENT
            )
        )
        parent_insert_args = {
            "client_order_id": stealth_order_id,
            "product_id": product_id,
            "side": side,
            "size": total_size,
            "price": limit_price,
            "target_movement": target_movement,
            "target_movement_type": target_movement_type,
            "max_order_replacement": effective_max_replacements,
            "current_order_replacement": 0,
            "status": StealthOrderStatus.PENDING.value,
            "parent_order_id": parent_order_id,
            "execution_owner_client_order_id": stealth_order_id,
            "enable_hotpoint_replication": (
                False if parent_order_id else enable_hotpoint_replication
            ),
            "reject_existing": True,
        }

        if _terminal_follow_up_origin is not None:
            if not parent_order_id:
                raise OrderCreationError(
                    "Terminal follow-up creation requires a flat root link",
                    client_order_id=stealth_order_id,
                )
            self._require_canonical_persisted_price(order_data)
            child_intent = TerminalFollowUpChildIntent(
                child_client_order_id=stealth_order_id,
                product_id=product_id,
                side=side,
                total_size=float(total_size),
                remaining_size=float(total_size),
                limit_price=float(limit_price),
                reveal_condition_type=order_data[
                    "reveal_condition_type"
                ],
                reveal_condition_json=json.dumps(
                    order_data["reveal_condition_json"]
                ),
                reveal_pricing_policy=order_data[
                    "reveal_pricing_policy"
                ],
                follow_up_reveal_direction=order_data[
                    "follow_up_reveal_direction"
                ],
                sizing_strategy_json=json.dumps(
                    order_data["sizing_strategy_json"]
                ),
                reason=reason,
                notes=notes,
                parent_order_id=parent_order_id,
                anchor_repricing_policy_json=json.dumps(
                    order_data["anchor_repricing_policy_json"]
                ),
                anchor_repricing_state_json=json.dumps(
                    order_data["anchor_repricing_state_json"]
                ),
                target_movement=float(target_movement),
                target_movement_type=target_movement_type,
                decision_context=dict(
                    _terminal_follow_up_decision_context or {}
                ),
            )
            created_transition = self._build_lifecycle_transition(
                order=order_data,
                event=StealthLifecycleEvent.CREATED,
                status_from=None,
                status_to=StealthOrderStatus.HIDDEN,
            )
            with self._get_creation_lock():
                commit_result = (
                    self._terminal_follow_up_persistence
                    .commit_terminal_follow_up_creation(
                        _terminal_follow_up_origin,
                        child_intent,
                        created_transition,
                    )
                )
                if (
                    commit_result.identity_conflict
                    or commit_result.decision
                    is not TerminalFollowUpDecision.CHILD_CREATED
                ):
                    return commit_result
                committed_child_id = (
                    commit_result.follow_up_client_order_id
                )
                if not committed_child_id:
                    raise OrderCreationError(
                        "Terminal child commit returned no child identity",
                        client_order_id=stealth_order_id,
                    )

                if commit_result.replayed:
                    committed_order = self._get_stealth_order(
                        committed_child_id
                    )
                    if committed_order is None:
                        raise OrderCreationError(
                            "Committed terminal child could not be hydrated",
                            client_order_id=committed_child_id,
                        )
                else:
                    order_data["_persisted_limit_price"] = order_data[
                        "limit_price"
                    ]
                    with self._get_orders_cache_lock():
                        self.in_memory_orders[committed_child_id] = order_data

            if not commit_result.replayed:
                reveal_type = reveal_condition.get("type", "time_delay")
                reveal_delay = (
                    reveal_condition.get("delay_seconds", 0)
                    if reveal_type == "time_delay"
                    else "N/A"
                )
                self.log_callback(
                    "info",
                    f"[LOT-TRACK] Stealth order created: "
                    f"{committed_child_id} ({side} {total_size} "
                    f"{product_id} @ {limit_price}, "
                    f"reveal_type={reveal_type}, "
                    f"delay={reveal_delay}s)",
                )
                self._notify_schedule_invalidated(committed_child_id)
            return commit_result

        with self._get_creation_lock():
            if stealth_order_id in self.in_memory_orders:
                raise OrderCreationError(
                    "Stealth order client_order_id already exists in memory",
                    client_order_id=stealth_order_id,
                )

            # Persist a fail-closed row first. If this process stops between
            # creation writes, hydration sees ERROR and cannot submit it.
            order_data["status"] = StealthOrderStatus.ERROR.value
            order_data["failure_reason"] = "creation persistence incomplete"
            try:
                stealth_saved = self._save_stealth_order_to_db(order_data)
            except Exception as stealth_save_error:
                stealth_saved = False
                save_failure_reason = str(stealth_save_error)
            else:
                save_failure_reason = "database write did not complete"
            if not stealth_saved:
                raise OrderCreationError(
                    f"Stealth order persistence failed: {save_failure_reason}",
                    client_order_id=stealth_order_id,
                )

            try:
                parent_db_id = self._stealth_parent_persistence.insert_order_parent(
                    **parent_insert_args
                )
            except Exception as parent_error:
                order_data["failure_reason"] = (
                    f"parent persistence failed: {parent_error}"
                )[:512]
                self._update_stealth_order(order_data)
                raise OrderCreationError(
                    f"Stealth order parent persistence failed: {parent_error}",
                    client_order_id=stealth_order_id,
                ) from parent_error
            if parent_db_id is None:
                order_data["failure_reason"] = (
                    "parent persistence returned no row id"
                )
                self._update_stealth_order(order_data)
                raise OrderCreationError(
                    "Stealth order parent persistence returned no row id",
                    client_order_id=stealth_order_id,
                )

            order_data["status"] = StealthOrderStatus.HIDDEN.value
            order_data["failure_reason"] = None
            created_transition = self._build_lifecycle_transition(
                order=order_data,
                event=StealthLifecycleEvent.CREATED,
                status_from=None,
                status_to=StealthOrderStatus.HIDDEN,
            )
            try:
                activated = self._commit_lifecycle_state(
                    order_data,
                    expected_status=StealthOrderStatus.ERROR,
                    transitions=(created_transition,),
                )
            except Exception:
                activated = False
            if not activated:
                # This parent was proven newly inserted by reject_existing.
                self._mark_placement_parent_failed(
                    stealth_order_id=stealth_order_id,
                    placement_client_order_id=stealth_order_id,
                )
                raise OrderCreationError(
                    "Stealth order activation persistence failed",
                    client_order_id=stealth_order_id,
                )
            order_data["_persisted_limit_price"] = order_data["limit_price"]

            # The order becomes locally active only after both durable rows
            # exist and the fail-closed database state has been activated.
            with self._get_orders_cache_lock():
                self.in_memory_orders[stealth_order_id] = order_data

        reveal_type = reveal_condition.get("type", "time_delay")
        reveal_delay = (
            reveal_condition.get("delay_seconds", 0)
            if reveal_type == "time_delay"
            else "N/A"
        )
        self.log_callback(
            "info",
            f"[LOT-TRACK] Stealth order created: {stealth_order_id} "
            f"({side} {total_size} {product_id} @ {limit_price}, "
            f"reveal_type={reveal_type}, delay={reveal_delay}s)",
        )
        self._notify_schedule_invalidated(stealth_order_id)

        return stealth_order_id
    
    def reset_continuous_condition(
        self,
        stealth_order_id: str,
        *,
        reason: str,
        market_data: Optional[Mapping[str, Any]] = None,
        evaluation_time: Optional[Any] = None,
    ) -> bool:
        """Break an in-progress price/spread hold through one state path.

        This is also the fail-closed recovery used if the ordered websocket
        event FIFO overflows: once an event is missing, continuity can no
        longer be proven, so a PENDING hold must restart from a later tick.
        A committed TRIGGERED snapshot is intentionally immutable.
        """

        order = self._get_stealth_order(stealth_order_id)
        if not order:
            return False
        if order.get("reveal_condition_type") not in {
            RevealConditionType.PRICE_THRESHOLD.value,
            RevealConditionType.SPREAD.value,
        }:
            return False
        if order.get("status") not in {
            StealthOrderStatus.HIDDEN.value,
            StealthOrderStatus.PENDING.value,
        }:
            return False
        if not (
            order.get("condition_first_met_at") is not None
            or order.get("condition_confirmed_at") is not None
            or order.get("status") == StealthOrderStatus.PENDING.value
        ):
            return False

        previous_status = order.get("status")
        previous_first_met_at = order.get("condition_first_met_at")
        previous_confirmed_at = order.get("condition_confirmed_at")
        order["condition_first_met_at"] = None
        order["condition_confirmed_at"] = None
        order["status"] = StealthOrderStatus.HIDDEN.value
        lifecycle_extra = {"reason": reason}
        if market_data is not None:
            lifecycle_extra.update(
                self._lifecycle_market_evidence(
                    market_data,
                    event_time=evaluation_time,
                )
            )
        transition = self._build_lifecycle_transition(
            order=order,
            event=StealthLifecycleEvent.CONDITION_RESET,
            status_from=StealthOrderStatus(str(previous_status)),
            status_to=StealthOrderStatus.HIDDEN,
            extra=lifecycle_extra,
        )
        try:
            persisted = self._commit_lifecycle_state(
                order,
                expected_status=StealthOrderStatus(str(previous_status)),
                transitions=(transition,),
            )
        except Exception:
            order["status"] = previous_status
            order["condition_first_met_at"] = previous_first_met_at
            order["condition_confirmed_at"] = previous_confirmed_at
            get_runtime_controller().request_pause()
            raise
        if not persisted:
            order["status"] = previous_status
            order["condition_first_met_at"] = previous_first_met_at
            order["condition_confirmed_at"] = previous_confirmed_at
            get_runtime_controller().request_pause()
            raise StealthOrderPersistenceError(
                "Failed to persist continuous-condition reset for "
                f"{stealth_order_id}"
            )
        self._notify_schedule_invalidated(stealth_order_id)
        return True

    def _persist_condition_transition(
        self,
        order: Dict[str, Any],
        *,
        previous_status: Any,
        previous_first_met_at: Any,
        previous_confirmed_at: Any,
        transition_status: StealthOrderStatus,
        lifecycle_event: StealthLifecycleEvent,
        lifecycle_extra: Optional[Mapping[str, Any]] = None,
    ) -> None:
        """Persist one condition transition or restore it fail-closed."""

        expected_status = StealthOrderStatus(str(previous_status))
        transition = self._build_lifecycle_transition(
            order=order,
            event=lifecycle_event,
            status_from=expected_status,
            status_to=transition_status,
            extra=lifecycle_extra,
        )
        try:
            persisted = self._commit_lifecycle_state(
                order,
                expected_status=expected_status,
                transitions=(transition,),
            )
        except Exception:
            order["status"] = previous_status
            order["condition_first_met_at"] = previous_first_met_at
            order["condition_confirmed_at"] = previous_confirmed_at
            get_runtime_controller().request_pause()
            raise
        if persisted:
            return

        order["status"] = previous_status
        order["condition_first_met_at"] = previous_first_met_at
        order["condition_confirmed_at"] = previous_confirmed_at
        get_runtime_controller().request_pause()
        raise StealthOrderPersistenceError(
            "Failed to persist condition "
            f"{transition_status.value} transition for "
            f"{order.get('reveal_condition_type')} stealth order "
            f"{order.get('stealth_order_id')}"
        )

    def evaluate_conditions(
        self,
        stealth_order_id: str,
        market_data: Optional[Mapping[str, Any]] = None,
        evaluation_time: Optional[datetime] = None,
    ) -> Tuple[bool, Optional[str]]:
        """
        Evaluate if reveal condition is met for a stealth order.
        
        Args:
            stealth_order_id: ID of stealth order to evaluate
            market_data: Optional immutable snapshot from the event that caused
                this evaluation.  When omitted, the latest ticker cache is used.
            evaluation_time: Optional UTC time associated with the event.  For
                continuous price/spread holds this is deliberately distinct
                from wall time: a deadline wake cannot use a stale ticker to
                prove that the condition remained true through the deadline.
            
        Returns:
            Tuple of (condition_met: bool, reason: Optional[str])
        """
        order = self._get_stealth_order(stealth_order_id)
        if not order:
            return False, "Stealth order not found"
        
        # Work against one defensive snapshot.  A websocket publication can
        # replace the shared cache while persistence/hooks run below, but it
        # must not change the evidence used for this evaluation midway through.
        market_snapshot = (
            dict(market_data)
            if market_data is not None
            else self._get_current_market_data(order["product_id"])
        )
        market_source = market_snapshot.get("source", "unknown")
        if market_source != "ticker":
            return False, f"Waiting for live ticker market data (source={market_source})"
        
        # Get evaluator for this condition type
        condition_type = order.get("reveal_condition_type", "time_delay")
        condition_config = order.get("reveal_condition_json", {})
        previous_condition_state = (
            order.get("status"),
            order.get("condition_first_met_at"),
            order.get("condition_confirmed_at"),
        )
        
        evaluator = get_evaluator(condition_type)

        continuous_condition_types = {
            RevealConditionType.PRICE_THRESHOLD.value,
            RevealConditionType.SPREAD.value,
        }
        if condition_type in continuous_condition_types:
            truth_result = evaluator.evaluate_truth(
                market_snapshot,
                condition_config,
                order,
            )
            if not truth_result.known:
                # Missing/invalid fields in an ordered market event cannot
                # prove continuity.  Treat the evidence gap like FIFO loss and
                # restart any in-progress hold fail-closed.
                self.reset_continuous_condition(
                    stealth_order_id,
                    reason=truth_result.reason,
                    market_data=market_snapshot,
                    evaluation_time=evaluation_time,
                )
                return False, truth_result.reason

            event_time = self._parse_runtime_datetime(evaluation_time)
            if event_time is None:
                event_time = self._parse_runtime_datetime(
                    market_snapshot.get("time")
                )
            if event_time is None:
                event_time = datetime.utcnow()

            first_met_at = self._parse_runtime_datetime(
                order.get("condition_first_met_at")
            )

            if not truth_result.truth:
                # Continuous means continuous.  Any qualifying false market
                # event breaks the hold and invalidates the previous deadline.
                # TRIGGERED is a committed snapshot and is never rolled back.
                self.reset_continuous_condition(
                    stealth_order_id,
                    reason=truth_result.reason,
                    market_data=market_snapshot,
                    evaluation_time=event_time,
                )
                return False, truth_result.reason

            first_met_was_missing = first_met_at is None
            if first_met_was_missing:
                order["condition_first_met_at"] = event_time
                first_met_at = event_time
            else:
                # Normalize ISO/aware persisted values once they are touched so
                # deadline arithmetic and the next database write use UTC-naive
                # values consistently with the rest of this module.
                order["condition_first_met_at"] = first_met_at

            deadline_result = evaluator.resolve_stable_deadline(
                condition_config,
                order,
            )
            if not deadline_result.available:
                return False, deadline_result.reason

            deadline_utc = self._parse_runtime_datetime(
                deadline_result.deadline_utc
            )
            if deadline_utc is None:
                return False, deadline_result.reason

            if event_time < deadline_utc:
                first_transition = (
                    first_met_was_missing
                    or
                    order.get("status") != StealthOrderStatus.PENDING.value
                )
                if first_transition:
                    order["status"] = StealthOrderStatus.PENDING.value
                    self._persist_condition_transition(
                        order,
                        previous_status=previous_condition_state[0],
                        previous_first_met_at=previous_condition_state[1],
                        previous_confirmed_at=previous_condition_state[2],
                        transition_status=StealthOrderStatus.PENDING,
                        lifecycle_event=(
                            StealthLifecycleEvent.CONDITION_WATCHING
                        ),
                        lifecycle_extra={
                            "reason": truth_result.reason,
                            **self._lifecycle_market_evidence(
                                market_snapshot,
                                event_time=event_time,
                            ),
                        },
                    )
                    self._notify_schedule_invalidated(stealth_order_id)
                remaining = max(
                    0.0,
                    (deadline_utc - event_time).total_seconds(),
                )
                return False, (
                    f"{truth_result.reason}; continuous hold needs "
                    f"{remaining:.3f}s more"
                )

            condition_met = True
            reason = (
                f"{truth_result.reason}; continuous hold deadline reached"
            )
        elif condition_type == RevealConditionType.TIME_DELAY.value:
            deadline_result = evaluator.resolve_stable_deadline(
                condition_config,
                order,
            )
            if deadline_result.supported:
                # A fixed time delay is wall-clock based.  Unlike a continuous
                # market hold it does not need a fresh ticker at the boundary;
                # the live-ticker source gate above merely preserves the
                # existing protection against synthetic cache seeds.
                time_result = evaluator.evaluate_truth(
                    market_snapshot,
                    condition_config,
                    order,
                    # Fixed delays are based on local wall-clock time. Exchange
                    # event timestamps are evidence ordering for continuous
                    # price/spread holds, not authority to advance a timer.
                    now_utc=datetime.utcnow(),
                )
                condition_met = bool(time_result.truth) if time_result.known else False
                reason = time_result.reason
            else:
                # Non-zero jitter intentionally retains the pre-existing
                # compatibility behavior; its random sample has no stable
                # deadline and is not silently redefined by this change.
                condition_met, reason = evaluator.evaluate(
                    market_snapshot,
                    condition_config,
                    order,
                )
        else:
            # Volume, ratio, and composite evaluators retain their current
            # mutable/compatibility semantics.  The scheduler merely decides
            # when to call this one authoritative evaluation path.
            condition_met, reason = evaluator.evaluate(
                market_snapshot,
                condition_config,
                order,
            )
        
        # Update condition tracking
        if condition_met and not order.get("condition_confirmed_at"):
            if condition_type in continuous_condition_types:
                confirmed_at = (
                    self._parse_runtime_datetime(evaluation_time)
                    or self._parse_runtime_datetime(market_snapshot.get("time"))
                    or datetime.utcnow()
                )
            else:
                # Fixed-time and compatibility conditions are evaluated on
                # host wall time. A Coinbase envelope timestamp is evidence
                # ordering for continuous holds, not their confirmation clock.
                confirmed_at = datetime.utcnow()
            order["condition_confirmed_at"] = confirmed_at
            order["status"] = StealthOrderStatus.TRIGGERED.value
            self._persist_condition_transition(
                order,
                previous_status=previous_condition_state[0],
                previous_first_met_at=previous_condition_state[1],
                previous_confirmed_at=previous_condition_state[2],
                transition_status=StealthOrderStatus.TRIGGERED,
                lifecycle_event=StealthLifecycleEvent.CONDITION_MET,
                lifecycle_extra=self._lifecycle_market_evidence(
                    market_snapshot,
                    event_time=confirmed_at,
                ),
            )
            # 📊 LOT-TRACKING: Log condition met
            market_price = market_snapshot.get("price", "unknown")
            self.log_callback("info", f"[LOT-TRACK] Stealth order condition met: {order['stealth_order_id']} ({order['side']} {order['total_size']} {order['product_id']} @ {order['limit_price']}, market_price={market_price})")
            self._notify_schedule_invalidated(stealth_order_id)
        elif not condition_met and order.get("condition_first_met_at") is None:
            # First time condition partially met
            if reason and ("watching" in reason or "waiting" in reason):
                order["condition_first_met_at"] = (
                    self._parse_runtime_datetime(evaluation_time)
                    or datetime.utcnow()
                )
                order["status"] = StealthOrderStatus.PENDING.value
                self._persist_condition_transition(
                    order,
                    previous_status=previous_condition_state[0],
                    previous_first_met_at=previous_condition_state[1],
                    previous_confirmed_at=previous_condition_state[2],
                    transition_status=StealthOrderStatus.PENDING,
                    lifecycle_event=(
                        StealthLifecycleEvent.CONDITION_WATCHING
                    ),
                    lifecycle_extra=self._lifecycle_market_evidence(
                        market_snapshot,
                        event_time=order.get("condition_first_met_at"),
                    ),
                )
                self._notify_schedule_invalidated(stealth_order_id)
        
        return condition_met, reason
    
    def should_trigger_reveal(
        self,
        stealth_order_id: str,
        market_data: Optional[Mapping[str, Any]] = None,
        evaluation_time: Optional[datetime] = None,
    ) -> Tuple[bool, Optional[str]]:
        """
        Determine if order should be revealed now.
        
        Combines condition evaluation with status checks.
        
        Snapshot-commit semantics: once the reveal condition has fired
        (status == TRIGGERED), the bridge commits to placing on the next
        admitting tick WITHOUT re-evaluating the live condition. The
        ``hold_duration_seconds`` gate already exists to filter ticker
        noise; re-running the evaluator after that gate has passed
        can strand committed orders when the triggering tick ages out.
        
        Returns:
            Tuple of (should_reveal: bool, reason: Optional[str])
        """
        order = self._get_stealth_order(stealth_order_id)
        
        if not order:
            return False, "Order not found"

        placeable_statuses = {
            StealthOrderStatus.HIDDEN.value,
            StealthOrderStatus.PENDING.value,
            StealthOrderStatus.TRIGGERED.value,
        }
        if (
            order.get("_price_validation_pending")
            or order.get("status") in placeable_statuses
        ):
            if not self._validate_local_price_read_only(order):
                return False, order.get(
                    "price_validation_error",
                    "Stored price validation is pending runtime metadata",
                )
        
        terminal_statuses = {
            StealthOrderStatus.ERROR.value,
            StealthOrderStatus.EXECUTED.value,
            StealthOrderStatus.CANCELLED.value,
        }
        if order["status"] in terminal_statuses:
            return False, f"Order already {order['status']}"
        
        if order["remaining_size"] <= 0:
            return False, "All size already revealed"
        
        # Snapshot commit: TRIGGERED means the condition gate (including
        # any hold_duration) already passed. Place on the next tick.
        # REVEALED is set only when remaining_size <= 0 (handled above);
        # a TRIGGERED order with remaining_size > 0 is awaiting placement
        # of either the first slice or a follow-up slice.
        if order["status"] == StealthOrderStatus.TRIGGERED.value:
            return True, "Reveal condition previously committed (snapshot semantics)"
        
        condition_met, reason = self.evaluate_conditions(
            stealth_order_id,
            market_data=market_data,
            evaluation_time=evaluation_time,
        )
        return condition_met, reason
    
    def reveal_order_slice(self, stealth_order_id: str) -> Optional[str]:
        """Reveal next slice of hidden order based on adaptive sizing.
        
        Integrates reveal execution planning:
        - Builds reveal execution plan based on pricing policy
        - Validates profitability at reveal time (if validator configured)
        - Uses plan's submitted price for order placement
        - Records plan details in reveal event audit trail
        
        Returns:
            client_order_id if slice was placed, None otherwise
            
        Raises:
            RevealPricingError: If profitability validation fails
            RevealOrderSliceError: If order slice operation fails
        """
        try:
            order = self._get_stealth_order(stealth_order_id)
            
            if not order:
                raise RevealOrderSliceError(
                    f"Stealth order not found: {stealth_order_id}"
                )
            
            # Calculate slice size (delegates to RevealStrategy in
            # business/stealth_reveal_strategy.py).
            slice_size = self._calculate_reveal_size(order)

            if slice_size <= 0:
                # Throttled diagnostic so a tranche-iceberg lock or a
                # fully-covered fixed strategy doesn't silently no-op
                # at the bridge poll rate.
                self._maybe_log_no_slice(stealth_order_id, order)
                return None
            
            # === PHASE 1: Build reveal execution plan ===
            # Determines what price to use for reveal based on policy and market conditions
            reveal_plan = self.build_reveal_execution_plan(stealth_order_id)
            if not reveal_plan:
                raise RevealOrderSliceError(
                    "Failed to build reveal execution plan",
                )
            
            # === PHASE 2: Validate profitability at reveal time ===
            # Checks if order will still meet profit target using reveal plan's price
            if self.profit_validator:
                try:
                    is_profitable, profit_reason = self._validate_reveal_profitability(
                        stealth_order_id=stealth_order_id,
                        reveal_execution_plan=reveal_plan,
                    )
                    if not is_profitable:
                        # Order would not be profitable with reveal price - block it
                        self.log_callback("warning", {
                            "event": "stealth_order_reveal_blocked_by_profitability",
                            "stealth_order_id": stealth_order_id,
                            "reason": profit_reason,
                            "reveal_price": reveal_plan.submitted_limit_price,
                            "configured_price": reveal_plan.configured_limit_price,
                        })
                        return None
                except RevealPricingError as e:
                    # Profitability validation raised. The stealth bridge
                    # retries reveal at ~10 Hz; without throttling, an
                    # economically-stuck stealth order produces hundreds of
                    # identical WARN lines per second. Suppress repeats of
                    # the same failure signature within a cooldown window.
                    if not self._should_emit_profitability_failure(
                            stealth_order_id, order, reveal_plan):
                        return None
                    suppressed_repeats = order.pop(
                        "_profit_failure_suppressed_since_last_log", 0
                    )
                    self.log_callback("warning", {
                        "event": "stealth_order_profitability_validation_failed",
                        "stealth_order_id": stealth_order_id,
                        "reason": str(e),
                        "fallback_used": e.fallback_used,
                        "suppressed_repeats": suppressed_repeats,
                        "reveal_pricing_policy": getattr(
                            reveal_plan, "reveal_pricing_policy", None
                        ),
                        "post_only": bool(getattr(reveal_plan, "post_only", False)),
                    })
                    # Surface to the dashboard via the lifecycle stream.
                    # PLACEMENT_BLOCKED is the right semantic: we made a
                    # pre-submission decision to NOT place because the
                    # economics don't clear the fee floor. Subscribers
                    # (dashboard, alerting) can render this prominently
                    # rather than relying on operators tailing logs.
                    self._record_placement_block(
                        order,
                        failure_reason=str(e),
                        extra={
                            "block_category": "unprofitable_at_reveal",
                            "fallback_used": e.fallback_used,
                            "suppressed_repeats": suppressed_repeats,
                            "reveal_price": reveal_plan.submitted_limit_price,
                            "configured_price": reveal_plan.configured_limit_price,
                        },
                    )
                    return None
        except RevealOrderSliceError as e:
            # Order not found or slice failed
            self.log_callback("error", {
                "event": "stealth_order_slice_error",
                "stealth_order_id": stealth_order_id,
                "error": str(e),
            })
            raise
        except RevealPricingError as e:
            # Pricing-related error
            self.log_callback("error", {
                "event": "stealth_order_reveal_pricing_error",
                "stealth_order_id": stealth_order_id,
                "error": str(e),
                "fallback_used": e.fallback_used,
            })
            raise
        
        # Place the revealed slice directly on the exchange. A REST return is
        # not acceptance: every attempt is classified fail-closed before any
        # success bookkeeping is allowed to run.
        rest_client = self._require_rest_client()

        market_data = self._get_current_market_data(order["product_id"]) or {}
        market_bid = reveal_plan.market_bid or market_data.get("bid")
        market_ask = reveal_plan.market_ask or market_data.get("ask")
        market_spread = safe_bid_ask_spread(market_bid, market_ask)
        placement_market_data = dict(market_data)
        placement_market_data["bid"] = market_bid
        placement_market_data["ask"] = market_ask

        # Preserve the extension contract: pre-submission hooks receive the
        # ordinary placement identity and may still change ``post_only``.
        # Identity is pinned again after hooks before any local/REST write.
        retry_post_only = bool(getattr(reveal_plan, "post_only", False))
        client_order_id = self._placement_client_order_id_for_order(order)
        order_for_submission = {
            "product_id": order["product_id"],
            "side": order["side"],
            "limit_price": reveal_plan.submitted_limit_price,
            "base_size": slice_size,
            "client_order_id": client_order_id,
            "post_only": retry_post_only,
            "stealth_order_id": stealth_order_id,
            "parent_order_id": order.get("parent_order_id"),
            "reason": order.get("reason"),
            "reveal_number": len(order.get("revealed_orders", [])) + 1,
            "reveal_condition_type": order.get("reveal_condition_type"),
            "reveal_condition_json": order.get("reveal_condition_json"),
            "condition_confirmed_at": (
                order.get("condition_confirmed_at").isoformat()
                if hasattr(order.get("condition_confirmed_at"), "isoformat")
                else order.get("condition_confirmed_at")
            ),
            "reveal_pricing_policy": reveal_plan.reveal_pricing_policy,
            "reveal_price_source": reveal_plan.reveal_price_source,
        }

        try:
            self.order_placement_hooks.call_pre_submission_hooks(order_for_submission)
        except Exception as hook_error:
            placed_order_id = str(uuid.uuid4())
            placement_error = f"Pre-submission hook blocked: {hook_error}"
            self.log_callback("warning", {
                "event": "stealth_order_submission_blocked_by_hook",
                "stealth_order_id": stealth_order_id,
                "size": slice_size,
                "product_id": order["product_id"],
                "block_reason": placement_error,
            })
            self._record_placement_block(
                order,
                failure_reason=placement_error,
                extra={"size": slice_size},
            )
            reveal_event = {
                "reveal_number": len(order["revealed_orders"]) + 1,
                "revealed_size": 0,
                "placed_order_id": placed_order_id,
                "placement_client_order_id": placed_order_id,
                "placement_success": False,
                "placement_error": placement_error,
                "reveal_time": datetime.utcnow(),
                "market_price": market_data.get("price"),
                "market_bid": market_bid,
                "market_ask": market_ask,
                "market_spread": market_spread,
                "market_volume_1m": market_data.get("volume_1m"),
                "market_source": market_data.get("source"),
                "configured_limit_price": reveal_plan.configured_limit_price,
                "submitted_limit_price": reveal_plan.submitted_limit_price,
                "reveal_pricing_policy": reveal_plan.reveal_pricing_policy,
                "reveal_price_source": reveal_plan.reveal_price_source,
                "reveal_price_fallback_used": reveal_plan.fallback_used,
            }
            order["revealed_orders"].append(reveal_event)
            order["updated_at"] = datetime.utcnow()
            self._update_stealth_order(order)
            self._record_reveal_event(order, reveal_event)
            return None

        # Hooks may enrich pricing flags, but identity/routing fields are
        # internal invariants and cannot be rewritten by extensions.
        order_for_submission["product_id"] = order["product_id"]
        order_for_submission["side"] = order["side"]
        order_for_submission["client_order_id"] = client_order_id
        order_for_submission["stealth_order_id"] = stealth_order_id

        retry_post_only = bool(order_for_submission.get("post_only"))
        order_for_submission["post_only"] = retry_post_only
        # A retryable POST_ONLY ladder needs a distinct child row for every
        # attempt, including the first. Reusing the stealth root id would make
        # the first rejection terminalize the logical root and leave a later
        # accepted retry without its own flat-hierarchy row.
        if retry_post_only and client_order_id == stealth_order_id:
            client_order_id = str(uuid.uuid4())
            order_for_submission["client_order_id"] = client_order_id

        # Hooks may modify the price. Re-normalize after every hook and before
        # either the parent-row write or REST submission.
        price_check = normalize_price_for_product(
            order_for_submission.get("limit_price"),
            product_id=order_for_submission["product_id"],
            side=order_for_submission["side"],
            policy=PriceRoundingPolicy.SIDE_CONSERVATIVE,
            metadata_reader=self._get_product_metadata,
        )
        if not price_check.ok or price_check.effective_price is None:
            failure_reason = (
                f"submission price failed product boundary validation: "
                f"{price_check.reason}"
            )
            # No REST request was attempted, so this is a retriable local
            # placement block—not an indeterminate exchange outcome.
            self.log_callback("warning", {
                "event": "stealth_order_slice_price_blocked",
                "stealth_order_id": stealth_order_id,
                "client_order_id": client_order_id,
                "failure_reason": failure_reason,
            })
            self._record_placement_block(
                order,
                failure_reason=failure_reason,
                extra={
                    "block_category": "invalid_submission_price",
                    "size": slice_size,
                    "requested_submission_price": order_for_submission.get(
                        "limit_price"
                    ),
                },
            )
            return None

        order_for_submission["limit_price"] = float(price_check.effective_price)
        order_for_submission["client_order_id"] = client_order_id

        final_submission_price = float(order_for_submission["limit_price"])
        hook_changed_execution = (
            final_submission_price
            != float(reveal_plan.submitted_limit_price)
            or retry_post_only
            != bool(getattr(reveal_plan, "post_only", False))
        )
        if self.profit_validator and hook_changed_execution:
            # Hooks are allowed to change price and post_only. Validate the
            # final normalized execution values through the same canonical
            # reveal gate before any order_parent or REST write occurs.
            final_reveal_plan = replace(
                reveal_plan,
                submitted_limit_price=final_submission_price,
                post_only=retry_post_only,
            )
            if not self._validate_reveal_execution_before_write(
                stealth_order_id=stealth_order_id,
                order=order,
                reveal_execution_plan=final_reveal_plan,
                validation_stage="post_hook",
            ):
                return None

        root_parent_for_placement = resolve_stealth_chain_root(order)
        try:
            inherited_tm, inherited_tm_type, _src = \
                self._resolve_target_movement_for_plan(stealth_order_id, order)
        except Exception:
            inherited_tm, inherited_tm_type = None, None

        max_attempts = self.POST_ONLY_MAX_ATTEMPTS if retry_post_only else 1
        attempt_price = float(order_for_submission["limit_price"])
        attempt_coid = client_order_id
        price_increment = self._get_price_increment(order_for_submission["product_id"])
        order_result = None
        classification = None
        post_only_attempts: List[Dict[str, Any]] = []
        retry_abort_reason = None
        admission_blocked = False
        journal_finalization_failed = False

        try:
            placement_side = OrderSide(str(order["side"]).upper())
            placement_target_type = TargetMovementType(
                inherited_tm_type or TargetMovementType.PERCENTAGE.value
            )
        except ValueError as identity_error:
            get_runtime_controller().request_pause()
            self.log_callback("error", {
                "event": "stealth_placement_identity_invalid",
                "stealth_order_id": stealth_order_id,
                "error": str(identity_error),
                "note": "No Coinbase placement request was made.",
            })
            return None

        for attempt_num in range(1, max_attempts + 1):
            attempt_intent = StealthPlacementAttemptIntent(
                attempt_id=str(uuid.uuid4()),
                placement_client_order_id=attempt_coid,
                stealth_order_id=stealth_order_id,
                root_client_order_id=root_parent_for_placement,
                kind=(
                    StealthPlacementAttemptKind.REVEAL
                    if attempt_num == 1
                    else StealthPlacementAttemptKind.POST_ONLY_RETRY
                ),
                product_id=str(order["product_id"]),
                side=placement_side,
                size=Decimal(str(slice_size)),
                limit_price=Decimal(str(attempt_price)),
                post_only=retry_post_only,
                target_movement=Decimal(str(inherited_tm or 0)),
                target_movement_type=placement_target_type,
                max_order_replacement=int(
                    order.get("max_order_replacements") or 0
                ),
                context={
                    "configured_limit_price": (
                        reveal_plan.configured_limit_price
                    ),
                    "reveal_pricing_policy": (
                        reveal_plan.reveal_pricing_policy
                    ),
                    "reveal_price_source": reveal_plan.reveal_price_source,
                    "market_bid": market_bid,
                    "market_ask": market_ask,
                    "market_source": market_data.get("source"),
                    "post_only_attempt_number": attempt_num,
                },
            )
            if not self._prepare_durable_placement_attempt(
                order,
                attempt_intent,
            ):
                admission_blocked = True
                break
            try:
                with get_runtime_controller().track_inflight(INFLIGHT_REST_PLACE):
                    order_result = rest_client.place_limit_order(
                        product_id=order_for_submission["product_id"],
                        side=order_for_submission["side"],
                        limit_price=str(attempt_price),
                        base_size=str(order_for_submission["base_size"]),
                        client_order_id=attempt_coid,
                        post_only=retry_post_only,
                    )
                classification = classify_placement_response(
                    order_result,
                    expected_client_order_id=attempt_coid,
                )
            except Exception as placement_exception:
                classification = classify_placement_response(
                    expected_client_order_id=attempt_coid,
                    exception=placement_exception,
                )

            order_for_submission["limit_price"] = attempt_price
            order_for_submission["client_order_id"] = attempt_coid
            client_order_id = attempt_coid

            if classification.accepted:
                break

            is_retryable_post_only = (
                retry_post_only
                and classification.outcome is OrderPlacementOutcome.REJECTED
                and self._is_post_only_rejection(order_result)
            )
            if not is_retryable_post_only:
                break

            rejected_failure_reason = classification.failure_reason or "POST_ONLY"
            post_only_attempts.append({
                "attempt": attempt_num,
                "rejected_at_price": attempt_price,
                "client_order_id": attempt_coid,
                "failure_reason": rejected_failure_reason,
            })
            if attempt_num == max_attempts:
                break

            try:
                next_price = self._next_safer_tick(
                    attempt_price,
                    order_for_submission["side"],
                    order_for_submission["product_id"],
                )
            except ValueError as retry_price_error:
                retry_abort_reason = (
                    f"post-only retry price normalization failed: "
                    f"{retry_price_error}"
                )
                break

            if self.profit_validator:
                retry_reveal_plan = replace(
                    reveal_plan,
                    submitted_limit_price=next_price,
                    post_only=retry_post_only,
                )
                try:
                    is_profitable, profit_reason = (
                        self._validate_reveal_profitability(
                            stealth_order_id=stealth_order_id,
                            reveal_execution_plan=retry_reveal_plan,
                        )
                    )
                    if not is_profitable:
                        retry_abort_reason = (
                            "post-only retry blocked by profitability: "
                            f"{profit_reason or 'candidate is not profitable'}"
                        )
                        break
                except RevealPricingError as retry_profitability_error:
                    retry_abort_reason = (
                        "post-only retry blocked by profitability: "
                        f"{retry_profitability_error}"
                    )
                    break

            # Only an attempt that is definitely followed by another REST
            # submission is finalized independently. The final attempt is
            # committed later with canonical ERROR and REVEAL_FAILED evidence.
            outcome_finalized = self._finalize_durable_placement_attempt(
                order,
                placement_client_order_id=attempt_coid,
                outcome=classification.outcome,
                exchange_order_id=classification.exchange_order_id,
                failure_reason=classification.failure_reason,
            )
            if not outcome_finalized:
                journal_finalization_failed = True
                break

            next_coid = str(uuid.uuid4())
            self.log_callback("info", {
                "event": "stealth_order_post_only_retry",
                "stealth_order_id": stealth_order_id,
                "product_id": order_for_submission["product_id"],
                "side": order_for_submission["side"],
                "attempt": attempt_num,
                "next_attempt": attempt_num + 1,
                "rejected_at_price": attempt_price,
                "next_attempt_price": next_price,
                "tick_increment": price_increment,
                "rejected_client_order_id": attempt_coid,
                "next_client_order_id": next_coid,
                "failure_reason": rejected_failure_reason,
            })
            attempt_price = next_price
            attempt_coid = next_coid

        if admission_blocked or journal_finalization_failed:
            return None

        if classification is None or not classification.accepted:
            failure_outcome = (
                classification.outcome
                if classification is not None
                else OrderPlacementOutcome.INDETERMINATE
            )
            failure_reason = retry_abort_reason or (
                classification.failure_reason
                if classification is not None
                else "placement attempt produced no classification"
            )
            if post_only_attempts:
                self.log_callback("warning", {
                    "event": "stealth_order_post_only_retries_exhausted",
                    "stealth_order_id": stealth_order_id,
                    "product_id": order_for_submission["product_id"],
                    "side": order_for_submission["side"],
                    "attempts": post_only_attempts,
                    "final_failure_reason": failure_reason,
                    "note": "Post-only intent was preserved; no taker fallback occurred.",
                })
            self._record_terminal_placement_failure(
                order,
                attempt_id=attempt_intent.attempt_id,
                placement_client_order_id=client_order_id,
                exchange_order_id=(
                    classification.exchange_order_id
                    if classification is not None
                    else None
                ),
                submitted_price=attempt_price,
                failure_reason=failure_reason,
                outcome=failure_outcome,
                attempted_size=slice_size,
                market_data=placement_market_data,
                audit_fields={
                    "configured_limit_price": reveal_plan.configured_limit_price,
                    "submitted_limit_price": attempt_price,
                    "reveal_pricing_policy": reveal_plan.reveal_pricing_policy,
                    "reveal_price_source": (
                        "post_only_retry"
                        if post_only_attempts
                        else reveal_plan.reveal_price_source
                    ),
                    "reveal_price_fallback_used": reveal_plan.fallback_used,
                    "post_only_retry_attempts": len(post_only_attempts),
                },
            )
            self.log_callback("error", {
                "event": "stealth_order_slice_placement_failed",
                "stealth_order_id": stealth_order_id,
                "client_order_id": client_order_id,
                "placement_outcome": failure_outcome.value,
                "failure_reason": failure_reason,
                "size": slice_size,
                "product_id": order["product_id"],
            })
            return None

        placed_order_id = client_order_id
        exchange_order_id = classification.exchange_order_id
        placement_success = True
        actual_submitted_price = float(order_for_submission["limit_price"])
        post_only_retried = bool(post_only_attempts)

        # Record the accepted reveal and consume size only after acceptance,
        # but before any fallible local-finalization callback. This prevents a
        # live accepted order from remaining TRIGGERED and being resubmitted.
        accepted_at = datetime.utcnow()
        reveal_event = {
            "reveal_number": len(order["revealed_orders"]) + 1,
            "revealed_size": slice_size,
            "placement_price": actual_submitted_price,
            "placed_order_id": placed_order_id,
            "placement_client_order_id": placed_order_id,
            "exchange_order_id": exchange_order_id,
            "placement_success": placement_success,  # ✓ Track if actually placed on exchange
            "placement_status": "placed",
            "placement_error": None,
            "reveal_time": accepted_at,
            "market_price": market_data.get("price"),
            "market_bid": market_bid,
            "market_ask": market_ask,
            "market_spread": market_spread,
            "market_volume_1m": market_data.get("volume_1m"),
            "market_source": market_data.get("source"),
            # Reveal execution plan audit trail (for post-reveal analysis/profitability recheck)
            "configured_limit_price": reveal_plan.configured_limit_price,
            "submitted_limit_price": actual_submitted_price,
            "reveal_pricing_policy": reveal_plan.reveal_pricing_policy,
            "reveal_price_source": (
                "post_only_retry"
                if post_only_retried
                else reveal_plan.reveal_price_source
            ),
            "reveal_price_fallback_used": reveal_plan.fallback_used,
            "post_only_retry_attempts": len(post_only_attempts),
        }

        next_revealed_size = order["revealed_size"] + slice_size
        next_remaining_size = order["total_size"] - next_revealed_size
        next_visibility_score = next_revealed_size / order["total_size"]
        next_status = (
            StealthOrderStatus.REVEALED
            if next_remaining_size <= 0
            else StealthOrderStatus(str(order["status"]))
        )
        next_anchor_state = self._normalize_anchor_repricing_state(
            order.get("anchor_repricing_state_json")
        )
        next_anchor_state["active_placement_client_order_id"] = placed_order_id
        next_anchor_state["active_exchange_order_id"] = exchange_order_id
        next_anchor_state["active_exchange_price"] = actual_submitted_price
        next_anchor_state[
            "current_logical_limit_price"
        ] = actual_submitted_price
        accepted_state = StealthAcceptedPlacementState(
            status=next_status,
            revealed_size=Decimal(str(next_revealed_size)),
            remaining_size=Decimal(str(max(next_remaining_size, 0))),
            visibility_score=Decimal(str(next_visibility_score)),
            revealed_orders=tuple(
                [*order["revealed_orders"], reveal_event]
            ),
            limit_price=Decimal(str(order["limit_price"])),
            anchor_repricing_state=next_anchor_state,
            last_placement_at=accepted_at,
        )
        accepted_order = deepcopy(order)
        accepted_order["revealed_orders"] = [
            *order["revealed_orders"],
            reveal_event,
        ]
        accepted_order["revealed_size"] = next_revealed_size
        accepted_order["remaining_size"] = max(next_remaining_size, 0)
        accepted_order["visibility_score"] = next_visibility_score
        accepted_order["status"] = next_status.value
        accepted_order["failure_reason"] = None
        accepted_order["updated_at"] = accepted_at
        accepted_order["last_placement_at"] = accepted_at
        accepted_order["anchor_repricing_state_json"] = next_anchor_state
        accepted_transition = self._build_lifecycle_transition(
            order=accepted_order,
            event=StealthLifecycleEvent.REVEAL_SUCCEEDED,
            status_from=StealthOrderStatus(str(order["status"])),
            status_to=next_status,
            event_id=stealth_placement_lifecycle_event_id(
                attempt_intent.attempt_id,
                StealthLifecycleEvent.REVEAL_SUCCEEDED,
            ),
            placement_client_order_id=placed_order_id,
            exchange_order_id=exchange_order_id,
            occurred_at=accepted_at,
            extra={
                "size": slice_size,
                "configured_limit_price": reveal_plan.configured_limit_price,
                "submitted_limit_price": actual_submitted_price,
                "reveal_pricing_policy": reveal_plan.reveal_pricing_policy,
                "reveal_price_source": (
                    "post_only_retry"
                    if post_only_retried
                    else reveal_plan.reveal_price_source
                ),
                "post_only_retry_attempts": len(post_only_attempts),
                **self._lifecycle_market_evidence(
                    market_data,
                    event_time=accepted_at,
                ),
            },
        )
        accepted_identity_persisted = self._finalize_durable_placement_attempt(
            order,
            placement_client_order_id=placed_order_id,
            outcome=OrderPlacementOutcome.ACCEPTED,
            exchange_order_id=exchange_order_id,
            failure_reason=None,
            accepted_state=accepted_state,
            transition=accepted_transition,
        )
        if not accepted_identity_persisted:
            get_runtime_controller().request_pause()

        # Exchange acceptance is proven. Index in-memory ownership even when
        # the local journal is temporarily unavailable so websocket events
        # cannot arrive as an unowned placement.
        index_succeeded = self._index_accepted_placement(
            order,
            placed_order_id,
            source="reveal_acceptance",
        )
        
        order["revealed_orders"].append(reveal_event)
        order["revealed_size"] = next_revealed_size
        order["remaining_size"] = next_remaining_size
        order["visibility_score"] = next_visibility_score
        
        if order["remaining_size"] <= 0:
            order["status"] = StealthOrderStatus.REVEALED.value

        # A previously retriable PLACEMENT_BLOCKED reason is no longer the
        # current state once this slice is explicitly accepted.
        order["failure_reason"] = None
        
        order["updated_at"] = accepted_at
        order["last_placement_at"] = accepted_at
        order["anchor_repricing_state_json"] = next_anchor_state

        if not index_succeeded:
            self._record_accepted_local_finalization_error(
                order,
                placement_client_order_id=placed_order_id,
                exchange_order_id=exchange_order_id,
                stage="reveal.index_accepted_placement",
                error=RuntimeError(
                    order.get("placement_index_error")
                    or "accepted placement could not be indexed"
                ),
                reveal_event=reveal_event,
            )

        # Any hook/bookkeeping exception from this point is a local-
        # finalization error and must never cause a resubmission or downgrade
        # the live exchange order to failed.
        try:
            hook_errors = self.order_placement_hooks.call_post_submission_hooks(
                order_for_submission,
                order_result,
            )
        except Exception as hook_error:
            hook_errors = [hook_error]
        if hook_errors:
            hook_error = RuntimeError(
                "; ".join(str(error) for error in hook_errors)
            )
            self._record_accepted_local_finalization_error(
                order,
                placement_client_order_id=placed_order_id,
                exchange_order_id=exchange_order_id,
                stage="reveal.post_submission_hook",
                error=hook_error,
                reveal_event=reveal_event,
            )

        self.log_callback("info", f"[LOT-TRACK] Stealth order revealed & placed: {stealth_order_id} ({order['side']} {slice_size} {order['product_id']} @ {actual_submitted_price}, reveal_policy={reveal_plan.reveal_pricing_policy}, exchange_order_id={exchange_order_id})")
        self.log_callback("info", {
            "event": "stealth_order_slice_placed_successfully",
            "stealth_order_id": order["stealth_order_id"],
            "client_order_id": placed_order_id,
            "exchange_order_id": exchange_order_id,
            "size": slice_size,
            "product_id": order["product_id"],
            "configured_limit_price": reveal_plan.configured_limit_price,
            "planned_submitted_limit_price": reveal_plan.submitted_limit_price,
            "submitted_limit_price": actual_submitted_price,
            "reveal_pricing_policy": reveal_plan.reveal_pricing_policy,
            "reveal_price_source": (
                "post_only_retry"
                if post_only_retried
                else reveal_plan.reveal_price_source
            ),
            "post_only_retry_attempts": len(post_only_attempts),
        })
        self._run_accepted_local_finalization_step(
            order,
            placement_client_order_id=placed_order_id,
            exchange_order_id=exchange_order_id,
            stage="reveal.persist_reveal_event",
            operation=lambda: self._record_reveal_event(order, reveal_event),
            incomplete_message="reveal history database update did not complete",
            reveal_event=reveal_event,
        )
        
        return placed_order_id
    
    def update_execution(
        self,
        stealth_order_id: str,
        executed_size: float,
        order_status: str = StealthOrderStatus.EXECUTED.value,
        placement_client_order_id: Optional[str] = None,
    ) -> bool:
        """
        Update stealth order with execution information.
        
        Args:
            stealth_order_id: ID of stealth order
            executed_size: Amount filled
            order_status: New status (EXECUTED, PARTIALLY_FILLED, etc.)
            placement_client_order_id: Placement that produced this terminal
                event. Omit only for legacy callers that have no source ID.
        """
        order = self._get_stealth_order(stealth_order_id)
        
        if not order:
            return False

        previous_order = deepcopy(order)
        previous_status = StealthOrderStatus(str(order["status"]))
        previous_executed_size = safe_float(
            order.get("executed_size"),
            default=0.0,
        )
        
        revealed_orders = order.get("revealed_orders") or []
        reveal_event = None
        if placement_client_order_id is not None:
            reveal_event = self._find_reveal_event_for_placement(
                order,
                placement_client_order_id,
            )
            if reveal_event is None:
                get_runtime_controller().request_pause()
                self.log_callback(
                    "error",
                    {
                        "event": "stealth_execution_source_not_found",
                        "stealth_order_id": stealth_order_id,
                        "placement_client_order_id": placement_client_order_id,
                    },
                )
                return False
        elif revealed_orders and isinstance(revealed_orders[-1], dict):
            reveal_event = revealed_orders[-1]

        placed_order_id = (
            reveal_event.get("placed_order_id")
            if reveal_event is not None
            else placement_client_order_id
        )
        exchange_order_id = (
            reveal_event.get("exchange_order_id")
            if reveal_event is not None
            else None
        )
        incoming_executed_size = safe_float(executed_size, default=0.0)
        order["executed_size"] = max(
            previous_executed_size,
            incoming_executed_size,
        )
        execution_delta = max(
            0.0,
            safe_float(order["executed_size"], default=0.0)
            - previous_executed_size,
        )
        order["updated_at"] = datetime.utcnow()
        anchor_state = self._normalize_anchor_repricing_state(order.get("anchor_repricing_state_json"))
        if self.is_operator_cancel_requested(order):
            # Promote legacy stop evidence before a fill clears pending_rearm
            # and changes the local outcome to EXECUTED.
            anchor_state.setdefault("operator_cancel_requested_at", datetime.utcnow().isoformat())
        active_placement_id = anchor_state.get(
            "active_placement_client_order_id"
        )
        stale_filled_placement = (
            order_status == StealthOrderStatus.EXECUTED.value
            and placement_client_order_id is not None
            and active_placement_id
            and active_placement_id != placed_order_id
        )
        containment_cancel_ready = False
        containment_identity_invalid = False
        if stale_filled_placement:
            containment_cancel_ready = (
                self._prepare_active_terminal_cancel_intent(
                    order,
                    anchor_state,
                    reprice_reason="stale_fill_containment",
                    requested_at=datetime.utcnow(),
                    identity_invalid_event=(
                        "stealth_stale_fill_containment_identity_invalid"
                    ),
                    filled_placement_client_order_id=placed_order_id,
                )
            )
            containment_identity_invalid = not containment_cancel_ready
            order["failure_reason"] = (
                "A stale placement fill arrived after a newer placement became "
                "live; the newer placement requires cancellation"
            )

        pending_rearm = anchor_state.get("pending_rearm")
        execution_parent_commit: Optional[
            Tuple[str, OrderStatus, OrderStatus]
        ] = None
        if (
            order_status == StealthOrderStatus.EXECUTED.value
            and isinstance(pending_rearm, Mapping)
            and placed_order_id
            and pending_rearm.get("placement_client_order_id") == placed_order_id
        ):
            execution_parent_commit = (
                str(placed_order_id),
                OrderStatus.FILLED,
                OrderStatus.FILLED,
            )
            anchor_state.pop("pending_rearm", None)
            if reveal_event is not None:
                reveal_event["rearm_cancel_consumed"] = True
                reveal_event["rearm_aborted_for_fill"] = True
        order["anchor_repricing_state_json"] = anchor_state
        if order_status in {StealthOrderStatus.EXECUTED.value, StealthOrderStatus.CANCELLED.value}:
            if (
                not stale_filled_placement
                and anchor_state.get("active_placement_client_order_id")
                == placed_order_id
            ):
                anchor_state["active_placement_client_order_id"] = None
                anchor_state["active_exchange_order_id"] = None
                anchor_state["active_exchange_price"] = None
                order["anchor_repricing_state_json"] = anchor_state

        order["status"] = (
            StealthOrderStatus.ERROR.value
            if containment_identity_invalid
            else order_status
        )

        # 📊 LOT-TRACKING: Log execution
        self.log_callback(
            "info",
            (
                f"[LOT-TRACK] Stealth order executed: {stealth_order_id} "
                f"({order['side']} {incoming_executed_size} of "
                f"{order['total_size']} {order['product_id']}, "
                f"status={order_status})"
            ),
        )

        final_status = StealthOrderStatus(str(order["status"]))
        lifecycle_extra = {
            "size": execution_delta,
            "cumulative_executed_size": order["executed_size"],
            "placed_order_id": placed_order_id,
            "exchange_order_id": exchange_order_id,
            "failure_reason": order.get("failure_reason"),
        }
        transitions: List[StealthLifecycleTransition] = []
        if execution_delta > 0:
            fill_order = dict(order)
            fill_order["status"] = previous_status.value
            transitions.append(
                self._build_lifecycle_transition(
                    order=fill_order,
                    event=StealthLifecycleEvent.FILL_RECEIVED,
                    status_from=previous_status,
                    status_to=previous_status,
                    placement_client_order_id=placed_order_id,
                    exchange_order_id=exchange_order_id,
                    extra=lifecycle_extra,
                )
            )
        if final_status is not previous_status:
            terminal_event = {
                StealthOrderStatus.EXECUTED: StealthLifecycleEvent.EXECUTED,
                StealthOrderStatus.CANCELLED: StealthLifecycleEvent.CANCELLED,
                StealthOrderStatus.ERROR: StealthLifecycleEvent.ERROR,
            }.get(final_status)
            if terminal_event is None:
                order.clear()
                order.update(previous_order)
                get_runtime_controller().request_pause()
                return False
            transitions.append(
                self._build_lifecycle_transition(
                    order=order,
                    event=terminal_event,
                    status_from=previous_status,
                    status_to=final_status,
                    placement_client_order_id=placed_order_id,
                    exchange_order_id=exchange_order_id,
                    extra=lifecycle_extra,
                )
            )
        try:
            if execution_parent_commit is not None:
                parent_id, placement_status, logical_status = (
                    execution_parent_commit
                )
                persisted = self._commit_lifecycle_state(
                    order,
                    expected_status=previous_status,
                    transitions=transitions,
                    placement_client_order_id=parent_id,
                    placement_status=placement_status,
                    logical_status=logical_status,
                )
            elif transitions:
                persisted = self._commit_lifecycle_state(
                    order,
                    expected_status=previous_status,
                    transitions=transitions,
                )
            else:
                persisted = self._update_stealth_order(order)
        except Exception:
            persisted = False
        if persisted is False:
            order.clear()
            order.update(previous_order)
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_execution_persistence_failed",
                    "stealth_order_id": stealth_order_id,
                    "placement_client_order_id": placed_order_id,
                    "status": order_status,
                },
            )
            return False

        if containment_identity_invalid:
            get_runtime_controller().request_pause()
            self._notify_schedule_invalidated(stealth_order_id)
            return False

        self._notify_schedule_invalidated(stealth_order_id)
        if stale_filled_placement:
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_stale_placement_fill_after_rereveal",
                    "stealth_order_id": stealth_order_id,
                    "filled_placement_client_order_id": placed_order_id,
                    "active_placement_client_order_id": active_placement_id,
                    "containment_cancel_persisted": containment_cancel_ready,
                },
            )
            if containment_cancel_ready:
                self._request_pending_anchor_rearm_cancel(order, anchor_state)
        return True
    
    def cancel_stealth_order(
        self,
        stealth_order_id: str,
        reason: str = "User cancelled",
        cancel_exchange: bool = True,
    ) -> bool:
        """Durably stop this logical order, then withdraw its live placement.

        The bridge holds the SID action lock shared with follow-up admission.
        Local CANCELLED disables triggers and new follow-ups; it is NOT proof
        of exchange cancellation. The existing pending intent/reconciliation
        path retains placement identity until authenticated terminal truth.

        True acknowledges the persisted stop, including an already pending stop,
        not exchange closure. Rejection/timeout retains the intent. False means
        missing/finished order, persistence failure, or unsafe placement identity
        (the latter still persists the local stop and pauses for reconciliation).
        ``cancel_exchange=False`` skips only the initial REST request, never
        clears live evidence or bypasses terminal confirmation.
        """
        order = self._get_stealth_order(stealth_order_id)
        if not order:
            return False
        previous_status = StealthOrderStatus(str(order["status"]))
        anchor_state = self._normalize_anchor_repricing_state(
            order.get("anchor_repricing_state_json")
        )
        pending_rearm = anchor_state.get("pending_rearm")
        has_live_exposure = bool(
            self.has_unresolved_exchange_exposure(order)
            or order.get("status") == StealthOrderStatus.REVEALED.value
        )
        if order.get("status") == StealthOrderStatus.EXECUTED.value and not has_live_exposure:
            return False
        if (
            anchor_state.get("operator_cancel_requested_at")
            and order.get("status") == StealthOrderStatus.CANCELLED.value
            and not has_live_exposure
        ):
            return True

        previous_order = deepcopy(order)
        now = datetime.utcnow()
        identity_is_safe = True
        if has_live_exposure:
            if not isinstance(pending_rearm, Mapping):
                active_event = self._find_reveal_event_for_placement(
                    order, anchor_state.get("active_placement_client_order_id")
                ) or {}
                revealed, executed, placement_size = (
                    Decimal(str(safe_float(value, default=float("nan"))))
                    for value in (
                        order.get("revealed_size"), order.get("executed_size"),
                        active_event.get("revealed_size"),
                    )
                )
                # The aggregate executed quantity is not placement-scoped, so
                # subtracting it could conceal older live exposure. This minimal
                # path requires all revealed inventory to fit the tracked slice;
                # other layouts stop locally and require reconciliation.
                identity_is_safe = (
                    all(
                        value.is_finite() and value >= 0
                        for value in (revealed, executed, placement_size)
                    )
                    and placement_size > 0
                    and revealed <= placement_size
                )
            if identity_is_safe:
                identity_is_safe = self._prepare_active_terminal_cancel_intent(
                    order, anchor_state,
                    reprice_reason="operator_cancel",
                    requested_at=now,
                    identity_invalid_event="stealth_operator_cancel_identity_invalid",
                    filled_placement_client_order_id=None,
                )
            if not identity_is_safe and isinstance(pending_rearm, Mapping):
                # Even an identity conflict must not resurrect an old rehide intent.
                anchor_state["pending_rearm"] = dict(pending_rearm, return_to_hidden=False)
        if (
            identity_is_safe
            and anchor_state.get("operator_cancel_requested_at")
            and order.get("status") == StealthOrderStatus.CANCELLED.value
            and isinstance(pending_rearm, Mapping)
            and pending_rearm.get("return_to_hidden") is False
        ):
            # Revalidate identity, but don't emit another mutation for repeat UI
            # requests. Exact reconciliation owns retries of committed intents.
            return True
        anchor_state.setdefault("operator_cancel_requested_at", now.isoformat())
        order["anchor_repricing_state_json"] = anchor_state
        if order.get("status") != StealthOrderStatus.EXECUTED.value:
            order["status"] = StealthOrderStatus.CANCELLED.value
        order["updated_at"] = now
        order["notes"] = f"{order.get('notes') or ''}\nCancelled: {reason}"
        if not identity_is_safe:
            order["failure_reason"] = "Automation stopped; live cancellation identity requires reconciliation"
        transitions: Tuple[StealthLifecycleTransition, ...] = ()
        if (
            previous_status is not StealthOrderStatus.CANCELLED
            and order.get("status") == StealthOrderStatus.CANCELLED.value
        ):
            active_placement_id = anchor_state.get(
                "active_placement_client_order_id"
            )
            active_exchange_order_id = anchor_state.get(
                "active_exchange_order_id"
            )
            transitions = (
                self._build_lifecycle_transition(
                    order=order,
                    event=StealthLifecycleEvent.CANCELLED,
                    status_from=previous_status,
                    status_to=StealthOrderStatus.CANCELLED,
                    placement_client_order_id=active_placement_id,
                    exchange_order_id=active_exchange_order_id,
                    occurred_at=now,
                    extra={
                        "size": 0.0,
                        "reason": reason,
                        "operator_cancel": True,
                        "exchange_withdrawal_pending": has_live_exposure,
                        "failure_reason": order.get("failure_reason"),
                    },
                ),
            )
        try:
            if transitions:
                cancellation_persisted = self._commit_lifecycle_state(
                    order,
                    expected_status=previous_status,
                    transitions=transitions,
                )
            else:
                cancellation_persisted = self._update_stealth_order(order)
        except Exception:
            cancellation_persisted = False
        if not cancellation_persisted:
            order.clear()
            order.update(previous_order)
            get_runtime_controller().request_pause()
            self.log_callback(
                "error",
                {
                    "event": "stealth_cancel_persistence_failed",
                    "stealth_order_id": stealth_order_id,
                    "note": "Exchange cancel was not requested; runtime paused.",
                },
            )
            return False
        self._notify_schedule_invalidated(stealth_order_id)
        if not identity_is_safe:
            get_runtime_controller().request_pause()
            return False
        if has_live_exposure and cancel_exchange:
            self._request_pending_anchor_rearm_cancel(order, anchor_state)
        return True
    
    # ===================== PRIVATE METHODS =====================
    
    def _calculate_reveal_size(self, order: Dict[str, Any]) -> float:
        """Calculate how much of hidden order to reveal now.

        Delegates to a ``RevealStrategy`` instance from
        ``business.stealth_reveal_strategy``. Strategies are pure
        size-computation functions; iceberg pacing is encoded inside
        ``TrancheRevealStrategy`` by inspecting
        ``anchor_repricing_state_json.active_placement_client_order_id``
        (the same SSOT the reprice flow uses).

        """
        from business.stealth_reveal_strategy import get_reveal_strategy

        sizing_strategy = order.get("sizing_strategy_json", {}) or {}
        strategy_type = sizing_strategy.get("type", "fixed")
        strategy = get_reveal_strategy(
            strategy_type,
            sizing_strategy,
            market_volume_provider=self._get_market_volume,
            baseline_volume_provider=self._get_baseline_volume,
        )
        return strategy.next_slice_size(order)

    # Throttle window for the "reveal returned size=0" diagnostic.
    # 30s matches the operator's expected feedback latency for a
    # never-progressing stealth without spamming the log at 10 Hz.
    _NO_SLICE_LOG_COOLDOWN_SECONDS = 30.0

    def _maybe_log_no_slice(
        self, stealth_order_id: str, order: Dict[str, Any]
    ) -> None:
        """Throttled INFO when ``_calculate_reveal_size`` returns 0.

        The bridge polls at ~10 Hz. Without throttling, a TRIGGERED
        stealth whose strategy returns 0 (iceberg lock, fully-covered
        fixed, exhausted tranche schedule) would emit ~10 lines/sec.
        We log once per ``_NO_SLICE_LOG_COOLDOWN_SECONDS`` per stealth
        so the operator sees "why isn't this progressing?" without
        drowning in repeats.

        Invariant: at least one line per status transition that lands
        in the "no-slice" branch. Caller is responsible for clearing
        ``_no_slice_log_emitted_at[stealth_order_id]`` if the throttle
        needs to be reset (e.g. on cancel / restart).
        """
        import time

        now = time.time()
        last = self._no_slice_log_emitted_at.get(stealth_order_id, 0.0)
        if now - last < self._NO_SLICE_LOG_COOLDOWN_SECONDS:
            return
        self._no_slice_log_emitted_at[stealth_order_id] = now

        state = order.get("anchor_repricing_state_json") or {}
        active = state.get("active_placement_client_order_id")
        sizing = order.get("sizing_strategy_json") or {}
        self.log_callback("info", {
            "event": "stealth_reveal_no_slice",
            "stealth_order_id": stealth_order_id,
            "strategy_type": sizing.get("type", "fixed"),
            "iceberg_mode": sizing.get("iceberg_mode"),
            "status": order.get("status"),
            "total_size": float(order.get("total_size", 0) or 0),
            "revealed_size": float(order.get("revealed_size", 0) or 0),
            "executed_size": float(order.get("executed_size", 0) or 0),
            "active_placement_client_order_id": active,
            "throttle": (
                f"1_emit_per_{int(self._NO_SLICE_LOG_COOLDOWN_SECONDS)}s"
            ),
        })

    
    def _get_stealth_order(self, stealth_order_id: str, raise_if_missing: bool = False) -> Optional[Dict[str, Any]]:
        """Get stealth order from memory cache or database.
        
        Args:
            stealth_order_id: ID of stealth order to retrieve
            raise_if_missing: If True, raise StealthOrderNotFoundError instead of returning None
            
        Returns:
            Stealth order dict or None if not found
            
        Raises:
            StealthOrderNotFoundError: If raise_if_missing=True and order not found
        """
        with self._get_orders_cache_lock():
            cached_order = self.in_memory_orders.get(stealth_order_id)
        if cached_order is not None:
            return cached_order
        
        # Load from database
        order = self._load_stealth_order_from_db(stealth_order_id)
        if order:
            with self._get_orders_cache_lock():
                self.in_memory_orders[stealth_order_id] = order
            self._notify_schedule_invalidated(stealth_order_id)
            return order
        
        if raise_if_missing:
            raise StealthOrderNotFoundError("stealth_order_id", stealth_order_id)
        
        return None
    
    def _get_current_market_data(self, product_id: str) -> MarketData:
        """Get current market data from cache (populated by StealthOrderBridge)."""
        with self._get_market_cache_lock():
            market_cache = getattr(self, "_market_cache", {})
            if product_id in market_cache:
                return dict(market_cache[product_id])

        # Return placeholder if data not available yet
        return {
            "product_id": product_id,
            "price": 0,
            "bid": 0,
            "ask": 0,
            "volume_1m": 0,
            "source": "unavailable",
        }
    
    def _get_market_volume(self, product_id: str, seconds: int) -> float:
        """Get market volume over specified time window."""
        # Would aggregate from recent trades
        return 0
    
    def _get_baseline_volume(self, product_id: str) -> float:
        """Get baseline volume for product."""
        # Would calculate from historical data
        return 1000
    
    def _get_active_stealth_orders(self) -> List[str]:
        """Get list of active stealth order IDs."""
        return self.snapshot_active_stealth_orders()

    def list_persisted_active_order_ids(self) -> List[str]:
        """Return active logical IDs from the injected persistence boundary."""

        return self._stealth_order_persistence.list_active_stealth_order_ids()
    
    def _serialize_order_for_json(self, order: Dict[str, Any]) -> Dict[str, Any]:
        """Convert order dict to JSON-serializable format.
        
        Converts datetime objects to ISO format strings and Decimal to float.
        """
        from decimal import Decimal
        
        serialized = order.copy()
        
        # Convert Decimal values to float
        for key, value in serialized.items():
            if isinstance(value, Decimal):
                serialized[key] = float(value)
        
        # Convert datetime objects to ISO format strings
        for key in ['created_at', 'updated_at', 'condition_first_met_at', 'condition_confirmed_at', 'last_placement_at']:
            if key in serialized and serialized[key]:
                if hasattr(serialized[key], 'isoformat'):
                    serialized[key] = serialized[key].isoformat()
        
        # Also handle revealed_orders array which contains datetime objects
        if 'revealed_orders' in serialized and isinstance(serialized['revealed_orders'], list):
            serialized_events = []
            for event in serialized['revealed_orders']:
                serialized_event = event.copy() if isinstance(event, dict) else event
                if isinstance(serialized_event, dict):
                    # Convert Decimal values in reveal events
                    for key, value in serialized_event.items():
                        if isinstance(value, Decimal):
                            serialized_event[key] = float(value)
                    # Convert datetime objects in reveal events
                    for dt_key in ['reveal_time', 'created_at', 'timestamp']:
                        if dt_key in serialized_event and serialized_event[dt_key]:
                            if hasattr(serialized_event[dt_key], 'isoformat'):
                                serialized_event[dt_key] = serialized_event[dt_key].isoformat()
                serialized_events.append(serialized_event)
            serialized['revealed_orders'] = serialized_events
        
        return serialized
    
    def get_serializable_orders(self) -> Dict[str, Any]:
        """Get detached orders in JSON-serializable format."""
        return {
            oid: self._serialize_order_for_json(order)
            for oid, order in self.snapshot_stealth_orders().items()
        }

    def snapshot_stealth_order_projection(self) -> Dict[str, Dict[str, Any]]:
        """Return fresh JSON-safe orders enriched with canonical root fields.

        The manager cache is detached before persistence I/O.  Parent rows are
        fetched once through the injected persistence capability, so callers do
        not reach around the lifecycle owner or hold its structural cache lock
        while waiting on the database.  Enrichment is fail-soft because the
        manager snapshot remains useful operator evidence if the parent read is
        temporarily unavailable.
        """

        orders = self.get_serializable_orders()
        root_client_order_ids = tuple(dict.fromkeys(
            root_client_order_id
            for order_client_order_id, order in orders.items()
            if isinstance(order, Mapping)
            for root_client_order_id in (
                order.get("parent_order_id") or order_client_order_id,
            )
            if isinstance(root_client_order_id, str)
            and root_client_order_id
        ))
        try:
            parent_rows = (
                self._stealth_parent_persistence
                .get_parent_orders_by_client_ids(root_client_order_ids)
            )
        except Exception as exc:
            self.logger.debug(
                "Failed to load parent data for operator projection: %s",
                exc,
            )
            return orders

        parents_by_client_order_id = {
            row.get("client_order_id"): row
            for row in (parent_rows or ())
            if isinstance(row, Mapping) and row.get("client_order_id")
        }
        default_target_type = TargetMovementType.PERCENTAGE.value

        def replacement_count(value: Any) -> int:
            try:
                return int(value or 0)
            except (TypeError, ValueError):
                return 0

        enriched: Dict[str, Dict[str, Any]] = {}
        for order_client_order_id, order in orders.items():
            enriched_order = dict(order)
            parent_client_order_id = enriched_order.get("parent_order_id")
            root_client_order_id = (
                parent_client_order_id or order_client_order_id
            )
            parent_data = parents_by_client_order_id.get(
                root_client_order_id
            )
            if parent_data is None:
                enriched[order_client_order_id] = enriched_order
                continue

            if parent_client_order_id:
                enriched_order["parent_target_movement"] = parent_data.get(
                    "target_movement"
                )
                enriched_order["parent_target_movement_type"] = (
                    parent_data.get("target_movement_type")
                    or default_target_type
                )
                parent_max_replacements = parent_data.get(
                    "max_order_replacement",
                    0,
                )
                enriched_order["parent_max_order_replacements"] = (
                    replacement_count(parent_max_replacements)
                )
            else:
                max_replacements = parent_data.get(
                    "max_order_replacement", 0
                )
                enriched_order["max_order_replacements"] = (
                    replacement_count(max_replacements)
                )
                if parent_data.get("enable_hotpoint_replication") is not None:
                    enriched_order["enable_hotpoint_replication"] = bool(
                        parent_data["enable_hotpoint_replication"]
                    )
                if not enriched_order.get("target_movement"):
                    enriched_order["target_movement"] = parent_data.get(
                        "target_movement"
                    )
                if not enriched_order.get("target_movement_type"):
                    enriched_order["target_movement_type"] = (
                        parent_data.get("target_movement_type")
                        or default_target_type
                    )
            enriched[order_client_order_id] = (
                self._serialize_order_for_json(enriched_order)
            )
        return enriched
    
    def update_root_target_movement(
        self,
        stealth_order_id: str,
        *,
        target_movement: float,
        target_movement_type: TargetMovementType,
    ) -> Dict[str, Any]:
        """Persist and publish one root-owned future profit target."""

        if isinstance(target_movement, bool):
            raise ValueError("target_movement must be a finite non-negative number")
        movement = float(target_movement)
        if not math.isfinite(movement) or movement < 0:
            raise ValueError("target_movement must be a finite non-negative number")
        if not isinstance(target_movement_type, TargetMovementType):
            raise TypeError("target_movement_type must be a TargetMovementType")

        with self._get_creation_lock():
            order = self._get_stealth_order(stealth_order_id)
            if order is None:
                raise KeyError(f"Stealth order not found: {stealth_order_id}")
            if order.get("parent_order_id"):
                raise ValueError(
                    "Strategy target updates require the original root "
                    "client_order_id"
                )
            if not self._stealth_parent_persistence.update_root_target_movement(
                stealth_order_id,
                movement,
                target_movement_type.value,
            ):
                raise StealthOrderPersistenceError(
                    "Root target persistence rejected the strategy update: "
                    f"{stealth_order_id}"
                )

            order["target_movement"] = movement
            order["target_movement_type"] = target_movement_type.value
            order["updated_at"] = datetime.utcnow()

        self._notify_schedule_invalidated(stealth_order_id)
        return {
            "parent_client_order_id": stealth_order_id,
            "target_movement": movement,
            "target_movement_type": target_movement_type.value,
        }

    def update_root_replacement_limit(
        self,
        stealth_order_id: str,
        *,
        max_order_replacements: int,
    ) -> Dict[str, Any]:
        """Persist and publish one root-owned future replacement ceiling."""

        if (
            isinstance(max_order_replacements, bool)
            or not isinstance(max_order_replacements, int)
            or max_order_replacements < 0
        ):
            raise ValueError(
                "max_order_replacements must be a non-negative integer"
            )

        with self._get_creation_lock():
            order = self._get_stealth_order(stealth_order_id)
            if order is None:
                raise KeyError(f"Stealth order not found: {stealth_order_id}")
            if order.get("parent_order_id"):
                raise ValueError(
                    "Replacement-limit updates require the original root "
                    "client_order_id"
                )
            if not self._stealth_parent_persistence.update_root_replacement_limit(
                stealth_order_id,
                max_order_replacements,
            ):
                raise StealthOrderPersistenceError(
                    "Root replacement-limit persistence rejected the strategy "
                    f"update: {stealth_order_id}"
                )

            order["max_order_replacements"] = max_order_replacements
            order["updated_at"] = datetime.utcnow()

        self._notify_schedule_invalidated(stealth_order_id)
        return {
            "parent_client_order_id": stealth_order_id,
            "max_order_replacements": max_order_replacements,
        }

    def _persist_price_condition_for_order(
        self,
        order: Dict[str, Any],
        reveal_condition: Dict[str, Any],
    ) -> bool:
        """Persist one already-materialized price condition fail-closed."""

        stealth_order_id = str(order["stealth_order_id"])
        anchor_state = self._normalize_anchor_repricing_state(
            order.get("anchor_repricing_state_json")
        )
        if isinstance(anchor_state.get("pending_rearm"), Mapping):
            self.log_callback(
                "warning",
                {
                    "event": "stealth_condition_update_blocked_pending_cancel",
                    "stealth_order_id": stealth_order_id,
                },
            )
            return False
        if order.get("reveal_condition_type") != (
            RevealConditionType.PRICE_THRESHOLD.value
        ):
            return False

        previous_condition = dict(order.get("reveal_condition_json") or {})
        previous_updated_at = order.get("updated_at")
        had_anchor_state = "anchor_repricing_state_json" in order
        previous_anchor_state = order.get("anchor_repricing_state_json")
        materialized_condition = deepcopy(reveal_condition)
        order["reveal_condition_json"] = materialized_condition
        order["updated_at"] = datetime.utcnow()
        if materialized_condition.get("price_threshold") != previous_condition.get(
            "price_threshold"
        ):
            # Persist the edited threshold and cache invalidation together.
            # A hold-duration-only edit must not change the saved price offset.
            anchor_state.pop("reveal_condition_price_offsets", None)
            order["anchor_repricing_state_json"] = anchor_state

        try:
            if self.reset_continuous_condition(
                stealth_order_id,
                reason="Price reveal condition configuration changed",
                market_data={"source": "configuration"},
            ):
                return True

            if not self._update_stealth_order(order):
                raise StealthOrderPersistenceError(
                    "Failed to persist price-condition update for "
                    f"{stealth_order_id}"
                )
        except Exception:
            order["reveal_condition_json"] = previous_condition
            order["updated_at"] = previous_updated_at
            if had_anchor_state:
                order["anchor_repricing_state_json"] = previous_anchor_state
            else:
                order.pop("anchor_repricing_state_json", None)
            get_runtime_controller().request_pause()
            raise

        self._notify_schedule_invalidated(stealth_order_id)
        return True

    def update_price_condition(
        self,
        stealth_order_id: str,
        *,
        price_threshold: float,
        hold_duration_seconds: Optional[int] = None,
    ) -> bool:
        """Serialize a root strategy edit against child creation."""

        if isinstance(price_threshold, bool):
            raise ValueError("price_threshold must be finite and positive")
        threshold = float(price_threshold)
        if not math.isfinite(threshold) or threshold <= 0:
            raise ValueError("price_threshold must be finite and positive")
        if (
            hold_duration_seconds is not None
            and (
                isinstance(hold_duration_seconds, bool)
                or not isinstance(hold_duration_seconds, int)
                or hold_duration_seconds < 0
            )
        ):
            raise ValueError(
                "hold_duration_seconds must be a non-negative integer or None"
            )

        with self._get_creation_lock():
            return self._update_price_condition_locked(
                stealth_order_id,
                price_threshold=threshold,
                hold_duration_seconds=hold_duration_seconds,
            )

    def _update_price_condition_locked(
        self,
        stealth_order_id: str,
        *,
        price_threshold: float,
        hold_duration_seconds: Optional[int] = None,
    ) -> bool:
        """Persist one root strategy edit and materialize it on hidden children.

        Parent+Children span members intentionally share the root's absolute
        initial threshold. Follow-up children retain their execution-specific
        percentage inversion, recomputed from durable derivation metadata. An
        in-progress continuous hold is reset for every affected execution unit;
        committed TRIGGERED snapshots are not rolled back.
        """

        root_order = self._get_stealth_order(stealth_order_id)
        if not root_order or root_order.get("parent_order_id"):
            return False
        if root_order.get("reveal_condition_type") != (
            RevealConditionType.PRICE_THRESHOLD.value
        ):
            return False

        root_condition = deepcopy(root_order.get("reveal_condition_json") or {})
        root_condition["price_threshold"] = float(price_threshold)
        if hold_duration_seconds is not None:
            root_condition["hold_duration_seconds"] = int(
                hold_duration_seconds
            )
        if not self._persist_price_condition_for_order(
            root_order,
            root_condition,
        ):
            return False

        editable_ids = self.strategy_condition_order_ids(stealth_order_id)
        for child_id in editable_ids:
            if child_id == stealth_order_id:
                continue
            child_order = self._get_stealth_order(child_id)
            if not child_order:
                continue
            child_condition = self._materialize_child_price_condition(
                root_order=root_order,
                child_order=child_order,
            )
            if child_condition is None:
                continue
            if not self._persist_price_condition_for_order(
                child_order,
                child_condition,
            ):
                get_runtime_controller().request_pause()
                raise StealthOrderPersistenceError(
                    "Failed to propagate root price-condition update to "
                    f"{child_id}"
                )
        return True

    def sync_price_condition_to_cache(
        self,
        stealth_order_id: str,
        *,
        price_threshold: float,
        hold_duration_seconds: Optional[int] = None,
    ) -> bool:
        """Compatibility alias for the canonical persisted update path."""

        return self.update_price_condition(
            stealth_order_id,
            price_threshold=price_threshold,
            hold_duration_seconds=hold_duration_seconds,
        )
    
    def find_stealth_order_by_placed_order_id(self, placed_order_id: str) -> Optional[Dict[str, Any]]:
        """Find stealth order that revealed the given placed_order_id.
        
        Uses indexed lookup for O(1) performance instead of iterating all orders.
        
        Args:
            placed_order_id: The order ID placed on the exchange
            
        Returns:
            Stealth order dict if found, None otherwise
        """
        return self._placed_order_index.get(placed_order_id)

    def sync_exchange_order_id_for_placed_order(self, placed_order_id: str, exchange_order_id: str) -> bool:
        """Backfill audit-only exchange_order_id once websocket data provides it."""
        if not placed_order_id or not exchange_order_id:
            return False

        order = self.find_stealth_order_by_placed_order_id(placed_order_id)
        if not order:
            return False

        updated = False
        revealed_orders = order.get("revealed_orders") or []
        for reveal_event in reversed(revealed_orders):
            if not isinstance(reveal_event, dict):
                continue
            if reveal_event.get("placed_order_id") != placed_order_id:
                continue
            existing_exchange_order_id = reveal_event.get("exchange_order_id")
            if existing_exchange_order_id == exchange_order_id:
                return True
            if existing_exchange_order_id:
                return False
            reveal_event["exchange_order_id"] = exchange_order_id
            anchor_state = self._normalize_anchor_repricing_state(order.get("anchor_repricing_state_json"))
            if anchor_state.get("active_placement_client_order_id") == placed_order_id:
                anchor_state["active_exchange_order_id"] = exchange_order_id
                order["anchor_repricing_state_json"] = anchor_state
            order["updated_at"] = datetime.utcnow()
            self._update_stealth_order(order)
            updated = True
            break

        try:
            self._stealth_order_persistence.update_stealth_audit_exchange_order_id(
                stealth_order_id=order["stealth_order_id"],
                placed_order_id=placed_order_id,
                exchange_order_id=exchange_order_id,
            )
        except Exception as exc:
            self.log_callback(
                "warning",
                {
                    "event": "stealth_exchange_order_id_audit_sync_failed",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "placed_order_id": placed_order_id,
                    "exchange_order_id": exchange_order_id,
                    "error": str(exc),
                },
            )

        return updated
    
    def create_follow_up_stealth_order(
        self,
        original_stealth_order_id: str,
        side: str,
        total_size: float,
        limit_price: float,
        terminal_follow_up_origin: TerminalFollowUpOrigin,
        reveal_condition: Optional[Dict[str, Any]] = None,
        follow_up_reveal_direction: Optional[str] = None,
        reveal_pricing_policy: Optional[str] = None,
        notes: str = "",
        target_movement: Optional[float] = None,
        target_movement_type: str = "P",
        follow_up_stealth_order_id: Optional[str] = None,
        decision_context: Optional[Mapping[str, Any]] = None,
    ) -> TerminalFollowUpCommitResult:
        """Serialize root-strategy resolution with follow-up persistence."""

        with self._get_creation_lock():
            return self._create_follow_up_stealth_order_locked(
                original_stealth_order_id=original_stealth_order_id,
                side=side,
                total_size=total_size,
                limit_price=limit_price,
                terminal_follow_up_origin=terminal_follow_up_origin,
                reveal_condition=reveal_condition,
                follow_up_reveal_direction=follow_up_reveal_direction,
                reveal_pricing_policy=reveal_pricing_policy,
                notes=notes,
                target_movement=target_movement,
                target_movement_type=target_movement_type,
                follow_up_stealth_order_id=follow_up_stealth_order_id,
                decision_context=decision_context,
            )

    def _create_follow_up_stealth_order_locked(
        self,
        original_stealth_order_id: str,
        side: str,
        total_size: float,
        limit_price: float,
        terminal_follow_up_origin: TerminalFollowUpOrigin,
        reveal_condition: Optional[Dict[str, Any]] = None,
        follow_up_reveal_direction: Optional[str] = None,
        reveal_pricing_policy: Optional[str] = None,
        notes: str = "",
        target_movement: Optional[float] = None,
        target_movement_type: str = "P",
        follow_up_stealth_order_id: Optional[str] = None,
        decision_context: Optional[Mapping[str, Any]] = None,
    ) -> TerminalFollowUpCommitResult:
        """Create a follow-up stealth order with same conditions as original.
        
        Used when a revealed stealth order fills and needs to be replaced on opposite side.
        
        Args:
            original_stealth_order_id: The stealth order that just filled
            side: Side for the follow-up ('BUY' or 'SELL')
            total_size: Size for follow-up order
            limit_price: Price for follow-up order
            reveal_condition: Optional override for reveal condition. If not provided, uses original's condition.
            follow_up_reveal_direction: Direction strategy for follow-up (FollowUpRevealDirection.SAME or OPPOSITE).
                                       Accepts enum or string value. If None, inherits from original.
                                       - SAME: Keep same side (BUY stays BUY, SELL stays SELL)
                                       - OPPOSITE: Flip side (BUY becomes SELL, SELL becomes BUY)
            reveal_pricing_policy: Optional pricing policy override. If None, inherits from original order.
            notes: Additional notes
            target_movement: Optional override for target movement. If not provided, uses original's target_movement.
            target_movement_type: Type for target movement ('P' or 'A'). Default 'P'.
            follow_up_stealth_order_id: Optional preselected client order ID
                used by the bridge to own the complete follow-up transaction.
            
        Returns:
            Typed durable creation, suppression, or replay result.
        """
        original_order = self._get_stealth_order(original_stealth_order_id)
        if not original_order:
            raise OrderCreationError(
                "Terminal follow-up source stealth order was not found",
                client_order_id=terminal_follow_up_origin.source_client_order_id,
            )
        if self.is_operator_cancel_requested(original_order):
            return (
                self._terminal_follow_up_persistence
                .record_terminal_follow_up_decision(
                    terminal_follow_up_origin,
                    TerminalFollowUpDecision.OPERATOR_STOPPED,
                    context={
                        **dict(decision_context or {}),
                        "reason": "durable_operator_stop_marker",
                    },
                )
            )

        strategy_order = self._resolve_root_strategy_order(original_order)
        effective_direction = self._coerce_follow_up_direction(
            follow_up_reveal_direction
            if follow_up_reveal_direction is not None
            else strategy_order.get("follow_up_reveal_direction")
        )
        inherited_pricing_policy = (
            strategy_order.get("reveal_pricing_policy") or "configured_limit"
        )
        effective_pricing_policy = reveal_pricing_policy or inherited_pricing_policy
        # Inherit anchor-repricing policy unless explicitly opted out. Build via
        # ``RepricingPolicy`` so the inheritance check uses the dataclass field
        # (not a magic string lookup) and on-disk shape stays identical.
        original_repricing = RepricingPolicy.from_dict(
            original_order.get("anchor_repricing_policy_json")
        )
        if original_repricing.inherit_to_follow_ups:
            anchor_repricing_policy = original_repricing.to_dict()
        else:
            anchor_repricing_policy = RepricingPolicy.disabled().to_dict()
        
        # Use provided target movement or inherit from the canonical root.
        if target_movement is not None:
            follow_up_target_movement = target_movement
            follow_up_target_movement_type = target_movement_type
        else:
            inherited_tm, inherited_tm_type, _src = \
                self._resolve_target_movement_for_plan(original_stealth_order_id, original_order)
            follow_up_target_movement = inherited_tm if inherited_tm is not None else 0.0
            follow_up_target_movement_type = inherited_tm_type or "P"

        # Create follow-up with same reveal condition and sizing strategy
        # Link the follow-up as a child order to the ORIGINAL root parent (not the filled child)
        # This maintains a flat, single-level Parent:Child hierarchy as per design

        # Pre-generate the follow-up's stealth_order_id so we can use it
        # as the deterministic seed for retreat jitter BEFORE creating
        # the order. Same UUID then flows into create_stealth_order so
        # the seed and the persisted coid match (audit-replayable).
        follow_up_stealth_order_id = (
            follow_up_stealth_order_id or str(uuid.uuid4())
        )

        # Apply post-fill retreat if configured, then normalize the resulting
        # target through the same side-conservative boundary used by
        # create_stealth_order. Reveal-threshold derivation happens only after
        # this point so it cannot use a preliminary target.
        retreat_policy = RepricingPolicy.from_dict(anchor_repricing_policy)
        anchored_limit_price = retreat_policy.compute_follow_up_price(
            anchor_price=float(limit_price),
            side=side,
            follow_up_client_order_id=follow_up_stealth_order_id,
        )
        retreat_applied = anchored_limit_price != float(limit_price)
        product_id = original_order["product_id"]
        # ``create_stealth_order`` remains the authoritative price-boundary
        # gate.  Pre-normalize here when metadata is available so percentage
        # threshold derivation sees the exact target that will be persisted.
        # Keeping the historical metadata-missing pass-through matters for
        # callers that replace ``create_stealth_order`` with another creation
        # boundary (including transaction wrappers and contract tests); the
        # real creation path will still reject missing metadata fail-closed.
        if self._get_product_metadata(str(product_id)).get("price_increment"):
            normalized_target = normalize_price_for_product(
                anchored_limit_price,
                product_id=product_id,
                side=side,
                policy=PriceRoundingPolicy.SIDE_CONSERVATIVE,
                metadata_reader=self._get_product_metadata,
            )
            if (
                not normalized_target.ok
                or normalized_target.effective_price is None
            ):
                raise ValueError(
                    normalized_target.reason
                    or "Follow-up target price normalization failed"
                )
            anchored_limit_price = float(normalized_target.effective_price)

        if reveal_condition is not None:
            follow_up_condition = deepcopy(reveal_condition)
        else:
            follow_up_condition = self._derive_follow_up_reveal_condition(
                source_order=original_order,
                strategy_order=strategy_order,
                final_target_price=anchored_limit_price,
                direction_choice=effective_direction,
            )
        # Audit trail: stuff the actual retreat values used into the
        # notes string. This is the only structured channel that
        # currently survives end-to-end through ``create_stealth_order``
        # without a schema change. If a dedicated audit field is added
        # later, move this there. (See genai_tools/ for the related TODO
        # if/when one is opened for stealth event audit fields.)
        retreat_audit = (
            f" [retreat: anchor={float(limit_price):.8f} "
            f"posted={anchored_limit_price:.8f} "
            f"distance={retreat_policy.follow_up_retreat_distance} "
            f"jitter={retreat_policy.follow_up_retreat_jitter}]"
            if retreat_applied else ""
        )

        commit_result = self.create_stealth_order(
            product_id=original_order["product_id"],
            side=side,
            total_size=total_size,
            limit_price=anchored_limit_price,
            reveal_condition=follow_up_condition,
            sizing_strategy=strategy_order.get("sizing_strategy_json", {}),
            parent_order_id=resolve_stealth_chain_root(original_order),
            follow_up_reveal_direction=effective_direction.value,
            reveal_pricing_policy=effective_pricing_policy,
            reason="follow_up_replacement",
            notes=f"Follow-up to {original_stealth_order_id[:8]}... {notes}{retreat_audit}",
            anchor_repricing_policy=anchor_repricing_policy,
            target_movement=follow_up_target_movement,
            target_movement_type=follow_up_target_movement_type,
            stealth_order_id=follow_up_stealth_order_id,
            _terminal_follow_up_origin=terminal_follow_up_origin,
            _terminal_follow_up_decision_context=decision_context,
        )
        if not isinstance(commit_result, TerminalFollowUpCommitResult):
            raise OrderCreationError(
                "Terminal follow-up creation returned an invalid result",
                client_order_id=follow_up_stealth_order_id,
            )

        # Mirror the target onto the in-memory stealth dict so cached lookups
        # match the canonical order_parent row written by create_stealth_order.
        follow_up_id = commit_result.follow_up_client_order_id
        if (
            follow_up_id
            and commit_result.decision
            is TerminalFollowUpDecision.CHILD_CREATED
            and not commit_result.replayed
        ):
            follow_up_order = self._get_stealth_order(follow_up_id)
            if follow_up_order:
                follow_up_order["target_movement"] = follow_up_target_movement
                follow_up_order["target_movement_type"] = follow_up_target_movement_type
                # Structured audit (programmatic counterpart to the human-readable
                # ``notes`` summary). Lives on the in-memory order so dashboards
                # and debugging tools can answer "what retreat was applied to
                # this follow-up?" without parsing free-form text. Always
                # populated, even when retreat was a no-op (so consumers don't
                # have to disambiguate "missing field" from "no retreat").
                follow_up_order["follow_up_audit"] = {
                    "parent_stealth_order_id": original_stealth_order_id,
                    "anchor_price":            float(limit_price),
                    "posted_price":            float(anchored_limit_price),
                    "retreat_applied":         retreat_applied,
                    "retreat_distance":        retreat_policy.follow_up_retreat_distance,
                    "retreat_jitter":          retreat_policy.follow_up_retreat_jitter,
                    "jitter_seed":             follow_up_stealth_order_id,
                    "reveal_condition":        deepcopy(follow_up_condition),
                }
                self._update_stealth_order(follow_up_order)
        
        return commit_result
    
    # Database operations

    def _recover_hydrated_condition_state(
        self,
        order: Dict[str, Any],
    ) -> None:
        """Preserve committed triggers and durably restart interrupted holds."""

        persisted_status = StealthOrderStatus(str(order["status"]))
        if persisted_status is not StealthOrderStatus.PENDING:
            return
        previous_order = deepcopy(order)
        order["status"] = StealthOrderStatus.HIDDEN.value
        order["condition_first_met_at"] = None
        order["condition_confirmed_at"] = None
        transition = self._build_lifecycle_transition(
            order=order,
            event=StealthLifecycleEvent.CONDITION_RESET,
            status_from=StealthOrderStatus.PENDING,
            status_to=StealthOrderStatus.HIDDEN,
            extra={
                "reason": (
                    "Restart reset an interrupted continuous-hold interval"
                ),
                "restart_recovery": True,
            },
        )
        try:
            persisted = self._commit_lifecycle_state(
                order,
                expected_status=StealthOrderStatus.PENDING,
                transitions=(transition,),
            )
        except Exception as error:
            order.clear()
            order.update(previous_order)
            get_runtime_controller().request_pause()
            raise StealthOrderPersistenceError(
                "Interrupted PENDING hold could not be reset during hydration"
            ) from error
        if not persisted:
            order.clear()
            order.update(previous_order)
            get_runtime_controller().request_pause()
            raise StealthOrderPersistenceError(
                "Interrupted PENDING hold reset did not complete"
            )

    def _validate_local_price_read_only(
        self,
        order: Dict[str, Any],
    ) -> bool:
        """Validate a stored limit price without rewriting price intent.

        A known-invalid placeable order is atomically contained as ERROR with
        durable lifecycle evidence. Missing metadata cannot prove invalidity,
        so validation remains pending and placement is deferred. Already-live
        and historical terminal orders retain their ownership/status and carry
        a diagnostic instead of being reclassified.
        """
        product_id = str(order.get("product_id") or "")
        metadata = self._get_product_metadata(product_id)
        metadata_available = metadata.get("price_increment") not in (None, "")
        result = normalize_price_for_product(
            order.get("limit_price"),
            product_id=product_id,
            side=order.get("side"),
            policy=PriceRoundingPolicy.SIDE_CONSERVATIVE,
            metadata_reader=self._get_product_metadata,
        )
        if result.ok and not result.adjusted:
            order.pop("_price_validation_pending", None)
            order.pop("price_validation_error", None)
            return True

        if not metadata_available:
            reason = (
                f"stored limit_price validation deferred because runtime "
                f"price_increment metadata is unavailable for {product_id}. "
                f"Database row was not modified."
            )
            should_log = order.get("price_validation_error") != reason
            order["_price_validation_pending"] = True
            order["price_validation_error"] = reason[:512]
            if should_log:
                self.log_callback("warning", {
                    "event": "stealth_order_hydration_price_metadata_unavailable",
                    "stealth_order_id": order.get("stealth_order_id"),
                    "product_id": product_id,
                    "side": order.get("side"),
                    "stored_limit_price": order.get("limit_price"),
                    "failure_reason": reason,
                    "status_preserved": order.get("status"),
                    "database_modified": False,
                })
            return False

        if result.ok:
            reason = (
                f"stored limit_price {result.requested_price} is off the "
                f"{result.increment} tick grid; canonical value would be "
                f"{result.effective_price}. Stored price was not rewritten."
            )
        else:
            reason = (
                f"stored limit_price could not be validated: {result.reason}. "
                f"Stored price was not rewritten."
            )
        order.pop("_price_validation_pending", None)
        order["price_validation_error"] = reason[:512]
        placeable_statuses = {
            StealthOrderStatus.HIDDEN.value,
            StealthOrderStatus.PENDING.value,
            StealthOrderStatus.TRIGGERED.value,
        }
        previous_status = order.get("status")
        if previous_status in placeable_statuses:
            previous_order = deepcopy(order)
            order["status"] = StealthOrderStatus.ERROR.value
            order["failure_reason"] = reason[:512]
            transition = self._build_lifecycle_transition(
                order=order,
                event=StealthLifecycleEvent.ERROR,
                status_from=StealthOrderStatus(str(previous_status)),
                status_to=StealthOrderStatus.ERROR,
                extra={
                    "failure_reason": reason[:512],
                    "error_category": "invalid_persisted_limit_price",
                    "stored_limit_price": order.get("limit_price"),
                },
            )
            try:
                persisted = self._commit_lifecycle_state(
                    order,
                    expected_status=StealthOrderStatus(str(previous_status)),
                    transitions=(transition,),
                )
            except Exception as persistence_error:
                order.clear()
                order.update(previous_order)
                get_runtime_controller().request_pause()
                raise StealthOrderPersistenceError(
                    "Invalid stealth price containment could not be persisted"
                ) from persistence_error
            if not persisted:
                order.clear()
                order.update(previous_order)
                get_runtime_controller().request_pause()
                raise StealthOrderPersistenceError(
                    "Invalid stealth price containment did not complete"
                )
        self.log_callback("error", {
            "event": "stealth_order_hydration_price_invalid",
            "stealth_order_id": order.get("stealth_order_id"),
            "product_id": order.get("product_id"),
            "side": order.get("side"),
            "stored_limit_price": order.get("limit_price"),
            "failure_reason": reason,
            "previous_status": previous_status,
            "status_after_validation": order.get("status"),
            "database_modified": previous_status in placeable_statuses,
        })
        return False

    def _require_canonical_persisted_price(self, order: Dict[str, Any]) -> None:
        """Reject, but never repair, an invalid price at the DB boundary."""
        result = normalize_price_for_product(
            order.get("limit_price"),
            product_id=str(order.get("product_id") or ""),
            side=order.get("side"),
            policy=PriceRoundingPolicy.SIDE_CONSERVATIVE,
            metadata_reader=self._get_product_metadata,
        )
        if result.ok and not result.adjusted:
            return
        reason = result.reason if not result.ok else (
            f"price {result.requested_price} is off the {result.increment} "
            f"tick grid (canonical {result.effective_price})"
        )
        raise StealthOrderPersistenceError(
            f"Refusing non-canonical stealth_orders price write: {reason}"
        )
    
    def _save_stealth_order_to_db(self, order: Dict[str, Any]) -> bool:
        """Persist stealth order to database."""
        self._require_canonical_persisted_price(order)
        
        try:
            completed = self._stealth_order_persistence.insert_stealth_order(
                stealth_order_id=order['stealth_order_id'],
                product_id=order['product_id'],
                side=order['side'],
                total_size=order['total_size'],
                remaining_size=order['remaining_size'],
                limit_price=order['limit_price'],
                status=order['status'],
                reveal_condition_type=order.get(
                    'reveal_condition_type',
                    RevealConditionType.TIME_DELAY.value,
                ),
                reveal_condition_json=json.dumps(
                    order.get('reveal_condition_json', {})
                ),
                reveal_pricing_policy=self._normalize_reveal_pricing_policy(
                    reveal_pricing_policy=order.get('reveal_pricing_policy'),
                    reveal_condition=order.get('reveal_condition_json'),
                ),
                follow_up_reveal_direction=order.get(
                    'follow_up_reveal_direction',
                    FollowUpRevealDirection.OPPOSITE.value,
                ) or FollowUpRevealDirection.OPPOSITE.value,
                sizing_strategy_json=json.dumps(
                    order.get('sizing_strategy_json', {})
                ),
                reason=order.get('reason', ''),
                notes=order.get('notes', ''),
                parent_order_id=order.get('parent_order_id'),
                anchor_repricing_policy_json=json.dumps(
                    order.get('anchor_repricing_policy_json', {})
                ),
                anchor_repricing_state_json=json.dumps(
                    order.get('anchor_repricing_state_json', {})
                ),
                failure_reason=order.get('failure_reason'),
            )
            if completed is False:
                return False
            order["_persisted_limit_price"] = order.get("limit_price")
            return True
        except Exception as e:
            self.log_callback("error", {"event": "stealth_order_save_failed", "stealth_order_id": order['stealth_order_id'], "error": str(e)})
            return False
    
    def _update_stealth_order(self, order: Dict[str, Any]) -> bool:
        """Update stealth order in database and report whether it completed."""
        persisted_price_missing = object()
        persisted_price = order.get(
            '_persisted_limit_price',
            persisted_price_missing,
        )
        try:
            write_limit_price = (
                persisted_price is persisted_price_missing
                or Decimal(str(persisted_price))
                != Decimal(str(order.get('limit_price')))
            )
        except Exception:
            write_limit_price = True
        if write_limit_price:
            self._require_canonical_persisted_price(order)
        
        try:
            # Convert datetime to string for database storage
            last_placement = order.get('last_placement_at')
            if hasattr(last_placement, 'isoformat'):
                last_placement = last_placement.isoformat()
            
            # Serialize revealed_orders, converting any datetime objects
            revealed_orders = order.get('revealed_orders', [])
            revealed_orders_json = json.dumps([
                {
                    **event,
                    'reveal_time': event.get('reveal_time').isoformat() if hasattr(event.get('reveal_time'), 'isoformat') else event.get('reveal_time')
                }
                for event in revealed_orders
            ])
            anchor_repricing_state = order.get('anchor_repricing_state_json', {})
            anchor_repricing_state_json = json.dumps({
                key: value.isoformat() if hasattr(value, 'isoformat') else value
                for key, value in dict(anchor_repricing_state or {}).items()
            })

            # Condition timestamps: serialise datetimes to ISO strings.
            # These mark when the reveal condition first became plausible
            # (``..._first_met_at``) and when it was firmly confirmed
            # (``..._confirmed_at``). Without persistence the post-restart
            # view reverts to NULL and the operator can't see how long a
            # stealth waited before triggering.
            def _iso_or_none(value):
                if value is None:
                    return None
                return value.isoformat() if hasattr(value, 'isoformat') else value

            condition_first_met_at = _iso_or_none(order.get('condition_first_met_at'))
            condition_confirmed_at = _iso_or_none(order.get('condition_confirmed_at'))
            write_reveal_pricing_policy = 'reveal_pricing_policy' in order
            normalized_reveal_pricing_policy = (
                self._normalize_reveal_pricing_policy(
                    reveal_pricing_policy=order.get('reveal_pricing_policy'),
                    reveal_condition=order.get('reveal_condition_json'),
                )
                if write_reveal_pricing_policy
                else None
            )
            write_failure_reason = 'failure_reason' in order
            
            completed = self._stealth_order_persistence.update_stealth_order(
                stealth_order_id=order['stealth_order_id'],
                status=order['status'],
                revealed_size=order.get('revealed_size', 0),
                remaining_size=order.get('remaining_size', 0),
                executed_size=order.get('executed_size', 0),
                visibility_score=order.get('visibility_score', 0),
                revealed_orders_json=revealed_orders_json,
                last_placement_at=last_placement,
                write_limit_price=write_limit_price,
                limit_price=order.get('limit_price'),
                reveal_condition_json=json.dumps(
                    order.get('reveal_condition_json', {})
                ),
                write_reveal_pricing_policy=write_reveal_pricing_policy,
                reveal_pricing_policy=normalized_reveal_pricing_policy,
                anchor_repricing_policy_json=json.dumps(
                    order.get('anchor_repricing_policy_json', {})
                ),
                anchor_repricing_state_json=anchor_repricing_state_json,
                condition_first_met_at=condition_first_met_at,
                condition_confirmed_at=condition_confirmed_at,
                write_failure_reason=write_failure_reason,
                failure_reason=order.get('failure_reason'),
            )
            if completed is False:
                return False
            if write_limit_price:
                order['_persisted_limit_price'] = order.get('limit_price')
            return True
        except Exception as e:
            self.log_callback("error", {"event": "stealth_order_update_failed", "stealth_order_id": order['stealth_order_id'], "error": str(e)})
            return False
    
    def _load_stealth_order_from_db(self, stealth_order_id: str) -> Optional[Dict[str, Any]]:
        """Load stealth order from database."""
        try:
            row = self._stealth_order_persistence.get_stealth_order(
                str(stealth_order_id)
            )
            if row:
                reveal_condition_json = _parse_json_container(
                    row.get('reveal_condition_json'),
                    {},
                )
                reveal_pricing_policy = self._normalize_reveal_pricing_policy(
                    reveal_pricing_policy=row.get('reveal_pricing_policy'),
                    reveal_condition=reveal_condition_json,
                )

                order_data = {
                    'stealth_order_id': row['stealth_order_id'],
                    'product_id': row['product_id'],
                    'side': row['side'],
                    'total_size': float(row['total_size']),
                    'revealed_size': float(row.get('revealed_size', 0)),
                    'remaining_size': float(row.get('remaining_size', 0)),
                    'executed_size': float(row.get('executed_size', 0)),
                    'visibility_score': float(row.get('visibility_score', 0.0)),
                    'limit_price': float(row['limit_price']),
                    'status': row['status'],
                    'reveal_condition_type': row.get('reveal_condition_type', 'time_delay'),
                    'reveal_condition_json': reveal_condition_json,
                    'reveal_pricing_policy': reveal_pricing_policy,
                    'follow_up_reveal_direction': row.get(
                        'follow_up_reveal_direction'
                    ) or FollowUpRevealDirection.OPPOSITE.value,
                    'sizing_strategy_json': _parse_json_container(row.get('sizing_strategy_json'), {}),
                    'reason': row.get('reason', ''),
                    'notes': row.get('notes', ''),
                    'parent_order_id': row.get('parent_order_id'),
                    'revealed_orders': _parse_revealed_orders(
                        row.get('revealed_orders')
                    ),
                    'anchor_repricing_policy_json': _parse_json_container(row.get('anchor_repricing_policy_json'), {}),
                    'anchor_repricing_state_json': _parse_json_container(row.get('anchor_repricing_state_json'), {}),
                    'created_at': row.get('created_at'),
                    'condition_first_met_at': row.get('condition_first_met_at'),
                    'condition_confirmed_at': row.get('condition_confirmed_at'),
                    'failure_reason': row.get('failure_reason'),
                    '_persisted_limit_price': float(row['limit_price']),
                }
                self._recover_hydrated_condition_state(order_data)
                self._validate_local_price_read_only(order_data)
                self._restore_hydrated_placement_index(order_data)
                return order_data
        except Exception as e:
            self.log_callback("error", {"event": "stealth_order_load_failed", "stealth_order_id": stealth_order_id, "error": str(e)})
        
        return None
    
    def load_all_active_orders_from_db(self) -> int:
        """Load all stealth orders from database into memory.
        
        Loads all orders (HIDDEN, PENDING, TRIGGERED, REVEALED, EXECUTED,
        CANCELLED, ERROR)
        to ensure UI displays the complete history and current state of stealth orders.
        
        Status handling on restart:
        - HIDDEN: Keep as-is for condition evaluation
        - PENDING: Durably reset to HIDDEN because hold continuity was interrupted
        - TRIGGERED: Preserve the committed reveal decision
        - REVEALED: Keep as-is (in-flight orders may complete)
        - EXECUTED: Keep as-is (historical record for UI display)
        - CANCELLED: Keep as-is (historical record for UI display)
        - ERROR: Keep as-is (terminal operator-visible placement failure)

        Existing stored prices are validated read-only. An off-grid or
        otherwise invalid placeable row is durably contained as ERROR; live
        and historical terminal rows retain their status with a diagnostic.
        Hydration never rewrites the stored price.
        
        Returns:
            Number of orders loaded
        """
        self._last_hydration_complete = False
        try:
            results = self._stealth_order_persistence.list_stealth_orders()
            
            loaded_count = 0
            failed_count = 0
            for row in results:
                try:
                    stealth_order_id = str(row['stealth_order_id'])
                    db_status = row['status']
                    condition_type = row.get('reveal_condition_type', 'time_delay')
                    condition_first_met = row.get('condition_first_met_at')
                    condition_confirmed = row.get('condition_confirmed_at')
                    reveal_condition_json = _parse_json_container(
                        row.get('reveal_condition_json'),
                        {},
                    )
                    reveal_pricing_policy = self._normalize_reveal_pricing_policy(
                        reveal_pricing_policy=row.get('reveal_pricing_policy'),
                        reveal_condition=reveal_condition_json,
                    )
                    
                    order_data = {
                        'stealth_order_id': stealth_order_id,
                        'product_id': row['product_id'],
                        'side': row['side'],
                        'total_size': float(row['total_size']),
                        'revealed_size': float(row.get('revealed_size', 0)),
                        'remaining_size': float(row.get('remaining_size', 0)),
                        'executed_size': float(row.get('executed_size', 0)),
                        'limit_price': float(row['limit_price']),
                        'status': db_status,
                        'reveal_condition_type': condition_type,
                        'reveal_condition_json': reveal_condition_json,
                        'reveal_pricing_policy': reveal_pricing_policy,
                        'follow_up_reveal_direction': row.get(
                            'follow_up_reveal_direction'
                        ) or FollowUpRevealDirection.OPPOSITE.value,
                        'sizing_strategy_json': _parse_json_container(row.get('sizing_strategy_json'), {}),
                        'reason': row.get('reason', ''),
                        'notes': row.get('notes', ''),
                        'parent_order_id': row.get('parent_order_id'),
                        'revealed_orders': _parse_revealed_orders(
                            row.get('revealed_orders')
                        ),
                        'anchor_repricing_policy_json': _parse_json_container(row.get('anchor_repricing_policy_json'), {}),
                        'anchor_repricing_state_json': _parse_json_container(row.get('anchor_repricing_state_json'), {}),
                        'created_at': row.get('created_at'),
                        'updated_at': row.get('updated_at'),
                        'visibility_score': float(row.get('visibility_score', 0.0)),
                        'last_placement_at': row.get('last_placement_at'),
                        'condition_first_met_at': condition_first_met,
                        'condition_confirmed_at': condition_confirmed,
                        'failure_reason': row.get('failure_reason'),
                        '_persisted_limit_price': float(row['limit_price']),
                        'revealed_count': 0,
                        'condition_monitoring_start': None,
                    }
                    
                    self._recover_hydrated_condition_state(order_data)
                    self._validate_local_price_read_only(order_data)
                    with self._get_orders_cache_lock():
                        self.in_memory_orders[stealth_order_id] = order_data
                    self._restore_hydrated_placement_index(order_data)
                    loaded_count += 1
                except Exception as e:
                    failed_count += 1
                    self.log_callback("error", {"event": "stealth_order_load_item_failed", "stealth_order_id": row.get('stealth_order_id'), "error": str(e)})

            self._last_hydration_complete = failed_count == 0
            return loaded_count
        except Exception as e:
            self.log_callback("error", {"event": "stealth_orders_batch_load_failed", "error": str(e)})
            return 0

    def _format_reveal_trigger_reason(
        self,
        order: Dict[str, Any],
        reveal_event: Dict[str, Any],
    ) -> str:
        """Build a human-readable trigger reason for the reveal_history audit row.

        Pulls the actual reveal_condition off the stealth order so reprice rows
        and price-condition reveals don't render as ``"Price below unknown"``.
        Falls back to the configured limit price when the condition lacks an
        explicit threshold.
        """
        reprice_reason = reveal_event.get('reprice_reason')
        if reprice_reason == StealthMutationKind.REHIDE.value:
            return "Manual rehide of revealed placement"
        if reveal_event.get('placement_status') == 'repriced' and reprice_reason:
            return f"Anchor reprice: {reprice_reason}"
        condition = order.get('reveal_condition_json') or {}
        cond_type = str(condition.get('type') or order.get('reveal_condition_type') or '').lower()
        if cond_type == 'price':
            direction = str(condition.get('direction') or '').lower()
            threshold = condition.get('price_threshold')
            if threshold is None:
                threshold = order.get('limit_price')
            verb = 'above' if direction == 'above' else ('below' if direction == 'below' else 'crosses')
            return f"Price {verb} {threshold}"
        if cond_type == 'time_delay':
            delay = condition.get('delay_seconds')
            return f"Time delay {delay}s elapsed" if delay else "Time delay elapsed"
        if cond_type:
            return f"Condition met: {cond_type}"
        return "Reveal condition met"

    def _record_reveal_event(
        self,
        order: Dict[str, Any],
        reveal_event: Dict[str, Any],
    ) -> bool:
        """Record reveal event to stealth_order_reveal_history table.
        
        Uses UPSERT (INSERT ... ON CONFLICT) to handle idempotent recording.
        If the same (stealth_order_id, reveal_number) is recorded twice, it updates
        with the latest data instead of failing. This handles race conditions or retries.
        """
        try:
            # Get stealth_order_id from order dict (not reveal_event)
            stealth_order_id = order.get('stealth_order_id')
            if not stealth_order_id:
                return False
            
            reveal_number = reveal_event.get('reveal_number', 1)
            revealed_size = reveal_event.get('revealed_size', 0)
            placement_price = reveal_event.get('placement_price')
            placed_order_id = reveal_event.get('placed_order_id')
            exchange_order_id = reveal_event.get('exchange_order_id')
            market_price = reveal_event.get('market_price')
            market_bid = reveal_event.get('market_bid')
            market_ask = reveal_event.get('market_ask')
            market_spread = reveal_event.get('market_spread')
            market_volume_1m = reveal_event.get('market_volume_1m')
            # Build a meaningful trigger reason from the stealth's reveal_condition
            # rather than a generic "Price below unknown" stub.
            trigger_reason = self._format_reveal_trigger_reason(order, reveal_event)
            # New audit columns (nullable; safe for legacy reveal events).
            placement_client_order_id = reveal_event.get('placement_client_order_id')
            placement_status = reveal_event.get('placement_status')
            placement_success = reveal_event.get('placement_success')
            cancelled_for_reprice = reveal_event.get('cancelled_for_reprice')
            reprice_reason = reveal_event.get('reprice_reason')
            anchor_target_price = reveal_event.get('anchor_target_price')
            anchor_max_price = reveal_event.get('anchor_max_price')
            reference_price_source = reveal_event.get('reference_price_source')
            reference_price = reveal_event.get('reference_price')
            reference_bid = reveal_event.get('reference_bid')
            reference_ask = reveal_event.get('reference_ask')
            market_source = reveal_event.get('market_source')
            # Classify event for downstream filtering.
            if reprice_reason == StealthMutationKind.REHIDE.value:
                reveal_event_type = StealthMutationKind.REHIDE.value
            elif placement_status == 'repriced' or reprice_reason:
                reveal_event_type = 'reprice'
            elif placement_success is False:
                reveal_event_type = 'reveal_blocked'
            else:
                reveal_event_type = 'reveal'
            trigger_data = json.dumps({
                'market_price': market_price,
                'market_bid': market_bid,
                'market_ask': market_ask,
                'market_spread': market_spread,
                'market_volume_1m': market_volume_1m,
                'market_source': market_source,
                'reveal_time': reveal_event.get('reveal_time').isoformat() if hasattr(reveal_event.get('reveal_time'), 'isoformat') else None
            })

            return self._stealth_order_persistence.upsert_stealth_reveal_event(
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
                reveal_trigger_reason=trigger_reason,
                reveal_trigger_data=trigger_data,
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
            )
        except Exception as e:
            self.log_callback("error", {"event": "stealth_reveal_event_recording_failed", "error": str(e)})
            return False
