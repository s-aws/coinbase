"""Stealth Order Bridge - Integrates the unified order system with OrderEngine.

Provides background tasks for:
- Condition evaluation (checks if reveal conditions are met)
- Reveal trigger management (executes reveals when conditions trigger)
- Database reconciliation (syncs in-memory state with PostgreSQL)

The bridge connects StealthOrderManager (responsible for order creation and state)
with OrderEngine (responsible for event processing and follow-up creation).
"""

import math
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager
from datetime import datetime
from decimal import Decimal
from typing import Any, Callable, Dict, Iterator, Mapping, Optional, Protocol, Tuple

from bridges.stealth_event_deadline_scheduler import (
    DeadlineWake,
    MarketEvent,
    MarketEventQueueFullError,
    SchedulerItem,
    SchedulerStoppedError,
    StealthEventDeadlineScheduler,
)
from business.stealth_condition_evaluator import get_evaluator
from core.enums import (
    MarketContinuityCause,
    MarketEventMode,
    OrderStatus,
    RevealConditionType,
    RevealPricingPolicy,
    StealthMoveReason,
    StealthSpanOrderResultStatus,
    StealthSpanResultStatus,
    StealthOrderStatus,
    StealthWakePurpose,
    TargetMovementType,
    TickerPublicationDisposition,
)
from core.execution_ports import SpanParentOrderReader
from core.market_continuity import MarketContinuityBoundary
from core.stealth_order_manager import StealthOrderManager
from core.models import (
    MarketData,
    RepricingPolicy,
    StealthMovePlan,
    StealthMoveResult,
    TerminalFollowUpCommitResult,
    TerminalFollowUpOrigin,
)
from core.runtime_controller import (
    INFLIGHT_REST_PLACE,
    INFLIGHT_STEALTH_REVEAL,
    EngineNotAdmittingError,
    get_runtime_controller,
)
from calculation.formatter import (
    safe_bid_ask_spread,
    safe_finite_float,
    safe_float,
)
from logging_service import get_logger


logger = get_logger("StealthOrderBridge")


class BridgeRestClient(Protocol):
    """Exchange capability needed only by reconciliation in this bridge."""

    def get_order(self, order_id: str) -> Any:
        """Return one exchange-native order response."""


class StealthOrderBridge:
    """Bridges StealthOrderManager with OrderEngine.
    
    Runs background tasks to evaluate conditions and trigger reveals
    based on market data updates.
    """
    
    _MARKET_EVENT_QUEUE_LIMIT = 10_000
    _COMPATIBILITY_RECHECK_SECONDS = 0.1
    _ADMISSION_RETRY_SECONDS = 0.1
    _OVERDUE_DEADLINE_RETRY_SECONDS = 0.1
    _ADMISSION_OPEN_HOOK_NAME = "stealth_order_bridge_scheduler"
    _CONDITION_WAKE_PURPOSES = (
        StealthWakePurpose.CONDITION_HOLD,
        StealthWakePurpose.TIME_DELAY,
        StealthWakePurpose.ADMISSION_RETRY,
        StealthWakePurpose.COMPATIBILITY_RECHECK,
    )
    _CONTINUOUS_MARKET_CONDITION_TYPES = {
        RevealConditionType.PRICE_THRESHOLD.value,
        RevealConditionType.SPREAD.value,
    }

    def __init__(
        self,
        stealth_manager: StealthOrderManager,
        order_engine,
        *,
        rest_client: BridgeRestClient,
        trading_product_resolver: Callable[[str], str],
        span_parent_order_reader: SpanParentOrderReader,
        scheduler: Optional[StealthEventDeadlineScheduler] = None,
    ):
        """
        Initialize the stealth order bridge.
        
        Args:
            stealth_manager: StealthOrderManager instance
            order_engine: OrderEngine instance for market data and order placement
            span_parent_order_reader: Canonical parent-row reader used only for
                deterministic span retry verification.
        """
        self.stealth_manager = stealth_manager
        self.order_engine = order_engine
        self.rest_client = rest_client
        self._trading_product_resolver = trading_product_resolver
        self._span_parent_order_reader = span_parent_order_reader
        # Pass order_engine's log_message to stealth_manager for consistent logging
        if hasattr(order_engine, 'log_message'):
            self.stealth_manager.log_callback = order_engine.log_message
        self.evaluation_thread = None
        self.reconciliation_thread = None
        self.running = False
        # Short one-shot publication boundary. Hydration and schedule
        # construction may block on DB/order locks and therefore never run
        # under it; only bounded thread/scheduler starts arbitrate with stop.
        self._lifecycle_lock = threading.RLock()
        self._startup_claimed = False
        self._activation_claimed = False
        self._stop_cleanup_lock = threading.Lock()
        # Drives interruptible sleeps in the background loops so stop()
        # collapses near-instantly instead of waiting out the current
        # tick. Stop intent is sticky because the scheduler is one-shot.
        self._shutdown_event = threading.Event()
        self._public_market_feed_available = threading.Event()
        self._public_market_feed_available.set()
        # Startup hydration may run before exchange/local reconciliation.  The
        # scheduler can accept derived deadlines during that window, but its
        # single consumer is deliberately not started until main.py declares
        # reconciliation complete via activate_decisions().
        self._decisions_ready = threading.Event()
        self._admission_open_hook_registered = False
        self._admission_open_hook_controller = None
        self._scheduler_failure_lock = threading.Lock()
        self._scheduler_failure_reported = False
        self._market_event_time_lock = threading.RLock()
        self._last_market_event_time: Dict[str, datetime] = {}
        self._order_action_locks_guard = threading.Lock()
        self._order_action_locks: Dict[str, threading.RLock] = {}
        # Anchor deadlines do not execute exchange/database work on the
        # decision worker.  They only mark an order due; the next live ticker
        # for that product consumes the marker on the historical ticker path.
        # Lock order is always anchor handoff -> scheduler Condition.  The
        # reentrant form lets full-order rebuilds call the one anchor-lane
        # helper while keeping invalidation+replacement atomic to ticker
        # claims.
        self._anchor_due_lock = threading.RLock()
        # Value = (claimed generation, original monotonic deadline). Keeping
        # deadline eligibility in the handoff prevents a ticker received just
        # before expiry from being treated as the first post-deadline ticker if
        # slower dashboard/metrics work lets the worker publish the marker.
        self._anchor_due_generations: Dict[str, Tuple[int, float]] = {}
        self.scheduler = scheduler or StealthEventDeadlineScheduler(
            market_queue_limit=self._MARKET_EVENT_QUEUE_LIMIT,
            thread_name="StealthOrderBridge-Evaluator",
        )
        self.stealth_manager.set_schedule_invalidation_callback(
            self._handle_order_schedule_change
        )

    def set_public_market_feed_available(self, available: bool) -> None:
        """Set the aggregate public-evidence gate without lifecycle mutation."""

        if not isinstance(available, bool):
            raise TypeError("available must be a boolean")
        if available:
            self._public_market_feed_available.set()
        else:
            self._public_market_feed_available.clear()

    @classmethod
    def _condition_requires_public_market_data(
        cls,
        condition_type: Any,
        condition_config: Any,
    ) -> bool:
        """Return whether one reveal condition needs current market evidence."""

        raw_type = condition_type
        if raw_type in (None, "") and isinstance(condition_config, dict):
            raw_type = condition_config.get("type")
        normalized_type = str(getattr(raw_type, "value", raw_type)).lower()
        if normalized_type == RevealConditionType.TIME_DELAY.value:
            return False
        if normalized_type != RevealConditionType.COMPOSITE.value:
            return True
        if not isinstance(condition_config, dict):
            return True
        children = condition_config.get("conditions")
        if not isinstance(children, list) or not children:
            return True
        return any(
            not isinstance(child, dict)
            or cls._condition_requires_public_market_data(
                child.get("type"),
                child,
            )
            for child in children
        )

    @classmethod
    def _order_requires_public_market_data(
        cls,
        order: Mapping[str, Any],
    ) -> bool:
        """Return whether revealing this order depends on public evidence."""

        pricing_policy = (
            order.get("reveal_pricing_policy")
            or RevealPricingPolicy.CONFIGURED_LIMIT
        )
        if (
            str(getattr(pricing_policy, "value", pricing_policy)).lower()
            != RevealPricingPolicy.CONFIGURED_LIMIT.value
        ):
            return True
        return cls._condition_requires_public_market_data(
            order.get("reveal_condition_type"),
            order.get("reveal_condition_json") or {},
        )
    
    def start(self):
        """Hydrate, then publish passive workers through a short boundary."""

        with self._lifecycle_lock:
            if self.running:
                return
            if (
                self._shutdown_event.is_set()
                or get_runtime_controller().is_stopping()
            ):
                raise RuntimeError("Stealth order bridge startup refused after stop")
            if self._startup_claimed:
                raise RuntimeError(
                    "Stealth order bridge startup has already been attempted"
                )
            self._startup_claimed = True
        return self._start_unlocked()

    def _start_unlocked(self):
        """Start background evaluation and reconciliation threads.
        
        Initializes local state and reconciliation.  Decision processing is
        activated separately, after startup exchange reconciliation, by
        :meth:`activate_decisions`.
        """
        if self.running:
            return

        with self._lifecycle_lock:
            if (
                self._shutdown_event.is_set()
                or get_runtime_controller().is_stopping()
            ):
                raise RuntimeError(
                    "Stealth order bridge startup refused before hydration"
                )
            self.stealth_manager.set_schedule_invalidation_callback(
                self._handle_order_schedule_change
            )

        # Load existing stealth orders from database.  Zero rows is valid, but
        # a failed/partial load is not: activating decisions from an incomplete
        # local snapshot would violate the startup safety barrier.
        loaded_count = self.stealth_manager.load_all_active_orders_from_db()
        if not getattr(
            self.stealth_manager,
            "_last_hydration_complete",
            True,
        ):
            self.stealth_manager.set_schedule_invalidation_callback(None)
            raise RuntimeError(
                "Stealth order database hydration did not complete"
            )
        logger.info(f"Loaded {loaded_count} existing stealth orders from database")

        with self._lifecycle_lock:
            if (
                self._shutdown_event.is_set()
                or get_runtime_controller().is_stopping()
            ):
                self.stealth_manager.set_schedule_invalidation_callback(None)
                raise RuntimeError(
                    "Stealth order bridge startup interrupted during hydration"
                )

            self._decisions_ready.clear()
            with self._scheduler_failure_lock:
                self._scheduler_failure_reported = False
            self.running = True

            # Thread.start is the only operation inside the publication
            # boundary; hydration above remains interruptible by stop.
            self.reconciliation_thread = threading.Thread(
                target=self.reconcile_stealth_orders_periodically,
                kwargs={"interval_seconds": 30},
                daemon=True,
                name="StealthOrderBridge-Reconciliation",
            )
            try:
                self.reconciliation_thread.start()
            except Exception:
                self.running = False
                self._shutdown_event.set()
                self.stealth_manager.set_schedule_invalidation_callback(None)
                raise
        
        logger.info(
            "Stealth order bridge started; decision scheduler awaiting "
            "startup reconciliation"
        )

    def activate_decisions(self) -> None:
        """Build schedules, then atomically publish the decision worker."""

        with self._lifecycle_lock:
            if (
                not self.running
                or self._shutdown_event.is_set()
                or get_runtime_controller().is_stopping()
            ):
                raise RuntimeError(
                    "Stealth order bridge must be running before activation"
                )
            if self._decisions_ready.is_set():
                return
            if self._activation_claimed:
                raise RuntimeError(
                    "Stealth decision activation has already been attempted"
                )
            self._activation_claimed = True
        self._activate_decisions_unlocked()

    def _activate_decisions_unlocked(self) -> None:
        """Start the single scheduler consumer after startup reconciliation."""

        if not self.running:
            raise RuntimeError("Stealth order bridge must be started before activation")
        if self._decisions_ready.is_set():
            return

        # Build disposable scheduling state from the manager's authoritative
        # hydrated snapshot before allowing the worker to consume anything.
        for stealth_order_id in self.stealth_manager.snapshot_active_stealth_orders():
            # Startup is strict: unlike a runtime invalidation callback, one
            # malformed/unschedulable active row must block readiness rather
            # than leave an apparently healthy but incomplete decision set.
            self._schedule_order(str(stealth_order_id))

        # Strict schedule construction is complete. Only readiness and the
        # bounded scheduler Thread.start are serialized with stop. A shutdown
        # that occurred while waiting on an order-action lock therefore wins
        # without waiting for the full construction pass.
        with self._lifecycle_lock:
            if (
                not self.running
                or self._shutdown_event.is_set()
                or get_runtime_controller().is_stopping()
            ):
                raise RuntimeError(
                    "Stealth decision activation interrupted by stop"
                )
            self._decisions_ready.set()
            try:
                self.evaluation_thread = self.scheduler.start(
                    on_market_event=self._handle_market_event,
                    on_deadline=self._handle_deadline_wake,
                    on_error=self._handle_scheduler_error,
                    on_fatal=self._handle_scheduler_fatal,
                    daemon=True,
                )
            except Exception:
                self._decisions_ready.clear()
                raise
            if (
                self.scheduler.stopped
                or not self.evaluation_thread.is_alive()
            ):
                self._decisions_ready.clear()
                worker_error = self.scheduler.worker_error
                raise RuntimeError(
                    "Stealth decision scheduler failed during activation"
                    + (
                        f": {type(worker_error).__name__}: {worker_error}"
                        if worker_error is not None
                        else ""
                    )
                )

        # Registration occurs only after the scheduler has proved live. It is
        # intentionally outside the bridge lifecycle lock because a
        # level-triggered registration can invoke the callback immediately.
        controller = get_runtime_controller()
        try:
            registered = controller.register_admission_open_hook(
                self._ADMISSION_OPEN_HOOK_NAME,
                self._handle_admission_open,
            )
        except Exception:
            self._decisions_ready.clear()
            raise
        if not registered:
            self._decisions_ready.clear()
            raise RuntimeError(
                "Stealth decision activation lost to runtime shutdown"
            )

        activation_lost = False
        with self._lifecycle_lock:
            if (
                not self.running
                or self._shutdown_event.is_set()
                or not self._decisions_ready.is_set()
                or self.scheduler.stopped
            ):
                activation_lost = True
            else:
                self._admission_open_hook_controller = controller
                self._admission_open_hook_registered = True

        if activation_lost:
            controller.unregister_admission_open_hook(
                self._ADMISSION_OPEN_HOOK_NAME
            )
            self._decisions_ready.clear()
            raise RuntimeError(
                "Stealth decision activation interrupted after worker start"
            )
        logger.info("Stealth decision scheduler activated")
    
    def stop(self):
        """Publish sticky stop intent, then clean up without long lock holds."""

        with self._lifecycle_lock:
            self.running = False
            self._shutdown_event.set()
            self._decisions_ready.clear()
            hook_controller = getattr(
                self,
                "_admission_open_hook_controller",
                None,
            )
            hook_registered = getattr(
                self,
                "_admission_open_hook_registered",
                False,
            )
            self._admission_open_hook_controller = None
            self._admission_open_hook_registered = False
        if hook_registered and hook_controller is not None:
            hook_controller.unregister_admission_open_hook(
                self._ADMISSION_OPEN_HOOK_NAME
            )
        self._stop_unlocked()

    def _handle_admission_open(self) -> None:
        """Publish one immediate retry for each locally committed trigger."""

        if not self.running or self._shutdown_event.is_set():
            return
        if not self._decisions_ready.is_set() or self.scheduler.stopped:
            self._fail_closed_scheduler(
                "runtime admission opened without a live decision scheduler"
            )
            return

        controller = get_runtime_controller()
        if not controller.is_admitting():
            return

        try:
            stealth_order_ids = (
                self.stealth_manager.snapshot_active_stealth_orders()
            )
            for stealth_order_id in stealth_order_ids:
                order_id = str(stealth_order_id)
                with self._get_order_action_lock(order_id):
                    if (
                        not self.running
                        or self._shutdown_event.is_set()
                        or not self._decisions_ready.is_set()
                        or not controller.is_admitting()
                    ):
                        return
                    order = self.stealth_manager.in_memory_orders.get(order_id)
                    if (
                        not order
                        or order.get("status")
                        != StealthOrderStatus.TRIGGERED.value
                        or float(order.get("remaining_size", 0) or 0) <= 0
                    ):
                        continue
                    self._schedule_condition_wake(
                        order_id,
                        order=order,
                        admission_delay_seconds=0.0,
                    )
        except Exception as exc:
            logger.exception(
                "Failed to publish admission-open stealth retries"
            )
            self._fail_closed_scheduler(
                "admission-open retry publication failed with "
                f"{type(exc).__name__}: {exc}"
            )

    def _stop_unlocked(self):
        """Stop background evaluation and reconciliation threads.

        Idempotent. Sets the shared shutdown event so loops exit at the
        next interruptible wait point (not at the end of the current
        sleep tick), then joins each thread with a generous safety
        ceiling. Typical observed shutdown latency is < 100ms.
        """
        with self._stop_cleanup_lock:
            # Component stops are idempotent. Re-run them on later calls so a
            # bounded join or transient cleanup exception is never converted
            # into a permanent false "done" latch.
            with self._anchor_due_lock:
                self._anchor_due_generations.clear()
            self.stealth_manager.set_schedule_invalidation_callback(None)
            scheduler_stopped = False
            scheduler_error = None
            try:
                scheduler_stopped = self.scheduler.stop(join_timeout=5)
            except Exception as exc:
                # Still join the independent reconciliation worker before
                # propagating; a later stop call will retry the scheduler.
                scheduler_error = exc
            reconciliation_thread = getattr(
                self,
                "reconciliation_thread",
                None,
            )
            reconciliation_stopped = True
            if (
                reconciliation_thread is not None
                and reconciliation_thread is not threading.current_thread()
            ):
                reconciliation_thread.join(timeout=5)
                reconciliation_stopped = not reconciliation_thread.is_alive()
            elif reconciliation_thread is threading.current_thread():
                reconciliation_stopped = False

            if scheduler_stopped and reconciliation_stopped:
                logger.info("Stealth order bridge stopped")
            else:
                logger.warning(
                    "Stealth order bridge stop requested; workers still "
                    "exiting (scheduler_stopped=%s, "
                    "reconciliation_stopped=%s)",
                    scheduler_stopped,
                    reconciliation_stopped,
                )
            if scheduler_error is not None:
                raise scheduler_error

    def _invalidate_order_deadlines(self, stealth_order_id: str) -> None:
        """Invalidate every derived wake for one logical client_order_id."""

        self._invalidate_condition_deadlines(stealth_order_id)
        with self._anchor_due_lock:
            self._anchor_due_generations.pop(stealth_order_id, None)
            try:
                self.scheduler.invalidate_deadline(
                    stealth_order_id,
                    StealthWakePurpose.ANCHOR_REPRICE,
                )
            except SchedulerStoppedError:
                self._fail_closed_scheduler(
                    "deadline invalidation rejected by stopped scheduler"
                )

    def _invalidate_condition_deadlines(self, stealth_order_id: str) -> None:
        """Invalidate condition/reveal wakes without touching anchor cadence."""

        for purpose in self._CONDITION_WAKE_PURPOSES:
            try:
                self.scheduler.invalidate_deadline(stealth_order_id, purpose)
            except SchedulerStoppedError:
                self._fail_closed_scheduler(
                    "condition invalidation rejected by stopped scheduler"
                )
                return

    @staticmethod
    def _seconds_until(deadline_utc: Optional[datetime]) -> Optional[float]:
        if deadline_utc is None:
            return None
        parsed = StealthOrderManager._parse_runtime_datetime(deadline_utc)
        if parsed is None:
            return None
        return max(0.0, (parsed - datetime.utcnow()).total_seconds())

    def _schedule_order(
        self,
        stealth_order_id: str,
        *,
        minimum_condition_delay: float = 0.0,
        defer_overdue_continuous: bool = False,
    ) -> None:
        """Rebuild all disposable deadlines from one authoritative order row."""

        with self._get_order_action_lock(stealth_order_id):
            self._schedule_order_locked(
                stealth_order_id,
                minimum_condition_delay=minimum_condition_delay,
                defer_overdue_continuous=defer_overdue_continuous,
            )

    def _schedule_order_locked(
        self,
        stealth_order_id: str,
        *,
        minimum_condition_delay: float = 0.0,
        defer_overdue_continuous: bool = False,
    ) -> None:
        """Rebuild one order while its bridge action lock is held."""

        # Condition and anchor lanes have independent ownership.  Leave the
        # existing anchor deadline live while rebuilding the condition lane;
        # `_schedule_anchor_wake` then swaps the anchor generation atomically
        # with respect to ticker claims.
        self._invalidate_condition_deadlines(stealth_order_id)

        order = self.stealth_manager.in_memory_orders.get(stealth_order_id)
        self._schedule_condition_wake(
            stealth_order_id,
            order=order,
            minimum_delay=minimum_condition_delay,
            defer_overdue_continuous=defer_overdue_continuous,
            invalidate_existing=False,
        )
        self._schedule_anchor_wake(
            stealth_order_id,
            order=order,
            minimum_delay=minimum_condition_delay,
            invalidate_existing=True,
        )

    def _schedule_condition_wake(
        self,
        stealth_order_id: str,
        *,
        order: Optional[Dict[str, Any]] = None,
        minimum_delay: float = 0.0,
        admission_delay_seconds: Optional[float] = None,
        defer_overdue_continuous: bool = False,
        invalidate_existing: bool = True,
    ) -> None:
        """Rebuild only condition/admission wakes for one logical order."""

        if invalidate_existing:
            self._invalidate_condition_deadlines(stealth_order_id)
        if order is None:
            order = self.stealth_manager.in_memory_orders.get(stealth_order_id)
        if not order:
            return
        if order.get("status") in {
            StealthOrderStatus.ERROR.value,
            StealthOrderStatus.EXECUTED.value,
            StealthOrderStatus.CANCELLED.value,
        }:
            return
        if float(order.get("remaining_size", 0) or 0) <= 0:
            return

        status = order.get("status")
        condition_type = str(
            order.get("reveal_condition_type")
            or RevealConditionType.TIME_DELAY.value
        ).lower()
        condition_config = order.get("reveal_condition_json") or {}

        if status == StealthOrderStatus.TRIGGERED.value:
            # A committed trigger is durable local state. While admission is
            # closed it needs no polling loop; the runtime's admission-open
            # hook publishes exactly one immediate retry when work may resume.
            if not get_runtime_controller().is_admitting():
                return
            retry_delay = (
                self._ADMISSION_RETRY_SECONDS
                if admission_delay_seconds is None
                else admission_delay_seconds
            )
            self.scheduler.schedule_after(
                stealth_order_id,
                StealthWakePurpose.ADMISSION_RETRY,
                max(minimum_delay, retry_delay),
            )
        else:
            evaluator = get_evaluator(condition_type)
            deadline = evaluator.resolve_stable_deadline(
                condition_config,
                order,
            )
            if not deadline.valid:
                raise ValueError(
                    f"Invalid {condition_type} condition for "
                    f"{stealth_order_id}: {deadline.reason}"
                )
            if deadline.available:
                delay = self._seconds_until(deadline.deadline_utc)
                if delay is not None:
                    is_continuous = condition_type in {
                        RevealConditionType.PRICE_THRESHOLD.value,
                        RevealConditionType.SPREAD.value,
                    }
                    if not (
                        is_continuous
                        and defer_overdue_continuous
                        and delay <= 0
                    ):
                        purpose = (
                            StealthWakePurpose.CONDITION_HOLD
                            if is_continuous
                            else StealthWakePurpose.TIME_DELAY
                        )
                        self.scheduler.schedule_after(
                            stealth_order_id,
                            purpose,
                            max(delay, minimum_delay),
                        )
            elif (
                deadline.supported
                and condition_type == RevealConditionType.TIME_DELAY.value
            ):
                # A fixed time condition without a usable creation/deadline
                # timestamp has no event that can ever repair it.  Startup
                # activation must fail closed instead of declaring readiness
                # with an unscheduled active order.
                raise ValueError(
                    f"Cannot schedule fixed time condition for "
                    f"{stealth_order_id}: {deadline.reason}"
                )
            elif not deadline.supported:
                # Existing jitter/volume/ratio/composite semantics remain on
                # one compatibility cadence; they are not redefined here.
                self.scheduler.schedule_after(
                    stealth_order_id,
                    StealthWakePurpose.COMPATIBILITY_RECHECK,
                    max(
                        minimum_delay,
                        self._COMPATIBILITY_RECHECK_SECONDS,
                    ),
                )

    def _schedule_anchor_wake(
        self,
        stealth_order_id: str,
        *,
        order: Optional[Dict[str, Any]] = None,
        minimum_delay: float = 0.0,
        invalidate_existing: bool = True,
    ) -> None:
        """Rebuild only the anchor deadline, preserving condition cadence."""

        with self._anchor_due_lock:
            if invalidate_existing:
                self._anchor_due_generations.pop(stealth_order_id, None)
                try:
                    self.scheduler.invalidate_deadline(
                        stealth_order_id,
                        StealthWakePurpose.ANCHOR_REPRICE,
                    )
                except SchedulerStoppedError:
                    self._fail_closed_scheduler(
                        "anchor invalidation rejected by stopped scheduler"
                    )
                    return
            if order is None:
                order = self.stealth_manager.in_memory_orders.get(
                    stealth_order_id
                )
            if not order:
                return
            if order.get("status") in {
                StealthOrderStatus.ERROR.value,
                StealthOrderStatus.EXECUTED.value,
                StealthOrderStatus.CANCELLED.value,
            }:
                return
            if (
                order.get("status") != StealthOrderStatus.REVEALED.value
                and float(order.get("remaining_size", 0) or 0) <= 0
            ):
                return

            policy = RepricingPolicy.from_dict(
                order.get("anchor_repricing_policy_json")
            )
            state = order.get("anchor_repricing_state_json") or {}
            anchor_eligible = (
                policy.enabled
                and not isinstance(state.get("pending_rearm"), dict)
                and (
                    order.get("status") != StealthOrderStatus.REVEALED.value
                    or policy.allow_revealed_reprice
                )
            )
            if anchor_eligible:
                next_reprice_at = StealthOrderManager._parse_runtime_datetime(
                    state.get("next_reprice_at")
                )
                anchor_delay = self._seconds_until(next_reprice_at)
                if anchor_delay is None:
                    anchor_delay = minimum_delay
                try:
                    self.scheduler.schedule_after(
                        stealth_order_id,
                        StealthWakePurpose.ANCHOR_REPRICE,
                        max(anchor_delay, minimum_delay),
                    )
                except SchedulerStoppedError:
                    self._fail_closed_scheduler(
                        "anchor scheduling rejected by stopped scheduler"
                    )
                    return

    def _handle_order_schedule_change(self, stealth_order_id: str) -> None:
        """Nonblocking manager callback: invalidate and rebuild one order."""

        order_id = str(stealth_order_id)
        try:
            self._schedule_order(order_id)
        except SchedulerStoppedError:
            self._fail_closed_scheduler(
                "order scheduling rejected by stopped scheduler"
            )
            return
        except Exception:
            logger.exception(
                "Failed to rebuild stealth schedule for %s",
                order_id,
            )
            self._fail_closed_scheduler(
                f"failed to rebuild schedule for {order_id}"
            )

    def _get_order_action_lock(self, stealth_order_id: str) -> threading.RLock:
        """Serialize reveal/reprice/cancel actions for one logical order."""

        with self._order_action_locks_guard:
            lock = self._order_action_locks.get(stealth_order_id)
            if lock is None:
                lock = threading.RLock()
                self._order_action_locks[stealth_order_id] = lock
            return lock

    def _evaluate_scheduled_order(
        self,
        stealth_order_id: str,
        *,
        market_data: Optional[Dict[str, Any]] = None,
        evaluation_time: Optional[datetime] = None,
        allow_committed_reveal: bool = False,
        defer_overdue_continuous: bool = False,
    ) -> None:
        with self._get_order_action_lock(stealth_order_id):
            self._evaluate_scheduled_order_locked(
                stealth_order_id,
                market_data=market_data,
                evaluation_time=evaluation_time,
                allow_committed_reveal=allow_committed_reveal,
                defer_overdue_continuous=defer_overdue_continuous,
            )

    def _evaluate_scheduled_order_locked(
        self,
        stealth_order_id: str,
        *,
        market_data: Optional[Dict[str, Any]] = None,
        evaluation_time: Optional[datetime] = None,
        allow_committed_reveal: bool = False,
        defer_overdue_continuous: bool = False,
    ) -> None:
        """Run one manager-owned decision and, when admitted, one reveal."""

        order_before = self.stealth_manager.in_memory_orders.get(stealth_order_id)
        if not order_before:
            self._invalidate_order_deadlines(stealth_order_id)
            return
        if (
            not self._public_market_feed_available.is_set()
            and self._order_requires_public_market_data(order_before)
        ):
            return
        status_before = order_before.get("status")
        controller = get_runtime_controller()
        reveal_attempted_or_deferred = False
        condition_generation_before = self.scheduler.current_generation(
            stealth_order_id,
            StealthWakePurpose.ADMISSION_RETRY,
        )

        try:
            should_reveal, reason = self.stealth_manager.should_trigger_reveal(
                stealth_order_id,
                market_data=market_data,
                evaluation_time=evaluation_time,
            )
            order_after = self.stealth_manager.in_memory_orders.get(
                stealth_order_id
            ) or {}
            became_triggered = (
                status_before != StealthOrderStatus.TRIGGERED.value
                and order_after.get("status") == StealthOrderStatus.TRIGGERED.value
            )

            # A ticker burst must not turn one committed condition into many
            # immediate REST attempts.  The first transition may place now;
            # subsequent attempts are owned by ADMISSION_RETRY deadlines.
            if should_reveal and (became_triggered or allow_committed_reveal):
                reveal_attempted_or_deferred = True
                if not controller.is_admitting():
                    logger.debug(
                        "Reveal deferred (engine state %s): %s",
                        controller.state.value,
                        stealth_order_id,
                    )
                    return

                logger.debug(
                    "Stealth order %s ready to reveal: %s",
                    stealth_order_id,
                    reason,
                )
                try:
                    # Admission and in-flight registration must be one
                    # state-lock boundary. The optimistic check above keeps
                    # the common paused path cheap, while this context closes
                    # the race where pause wins immediately afterward.
                    with controller.track_admitted_inflight(
                        INFLIGHT_STEALTH_REVEAL
                    ):
                        client_order_id = (
                            self.stealth_manager.reveal_order_slice(
                                stealth_order_id
                            )
                        )
                        if client_order_id:
                            logger.debug(
                                "Revealed slice: %s", client_order_id
                            )
                except EngineNotAdmittingError:
                    logger.debug(
                        "Reveal deferred after atomic admission closed "
                        "(engine state %s): %s",
                        controller.state.value,
                        stealth_order_id,
                    )
                    return
        finally:
            order_after_final = self.stealth_manager.in_memory_orders.get(
                stealth_order_id
            )
            terminal_after = (
                order_after_final is None
                or order_after_final.get("status")
                in {
                    StealthOrderStatus.ERROR.value,
                    StealthOrderStatus.EXECUTED.value,
                    StealthOrderStatus.CANCELLED.value,
                }
            )
            status_changed = (
                order_after_final is None
                or order_after_final.get("status") != status_before
            )
            manager_callback_owns_successor = (
                self.scheduler.current_generation(
                    stealth_order_id,
                    StealthWakePurpose.ADMISSION_RETRY,
                )
                != condition_generation_before
            )
            if not manager_callback_owns_successor:
                if terminal_after:
                    self._invalidate_order_deadlines(stealth_order_id)
                elif reveal_attempted_or_deferred:
                    self._schedule_condition_wake(
                        stealth_order_id,
                        order=order_after_final,
                        minimum_delay=self._ADMISSION_RETRY_SECONDS,
                        defer_overdue_continuous=defer_overdue_continuous,
                    )
                elif status_changed:
                    # Real managers publish synchronously. This fallback keeps
                    # fake/embedded managers safe without a second owner.
                    self._schedule_condition_wake(
                        stealth_order_id,
                        order=order_after_final,
                        defer_overdue_continuous=defer_overdue_continuous,
                    )

    def _handle_stale_market_invalidation(
        self,
        event: MarketEvent,
        snapshot: Dict[str, Any],
    ) -> None:
        """Use stale evidence only to disprove an existing continuous hold."""

        event_time = StealthOrderManager._parse_runtime_datetime(
            snapshot.get("time")
        )
        reset_failures = []
        for stealth_order_id in self.stealth_manager.snapshot_active_stealth_orders(
            event.product_id
        ):
            if not self._decisions_ready.is_set():
                break
            with self._get_order_action_lock(stealth_order_id):
                if not self._decisions_ready.is_set():
                    break
                order = self.stealth_manager.in_memory_orders.get(
                    stealth_order_id,
                    {},
                )
                if (
                    order.get("reveal_condition_type")
                    not in self._CONTINUOUS_MARKET_CONDITION_TYPES
                    or order.get("status")
                    not in {
                        StealthOrderStatus.HIDDEN.value,
                        StealthOrderStatus.PENDING.value,
                    }
                    or not (
                        order.get("status") == StealthOrderStatus.PENDING.value
                        or order.get("condition_first_met_at") is not None
                        or order.get("condition_confirmed_at") is not None
                    )
                ):
                    continue

                hold_started_at = StealthOrderManager._parse_runtime_datetime(
                    order.get("condition_first_met_at")
                )
                temporal_relevance_unknown = (
                    event_time is None or hold_started_at is None
                )
                if (
                    event_time is not None
                    and hold_started_at is not None
                    and event_time < hold_started_at
                ):
                    # A late observation from before this hold began cannot
                    # disprove the newer interval.
                    continue

                try:
                    truth_result = get_evaluator(
                        order.get("reveal_condition_type")
                    ).evaluate_truth(
                        snapshot,
                        order.get("reveal_condition_json") or {},
                        order,
                    )
                except Exception as error:
                    self._handle_scheduler_error(error, event)
                    reset_reason = (
                        "Stale market evidence could not be evaluated: "
                        f"{type(error).__name__}: {error}"
                    )
                else:
                    if truth_result.known and truth_result.truth:
                        # Stale evidence may preserve a hold, but must never
                        # start, advance, confirm, or reschedule one.
                        continue
                    result_kind = (
                        "false" if truth_result.known else "unknown"
                    )
                    reset_reason = (
                        "Stale market evidence was "
                        f"{result_kind}: {truth_result.reason}"
                    )

                if temporal_relevance_unknown:
                    reset_reason += (
                        "; temporal relevance to the in-progress hold could "
                        "not be proven"
                    )

                try:
                    self.stealth_manager.reset_continuous_condition(
                        stealth_order_id,
                        reason=reset_reason,
                        market_data=snapshot,
                        evaluation_time=event_time,
                    )
                except Exception as reset_error:
                    reset_failures.append((stealth_order_id, reset_error))

        if reset_failures:
            for failed_order_id, reset_error in reset_failures:
                logger.error(
                    "Continuous-condition stale invalidation failed for "
                    "%s: %s",
                    failed_order_id,
                    reset_error,
                    exc_info=(
                        type(reset_error),
                        reset_error,
                        reset_error.__traceback__,
                    ),
                )
            first_order_id, first_error = reset_failures[0]
            self._latch_continuity_failure(
                first_error,
                context=f"stale market invalidation for {first_order_id}",
            )
            raise first_error

    @staticmethod
    def _market_continuity_reason(
        boundary: MarketContinuityBoundary,
        product_id: str,
    ) -> str:
        """Describe exact and unknown evidence without conflating them."""

        details = []
        discarded_count = dict(boundary.discarded_event_counts).get(product_id)
        if discarded_count:
            details.append(
                f"{discarded_count} {product_id} market events unavailable"
            )
        if boundary.aggregate_blind_interval_count:
            gap_seconds = boundary.max_aggregate_blind_seconds
            details.append(
                f"{boundary.aggregate_blind_interval_count} aggregate public "
                "feed blind interval(s), longest "
                f"{gap_seconds:.3f}s; missing event count unknown"
            )
        if (
            MarketContinuityCause.PUBLIC_FEED_CONTINUITY_OBSERVER_FAILURE
            in boundary.causes
        ):
            details.append(
                "public-feed continuity observation failed; missing event "
                "count unknown"
            )
        if (
            MarketContinuityCause.PUBLIC_TICKER_STRUCTURE_INVALID
            in boundary.causes
        ):
            details.append(
                "public ticker structure was unattributable; missing event "
                "count unknown"
            )
        if not details:
            details.append(
                "continuity unprovable: "
                + ", ".join(cause.value for cause in boundary.causes)
            )
        return "Ordered market-event continuity reset (" + "; ".join(details) + ")"

    def _handle_market_event(self, event: MarketEvent) -> None:
        if not self._decisions_ready.is_set():
            return

        snapshot = dict(event.payload or {})
        boundary = event.continuity_boundary
        if boundary is not None:
            reset_failures = []
            for reset_product_id in boundary.affected_product_ids:
                if not self._decisions_ready.is_set():
                    return
                for stealth_order_id in (
                    self.stealth_manager.snapshot_active_stealth_orders(
                        reset_product_id
                    )
                ):
                    if not self._decisions_ready.is_set():
                        return
                    with self._get_order_action_lock(stealth_order_id):
                        if not self._decisions_ready.is_set():
                            return
                        order = self.stealth_manager.in_memory_orders.get(
                            stealth_order_id,
                            {},
                        )
                        if order.get("status") not in {
                            StealthOrderStatus.HIDDEN.value,
                            StealthOrderStatus.PENDING.value,
                        }:
                            continue
                        try:
                            self.stealth_manager.reset_continuous_condition(
                                stealth_order_id,
                                reason=self._market_continuity_reason(
                                    boundary,
                                    reset_product_id,
                                ),
                                market_data={
                                    "source": boundary.causes[0].value,
                                    "time": snapshot.get("time"),
                                },
                                evaluation_time=snapshot.get("time"),
                            )
                        except Exception as reset_error:
                            reset_failures.append(
                                (stealth_order_id, reset_error)
                            )
            if reset_failures:
                for failed_order_id, reset_error in reset_failures:
                    logger.error(
                        "Continuous-condition reset failed for %s at an "
                        "ordered market continuity boundary: %s",
                        failed_order_id,
                        reset_error,
                        exc_info=(
                            type(reset_error),
                            reset_error,
                            reset_error.__traceback__,
                        ),
                    )
                first_order_id, first_error = reset_failures[0]
                self._latch_continuity_failure(
                    first_error,
                    context=(
                        "market-event continuity reset for "
                        f"{first_order_id}"
                    ),
                )
                # The retained snapshot must not start/confirm a hold after a
                # continuity boundary failed to persist for any affected SID.
                raise first_error
        if event.mode == MarketEventMode.STALE_INVALIDATION:
            self._handle_stale_market_invalidation(event, snapshot)
            return
        if not event.contains_market_snapshot:
            return

        event_time = StealthOrderManager._parse_runtime_datetime(
            snapshot.get("time")
        )
        reset_failure: Optional[Exception] = None
        for stealth_order_id in self.stealth_manager.snapshot_active_stealth_orders(
            event.product_id
        ):
            if not self._decisions_ready.is_set():
                break
            with self._get_order_action_lock(stealth_order_id):
                if not self._decisions_ready.is_set():
                    break
                order = self.stealth_manager.in_memory_orders.get(
                    stealth_order_id
                )
                if not self._condition_uses_market_event(order):
                    continue
                try:
                    self._evaluate_scheduled_order_locked(
                        stealth_order_id,
                        market_data=snapshot,
                        evaluation_time=event_time,
                        allow_committed_reveal=False,
                    )
                except Exception as error:
                    # One malformed order must not suppress the same websocket
                    # event for every other local order on the product. For a
                    # continuous hold, however, the failed evaluation consumed
                    # an ordered observation without proving truth. Restart
                    # that order's hold while the same SID ownership is held.
                    self._handle_scheduler_error(error, event)
                    order_after_error = (
                        self.stealth_manager.in_memory_orders.get(
                            stealth_order_id,
                            {},
                        )
                    )
                    if (
                        order_after_error.get("reveal_condition_type")
                        in self._CONTINUOUS_MARKET_CONDITION_TYPES
                        and order_after_error.get("status")
                        in {
                            StealthOrderStatus.HIDDEN.value,
                            StealthOrderStatus.PENDING.value,
                        }
                    ):
                        try:
                            self.stealth_manager.reset_continuous_condition(
                                stealth_order_id,
                                reason=(
                                    "Continuous condition evaluation failed "
                                    "for ordered market event: "
                                    f"{type(error).__name__}: {error}"
                                ),
                                market_data=snapshot,
                                evaluation_time=event_time,
                            )
                        except Exception as reset_error:
                            # Preserve peer isolation, then latch after every
                            # same-product order consumes this boundary.
                            if reset_failure is None:
                                reset_failure = reset_error

        if reset_failure is not None:
            self._latch_continuity_failure(
                reset_failure,
                context="continuous-condition evaluation recovery",
            )
            raise reset_failure

    def _latch_continuity_failure(
        self,
        error: Exception,
        *,
        context: str,
    ) -> None:
        """Make an unpersisted continuity boundary terminal until restart."""

        self._decisions_ready.clear()
        # stop() is safe on the scheduler worker itself; it marks the scheduler
        # terminal and skips a self-join. Restart/reconciliation must rebuild
        # authoritative state before ordered evidence can be trusted again.
        self.scheduler.stop(join_timeout=0)
        self._fail_closed_scheduler(
            f"{context} failed with {type(error).__name__}: {error}"
        )

    @classmethod
    def _condition_uses_market_event(
        cls,
        order: Optional[Dict[str, Any]],
    ) -> bool:
        """Return whether this condition belongs on the ordered ticker lane.

        Price/spread continuity must consume every ordered ticker.  A fixed
        (non-jittered) time delay may also use a ticker to observe that its
        stable deadline has passed.  Mutable volume/ratio/composite evaluators
        and jittered time conditions stay exclusively on the retained
        compatibility cadence; calling them from both lanes would change their
        pre-existing stateful semantics.
        """

        if not order or order.get("status") not in {
            StealthOrderStatus.HIDDEN.value,
            StealthOrderStatus.PENDING.value,
        }:
            return False
        if float(order.get("remaining_size", 0) or 0) <= 0:
            return False

        condition_type = str(
            order.get("reveal_condition_type")
            or RevealConditionType.TIME_DELAY.value
        ).lower()
        if condition_type in cls._CONTINUOUS_MARKET_CONDITION_TYPES:
            return True
        if condition_type != RevealConditionType.TIME_DELAY.value:
            return False

        deadline = get_evaluator(condition_type).resolve_stable_deadline(
            order.get("reveal_condition_json") or {},
            order,
        )
        return deadline.supported

    def _handle_deadline_wake(self, wake: DeadlineWake) -> None:
        if not self._decisions_ready.is_set():
            return

        # ``take_due`` captures both lanes before dispatching them.  A market
        # event from that same batch can invalidate/rebuild this logical wake,
        # so generation ownership must be checked again at callback time.
        if wake.purpose == StealthWakePurpose.ANCHOR_REPRICE:
            # The ticker path can claim the same due wake directly while this
            # callback is waiting to run.  Hold the handoff lock across the
            # scheduler CAS and marker publication so there is no observable
            # gap between owning the wake and making it available to a ticker.
            with self._anchor_due_lock:
                claimed_generation = self.scheduler.claim_deadline_wake(wake)
                if claimed_generation is None:
                    return
                self._anchor_due_generations[
                    wake.stealth_order_id
                ] = (claimed_generation, wake.deadline_monotonic)
            return

        with self._get_order_action_lock(wake.stealth_order_id):
            if not self._decisions_ready.is_set():
                return
            if self.scheduler.current_generation(
                wake.stealth_order_id,
                wake.purpose,
            ) != wake.generation:
                return

            if wake.purpose == StealthWakePurpose.CONDITION_HOLD:
                # A timer proves only that elapsed time passed; it cannot prove
                # the price/spread stayed true. Leave the order PENDING and let
                # the next ordered websocket snapshot confirm or reset it.
                return

            try:
                self._evaluate_scheduled_order_locked(
                    wake.stealth_order_id,
                    allow_committed_reveal=(
                        wake.purpose == StealthWakePurpose.ADMISSION_RETRY
                    ),
                )
            finally:
                # The consumed wake and its replacement are one per-SID
                # ownership transaction. A concurrent persisted update cannot
                # publish a newer schedule and then be overwritten here.
                if (
                    self._decisions_ready.is_set()
                    and self.scheduler.current_generation(
                        wake.stealth_order_id,
                        wake.purpose,
                    )
                    == wake.generation
                ):
                    self._schedule_condition_wake(
                        wake.stealth_order_id,
                        minimum_delay=self._OVERDUE_DEADLINE_RETRY_SECONDS,
                    )

    def _handle_scheduler_error(
        self,
        error: Exception,
        item: SchedulerItem,
    ) -> None:
        logger.error(
            "Stealth scheduler item failed (%s): %s",
            type(item).__name__,
            error,
            exc_info=(type(error), error, error.__traceback__),
        )

    def _handle_scheduler_fatal(self, error: Exception) -> None:
        """Autonomously pause if the sole decision worker exits."""

        self._decisions_ready.clear()
        self._fail_closed_scheduler(
            f"decision worker exited with {type(error).__name__}: {error}"
        )

    def _fail_closed_scheduler(self, reason: str) -> None:
        """Keep a terminal decision-worker failure fail-closed.

        The first report owns the diagnostic log. Later rejected publications
        remain supervisory evidence: if an operator resumed the runtime while
        the terminal scheduler is still dead, pause it again without flooding
        the same failure log.
        """

        if not self.running or self._shutdown_event.is_set():
            return
        self._decisions_ready.clear()
        # A failed authoritative schedule cannot coexist safely with continued
        # condition/admission callbacks. Terminally stop the sole worker; a
        # restart plus hydration/reconciliation is the recovery boundary.
        self.scheduler.stop(join_timeout=0)
        with self._scheduler_failure_lock:
            first_report = not self._scheduler_failure_reported
            if first_report:
                self._scheduler_failure_reported = True

        if first_report:
            worker_error = self.scheduler.worker_error
            logger.error(
                "Stealth decision scheduler failed; pausing originating work: "
                "%s (worker_error=%r)",
                reason,
                worker_error,
            )

        controller = get_runtime_controller()
        if first_report or controller.is_admitting():
            controller.request_pause()
    
    def reconcile_stealth_orders_periodically(self, interval_seconds: int = 30) -> None:
        """Periodically load stealth orders from database and sync with memory.
        
        Runs in daemon thread, loops forever. Ensures that orders created
        externally (via other clients or processes) are loaded and tracked.
        
        Args:
            interval_seconds: Sleep duration between syncs (default 30).
            
        Returns:
            None (infinite loop)
        """
        while self.running:
            try:
                self._reconcile_stealth_orders(force_log=False)
            except Exception as e:
                logger.error(f"Stealth order reconciliation error: {e}")

            # Interruptible sleep: stop() wakes us immediately rather
            # than waiting out the full reconciliation interval.
            if self._shutdown_event.wait(timeout=interval_seconds):
                break
    
    def _reconcile_stealth_orders(self, force_log: bool = False) -> bool:
        """Load active stealth orders from database and merge with in-memory state.
        
        Args:
            force_log: Whether to log reconciliation events
            
        Returns:
            True if state changed, False if already in sync
        """
        if force_log:
            logger.info("Stealth order reconciliation started")
        
        try:
            # Load all active orders from database
            loaded_count = 0
            changed = False
            # Get current in-memory order IDs
            with self.stealth_manager._get_orders_cache_lock():
                current_ids = set(
                    self.stealth_manager.in_memory_orders.keys()
                )
            
            # Query manager-owned persistence for active orders.
            try:
                db_ids = set(
                    self.stealth_manager.list_persisted_active_order_ids()
                )

                # Find new orders in database that aren't in memory
                new_ids = db_ids - current_ids

                if new_ids:
                    logger.info(
                        f"Found {len(new_ids)} new stealth orders in database"
                    )

                    # Load each new order from database
                    for order_id in new_ids:
                        try:
                            # Use the manager's canonical lazy-load path;
                            # it inserts under the creation lock and emits
                            # the one order-schedule invalidation callback.
                            order_data = self.stealth_manager._get_stealth_order(
                                order_id
                            )
                            if order_data:
                                loaded_count += 1
                                changed = True
                        except Exception as e:
                            logger.error(f"Failed to load order {order_id}: {e}")

                if force_log or changed:
                    logger.info(
                        f"Stealth order reconciliation complete - "
                        f"database: {len(db_ids)}, memory: "
                        f"{len(self.stealth_manager.in_memory_orders)}, "
                        f"loaded: {loaded_count}"
                    )

                return changed

            except Exception as e:
                logger.error(f"Database query failed during reconciliation: {e}")
                return changed
            
        except Exception as e:
            logger.error(f"Reconciliation error: {e}")
            return False

    @staticmethod
    def _build_ticker_market_snapshot(
        trading_product_id: str,
        ticker_data: Dict[str, Any],
        *,
        event_time: Optional[Any] = None,
    ) -> MarketData:
        """Normalize one Coinbase ticker without mutating shared state."""

        normalized_event_time = StealthOrderManager._parse_runtime_datetime(
            event_time
        ) or StealthOrderManager._parse_runtime_datetime(
            ticker_data.get("time")
        ) or datetime.utcnow()
        price = max(
            safe_finite_float(ticker_data.get("price"), 0.0),
            0.0,
        )
        bid = max(
            safe_finite_float(ticker_data.get("best_bid"), 0.0),
            0.0,
        )
        ask = max(
            safe_finite_float(ticker_data.get("best_ask"), 0.0),
            0.0,
        )
        if (
            bid > 0
            and ask > 0
            and safe_bid_ask_spread(bid, ask) is None
        ):
            # The compatibility entrypoint may be called without the public
            # component's authoritative admission. Neither side of a crossed
            # pair can be trusted independently, so preserve the established
            # unavailable sentinel instead of guessing which side is wrong.
            bid = 0.0
            ask = 0.0
        volume_24_h = max(
            safe_finite_float(ticker_data.get("volume_24_h"), 0.0),
            0.0,
        )
        return {
            "product_id": trading_product_id,
            "price": price,
            "bid": bid,
            "ask": ask,
            "volume_1m": volume_24_h / 1440,
            "time": normalized_event_time,
            "source": "ticker",
        }

    def rehide_stealth_order(self, stealth_order_id: str) -> bool:
        """Serialize an already-admitted rehide with other order mutations.

        Application admission is owned by :class:`core.execution_core.ExecutionCore`.
        Keeping the per-order lock and readiness checks here preserves lifecycle
        ownership without registering the same command twice.
        """
        if not self._decisions_ready.is_set():
            raise RuntimeError("Stealth decisions are not active; await startup reconciliation")
        with self._get_order_action_lock(stealth_order_id):
            # Acquiring the order lock may wait behind a fill or shutdown.
            if not self._decisions_ready.is_set():
                raise RuntimeError("Stealth decisions are not active")
            return self.stealth_manager.rehide_revealed_order(stealth_order_id)

    def reprice_stealth_order_now(self, stealth_order_id: str) -> int:
        """Run one operator-requested anchor reprice and rebuild its deadline."""

        if not self._decisions_ready.is_set():
            raise RuntimeError(
                "Stealth decisions are not active; startup reconciliation "
                "must complete before manual repricing"
            )
        if not self._public_market_feed_available.is_set():
            raise RuntimeError(
                "Anchor repricing requires a fresh public market feed"
            )

        with self._get_order_action_lock(stealth_order_id):
            order = self.stealth_manager.in_memory_orders.get(stealth_order_id)
            if not order:
                raise KeyError(f"Stealth order not found: {stealth_order_id}")

            policy = RepricingPolicy.from_dict(
                order.get("anchor_repricing_policy_json")
            )
            if not policy.enabled:
                raise ValueError("Anchor repricing is not enabled for this order")

            active_statuses = {
                StealthOrderStatus.HIDDEN.value,
                StealthOrderStatus.PENDING.value,
                StealthOrderStatus.TRIGGERED.value,
                StealthOrderStatus.REVEALED.value,
            }
            if order.get("status") not in active_statuses:
                raise ValueError(
                    f"Order status {order.get('status')} is not repriceable"
                )

            state = self.stealth_manager._normalize_anchor_repricing_state(
                order.get("anchor_repricing_state_json")
            )
            state.pop("next_reprice_at", None)
            order["anchor_repricing_state_json"] = state

            try:
                return int(
                    self.stealth_manager.process_anchor_repricing_for_product(
                        order.get("product_id", ""),
                        stealth_order_ids=(stealth_order_id,),
                    )
                    or 0
                )
            finally:
                self._schedule_anchor_wake(
                    stealth_order_id,
                    minimum_delay=self._OVERDUE_DEADLINE_RETRY_SECONDS,
                )

    def move_revealed_stealth_order(
        self,
        stealth_order_id: str,
        new_limit_price: float,
        *,
        new_target_movement: Optional[float] = None,
        new_target_movement_type: Optional[str] = None,
        reason: Optional[StealthMoveReason] = None,
        notes: Optional[str] = None,
    ) -> Tuple[StealthMovePlan, StealthMoveResult]:
        """Build and execute one already-admitted manual move.

        The manager remains the lifecycle owner. This explicit bridge method
        prevents operator transports from reaching through the bridge to call
        manager mutation methods directly.
        """

        plan = self.stealth_manager.build_stealth_move_plan(
            stealth_order_id,
            new_limit_price,
            new_target_movement=new_target_movement,
            new_target_movement_type=new_target_movement_type,
            reason=reason,
            notes=notes,
        )
        return plan, self.stealth_manager.execute_stealth_move(plan)

    def update_price_condition(
        self,
        stealth_order_id: str,
        *,
        price_threshold: float,
        hold_duration_seconds: Optional[int] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Serialize a root strategy edit across affected execution units."""

        affected_snapshot = getattr(
            self.stealth_manager,
            "strategy_condition_order_ids",
            None,
        )
        affected_ids = (
            affected_snapshot(stealth_order_id)
            if callable(affected_snapshot)
            else ()
        )
        if not isinstance(affected_ids, (list, tuple, set)) or not affected_ids:
            affected_ids = (str(stealth_order_id),)
        locked_ids = {str(affected_id) for affected_id in affected_ids}
        while True:
            # This is the only multi-order action-lock acquisition. Sorting
            # makes the order deterministic if two operator edits race on the
            # same root. Child creation takes its new-SID action lock before
            # the manager creation lock, so retain that order here. Once the
            # creation lock is held, retry if a child appeared between the
            # optimistic snapshot and lock acquisition.
            retry_ids: Optional[set[str]] = None
            with ExitStack() as locks:
                for affected_id in sorted(locked_ids):
                    locks.enter_context(
                        self._get_order_action_lock(affected_id)
                    )
                with self.stealth_manager._get_creation_lock():
                    current_ids = (
                        affected_snapshot(stealth_order_id)
                        if callable(affected_snapshot)
                        else tuple(locked_ids)
                    )
                    current_ids = {
                        str(affected_id) for affected_id in current_ids
                    }
                    if not current_ids.issubset(locked_ids):
                        retry_ids = locked_ids | current_ids
                    else:
                        updated = self.stealth_manager.update_price_condition(
                            stealth_order_id,
                            price_threshold=price_threshold,
                            hold_duration_seconds=hold_duration_seconds,
                        )
                        if not updated:
                            if (
                                self.stealth_manager.snapshot_stealth_order(
                                    stealth_order_id
                                )
                                is None
                            ):
                                raise KeyError(
                                    "Stealth order not found: "
                                    f"{stealth_order_id}"
                                )
                            raise ValueError(
                                "Price condition was not found or is not "
                                f"editable: {stealth_order_id}"
                            )
                        conditions: Dict[str, Dict[str, Any]] = {}
                        for affected_id in sorted(current_ids or locked_ids):
                            order = (
                                self.stealth_manager.snapshot_stealth_order(
                                    affected_id
                                )
                            )
                            if order is None:
                                continue
                            conditions[affected_id] = dict(
                                order.get("reveal_condition_json") or {}
                            )
                        return conditions
            if retry_ids is not None:
                locked_ids = retry_ids

    def update_root_target_movement(
        self,
        stealth_order_id: str,
        *,
        target_movement: float,
        target_movement_type: TargetMovementType,
    ) -> Dict[str, Any]:
        """Serialize one root-owned target edit with lifecycle mutations."""

        with self._get_order_action_lock(stealth_order_id):
            return self.stealth_manager.update_root_target_movement(
                stealth_order_id,
                target_movement=target_movement,
                target_movement_type=target_movement_type,
            )

    def update_root_replacement_limit(
        self,
        stealth_order_id: str,
        *,
        max_order_replacements: int,
    ) -> Dict[str, Any]:
        """Serialize one root-owned replacement-ceiling edit."""

        with self._get_order_action_lock(stealth_order_id):
            return self.stealth_manager.update_root_replacement_limit(
                stealth_order_id,
                max_order_replacements=max_order_replacements,
            )

    def publish_ticker_update(
        self,
        product_id: str,
        ticker_data: Dict[str, Any],
        *,
        event_time: Optional[Any] = None,
    ) -> TickerPublicationDisposition:
        """
        Publish one ordered websocket snapshot to the decision scheduler.
        
        Cache replacement happens before queue publication, so deadline wakes
        always see at least this snapshot.  The FIFO retains the event itself
        for continuous-hold semantics; repeated product ticks are not silently
        coalesced.
        
        Args:
            product_id: Product that was updated (may be ticker product like BTC-USD)
            ticker_data: Latest ticker data from Coinbase
        """
        # Convert ticker product to trading product if necessary
        trading_product_id = self._trading_product_resolver(product_id)
        
        market_data = self._build_ticker_market_snapshot(
            trading_product_id,
            ticker_data,
            event_time=event_time,
        )

        event_time_utc = market_data["time"]
        with self._market_event_time_lock:
            previous_event_time = self._last_market_event_time.get(
                trading_product_id
            )
            stale_event = (
                previous_event_time is not None
                and event_time_utc < previous_event_time
            )
            if not stale_event:
                self._last_market_event_time[trading_product_id] = (
                    event_time_utc
                )

            if stale_event:
                # The timestamp decision, cache replacement, and FIFO append
                # are one publication transaction.  Otherwise two direct
                # producers can both pass the timestamp check and then append
                # in the opposite order.
                try:
                    self.scheduler.publish_market_event(
                        trading_product_id,
                        dict(market_data),
                        mode=MarketEventMode.STALE_INVALIDATION,
                    )
                except MarketEventQueueFullError as error:
                    stale_loss_boundary = MarketContinuityBoundary.exact_loss(
                        MarketContinuityCause.STEALTH_MARKET_QUEUE_LOSS,
                        {trading_product_id: 1},
                    )
                    discarded = (
                        self.scheduler.replace_pending_market_events_for_recovery(
                            trading_product_id,
                            dict(market_data),
                            incoming_boundary=stale_loss_boundary,
                            contains_market_snapshot=False,
                        )
                    )
                    logger.error(
                        "Stealth market-event FIFO overflow while publishing "
                        "stale invalidation for %s; discarded %d queued "
                        "events: %s",
                        trading_product_id,
                        len(discarded),
                        error,
                    )
                except SchedulerStoppedError:
                    if self.running:
                        self._fail_closed_scheduler(
                            "stale ticker publication rejected for "
                            f"{trading_product_id}"
                        )
                logger.debug(
                    "Queued out-of-order ticker as invalidation evidence for "
                    "%s: event_time=%s, last_event_time=%s",
                    trading_product_id,
                    event_time_utc.isoformat(),
                    previous_event_time.isoformat(),
                )
                return TickerPublicationDisposition.STALE_INVALIDATION

            self._update_market_cache(trading_product_id, market_data)
            try:
                self.scheduler.publish_market_event(
                    trading_product_id,
                    dict(market_data),
                )
            except MarketEventQueueFullError as error:
                # Explicit recovery favors the newest snapshot.  Clearing the
                # queued backlog is observable (count logged), and the replacement
                # event resets continuous holds in FIFO order on the decision
                # thread before it is evaluated as a fresh starting point.
                recovery_snapshot = dict(market_data)
                discarded = (
                    self.scheduler.replace_pending_market_events_for_recovery(
                        trading_product_id,
                        recovery_snapshot,
                    )
                )
                logger.error(
                    "Stealth market-event FIFO overflow for %s; discarded %d "
                    "queued events and enqueued a continuity reset: %s",
                    trading_product_id,
                    len(discarded),
                    error,
                )
            except SchedulerStoppedError:
                if self.running:
                    self._fail_closed_scheduler(
                        "ticker publication rejected for "
                        f"{trading_product_id}"
                    )
        return TickerPublicationDisposition.ACCEPTED

    def publish_market_continuity_boundary(
        self,
        boundary: MarketContinuityBoundary,
        *,
        event_time: Optional[Any] = None,
    ) -> Tuple[str, ...]:
        """Publish one typed fail-closed boundary through the ordered FIFO."""

        if not isinstance(boundary, MarketContinuityBoundary):
            raise TypeError("boundary must be a MarketContinuityBoundary")

        resolved_product_ids = []
        product_mapping = {}
        for product_id in boundary.affected_product_ids:
            trading_product_id = self._trading_product_resolver(product_id)
            product_mapping[product_id] = trading_product_id
            if trading_product_id not in resolved_product_ids:
                resolved_product_ids.append(trading_product_id)

        resolved_counts: Dict[str, int] = {}
        for product_id, count in boundary.discarded_event_counts:
            trading_product_id = product_mapping[product_id]
            resolved_counts[trading_product_id] = (
                resolved_counts.get(trading_product_id, 0) + count
            )
        resolved_boundary = MarketContinuityBoundary(
            causes=boundary.causes,
            affected_product_ids=tuple(resolved_product_ids),
            discarded_event_counts=tuple(resolved_counts.items()),
            aggregate_blind_interval_count=(
                boundary.aggregate_blind_interval_count
            ),
            max_aggregate_blind_seconds=(
                boundary.max_aggregate_blind_seconds
            ),
        )
        primary_product_id = resolved_boundary.affected_product_ids[0]
        marker = {
            "product_id": primary_product_id,
            "price": 0.0,
            "bid": 0.0,
            "ask": 0.0,
            "volume_1m": 0.0,
            "time": (
                StealthOrderManager._parse_runtime_datetime(event_time)
                or datetime.utcnow()
            ),
            "source": resolved_boundary.causes[0].value,
        }
        try:
            self.scheduler.publish_market_continuity_boundary(
                resolved_boundary,
                marker,
            )
        except MarketEventQueueFullError as error:
            discarded = self.scheduler.replace_pending_market_events_for_recovery(
                primary_product_id,
                marker,
                incoming_boundary=resolved_boundary,
                contains_market_snapshot=False,
            )
            logger.error(
                "Stealth market-event FIFO overflow while publishing an "
                "upstream continuity boundary for %s; discarded %d queued "
                "events: %s",
                primary_product_id,
                len(discarded),
                error,
            )
        except SchedulerStoppedError:
            if self.running:
                self._fail_closed_scheduler(
                    "continuity-boundary publication rejected for "
                    f"{primary_product_id}"
                )
        return tuple(resolved_product_ids)

    def process_due_anchor_repricing(
        self,
        product_id: str,
        ticker_data: Dict[str, Any],
        *,
        event_time: Optional[Any] = None,
        received_monotonic: Optional[float] = None,
    ) -> int:
        """Process anchor deadlines only in response to a live ticker.

        The scheduler worker marks logical orders due without performing REST
        or database work.  This method is called later in the existing ticker
        path, scopes each manager invocation to one ``stealth_order_id``, and
        always rebuilds that order's disposable anchor deadline afterward.
        """

        # The startup barrier is authoritative inside the bridge, not merely
        # an assumption about main.py ordering. Pre-activation heap entries
        # must remain untouched until reconciliation and strict scheduling
        # validation have completed.
        if not self._decisions_ready.is_set():
            return 0
        if not self._public_market_feed_available.is_set():
            return 0

        receipt_monotonic = (
            time.monotonic()
            if received_monotonic is None
            else float(received_monotonic)
        )
        if not math.isfinite(receipt_monotonic):
            raise ValueError("received_monotonic must be a finite number")

        # A due anchor can originate a cancel-to-hidden rearm. Keep its handoff
        # marker intact while paused/draining so the first live ticker after
        # resume can process it; do not cancel a resting order while exchange
        # action admission is closed.
        controller = get_runtime_controller()
        if not controller.is_admitting():
            return 0

        trading_product_id = self._trading_product_resolver(product_id)
        market_data = self._build_ticker_market_snapshot(
            trading_product_id,
            ticker_data,
            event_time=event_time,
        )

        with self._market_event_time_lock:
            latest_event_time = self._last_market_event_time.get(
                trading_product_id
            )
        if (
            latest_event_time is not None
            and market_data["time"] < latest_event_time
        ):
            return 0

        # A live ticker is itself allowed to claim a due anchor deadline from
        # the central heap.  This covers the exact interval after the scheduler
        # worker captured a wake but before its callback published the handoff
        # marker; it does not create a second timer or evaluate wall-clock work
        # independently of the scheduler.
        active_product_order_ids = tuple(
            self.stealth_manager.snapshot_active_stealth_orders(
                trading_product_id
            )
        )

        with self._anchor_due_lock:
            for stealth_order_id in active_product_order_ids:
                if not controller.is_admitting():
                    break
                if stealth_order_id in self._anchor_due_generations:
                    continue
                try:
                    claimed_generation = self.scheduler.claim_due_deadline(
                        stealth_order_id,
                        StealthWakePurpose.ANCHOR_REPRICE,
                        now=receipt_monotonic,
                    )
                except SchedulerStoppedError:
                    return 0
                if claimed_generation is not None:
                    self._anchor_due_generations[
                        stealth_order_id
                    ] = (claimed_generation, receipt_monotonic)

            due_order_ids = sorted(
                stealth_order_id
                for stealth_order_id, (
                    _generation,
                    deadline_monotonic,
                ) in (
                    self._anchor_due_generations.items()
                )
                if (
                    self.stealth_manager.in_memory_orders.get(
                        stealth_order_id,
                        {},
                    ).get("product_id")
                    == trading_product_id
                    and receipt_monotonic >= deadline_monotonic
                )
            )

        processed = 0
        for stealth_order_id in due_order_ids:
            if (
                not self._decisions_ready.is_set()
                or not controller.is_admitting()
            ):
                break

            # Consume only this SID's marker. Every later SID remains in the
            # handoff map if admission closes during this action.
            with self._anchor_due_lock:
                handoff = self._anchor_due_generations.get(stealth_order_id)
                if handoff is None:
                    continue
                generation, deadline_monotonic = handoff
                order = self.stealth_manager.in_memory_orders.get(
                    stealth_order_id,
                    {},
                )
                if (
                    order.get("product_id") != trading_product_id
                    or receipt_monotonic < deadline_monotonic
                ):
                    continue
                if (
                    not self._decisions_ready.is_set()
                    or not controller.is_admitting()
                ):
                    break
                self._anchor_due_generations.pop(stealth_order_id, None)

            # Readiness/admission can change immediately after the marker is
            # removed. Before the generation CAS, restoring the exact marker
            # is safe if no newer authoritative schedule superseded it.
            if (
                not self._decisions_ready.is_set()
                or not controller.is_admitting()
            ):
                with self._anchor_due_lock:
                    if (
                        stealth_order_id not in self._anchor_due_generations
                        and self.scheduler.current_generation(
                            stealth_order_id,
                            StealthWakePurpose.ANCHOR_REPRICE,
                        )
                        == generation
                    ):
                        self._anchor_due_generations[
                            stealth_order_id
                        ] = handoff
                break

            try:
                claimed_generation = self.scheduler.invalidate_deadline(
                    stealth_order_id,
                    StealthWakePurpose.ANCHOR_REPRICE,
                    expected_generation=generation,
                )
            except SchedulerStoppedError:
                with self._anchor_due_lock:
                    if (
                        stealth_order_id not in self._anchor_due_generations
                        and self.scheduler.current_generation(
                            stealth_order_id,
                            StealthWakePurpose.ANCHOR_REPRICE,
                        )
                        == generation
                    ):
                        self._anchor_due_generations[
                            stealth_order_id
                        ] = handoff
                return processed
            if claimed_generation is None:
                # A newer authoritative schedule revoked this due marker
                # after it was copied from the handoff map.
                continue

            # The CAS consumed the handoff generation. If admission closes at
            # this boundary, restore an overdue heap wake rather than losing
            # the logical action.
            if (
                not self._decisions_ready.is_set()
                or not controller.is_admitting()
            ):
                if not self._decisions_ready.is_set():
                    with self._anchor_due_lock:
                        if (
                            stealth_order_id
                            not in self._anchor_due_generations
                            and self.scheduler.current_generation(
                                stealth_order_id,
                                StealthWakePurpose.ANCHOR_REPRICE,
                            )
                            == claimed_generation
                        ):
                            self._anchor_due_generations[
                                stealth_order_id
                            ] = (
                                claimed_generation,
                                deadline_monotonic,
                            )
                else:
                    self._schedule_anchor_wake(
                        stealth_order_id,
                        minimum_delay=0.0,
                    )
                break

            action_started = False
            admission_deferred = False
            readiness_deferred = False
            try:
                with self._get_order_action_lock(stealth_order_id):
                    if not self._decisions_ready.is_set():
                        readiness_deferred = True
                    elif not controller.is_admitting():
                        admission_deferred = True
                    else:
                        try:
                            # Admission and in-flight registration are one
                            # state-lock boundary. Pause either wins first, or
                            # this action is already tracked before pause.
                            with controller.track_admitted_inflight(
                                INFLIGHT_REST_PLACE
                            ):
                                if not self._decisions_ready.is_set():
                                    readiness_deferred = True
                                else:
                                    action_started = True
                                    processed += int(
                                        self.stealth_manager.process_anchor_repricing_for_product(
                                            trading_product_id,
                                            stealth_order_ids=(stealth_order_id,),
                                            market_data=market_data,
                                        )
                                        or 0
                                    )
                        except EngineNotAdmittingError:
                            admission_deferred = True
            except Exception:
                logger.exception(
                    "Anchor repricing failed for %s on live ticker %s",
                    stealth_order_id,
                    trading_product_id,
                )
            finally:
                if action_started:
                    self._schedule_anchor_wake(
                        stealth_order_id,
                        minimum_delay=self._OVERDUE_DEADLINE_RETRY_SECONDS,
                    )
                elif readiness_deferred:
                    with self._anchor_due_lock:
                        if (
                            stealth_order_id
                            not in self._anchor_due_generations
                            and self.scheduler.current_generation(
                                stealth_order_id,
                                StealthWakePurpose.ANCHOR_REPRICE,
                            )
                            == claimed_generation
                        ):
                            self._anchor_due_generations[
                                stealth_order_id
                            ] = (
                                claimed_generation,
                                deadline_monotonic,
                            )
                elif admission_deferred:
                    self._schedule_anchor_wake(
                        stealth_order_id,
                        minimum_delay=0.0,
                    )
            if readiness_deferred or admission_deferred:
                break
        return processed

    def process_ticker_update(
        self,
        product_id: str,
        ticker_data: Dict[str, Any],
    ) -> str:
        """Compatibility wrapper for callers using the historical method."""

        received_monotonic = time.monotonic()
        disposition = self.publish_ticker_update(product_id, ticker_data)
        if disposition == TickerPublicationDisposition.ACCEPTED:
            self.process_due_anchor_repricing(
                product_id,
                ticker_data,
                received_monotonic=received_monotonic,
            )
        return self._trading_product_resolver(product_id)
    
    def get_stealth_orders(
        self,
        status: Optional[StealthOrderStatus] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """
        Get detached stealth orders, optionally filtered by status.
        
        Args:
            status: Optional typed logical lifecycle status filter.
            
        Returns:
            Dict mapping root client_order_id to caller-owned order data.
        """
        if status is not None and not isinstance(status, StealthOrderStatus):
            raise TypeError("status must be a StealthOrderStatus or None")

        all_orders = self.stealth_manager.snapshot_stealth_orders()
        
        if status is not None:
            return {
                sid: order for sid, order in all_orders.items()
                if order.get("status") == status.value
            }
        
        return all_orders

    def get_stealth_order_projection(self) -> Dict[str, Dict[str, Any]]:
        """Return the manager-owned enriched operator read projection."""

        return self.stealth_manager.snapshot_stealth_order_projection()
    
    def create_stealth_order(
        self,
        stealth_order_id: Optional[str] = None,
        **kwargs,
    ) -> str:
        """Convenience method to create stealth order.
        
        Args:
            stealth_order_id: Optional UUID for the stealth order. If not provided, one will be generated.
            **kwargs: Additional arguments passed to stealth_manager.create_stealth_order()
            
        Returns:
            The stealth_order_id (either provided or newly generated)
        """
        order_id = (
            str(stealth_order_id)
            if stealth_order_id
            else str(uuid.uuid4())
        )
        with self._get_order_action_lock(order_id):
            return self.stealth_manager.create_stealth_order(
                stealth_order_id=order_id,
                **kwargs,
            )

    @staticmethod
    def _span_values_match(left: Any, right: Any) -> bool:
        """Compare persisted span values without hiding meaningful drift."""

        if isinstance(left, (int, float, Decimal)) and isinstance(
            right, (int, float, Decimal)
        ):
            try:
                return math.isclose(float(left), float(right), rel_tol=0.0, abs_tol=1e-12)
            except (TypeError, ValueError):
                return False
        return left == right

    def _span_existing_mismatches(self, spec, existing: Mapping[str, Any]) -> list[str]:
        """Return immutable request fields that disagree with an existing rung."""

        expected_stealth_fields = {
            "product_id": spec.product_id,
            "side": spec.side,
            "total_size": spec.total_size,
            "limit_price": spec.limit_price,
            "reveal_condition_json": spec.reveal_condition,
            "reveal_pricing_policy": spec.reveal_pricing_policy,
            "sizing_strategy_json": spec.sizing_strategy,
            "parent_order_id": spec.parent_order_id,
            "follow_up_reveal_direction": spec.follow_up_reveal_direction,
            "notes": spec.notes,
            "anchor_repricing_policy_json": spec.anchor_repricing_policy,
        }
        mismatches = [
            field_name
            for field_name, expected in expected_stealth_fields.items()
            if not self._span_values_match(existing.get(field_name), expected)
        ]

        # Strategy economics and root-only flags are canonical on order_parent,
        # not stealth_orders. Verify both durable rows before treating a retry
        # as idempotently complete.
        parent_row = self._span_parent_order_reader.get_parent_order(
            spec.client_order_id
        )
        if not parent_row:
            mismatches.append("order_parent")
            return mismatches

        is_child = spec.parent_order_id is not None
        expected_parent_fields = {
            "product_id": spec.product_id,
            "side": spec.side,
            "size": spec.total_size,
            "price": spec.limit_price,
            "parent_order_id": spec.parent_order_id,
            "target_movement": spec.target_movement,
            "target_movement_type": spec.target_movement_type,
            "max_order_replacement": 0 if is_child else spec.max_order_replacements,
            "enable_hotpoint_replication": (
                False if is_child else spec.enable_hotpoint_replication
            ),
        }
        mismatches.extend(
            f"order_parent.{field_name}"
            for field_name, expected in expected_parent_fields.items()
            if not self._span_values_match(parent_row.get(field_name), expected)
        )
        return mismatches

    def _build_stealth_order_span_plan(self, span_request: Mapping[str, Any]):
        """Build the canonical plan shared by preview and materialization."""

        from business.stealth_order_span import plan_stealth_order_span

        return plan_stealth_order_span(
            span_request,
            metadata_reader=self.stealth_manager.get_product_metadata,
        )

    def plan_stealth_order_span(
        self,
        span_request: Mapping[str, Any],
    ) -> Dict[str, Any]:
        """Return a validated deterministic span plan without writing state."""

        return self._build_stealth_order_span_plan(span_request).to_dict()

    def create_stealth_order_span(self, span_request: Mapping[str, Any]) -> Dict[str, Any]:
        """Create one validated, deterministic, resumable order span.

        The operation is intentionally non-atomic across database rows. The
        planner validates every rung first; deterministic client IDs then make
        a runtime partial failure safe to inspect and resume. All rung action
        locks are held until materialization stops so an early order cannot be
        evaluated, revealed, or cancelled midway through the batch.
        """

        plan = self._build_stealth_order_span_plan(span_request)
        results = []
        created_count = 0
        existing_count = 0
        failed_count = 0

        with ExitStack() as stack:
            for client_order_id in sorted(
                order.client_order_id for order in plan.orders
            ):
                stack.enter_context(self._get_order_action_lock(client_order_id))

            # Resolve and verify every deterministic ID before the first write.
            # This prevents a changed-payload conflict on a later rung from
            # creating an earlier missing rung. Profitability is rechecked only
            # for missing roots; already-created matching rungs remain safely
            # retryable if fee configuration changes after their creation.
            existing_ids = set()
            preflight_failure = None
            for spec in plan.orders:
                try:
                    existing = self.stealth_manager._get_stealth_order(
                        spec.client_order_id
                    )
                    if existing is not None:
                        if existing.get("status") == StealthOrderStatus.ERROR.value:
                            raise ValueError(
                                "deterministic client_order_id already exists in ERROR state"
                            )
                        mismatches = self._span_existing_mismatches(spec, existing)
                        if mismatches:
                            raise ValueError(
                                "span_id conflicts with existing order fields: "
                                + ", ".join(sorted(set(mismatches)))
                            )
                        existing_ids.add(spec.client_order_id)
                        continue

                    if spec.parent_order_id is not None or spec.target_movement <= 0:
                        continue
                    infeasible_reason = (
                        self.stealth_manager._check_target_movement_feasibility(
                            product_id=spec.product_id,
                            side=spec.side,
                            limit_price=spec.limit_price,
                            order_size=spec.total_size,
                            target_movement=spec.target_movement,
                            target_movement_type=spec.target_movement_type,
                            reveal_pricing_policy=spec.reveal_pricing_policy,
                        )
                    )
                    if infeasible_reason is not None:
                        raise ValueError(
                            f"target_movement is below the round-trip fee floor: "
                            f"{infeasible_reason}"
                        )
                except Exception as exc:
                    preflight_failure = (spec.client_order_id, str(exc))
                    break

            if preflight_failure is not None:
                failed_id, failure_message = preflight_failure
                for spec in plan.orders:
                    result = spec.to_dict()
                    if spec.client_order_id in existing_ids:
                        result["status"] = StealthSpanOrderResultStatus.EXISTING.value
                        existing_count += 1
                    elif spec.client_order_id == failed_id:
                        result["status"] = StealthSpanOrderResultStatus.FAILED.value
                        result["error"] = failure_message
                        failed_count += 1
                    else:
                        result["status"] = (
                            StealthSpanOrderResultStatus.NOT_ATTEMPTED.value
                        )
                    results.append(result)
            else:
                stopped = False
                for spec in plan.orders:
                    result = spec.to_dict()
                    if stopped:
                        result["status"] = (
                            StealthSpanOrderResultStatus.NOT_ATTEMPTED.value
                        )
                        results.append(result)
                        continue

                    if spec.client_order_id in existing_ids:
                        result["status"] = StealthSpanOrderResultStatus.EXISTING.value
                        existing_count += 1
                        results.append(result)
                        continue

                    try:
                        created_id = self.stealth_manager.create_stealth_order(
                            **spec.creation_kwargs()
                        )
                        if str(created_id) != spec.client_order_id:
                            raise RuntimeError(
                                "single-order creation returned an unexpected client_order_id"
                            )
                        result["status"] = StealthSpanOrderResultStatus.CREATED.value
                        created_count += 1
                    except Exception as exc:
                        result["status"] = StealthSpanOrderResultStatus.FAILED.value
                        result["error"] = str(exc)
                        failed_count += 1
                        stopped = True
                    results.append(result)

        if failed_count:
            aggregate_status = (
                StealthSpanResultStatus.PARTIAL
                if created_count or existing_count
                else StealthSpanResultStatus.ERROR
            )
        else:
            aggregate_status = StealthSpanResultStatus.SUCCESS

        return {
            "span_id": plan.span_id,
            "status": aggregate_status.value,
            "creation_mode": plan.creation_mode.value,
            "size_distribution": plan.size_distribution.value,
            "requested_count": len(plan.orders),
            "requested_total_size": plan.requested_total_size,
            "effective_total_size": plan.effective_total_size,
            "created_count": created_count,
            "existing_count": existing_count,
            "failed_count": failed_count,
            "orders": results,
        }

    @contextmanager
    def guard_follow_up_creation(self, original_stealth_order_id: str) -> Iterator[bool]:
        """Linearize new automation against cancellation of its source SID.

        A child already created when cancellation wins is not cancelled here.
        The source lock remains held through the originating action, not just
        a snapshot check; the existing new-SID lock still owns child creation.
        """
        with self._get_order_action_lock(original_stealth_order_id):
            original_order = self.stealth_manager._get_stealth_order(
                original_stealth_order_id
            )
            # A previously resolved managed source may have been cleared while
            # this caller waited. Missing ownership is not admission to originate.
            yield original_order is not None and not StealthOrderManager.is_operator_cancel_requested(original_order)

    def create_follow_up_stealth_order(
        self,
        terminal_follow_up_origin: TerminalFollowUpOrigin,
        follow_up_stealth_order_id: Optional[str] = None,
        **kwargs,
    ) -> Optional[TerminalFollowUpCommitResult]:
        """Serialize follow-up creation with its source cancel and new SID."""

        order_id = (
            str(follow_up_stealth_order_id)
            if follow_up_stealth_order_id
            else str(uuid.uuid4())
        )
        with self.guard_follow_up_creation(kwargs["original_stealth_order_id"]) as allowed:
            if not allowed:
                return None
            with self._get_order_action_lock(order_id):
                return self.stealth_manager.create_follow_up_stealth_order(
                    terminal_follow_up_origin=terminal_follow_up_origin,
                    follow_up_stealth_order_id=order_id,
                    **kwargs,
                )

    def sync_exchange_order_id_for_placed_order(
        self,
        placed_order_id: str,
        exchange_order_id: str,
    ) -> bool:
        """Serialize websocket exchange-ID enrichment with SID decisions."""

        order = self.stealth_manager.find_stealth_order_by_placed_order_id(
            placed_order_id
        )
        if not order:
            return False
        stealth_order_id = order.get("stealth_order_id")
        if not stealth_order_id:
            return False

        with self._get_order_action_lock(str(stealth_order_id)):
            current_order = (
                self.stealth_manager.find_stealth_order_by_placed_order_id(
                    placed_order_id
                )
            )
            if (
                not current_order
                or current_order.get("stealth_order_id") != stealth_order_id
            ):
                return False
            return self.stealth_manager.sync_exchange_order_id_for_placed_order(
                placed_order_id,
                exchange_order_id,
            )

    def update_execution(
        self,
        stealth_order_id: str,
        executed_size: float,
        order_status: str = StealthOrderStatus.EXECUTED.value,
        placement_client_order_id: Optional[str] = None,
    ) -> bool:
        """Serialize websocket terminal execution state with SID decisions."""

        with self._get_order_action_lock(stealth_order_id):
            execution_kwargs = dict(
                stealth_order_id=stealth_order_id,
                executed_size=executed_size,
                order_status=order_status,
            )
            if placement_client_order_id is not None:
                execution_kwargs["placement_client_order_id"] = (
                    placement_client_order_id
                )
            return self.stealth_manager.update_execution(**execution_kwargs)

    def consume_anchor_rearm_cancellation(
        self,
        placement_client_order_id: str,
        *,
        exchange_order_id: Optional[str] = None,
        cumulative_filled_size: float = 0.0,
        number_of_fills: int = 0,
    ) -> Optional[StealthOrderStatus]:
        """Serialize an expected rearm cancellation with SID decisions."""

        order = self.stealth_manager.find_stealth_order_by_placed_order_id(
            placement_client_order_id
        )
        if not order:
            return None
        stealth_order_id = order.get("stealth_order_id")
        if not stealth_order_id:
            return None

        with self._get_order_action_lock(str(stealth_order_id)):
            current_order = (
                self.stealth_manager.find_stealth_order_by_placed_order_id(
                    placement_client_order_id
                )
            )
            if (
                not current_order
                or current_order.get("stealth_order_id") != stealth_order_id
            ):
                return None
            try:
                return self.stealth_manager.consume_anchor_rearm_cancellation(
                    placement_client_order_id,
                    exchange_order_id=exchange_order_id,
                    cumulative_filled_size=cumulative_filled_size,
                    number_of_fills=number_of_fills,
                )
            except Exception:
                # Once a mapped cancellation may belong to a persisted rearm,
                # ordinary cancel/follow-up handling is unsafe. Pause and keep
                # the conservative current state for reconciliation.
                get_runtime_controller().request_pause()
                logger.exception(
                    "Failed consuming anchor rearm cancellation for %s",
                    placement_client_order_id,
                )
                try:
                    return StealthOrderStatus(current_order.get("status"))
                except ValueError:
                    return StealthOrderStatus.REVEALED

    def is_anchor_rearm_placement_tombstoned(
        self,
        placement_client_order_id: str,
        *,
        exchange_order_id: Optional[str] = None,
    ) -> bool:
        """Read one authenticated placement tombstone under its SID lock."""

        order = self.stealth_manager.find_stealth_order_by_placed_order_id(
            placement_client_order_id
        )
        if not order:
            return False
        stealth_order_id = order.get("stealth_order_id")
        if not stealth_order_id:
            return False

        with self._get_order_action_lock(str(stealth_order_id)):
            current_order = (
                self.stealth_manager.find_stealth_order_by_placed_order_id(
                    placement_client_order_id
                )
            )
            if (
                not current_order
                or current_order.get("stealth_order_id") != stealth_order_id
            ):
                return False
            return self.stealth_manager.is_anchor_rearm_placement_tombstoned(
                placement_client_order_id,
                exchange_order_id=exchange_order_id,
            )

    def cancel_stealth_order(
        self,
        stealth_order_id: str,
        reason: str = "User cancelled",
        cancel_exchange: bool = True,
    ) -> bool:
        """Cancel a stealth order (and, by default, its live exchange order)."""
        with self._get_order_action_lock(stealth_order_id):
            return self.stealth_manager.cancel_stealth_order(
                stealth_order_id, reason, cancel_exchange=cancel_exchange
            )

    def cancel_stealth_order_for_operator(
        self,
        stealth_order_id: str,
        reason: str = "User cancelled",
    ) -> Dict[str, Any]:
        """Return committed local cancellation truth and exposure evidence."""

        if not isinstance(stealth_order_id, str) or not stealth_order_id.strip():
            raise ValueError("A non-empty client_order_id is required")
        with self._get_order_action_lock(stealth_order_id):
            accepted = self.stealth_manager.cancel_stealth_order(
                stealth_order_id,
                reason,
            )
            order = self.stealth_manager.snapshot_stealth_order(
                stealth_order_id
            )
        pending = bool(
            order is not None
            and self.stealth_manager.has_unresolved_exchange_exposure(order)
        )
        message = (
            "Automation stopped; exchange cancellation pending confirmation."
            if accepted and pending
            else "Order cancelled; automation stopped."
            if accepted
            else (
                "Cancellation could not be completed; review the order's "
                "current state."
            )
        )
        result = {
            "client_order_id": stealth_order_id,
            "accepted": bool(accepted),
            "exchange_cancel_pending": pending,
            "order": order,
            "message": message,
        }
        if not accepted:
            result["error"] = (order or {}).get("failure_reason") or message
        return result

    def clear_all_stealth_orders(self) -> Dict[str, Any]:
        """Stop active automation, then clear only fully settled state."""

        cancelled_in_memory = 0
        cancel_failures = 0
        terminal_statuses = {
            StealthOrderStatus.CANCELLED.value,
            StealthOrderStatus.EXECUTED.value,
            StealthOrderStatus.ERROR.value,
        }
        for stealth_order_id, order in self.get_stealth_orders().items():
            if (
                order.get("status") in terminal_statuses
                and not self.stealth_manager.has_pending_exchange_cancellation(
                    order
                )
            ):
                # Quantity-only residue has no safe identity to cancel again.
                # The durable deletion guard alone may account it from exact
                # per-placement terminal reconciliation evidence.
                continue
            try:
                outcome = self.cancel_stealth_order_for_operator(
                    stealth_order_id,
                    "Clear All Orders (operator RPC)",
                )
                if outcome["accepted"]:
                    cancelled_in_memory += 1
                else:
                    cancel_failures += 1
            except Exception:
                cancel_failures += 1
                logger.exception(
                    "Clear All failed to cancel %s",
                    stealth_order_id,
                )

        result = self.stealth_manager.clear_settled_stealth_orders(
            cancel_failures=cancel_failures,
        )
        result["in_memory_cancelled"] = cancelled_in_memory
        result["in_memory_cancel_failures"] = cancel_failures
        return result
    
    # ===================== PRIVATE METHODS =====================
    
    def _update_market_cache(self, product_id: str, market_data: MarketData):
        """Update market data cache for evaluators."""
        self.stealth_manager.publish_market_data(product_id, market_data)
