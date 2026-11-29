"""OrderEngine - multithreaded event-driven order lifecycle engine.

This module coordinates Coinbase WebSocket events, thread-safe in-memory state,
and persistent order/position tracking.

Current feature set:
- Real-time user/ticker ingestion and channel queue fan-out.
- Event deduplication via rolling hash buckets (EventBridge).
- RLock-protected orderbook mutations.
- Parent-child lifecycle management with flat hierarchy semantics.
- Follow-up generation for FILLED/CANCELLED flows using target movement rules.
- Stealth order integration via StealthOrderBridge and reveal-linked fills.
- Optional lot tracking via injected post-fill hooks.
- Injected projections for orders, positions, ticker, status, and logs.

Critical ID semantics:
- Use client_order_id for all internal tracking and parent-child linkage.
- Use order_id only for exchange-facing operations and external references.

Extension points:
- websocket_hooks: add custom WebSocket message handlers without forking core loops.
- fill_event_hooks: add post-fill business integrations (risk, analytics, persistence).
- logging_flags + structured payload builders: increase observability safely.

Example: initialize and run
    >>> from core.order_engine import OrderEngine
    >>> engine = OrderEngine(
    ...     orderbook=ORDERBOOK,
    ...     parent_persistence=PARENT_PERSISTENCE,
    ...     execution_reconciliation_persistence=EXECUTION_PERSISTENCE,
    ...     hotpoint_persistence=HOTPOINT_PERSISTENCE,
    ...     event_stream_persistence=EVENT_STREAM_PERSISTENCE,
    ...     cancelled_move_persistence=CANCELLED_MOVE_PERSISTENCE,
    ...     subscription=Subscription,
    ...     api_key=API_KEY,
    ...     api_secret=API_SECRET,
    ...     order_post_only=ORDER_POST_ONLY,
    ...     websocket_thread_maximum=2,
    ...     max_workers=8,
    ... )
    >>> engine.logging_flags['order'] = True

``main.py`` owns reconciliation and readiness publication; production startup
must run through that entry point rather than calling ``run_forever`` bare.

Example: inject and register a custom fill hook
    A composition root may register ``my_fill_hook`` on its concrete fill-hook
    adapter, then pass that adapter as ``fill_event_hooks`` when constructing
    ``OrderEngine``. The engine depends only on the structural capability.

Example: resolve parent linkage
    >>> is_parent, parent_id = engine.resolve_parent_client_order_id(
    ...     client_order_id='550e8400-e29b-41d4-a716-446655440000'
    ... )
    >>> isinstance(is_parent, bool)
    True
"""

import json
import threading
import uuid
from contextlib import nullcontext
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from time import monotonic, sleep
from queue import Queue, Full, Empty
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Protocol, Tuple
from weakref import WeakValueDictionary
from coinbase.websocket import (
    WSClient,
    WSClientConnectionClosedException,
    WSUserClient,
)

from external import CoinbaseWebSocketClient

from calculation.order_movement import (
    calculate_new_order_move_from_snapshot,
    apply_calculated_position_update,
)

from core.constants import DEFAULT_MAX_ORDER_REPLACEMENT, get_local_now
from core.enums import (
    ChannelType,
    EngineState,
    ExecutionObservationSource,
    ExecutionReconciliationReason,
    EventSourceChannel,
    EventStreamType,
    FollowUpKind,
    FollowUpRevealDirection,
    OrderSide,
    OrderStatus,
    ProductType,
    StealthOrderStatus,
    TargetMovementType,
    TickerPublicationDisposition,
    TerminalFollowUpDecision,
    UserFeedPhase,
    WebSocketEventType,
)
from core.stealth_order_manager import StealthOrderManager, resolve_stealth_chain_root
from core.exceptions import (
    OrderProcessingError,
    OrderCalculationError,
    OrderCreationError,
    FollowUpOrderError,
    WebSocketMessageError,
    CoinbaseAPIError,
)
from core.runtime_controller import (
    INFLIGHT_REST_PLACE,
    EngineNotAdmittingError,
    get_runtime_controller,
)
from calculation.resolver import (
    resolve_order_size,
    resolve_order_side,
    resolve_cumulative_filled,
    resolve_remaining_size,
)
from calculation.formatter import safe_float
from bridges.event_bridge import EventBridge
from business.execution_reconciliation import ExecutionReconciler
from core.execution_ports import (
    CancelledOrderMovePersistence,
    EngineParentPersistence,
    ExecutionReconciliationPersistence,
    ExecutionProjectionSink,
    FillEventHooks,
    HotpointPersistence,
    NO_OP_EXECUTION_PROJECTION_SINK,
    NO_OP_FILL_EVENT_HOOKS,
    NO_OP_ORDER_PLACEMENT_HOOKS,
    NO_OP_STEALTH_LIFECYCLE_HOOKS,
    NO_OP_WEBSOCKET_HOOKS,
    OrderEventStreamPersistence,
    OrderPlacementHooks,
    StealthLifecycleHooks,
    TerminalFollowUpPersistence,
    WebSocketHooks,
)
from core.models import (
    AuthoritativeExecutionSummary,
    AuthoritativeFill,
    OrderExecutionObservation,
    OrderObservationMetadata,
    TerminalFollowUpCommitResult,
    TerminalFollowUpOrigin,
)
from core.user_feed_processor import (
    LIVE_USER_ORDER_REQUIRED_FIELDS as _LIVE_USER_ORDER_REQUIRED_FIELDS,
    PRIVATE_CHANNELS as _PRIVATE_CHANNELS,
    USER_BOOTSTRAP_TIMEOUT_SECONDS as _USER_BOOTSTRAP_TIMEOUT_SECONDS,
    USER_SNAPSHOT_PAGE_SIZE as _USER_SNAPSHOT_PAGE_SIZE,
    UserFeedProcessor,
    UserStreamEnvelope,
    _KeyedSerialDispatcher,
)


# Private metadata carried only through OrderEngine's bounded ticker queue.
# Coinbase places event time on the websocket message envelope, not each ticker.
_COINBASE_MESSAGE_TIMESTAMP_KEY = "_coinbase_message_timestamp"
_TICKER_CONTINUITY_RESET_COUNTS_KEY = "_ticker_continuity_reset_counts"
_TICKER_RECEIVED_MONOTONIC_KEY = "_ticker_received_monotonic"


class OrderEngineRestClient(Protocol):
    """REST capabilities consumed by the engine and its owned workers."""

    def get_transaction_summary(self, **kwargs) -> Any: ...

    def cancel_orders(self, *, order_ids: list[str]) -> Any: ...

    def limit_order_gtc(self, **kwargs) -> Any: ...

    def get_order(self, order_id: str) -> Any: ...

    def list_fills(self, **kwargs) -> Any: ...


# Market-tick persistence (optional - degrades to no-op if module fails to
# import, e.g. in DB-less smoke tests). Retained for durable market analysis.
# See business/market_tick_recorder.py.
try:
    from business.market_tick_recorder import (
        get_recorder as _get_market_tick_recorder,
        init_recorder as _init_market_tick_recorder,
    )
    MARKET_TICK_RECORDER_AVAILABLE = True
except ImportError:
    MARKET_TICK_RECORDER_AVAILABLE = False
    def _get_market_tick_recorder(): return None
    def _init_market_tick_recorder(*args, **kwargs): return None

# In-memory Fibonacci-window market metrics. Read by the dashboard at
# broadcast time; written here on every ticker tick. No DB,
# no I/O, bounded memory. Keep this hook in lock-step with
# ``business/market_metrics.py::FIBONACCI_WINDOWS_MINUTES``.
try:
    from business.market_metrics import (
        get_market_metrics_tracker as _get_market_metrics_tracker,
    )
    MARKET_METRICS_AVAILABLE = True
except ImportError:
    MARKET_METRICS_AVAILABLE = False
    def _get_market_metrics_tracker(): return None

class OrderEngine:
    """Multithreaded trading engine for Coinbase Advanced API order management.
    
    Orchestrates realtime event processing, parent-child tracking, follow-up
    creation, and optional business integrations (dashboard, lot tracking, hooks).
    
    Attributes:
        orderbook: OrderBook instance (source-of-truth for orders/positions).
        parent_persistence: Parent-row and flat-lineage persistence capability.
        subscription: Subscription config (products, channels).
        api_key: Coinbase API key for websocket authentication.
        api_secret: Coinbase API secret for websocket authentication.
        order_post_only: Dict mapping side ('BUY'/'SELL') to post_only flag.
        websocket_thread_maximum: Number of websocket connection threads.
        max_workers: Thread pool size for event processing.
        max_rotate_seen_events_bucket_seconds: Dedup bucket rotation interval (seconds).
        max_seen_event_buckets: Number of rolling dedup hash buckets.
        ticker: Dict mapping product_id to last ticker data.
        ticker_lock: Thread lock for ticker updates.
        orderbook_lock: Thread lock for orderbook mutations.
        event_executor: ThreadPoolExecutor for user event processing.
        event_queue: Dict mapping channel name to Queue.
        logging_flags: Dict controlling which log types are emitted.
        debug_logging_enabled: Whether to include debug fields in logs.
        evt_bridge: EventBridge instance for event deduplication and bucket rotation.
        websocket_events: Event type schemas (internal reference).
        websocket_hooks: Injected WebSocket extension capability.
        fill_event_hooks: Injected post-fill extension capability.
    
    Example:
        >>> from core.order_engine import OrderEngine
        >>> engine = OrderEngine(
        ...     orderbook=ORDERBOOK,
        ...     parent_persistence=PARENT_PERSISTENCE,
        ...     execution_reconciliation_persistence=EXECUTION_PERSISTENCE,
        ...     hotpoint_persistence=HOTPOINT_PERSISTENCE,
        ...     event_stream_persistence=EVENT_STREAM_PERSISTENCE,
        ...     cancelled_move_persistence=CANCELLED_MOVE_PERSISTENCE,
        ...     subscription=Subscription,
        ...     api_key=API_KEY,
        ...     api_secret=API_SECRET,
        ...     order_post_only=ORDER_POST_ONLY,
        ...     websocket_thread_maximum=2,
        ...     max_workers=8
        ... )
        >>> engine.logging_flags['order'] = True

    ``main.py`` owns reconciliation and readiness publication. A bare
    ``run_forever`` call intentionally leaves RuntimeController in STARTING.
    """

    _TOMBSTONED_REARM_NONTERMINAL_STATUSES = frozenset(
        {
            OrderStatus.PENDING.value,
            OrderStatus.QUEUED.value,
            OrderStatus.OPEN.value,
            OrderStatus.UPDATE.value,
            OrderStatus.SNAPSHOT.value,
            OrderStatus.CANCEL_QUEUED.value,
            OrderStatus.EDIT_QUEUED.value,
        }
    )

    def __init__(
        self,
        orderbook,
        parent_persistence: EngineParentPersistence,
        execution_reconciliation_persistence: ExecutionReconciliationPersistence,
        hotpoint_persistence: HotpointPersistence,
        event_stream_persistence: OrderEventStreamPersistence,
        cancelled_move_persistence: CancelledOrderMovePersistence,
        terminal_follow_up_persistence: TerminalFollowUpPersistence,
        subscription,
        api_key,
        api_secret,
        order_post_only,
        websocket_thread_maximum=3,
        max_workers=16,
        max_rotate_seen_events_bucket_seconds=60,
        max_seen_event_buckets=3,
        queue_maxsize=10000,
        stealth_order_bridge=None,
        websocket_hooks: Optional[WebSocketHooks] = None,
        fill_event_hooks: Optional[FillEventHooks] = None,
        order_placement_hooks: Optional[OrderPlacementHooks] = None,
        stealth_lifecycle_hooks: Optional[StealthLifecycleHooks] = None,
        projection_sink: Optional[ExecutionProjectionSink] = None,
        rest_client: Optional[OrderEngineRestClient] = None,
        futures_positions_reader: Optional[Callable[[], Dict[str, dict]]] = None,
    ) -> None:
        """Initialize the OrderEngine with configuration and state.
        
        Args:
            orderbook: OrderBook instance for state tracking.
            parent_persistence: Parent-row and flat-lineage persistence capability.
            execution_reconciliation_persistence: Required exact execution,
                fill-ledger, observation, retry, and recovery capability.
            hotpoint_persistence: Required atomic placement, strict startup
                hydration, and decay-candidate capability.
            event_stream_persistence: Best-effort event audit persistence.
            cancelled_move_persistence: Required cancelled-parent move persistence.
            terminal_follow_up_persistence: Durable terminal-decision and
                atomic child-origination capability.
            subscription: Subscription config object.
            api_key: Coinbase API key.
            api_secret: Coinbase API secret.
            order_post_only: Dict mapping order side to post_only flag.
            websocket_thread_maximum: Number of parallel websocket threads (default 3).
            max_workers: Thread pool size (default 16).
            max_rotate_seen_events_bucket_seconds: Dedup bucket rotation interval (default 60).
            max_seen_event_buckets: Number of dedup buckets (default 3).
            queue_maxsize: Max size for event queues (default 10000).
            stealth_order_bridge: Optional StealthOrderBridge for market data updates.
            websocket_hooks: Ordered WebSocket normalization/status hooks.
            fill_event_hooks: Ordered fill-ledger hooks.
            order_placement_hooks: Ordered exchange-submission hooks.
            stealth_lifecycle_hooks: Best-effort lifecycle audit hooks.
            projection_sink: Bounded runtime/operator projection adapter.
        """
        self.orderbook = orderbook
        self.parent_persistence = parent_persistence
        if execution_reconciliation_persistence is None:
            raise ValueError(
                "OrderEngine requires execution reconciliation persistence"
            )
        self.execution_reconciliation_persistence = (
            execution_reconciliation_persistence
        )
        if hotpoint_persistence is None:
            raise ValueError("OrderEngine requires Hotpoint persistence")
        self.hotpoint_persistence = hotpoint_persistence
        self.cancelled_move_persistence = cancelled_move_persistence
        self.terminal_follow_up_persistence = terminal_follow_up_persistence
        self.subscription = subscription
        self.api_key = api_key
        self.api_secret = api_secret
        self.order_post_only = order_post_only
        self.stealth_order_bridge = stealth_order_bridge
        self.rest_client = rest_client
        self._futures_positions_reader = futures_positions_reader
        
        # The canonical runtime injects concrete adapters from ``main.py``.
        # No-op ports keep isolated construction deterministic without
        # importing operator or integration modules back into the engine.
        self.websocket_hooks = (
            websocket_hooks
            if websocket_hooks is not None
            else NO_OP_WEBSOCKET_HOOKS
        )
        self.fill_event_hooks = (
            fill_event_hooks
            if fill_event_hooks is not None
            else NO_OP_FILL_EVENT_HOOKS
        )
        self.order_placement_hooks = (
            order_placement_hooks
            if order_placement_hooks is not None
            else NO_OP_ORDER_PLACEMENT_HOOKS
        )
        self.stealth_lifecycle_hooks = (
            stealth_lifecycle_hooks
            if stealth_lifecycle_hooks is not None
            else NO_OP_STEALTH_LIFECYCLE_HOOKS
        )
        self.projection_sink = (
            projection_sink
            if projection_sink is not None
            else NO_OP_EXECUTION_PROJECTION_SINK
        )

        self.websocket_thread_maximum = websocket_thread_maximum
        self.max_rotate_seen_events_bucket_seconds = max_rotate_seen_events_bucket_seconds
        self.max_seen_event_buckets = max_seen_event_buckets
        self.queue_maxsize = queue_maxsize

        self.ticker = {}
        self.ticker_lock = threading.RLock()
        self.orderbook_lock = threading.RLock()

        # Diagnostic throttle for the parent/child reconciler drift
        # diagnostic. Stores monotonic seconds of the last emit so we
        # only fire one diff log per ~1h even if drift is observed
        # every reconciler tick (the typical symptom). ``None`` means
        # never emitted yet â€” the first drift detection always fires.
        self._reconcile_diff_last_emit_monotonic: Optional[float] = None

        # Suppress the periodic ``parent_child_reconciled`` success line
        # when nothing has actually changed since the last emit. The
        # reconciler runs every ~30s; emitting a 73/230 status line every
        # tick produces ~2880 identical log entries per day. We re-emit
        # only when (parent_count, child_count) differs, when force_log
        # is set (operator-initiated), or when the drift diagnostic
        # fires. ``None`` means never emitted â€” the first call always logs.
        self._last_reconciled_counts: Optional[tuple] = None

        # Dedup gate for snapshot_drift_detected. Repeated snapshots or
        # reconnect checks can report the same drift state; retain only the
        # first warning for a signature until the observed state changes.
        # This keeps a real transition visible without repeated log noise.
        # Track the last-emitted signature per source under a lock and
        # skip re-emission when the signature is unchanged.
        self._snapshot_drift_last_signature: Dict[str, tuple] = {}
        self._snapshot_drift_emit_lock = threading.Lock()

        # Per-COID serialization for parent assurance plus required durable
        # observation merge. The keyed user-order dispatcher owns production
        # FIFO; this lock also protects direct test/integration callers.
        self._coid_handler_locks: WeakValueDictionary[str, threading.Lock] = (
            WeakValueDictionary()
        )
        self._coid_handler_locks_guard = threading.Lock()

        # Cooperative shutdown signal for all background loops/threads owned
        # by this engine. Set by ``stop()`` (registered as a runtime stop
        # hook in main.py); checked by every ``while`` loop below in lieu of
        # ``while True``. Threads use ``Event.wait`` instead of ``time.sleep``
        # so they wake immediately on shutdown rather than after the next
        # interval expires.
        # Short publication boundary for the one-shot background lifecycle.
        # DB/REST preparation never runs under this lock. Each bounded worker
        # activation either commits before stop, or observes the sticky
        # shutdown event and is refused. The executor cannot be reopened.
        self._lifecycle_lock = threading.RLock()
        self._startup_claimed = False
        self._background_threads_started = False
        self._stop_cleanup_lock = threading.Lock()
        self._market_tick_recorder = None
        self._shutdown_event = threading.Event()
        # Short blocking timeout used by event-worker queue.get() calls so
        # workers can periodically observe the shutdown event between events.
        self._worker_queue_poll_seconds = 0.5

        self.event_executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="user_event_thread",
        )
        self.event_queue = {
            channel: Queue(maxsize=self.queue_maxsize)
            for channel in self._configured_event_channels()
        }
        self._user_feed_processor = UserFeedProcessor(
            self,
            executor=self.event_executor,
            max_pending=self.queue_maxsize,
            # Resolve the module global at call time so deterministic tests can
            # replace OrderEngine's monotonic clock without reaching into the
            # processor implementation.
            clock=lambda: monotonic(),
        )
        # Multiple websocket clients can publish concurrently.  Serializing
        # ticker enqueue/recovery makes a full-queue replacement an explicit
        # ordered boundary instead of an unobservable event drop.
        self._ticker_ingress_lock = threading.Lock()

        self.logging_flags = {
            "snapshot": False,
            "open": True,
            "filled": True,
            "cancelled": True,
            "update": True,
            "user": False,
            "ticker": False,
            "connection": True,
            "event": True,
            "order": True,
            "database": True,
            "warning": True,
            "error": True,
            "reconcile": True,
        }
        self.debug_logging_enabled = False
        
        # WebSocket event deduplication bridge
        self.evt_bridge = EventBridge(
            max_dedup_buckets=max_seen_event_buckets,
            dedup_bucket_duration_secs=max_rotate_seen_events_bucket_seconds,
        )
        
        # Profit Tracking: FeeManager and ProfitValidator for profitable order validation
        from calculation.fee_manager import FeeManager
        from calculation.profit_validator import ProfitValidator
        
        self.fee_manager = FeeManager(
            self.rest_client,
            log_callback=self.log_message,
            orderbook=self.orderbook,
        )
        self.profit_validator = ProfitValidator(
            fee_manager=self.fee_manager,
            orderbook=self.orderbook,
        )

        # Exact fill notifications are post-commit only. Register the default
        # logger before the event-stream subscriber to retain callback order.
        self.event_stream_publisher = None
        self._register_default_fill_hook()

        # Reconstructive timeline event stream integration via existing hooks.
        self._initialize_event_stream_integration(event_stream_persistence)

        # Hotpoint Auto-Replicate subsystem: `business/hotpoint_*.py`.
        # Detector and rate limiter live
        # entirely in memory (rate limiter is restart-rebuilt from
        # `order_parent` rows in `start_background_threads`). Sweeper is
        # daemon-thread, also started in `start_background_threads`.
        self._initialize_hotpoint_subsystem()

        self.execution_reconciler = ExecutionReconciler(
            persistence=self.execution_reconciliation_persistence,
            rest_client=self.rest_client,
            on_fill_committed=self._on_authoritative_fill_committed,
            on_execution_converged=self._on_authoritative_execution_converged,
            product_metadata_reader=lambda product_id: dict(
                self.orderbook.product.get(product_id, {})
            ),
            request_pause=get_runtime_controller().request_pause,
            log_callback=self.log_message,
        )

        self.websocket_events = {
            WebSocketEventType.SNAPSHOT.name: {
                "type": WebSocketEventType.SNAPSHOT.value,
                "orders": [],
                "positions": [
                    "perpetual_futures_positions",
                    "expiring_futures_positions",
                ],
            },
            # Compatibility inputs. Coinbase's authenticated wire
            # contract uses SNAPSHOT plus UPDATE/PATCH envelopes; lifecycle
            # status is carried by each order row.
            OrderStatus.OPEN.name: {"type": "open", "orders": []},
            OrderStatus.FILLED.name: {"type": "filled", "orders": []},
            OrderStatus.CANCELLED.name: {"type": "cancelled", "orders": []},
            WebSocketEventType.UPDATE.name: {
                "type": WebSocketEventType.UPDATE.value,
                "orders": [],
                "positions": [
                    "perpetual_futures_positions",
                    "expiring_futures_positions",
                ],
            },
            WebSocketEventType.PATCH.name: {
                "type": WebSocketEventType.PATCH.value,
                "orders": [],
                "positions": [
                    "perpetual_futures_positions",
                    "expiring_futures_positions",
                ],
            },
        }

    def _initialize_event_stream_integration(
        self,
        persistence: OrderEventStreamPersistence,
    ) -> None:
        """Initialize order event stream and wire it into existing hook registries."""
        try:
            from business.order_event_stream import OrderEventStreamPublisher

            self.event_stream_publisher = OrderEventStreamPublisher(persistence)
            self.event_stream_publisher.set_fee_info_provider(
                self.fee_manager.get_fee_info if self.fee_manager else None
            )
            self.event_stream_publisher.register_hook_integrations(
                websocket_hooks=self.websocket_hooks,
                fill_event_hooks=self.fill_event_hooks,
                order_placement_hooks=self.order_placement_hooks,
                stealth_lifecycle_hooks=self.stealth_lifecycle_hooks,
            )
            if self.event_stream_publisher.enabled:
                self.log_message("info", "[EVENT-STREAM] Hook integration enabled")
            else:
                self.log_message("warning", "[EVENT-STREAM] Integration disabled (table init failed)")
        except Exception as e:
            self.log_message("warning", f"[EVENT-STREAM] Integration init failed: {e}")

    def _initialize_hotpoint_subsystem(self) -> None:
        """Construct the hotpoint detector + rate limiter (in-memory).

        Sweeper start + rate-limiter restart-rebuild happen in
        :meth:`start_background_threads` once DB and REST are reachable.

        Failures are logged and the subsystem is marked disabled rather
        than aborting engine startup.
        """
        from core import constants as _constants

        self._hotpoint_detector = None
        self._hotpoint_rate_limiter = None
        self._hotpoint_decay_sweeper = None
        self._hotpoint_policy = None
        self._hotpoint_width_pct = float(
            getattr(_constants, "HOTPOINT_WIDTH_PCT", 0.005)
        )
        self._hotpoint_rate_window_seconds = float(
            getattr(_constants, "HOTPOINT_RATE_LIMIT_WINDOW_SECONDS", 300)
        )

        try:
            from business.hotpoint_detector import HotpointDetector
            from business.hotpoint_rate_limiter import HotpointRateLimiter
            from core.enums import HotpointPlacementPolicy

            self._hotpoint_detector = HotpointDetector(
                width_pct=self._hotpoint_width_pct,
                trigger_n=int(getattr(_constants, "HOTPOINT_TRIGGER_N", 3)),
                trigger_window_seconds=float(
                    getattr(_constants, "HOTPOINT_TRIGGER_WINDOW_SECONDS", 60)
                ),
            )
            self._hotpoint_rate_limiter = HotpointRateLimiter(
                cap_n=int(getattr(_constants, "HOTPOINT_RATE_LIMIT_N", 5)),
                window_seconds=self._hotpoint_rate_window_seconds,
            )
            policy_name = str(
                getattr(_constants, "HOTPOINT_DEFAULT_POLICY", "WINDOW_CENTER")
            )
            try:
                self._hotpoint_policy = HotpointPlacementPolicy(policy_name)
            except ValueError:
                self.log_message(
                    "warning",
                    f"[HOTPOINT] Unknown policy {policy_name!r}, falling back to WINDOW_CENTER",
                )
                self._hotpoint_policy = HotpointPlacementPolicy.WINDOW_CENTER
            self.log_message(
                "info",
                f"[HOTPOINT] Subsystem initialized: width_pct={self._hotpoint_width_pct}, "
                f"policy={self._hotpoint_policy.value}",
            )
        except Exception as e:
            self.log_message(
                "warning",
                f"[HOTPOINT] Subsystem init failed (feature disabled): {type(e).__name__}: {e}",
            )

    def _start_hotpoint_background(self) -> None:
        """Restart-rebuild the rate limiter and start the decay sweeper.

        Called from :meth:`start_background_threads` after market-tick
        recorder init. Unsafe persistence hydration permanently disables
        Hotpoint origination for this process while leaving the engine alive.
        """
        try:
            from core import constants as _constants
            from business.hotpoint_decay_sweeper import HotpointDecaySweeper
            from business.hotpoint_detector import compute_bucket_id

            # 1. Restart-rebuild rate limiter from persisted rows.
            if self._hotpoint_rate_limiter is not None:
                try:
                    placements = (
                        self.hotpoint_persistence
                        .list_recent_hotpoint_placements(
                            int(self._hotpoint_rate_window_seconds)
                        )
                    )
                    hydrated = []
                    for placement in placements:
                        price = float(placement.price)
                        bid = compute_bucket_id(
                            price,
                            self._hotpoint_width_pct,
                        )
                        hydrated.append((
                            placement.product_id,
                            placement.side.value,
                            bid,
                            placement.epoch_seconds,
                        ))
                    n = self._hotpoint_rate_limiter.hydrate(hydrated)
                    self.log_message(
                        "info",
                        f"[HOTPOINT] Rate limiter rebuilt from DB: {n} placement(s)",
                    )
                except Exception as e:
                    self._hotpoint_detector = None
                    self._hotpoint_rate_limiter = None
                    self._hotpoint_policy = None
                    self._hotpoint_decay_sweeper = None
                    self.log_message(
                        "error",
                        "[HOTPOINT] Persistence hydration unsafe; Hotpoint "
                        "origination disabled for this process: "
                        f"{type(e).__name__}: {e}",
                    )
                    return

            # 2. Start decay sweeper daemon.
            if self._hotpoint_detector is not None:
                try:
                    self._hotpoint_decay_sweeper = HotpointDecaySweeper(
                        detector=self._hotpoint_detector,
                        width_pct=self._hotpoint_width_pct,
                        interval_seconds=float(getattr(
                            _constants,
                            "HOTPOINT_DECAY_SWEEP_INTERVAL_SECONDS",
                            30,
                        )),
                        list_open_fn=(
                            self.hotpoint_persistence
                            .list_open_hotpoint_decay_candidates
                        ),
                        rest_client=self.rest_client,
                        shutdown_event=self._shutdown_event,
                        log_callback=self.log_message,
                    )
                    self._commit_startup_activation(
                        "hotpoint-decay-sweeper",
                        self._hotpoint_decay_sweeper.start,
                    )
                    self.log_message("info", "[HOTPOINT] Decay sweeper started")
                except Exception as e:
                    self.log_message(
                        "warning",
                        f"[HOTPOINT] Decay sweeper start failed: {type(e).__name__}: {e}",
                    )
        except Exception as e:
            self.log_message(
                "warning",
                f"[HOTPOINT] Background init failed: {type(e).__name__}: {e}",
            )

    def _maybe_dispatch_hotpoint(self, fill: AuthoritativeFill) -> None:
        """Feed one newly committed exact REST fill into Hotpoint.

        Silently no-ops if:

          * The hotpoint subsystem failed to initialise.
          * The fill came from an order whose parent does NOT have
            ``enable_hotpoint_replication=TRUE`` (lookup via the orderbook
            cache, falling back to a single DB read).
          * the exact fill price is non-positive.

        All errors are caught and logged. This method MUST NEVER raise into
        the WS pipeline.
        """
        try:
            detector = self._hotpoint_detector
            rate_limiter = self._hotpoint_rate_limiter
            policy = self._hotpoint_policy
            if not (detector and rate_limiter and policy):
                return
            if fill.price <= 0:
                return

            # Opt-in gate: only fills from parents flagged
            # ``enable_hotpoint_replication=TRUE`` count toward triggers.
            parent_root = fill.root_client_order_id
            if not self._get_parent_enable_hotpoint_replication(parent_root):
                return

            # Fill accounting already ran. Only new automation is stopped;
            # hold the source SID lock through placement so cancel cannot win
            # between this check and the exchange side effect.
            source_order = (
                self.stealth_order_bridge.stealth_manager
                .find_stealth_order_by_placed_order_id(fill.client_order_id)
                if self.stealth_order_bridge else None
            )
            source_guard = (
                self.stealth_order_bridge.guard_follow_up_creation(
                    source_order["stealth_order_id"]
                )
                if source_order else nullcontext(True)
            )
            try:
                with source_guard as allowed:
                    if not allowed:
                        return
                    event = detector.record_fill(
                        product_id=fill.product_id,
                        side=fill.side.value,
                        fill_price=float(fill.price),
                    )
                    if event is None:
                        return

                    from business.hotpoint_placer import place_hotpoint_order

                    product_meta = self.orderbook.product.get(fill.product_id, {})
                    # Runtime admission still atomically owns the REST action.
                    with get_runtime_controller().track_admitted_inflight(
                        INFLIGHT_REST_PLACE
                    ):
                        place_hotpoint_order(
                            event=event,
                            rate_limiter=rate_limiter,
                            product_meta=product_meta,
                            policy=policy,
                            rest_client=self.rest_client,
                            hotpoint_persistence=self.hotpoint_persistence,
                            request_pause_callback=(
                                get_runtime_controller().request_pause
                            ),
                            log_callback=self.log_message,
                        )
            except EngineNotAdmittingError as admission_error:
                self.log_message(
                    "info",
                    self.build_event_log_payload(
                        "hotpoint_placement_skipped_not_admitting",
                        client_order_id=fill.client_order_id,
                        product_id=fill.product_id,
                        engine_state=admission_error.state.value,
                    ),
                )
        except Exception as e:
            self.log_message(
                "warning",
                f"[HOTPOINT] dispatch failed for {fill.client_order_id}: "
                f"{type(e).__name__}: {e}",
            )

    def _get_parent_enable_hotpoint_replication(self, parent_id: str) -> bool:
        """Return whether ``enable_hotpoint_replication`` is set for a parent.

        Uses the orderbook cache first and one DB lookup on a miss.
        """
        if not parent_id:
            return False
        with self.orderbook_lock:
            parent = self.orderbook.parent_order_ids.get(parent_id, {})
            if "enable_hotpoint_replication" in parent:
                return bool(parent["enable_hotpoint_replication"])
        try:
            row = self.parent_persistence.get_parent_order(parent_id)
            if row:
                return bool(row.get("enable_hotpoint_replication", False))
        except Exception as e:
            self.log_message(
                "warning",
                f"[HOTPOINT] enable_hotpoint_replication lookup failed for {parent_id}: {e}",
            )
        return False

    # ------------------------------------------------------------------
    # Provisional observation and authoritative execution boundary
    # ------------------------------------------------------------------

    @staticmethod
    def _observation_decimal(value: Any, field: str) -> Decimal:
        if isinstance(value, bool):
            raise OrderProcessingError(f"{field} must be a decimal")
        try:
            parsed = Decimal(str(value if value not in (None, "") else 0))
        except (InvalidOperation, ValueError) as exc:
            raise OrderProcessingError(f"{field} must be a decimal") from exc
        if not parsed.is_finite() or parsed < 0:
            raise OrderProcessingError(f"{field} must be finite and nonnegative")
        return parsed

    def _build_execution_observation(
        self,
        order: dict,
        metadata: OrderObservationMetadata,
        *,
        raw_payload: Optional[dict] = None,
    ) -> OrderExecutionObservation:
        client_order_id = str(order["client_order_id"])
        root_client_order_id = (
            self.get_parent_of_child(client_order_id) or client_order_id
        )
        raw_side = resolve_order_side(order)
        if raw_side is None:
            raise OrderProcessingError("user order is missing a valid side")
        try:
            side = OrderSide(str(raw_side).upper())
            status = OrderStatus(str(order["status"]).upper())
        except ValueError as exc:
            raise OrderProcessingError(
                "user order contains an invalid status or side"
            ) from exc
        number_of_fills = self._observation_decimal(
            order.get("number_of_fills", 0),
            "number_of_fills",
        )
        if number_of_fills != number_of_fills.to_integral_value():
            raise OrderProcessingError("number_of_fills must be an integer")
        return OrderExecutionObservation(
            client_order_id=client_order_id,
            exchange_order_id=str(order["order_id"]),
            root_client_order_id=root_client_order_id,
            product_id=str(order["product_id"]),
            side=side,
            status=status,
            intended_size=self._observation_decimal(
                resolve_order_size(order),
                "order_size",
            ),
            cumulative_filled_size=self._observation_decimal(
                resolve_cumulative_filled(order),
                "cumulative_quantity",
            ),
            filled_value=self._observation_decimal(
                order.get("filled_value", 0),
                "filled_value",
            ),
            total_fees=self._observation_decimal(
                order.get("total_fees", 0),
                "total_fees",
            ),
            number_of_fills=int(number_of_fills),
            completion_percentage=self._observation_decimal(
                order.get("completion_percentage", 0),
                "completion_percentage",
            ),
            outstanding_hold_amount=self._observation_decimal(
                order.get("outstanding_hold_amount", 0),
                "outstanding_hold_amount",
            ),
            metadata=metadata,
            raw_payload=deepcopy(
                order if raw_payload is None else raw_payload
            ),
        )

    def _record_execution_observation(
        self,
        order: dict,
        metadata: OrderObservationMetadata,
        *,
        allow_automation: bool,
        raw_payload: Optional[dict] = None,
    ) -> None:
        observation = self._build_execution_observation(
            order,
            metadata,
            raw_payload=raw_payload,
        )
        commit = (
            self.execution_reconciliation_persistence
            .merge_order_execution_observation(observation)
        )
        if commit.reconciliation_required:
            self.execution_reconciler.request(
                observation.client_order_id,
                allow_automation=allow_automation,
            )

    def _on_authoritative_fill_committed(
        self,
        fill: AuthoritativeFill,
        allow_automation: bool,
    ) -> None:
        """Deliver best-effort consumers only after the exact row commits."""

        fill_data = {
            "instrument": fill.product_id,
            "product_id": fill.product_id,
            "side": fill.side.value,
            "quantity": str(fill.size),
            "price": str(fill.price),
            "fees": str(fill.commission),
            "client_order_id": fill.client_order_id,
            "root_client_order_id": fill.root_client_order_id,
            "exchange_order_id": fill.exchange_order_id,
            "exchange_trade_id": fill.exchange_trade_id,
            "exchange_entry_id": fill.exchange_entry_id,
            "timestamp": fill.trade_time,
        }
        self.fill_event_hooks.call_post_fill_hooks(
            fill_data,
            fill.exchange_entry_id,
        )
        if allow_automation:
            self._maybe_dispatch_hotpoint(fill)

    def reconcile_authoritative_execution_startup(
        self,
        exchange_open_client_order_ids: List[str],
    ) -> None:
        self.execution_reconciler.reconcile_startup(
            exchange_open_client_order_ids
        )

    def request_authoritative_execution(
        self,
        client_order_id: str,
        *,
        reason: ExecutionReconciliationReason,
        allow_automation: bool = False,
    ) -> bool:
        """Durably enqueue exact work discovered outside the user feed."""

        requested = (
            self.execution_reconciliation_persistence
            .request_execution_reconciliation(
                client_order_id,
                reason=reason.value,
            )
        )
        if not requested:
            return False
        self.execution_reconciler.request(
            client_order_id,
            allow_automation=allow_automation,
        )
        return True

    def _authoritative_order_payload(
        self,
        summary: AuthoritativeExecutionSummary,
    ) -> dict:
        with self.orderbook_lock:
            existing = deepcopy(
                self.orderbook.order.get(summary.client_order_id, {})
            )
        if not existing:
            parent = self.parent_persistence.get_parent_order(
                summary.client_order_id
            ) or {}
            existing = dict(parent)
        accepted_price = existing.get(
            "limit_price",
            existing.get("price", 0),
        )
        if accepted_price in (None, ""):
            accepted_price = 0
        exact_price = (
            summary.weighted_average_price
            if summary.weighted_average_price > 0
            else accepted_price
        )
        product_type = self.normalize_product_type(
            {
                **existing,
                "product_id": summary.product_id,
            }
        )
        existing.update(
            {
                "client_order_id": summary.client_order_id,
                "order_id": summary.exchange_order_id,
                "product_id": summary.product_id,
                "order_side": summary.side.value,
                "side": summary.side.value,
                "status": summary.status.value,
                "size": str(summary.intended_size),
                "base_size": str(summary.intended_size),
                "cumulative_quantity": str(summary.filled_size),
                "filled_size": str(summary.filled_size),
                "leaves_quantity": str(summary.remaining_size),
                "number_of_fills": summary.fill_count,
                "avg_price": str(summary.weighted_average_price),
                "price": str(exact_price),
                "limit_price": str(accepted_price),
                "average_filled_price": str(
                    summary.weighted_average_price
                ),
                "total_fees": str(summary.total_commission),
                "outstanding_hold_amount": str(
                    summary.outstanding_hold_amount
                ),
                "product_type": product_type,
            }
        )
        return existing

    @staticmethod
    def _authoritative_decision_context(
        summary: AuthoritativeExecutionSummary,
        **details: Any,
    ) -> dict:
        """Build immutable terminal-decision evidence from exact REST data."""

        return {
            "execution_evidence_source": "REST_HISTORICAL_FILLS",
            "execution_status": summary.status.value,
            "execution_filled_size": str(summary.filled_size),
            "execution_remaining_size": str(summary.remaining_size),
            "execution_fill_count": summary.fill_count,
            "execution_weighted_average_price": str(
                summary.weighted_average_price
            ),
            "execution_total_commission": str(summary.total_commission),
            "execution_fill_set_digest": summary.fill_set_digest,
            "execution_entry_ids": [
                fill.exchange_entry_id for fill in summary.fills
            ],
            **details,
        }

    def _on_authoritative_execution_converged(
        self,
        summary: AuthoritativeExecutionSummary,
    ) -> bool:
        """Apply one exact summary through the single lifecycle boundary."""

        client_order_id = summary.client_order_id
        order = self._authoritative_order_payload(summary)
        coid_lock = self._get_coid_handler_lock(client_order_id)
        with coid_lock:
            with self.orderbook_lock:
                self.orderbook.order[client_order_id] = order

            if summary.status not in {
                OrderStatus.FILLED,
                OrderStatus.CANCELLED,
                OrderStatus.FAILED,
                OrderStatus.EXPIRED,
            }:
                if not self._try_persist_execution_unit_order_status(order):
                    return False
                if self.stealth_order_bridge:
                    owner = (
                        self.stealth_order_bridge.stealth_manager
                        .find_stealth_order_by_placed_order_id(
                            client_order_id
                        )
                    )
                    if owner:
                        state = owner.get(
                            "anchor_repricing_state_json"
                        ) or {}
                        pending = (
                            state.get("pending_rearm")
                            if isinstance(state, dict)
                            else None
                        )
                        if (
                            isinstance(pending, dict)
                            and pending.get(
                                "placement_client_order_id"
                            ) == client_order_id
                        ):
                            (
                                self.stealth_order_bridge.stealth_manager
                                .retry_pending_anchor_rearm_cancel(
                                    str(owner["stealth_order_id"])
                                )
                            )
                self._update_dashboard_order_status(
                    client_order_id,
                    order,
                    summary.status,
                )
                return True

            if summary.status is OrderStatus.CANCELLED:
                rearm_status = None
                cancel_projection_consumed = False
                if self.stealth_order_bridge:
                    candidate = (
                        self.stealth_order_bridge
                        .consume_anchor_rearm_cancellation(
                            client_order_id,
                            exchange_order_id=summary.exchange_order_id,
                            cumulative_filled_size=float(summary.filled_size),
                            number_of_fills=summary.fill_count,
                        )
                    )
                    if isinstance(candidate, StealthOrderStatus):
                        rearm_status = candidate
                    elif candidate is None:
                        cancel_projection_consumed = (
                            self.stealth_order_bridge
                            .is_anchor_rearm_placement_tombstoned(
                                client_order_id,
                                exchange_order_id=summary.exchange_order_id,
                            )
                            is True
                        )
                if rearm_status is not None:
                    self.complete_follow_up_processing(
                        FollowUpKind.CANCELLED,
                        client_order_id,
                    )
                elif not cancel_projection_consumed:
                    if not self._try_persist_execution_unit_order_status(order):
                        return False
                    if self.handle_cancelled_order(
                        order,
                        execution_summary=summary,
                    ) is False:
                        return False
            elif summary.status is OrderStatus.FILLED:
                if not self._try_persist_execution_unit_order_status(order):
                    return False
                if self.handle_filled_order(summary) is False:
                    return False
            elif summary.status in {OrderStatus.FAILED, OrderStatus.EXPIRED}:
                if summary.filled_size != 0:
                    return False
                if not self._try_persist_execution_unit_order_status(order):
                    return False
            else:
                return True

            if (
                summary.status is not OrderStatus.CANCELLED
                or (
                    rearm_status is None
                    and not cancel_projection_consumed
                )
                or self.is_child_order(client_order_id)
            ):
                self._update_dashboard_order_status(
                    client_order_id,
                    order,
                    summary.status,
                )
            with self.orderbook_lock:
                self.orderbook.order.pop(client_order_id, None)
        return True

    def log_message(self, log_type: str, message) -> None:
        """Log a message if the log type is enabled.
        
        Formats message with timestamp and thread name. Converts dicts/lists to JSON.
        
        Args:
            log_type: Log category (enabled via logging_flags dict).
            message: Message text or dict/list to log.
        
        Returns:
            None
        
        Example:
            >>> engine.log_message("order", {"event": "order_placed", "id": "123"})
        """
        if not self.logging_flags.get(log_type, False):
            return

        if isinstance(message, (dict, list)):
            message = json.dumps(message, sort_keys=True, default=str)

        from logging_service import get_logger
        logger = get_logger("OrderEngine")
        logger.info(f"{threading.current_thread().name} [{log_type.upper()}] {message}")

    @staticmethod
    def order_limit_price_or_avg_price(order: dict) -> float:
        """Extract the price from an order, preferring limit_price over avg_price.
        
        Args:
            order: Order dict with optional 'limit_price' and 'avg_price' fields.
        
        Returns:
            The price as a float (limit_price if present and > 0, else avg_price).
        
        Example:
            >>> price = OrderEngine.order_limit_price_or_avg_price(
            ...     {'limit_price': '100.50', 'avg_price': '100.00'})
            >>> price
            100.5
        """
        if order.get("limit_price") and float(order["limit_price"]) > 0:
            return float(order["limit_price"])
        return float(order["avg_price"])

    def build_order_log_context(self, order: dict) -> dict:
        """Build a concise log dict from order data.
        
        Extracts key fields for logging without dumping entire order.
        
        Args:
            order: Order dict.
        
        Returns:
            Dict with client_order_id, order_id, product_type, product_id, side, status, price.
        
        Example:
            >>> ctx = engine.build_order_log_context({'client_order_id': 'id123', ...})
            >>> ctx['product_id']
            'BTC-USDC'
        """
        if not order:
            return {}

        price = None
        try:
            price = self.order_limit_price_or_avg_price(order)
        except Exception:
            price = None

        return {
            "client_order_id": order.get("client_order_id"),
            "order_id": order.get("order_id"),
            "product_type": self.normalize_product_type(order),
            "product_id": order.get("product_id"),
            "side": order.get("order_side") or order.get("side"),
            "status": order.get("status"),
            "price": price,
        }

    def build_event_log_payload(self, event: str, **kwargs) -> dict:
        """Build a structured log payload with event name and kwargs.
        
        Args:
            event: Event name.
            **kwargs: Additional fields to include.
        
        Returns:
            Dict with 'event' key plus all kwargs.
        
        Example:
            >>> payload = engine.build_event_log_payload(
            ...     'order_placed', product_id='BTC-USDC', side='BUY')
            >>> payload['event']
            'order_placed'
        """
        payload = {"event": event}
        payload.update(kwargs)
        return payload

    def include_debug_fields(self, **kwargs) -> dict:
        """Return kwargs dict only if debug_logging_enabled is True.
        
        Used to conditionally include verbose fields in logs.
        
        Args:
            **kwargs: Fields to include if debugging.
        
        Returns:
            kwargs if debug enabled, else {}.
        
        Example:
            >>> debug_ctx = engine.include_debug_fields(raw_order={...})
            >>> len(debug_ctx)  # 0 if debug disabled, 1 if enabled
        """
        if not self.debug_logging_enabled:
            return {}
        return {
            key: value for key, value in kwargs.items()
            if value is not None
        }

    def normalize_product_type(self, order: dict) -> str:
        """Determine if order is SPOT or FUTURE.
        
        Checks order field, product metadata, and product_id suffix.
        Thread-safe access to orderbook.
        
        Args:
            order: Order dict.
        
        Returns:
            'SPOT' or 'FUTURE'.
        
        Example:
            >>> ptype = engine.normalize_product_type({'product_id': 'BTC-USDC'})
            >>> ptype
            'SPOT'
        """
        product_type = str(order.get("product_type") or "").upper()
        if product_type in {"SPOT", "FUTURE"}:
            return product_type

        product_id = order.get("product_id")
        with self.orderbook_lock:
            product = self.orderbook.product.get(product_id, {})

        configured_product_type = str(product.get("product_type") or "").upper()
        if configured_product_type in {"SPOT", "FUTURE"}:
            return configured_product_type

        if product_id and product_id.endswith("-CDE"):
            return "FUTURE"
        return "SPOT"

    # Note: resolve_order_size is now imported from calculation.resolver

    def resolve_profit_target(self, order: dict) -> float:
        """Get configured profit target % for an order.
        
        Args:
            order: Order dict with product_id and order_side.
        
        Returns:
            Profit % (e.g., 0.004 for 0.4%).
        
        Example:
            >>> profit = engine.resolve_profit_target({'product_id': 'BTC-USDC', 'order_side': 'BUY'})
            >>> profit
            0.004
        """
        product_type = self.normalize_product_type(order)
        product_id = order.get("product_id")
        order_side = order.get("order_side")

        product_profit = self.orderbook.profit.get(product_id)
        if isinstance(product_profit, dict) and order_side in product_profit:
            return product_profit[order_side]

        type_profit = self.orderbook.profit.get(product_type, {})
        return type_profit[order_side]

    def get_orderbook_snapshot(self) -> dict:
        """Get thread-safe snapshot of orderbook state.
        
        Deep copies mutable state to prevent concurrent modification issues.
        
        Returns:
            Dict with order, positions, product, profit, mandatory_fee_per_contract,
            parent_order_ids, child_order_ids keys.
        
        Example:
            >>> snap = engine.get_orderbook_snapshot()
            >>> orders = snap['order']
        """
        # Single-lock snapshot via the v2 OrderBook implementation â€” replaces
        # the previous block of seven sequential ``deepcopy(...)`` reads which
        # required holding ``orderbook_lock`` across multiple attribute
        # accesses.  Shape is byte-for-byte identical.
        return self.orderbook.diagnostic_snapshot()

    def refresh_positions_if_needed(self, product_id: str) -> None:
        """Refresh futures positions from API if product_id not in cache.
        
        Args:
            product_id: Product ID to check/refresh.
        
        Returns:
            None
        
        Example:
            >>> engine.refresh_positions_if_needed('BIP-20DEC30-CDE')
        """
        with self.orderbook_lock:
            future_positions = self.orderbook.positions.setdefault("FUTURE", {})
            if product_id in future_positions:
                return

        try:
            if self._futures_positions_reader is None:
                raise RuntimeError("futures positions reader is not configured")
            refreshed_positions = self._futures_positions_reader()
        except Exception as e:
            self.log_message("error", f"Failed to refresh futures positions for {product_id}: {e}")
            return

        with self.orderbook_lock:
            self.orderbook.positions["FUTURE"] = refreshed_positions

    def resolve_parent_client_order_id(
        self,
        client_order_id: str,
        order: dict = None,
        create_parent: bool = False,
        status: str = None,
        stealth_order: dict = None,
        externally_created: bool = False,
    ) -> tuple:
        """Resolve if an order is a parent or find its parent.
        
        Returns (is_parent: bool, parent_client_order_id: str).
        Optionally creates a new parent entry if create_parent=True.
        
        Args:
            client_order_id: The order to resolve.
            order: Order data (required if create_parent=True).
            create_parent: Whether to create parent entry if not found.
            status: Order status (for parent creation).
            stealth_order: Optional stealth order dict with target_movement/target_movement_type
                          to use instead of defaults. Used when revealing stealth orders.
        
        Returns:
            Tuple (is_parent, parent_client_order_id).
        
        Example:
            >>> is_parent, parent_id = engine.resolve_parent_client_order_id('order_123')
            >>> if is_parent:
            ...     print(f"This is a parent order")
        """
        is_parent = False
        parent_client_order_id = None

        if self.is_parent_order(client_order_id):
            is_parent = True
            parent_client_order_id = client_order_id

        elif self.is_child_order(client_order_id):
            parent_client_order_id = self.get_parent_of_child(client_order_id)

        elif create_parent and order is not None:
            max_order_replacement = getattr(
                self.orderbook,
                "default_max_order_replacement",
                DEFAULT_MAX_ORDER_REPLACEMENT,
            )

            # âœ… FIX: Use stealth order's target_movement if available (for revealed orders)
            # This preserves the target_movement configured when the stealth order was created
            if stealth_order and stealth_order.get("target_movement"):
                target_movement_value = stealth_order["target_movement"]
                target_movement_type = stealth_order.get("target_movement_type", "P")
            else:
                target_movement_value = self.resolve_profit_target(order)
                target_movement_type = "P"

            self.orderbook.parent_order_ids[client_order_id] = {
                "orders": [],
                "target_movement": {
                    "movement": target_movement_value,
                    "type": target_movement_type,
                },
                "max_order_replacement": max_order_replacement,
                "current_order_replacement": 0,
                "externally_created": externally_created,
            }

            self.log_message(
                "order",
                self.build_event_log_payload(
                    "parent_order_entry_created",
                    source=self.build_order_log_context(order),
                ),
            )

            parent_id = self.parent_persistence.insert_order_parent(
                client_order_id=client_order_id,
                product_id=order["product_id"],
                side=order["order_side"],
                size=float(resolve_order_size(order)),
                price=float(self.order_limit_price_or_avg_price(order)),
                target_movement=float(
                    self.orderbook.parent_order_ids[client_order_id]["target_movement"]["movement"]
                ),
                target_movement_type=self.orderbook.parent_order_ids[client_order_id]["target_movement"]["type"],
                status=status or order.get("status"),
                max_order_replacement=self.orderbook.parent_order_ids[client_order_id]["max_order_replacement"],
                current_order_replacement=self.orderbook.parent_order_ids[client_order_id]["current_order_replacement"],
                externally_created=externally_created,
            )

            self.orderbook.parent_order_ids[client_order_id]["parent_id"] = parent_id
            is_parent = True
            parent_client_order_id = client_order_id

        return is_parent, parent_client_order_id

    def is_parent_order(self, client_order_id: str) -> bool:
        """Check if a client_order_id is a parent order.
        
        Args:
            client_order_id: Order ID to check.
        
        Returns:
            True if parent, False if child or not found.
        """
        with self.orderbook_lock:
            return client_order_id in self.orderbook.parent_order_ids

    def _is_parent_order_unlocked(self, client_order_id: str) -> bool:
        """Internal: Check if order is parent (assumes lock already held)."""
        return client_order_id in self.orderbook.parent_order_ids

    def is_child_order(self, client_order_id: str) -> bool:
        """Check if a client_order_id is a child order.
        
        Args:
            client_order_id: Order ID to check.
        
        Returns:
            True if child, False if parent or not found.
        """
        with self.orderbook_lock:
            return client_order_id in self.orderbook.child_order_ids

    def _is_child_order_unlocked(self, client_order_id: str) -> bool:
        """Internal: Check if order is child (assumes lock already held)."""
        return client_order_id in self.orderbook.child_order_ids

    def get_parent_of_child(self, child_client_order_id: str) -> str | None:
        """Get the parent ID of a child order.
        
        Args:
            child_client_order_id: Child order ID to resolve.
        
        Returns:
            Parent order ID if child exists, None otherwise.
        """
        with self.orderbook_lock:
            return self.orderbook.child_order_ids.get(child_client_order_id)

    def _get_parent_of_child_unlocked(self, child_client_order_id: str) -> str | None:
        """Internal: Get parent of child (assumes lock already held)."""
        return self.orderbook.child_order_ids.get(child_client_order_id)

    def _register_stealth_placement_under_root(
        self,
        client_order_id: str,
        original_stealth_order: dict,
    ) -> None:
        """Register a stealth placement uuid as a child of its root parent.

        Flat hierarchy (see ``agent.md``): every child links to the original root,
        never to an intermediate slice. When a stealth order reveals with
        ``anchor_repricing.allow_revealed_reprice=True`` the placement uuid sent to
        the exchange differs from ``stealth_order_id`` and represents a slice that
        must be linked to the chain's root, not become its own parent.

        Root resolution:
          * stealth has ``parent_order_id``  â†’ root is that parent_order_id
          * stealth has no ``parent_order_id`` â†’ stealth itself is the root

        No-ops when ``client_order_id == stealth_order_id`` (same logical order)
        or when the placement is already registered as a child.

        Safety net: stealth follow-ups created by our engine are already
        registered at creation time; this catches orphaned/recovered placements.
        """
        stealth_order_id = original_stealth_order.get("stealth_order_id")
        if not stealth_order_id or client_order_id == stealth_order_id:
            return
        if self.is_child_order(client_order_id):
            return

        root_parent = resolve_stealth_chain_root(original_stealth_order)
        if not root_parent:
            return

        # Seed the root parent's in-memory metadata BEFORE registering, so
        # downstream resolve_parent_target_movement / resolve_parent_replacement_state
        # see the real configured values instead of an empty cache. Without this,
        # follow-ups computed off the placement uuid's parent fall back to system
        # defaults for target_movement, producing prices that erode the user's
        # profit margin (root cause of follow_up_order_skipped_unprofitable).
        self._seed_parent_order_cache_from_db(root_parent)

        self.register_child_order(client_order_id, root_parent)

    def claim_follow_up_processing(self, processed_flag_name: str, client_order_id: str) -> bool:
        """Atomically claim processing rights for a follow-up order.

        Prevents duplicate follow-up creation by acquiring a per-(kind,
        client_order_id) token in the OrderBook's typed claim ledger.
        Returns False if already claimed or done.

        Args:
            processed_flag_name: Kind name ('filled' or 'cancelled') â€” accepted
                as a plain string for backward compatibility, but validated
                against :class:`FollowUpKind` at the boundary.
            client_order_id: Order to claim.

        Returns:
            True if claimed, False if already in progress/done.

        Example:
            >>> if engine.claim_follow_up_processing('filled', 'order_123'):
            ...     # Do follow-up work

        Note:
            Uses the typed OrderBook.try_claim_follow_up API, which validates
            the kind against FollowUpKind at the boundary.
        """
        return self.orderbook.try_claim_follow_up(processed_flag_name, client_order_id)

    def release_follow_up_processing(self, processed_flag_name: str, client_order_id: str) -> None:
        """Release a processing claim (on error, before retry).

        Args:
            processed_flag_name: Kind name ('filled' or 'cancelled').
            client_order_id: Order to release.

        Returns:
            None
        """
        self.orderbook.release_follow_up(processed_flag_name, client_order_id)

    def complete_follow_up_processing(self, processed_flag_name: str, client_order_id: str) -> None:
        """Mark follow-up processing as complete (prevents future retries).

        Args:
            processed_flag_name: Kind name ('filled' or 'cancelled').
            client_order_id: Order to complete.

        Returns:
            None
        """
        self.orderbook.complete_follow_up(processed_flag_name, client_order_id)

    @staticmethod
    def _terminal_follow_up_origin(
        *,
        order: dict,
        kind: FollowUpKind,
        original_stealth_order: Optional[dict],
    ) -> TerminalFollowUpOrigin:
        source_client_order_id = str(order["client_order_id"])
        source_stealth_order_id = None
        root_client_order_id = source_client_order_id
        if original_stealth_order is not None:
            source_stealth_order_id = str(
                original_stealth_order["stealth_order_id"]
            )
            root_client_order_id = str(
                resolve_stealth_chain_root(original_stealth_order)
            )
        exchange_order_id = order.get("order_id")
        return TerminalFollowUpOrigin(
            source_client_order_id=source_client_order_id,
            follow_up_kind=kind,
            source_exchange_order_id=(
                str(exchange_order_id) if exchange_order_id else None
            ),
            source_stealth_order_id=source_stealth_order_id,
            root_client_order_id=root_client_order_id,
        )

    def _apply_terminal_follow_up_result(
        self,
        result: TerminalFollowUpCommitResult,
    ) -> bool:
        """Publish one durable result to disposable memory, or pause."""

        if result.identity_conflict:
            get_runtime_controller().request_pause()
            self.log_message(
                "error",
                self.build_event_log_payload(
                    "terminal_follow_up_identity_conflict",
                    client_order_id=result.source_client_order_id,
                    parent_client_order_id=result.root_client_order_id,
                    follow_up_kind=result.follow_up_kind.value,
                    durable_decision=result.decision.value,
                ),
            )
            return False

        if result.decision is TerminalFollowUpDecision.CHILD_CREATED:
            child_client_order_id = result.follow_up_client_order_id
            if not child_client_order_id or not self.stealth_order_bridge:
                get_runtime_controller().request_pause()
                self.log_message(
                    "error",
                    self.build_event_log_payload(
                        "terminal_follow_up_committed_child_unavailable",
                        client_order_id=result.source_client_order_id,
                        parent_client_order_id=result.root_client_order_id,
                        child_client_order_id=child_client_order_id,
                    ),
                )
                return False

            committed_order = (
                self.stealth_order_bridge.stealth_manager
                ._get_stealth_order(child_client_order_id)
            )
            if committed_order is None or not self._seed_parent_order_cache_from_db(
                child_client_order_id
            ):
                get_runtime_controller().request_pause()
                self.log_message(
                    "error",
                    self.build_event_log_payload(
                        "terminal_follow_up_committed_child_hydration_failed",
                        client_order_id=result.source_client_order_id,
                        parent_client_order_id=result.root_client_order_id,
                        child_client_order_id=child_client_order_id,
                    ),
                )
                return False

            if result.root_replacement_count is not None:
                with self.orderbook_lock:
                    root_entry = self.orderbook.parent_order_ids.get(
                        result.root_client_order_id
                    )
                    if root_entry is None:
                        get_runtime_controller().request_pause()
                        return False
                    root_entry["current_order_replacement"] = max(
                        int(root_entry.get("current_order_replacement", 0)),
                        int(result.root_replacement_count),
                    )

        self.log_message(
            "order",
            self.build_event_log_payload(
                "terminal_follow_up_decision_replayed"
                if result.replayed
                else "terminal_follow_up_decision_committed",
                client_order_id=result.source_client_order_id,
                parent_client_order_id=result.root_client_order_id,
                child_client_order_id=result.follow_up_client_order_id,
                follow_up_kind=result.follow_up_kind.value,
                decision=result.decision.value,
            ),
        )
        return True

    def _replay_existing_terminal_follow_up(
        self,
        origin: TerminalFollowUpOrigin,
    ) -> Optional[bool]:
        """Return ``None`` when absent, otherwise whether replay published."""

        try:
            existing = (
                self.terminal_follow_up_persistence
                .get_terminal_follow_up_decision(origin)
            )
        except Exception as exc:
            get_runtime_controller().request_pause()
            self.release_follow_up_processing(
                origin.follow_up_kind,
                origin.source_client_order_id,
            )
            self.log_message(
                "error",
                self.build_event_log_payload(
                    "terminal_follow_up_decision_lookup_failed",
                    client_order_id=origin.source_client_order_id,
                    follow_up_kind=origin.follow_up_kind.value,
                    error=str(exc),
                ),
            )
            return False
        if existing is None:
            return None
        return self._finish_terminal_follow_up_result(existing)

    def _finish_terminal_follow_up_result(
        self,
        result: TerminalFollowUpCommitResult,
    ) -> bool:
        """Close and discard the local claim after durable state is publishable.

        The database decision owns replay safety.  ``ClaimLedger`` only fences
        concurrent work in this process, so retaining a completed slot would
        recreate an unbounded in-memory decision ledger.
        """

        if self._apply_terminal_follow_up_result(result):
            self.complete_follow_up_processing(
                result.follow_up_kind,
                result.source_client_order_id,
            )
            self.orderbook.discard_completed_follow_up(
                result.follow_up_kind,
                result.source_client_order_id,
            )
            return True
        self.release_follow_up_processing(
            result.follow_up_kind,
            result.source_client_order_id,
        )
        return False

    def _record_final_terminal_follow_up(
        self,
        origin: TerminalFollowUpOrigin,
        decision: TerminalFollowUpDecision,
        *,
        context: dict,
    ) -> bool:
        """Persist one immutable final decision and publish it locally."""

        try:
            result = (
                self.terminal_follow_up_persistence
                .record_terminal_follow_up_decision(
                    origin,
                    decision,
                    context=context,
                )
            )
        except Exception as exc:
            get_runtime_controller().request_pause()
            self.release_follow_up_processing(
                origin.follow_up_kind,
                origin.source_client_order_id,
            )
            self.log_message(
                "error",
                self.build_event_log_payload(
                    "terminal_follow_up_decision_persist_failed",
                    client_order_id=origin.source_client_order_id,
                    parent_client_order_id=origin.root_client_order_id,
                    follow_up_kind=origin.follow_up_kind.value,
                    attempted_decision=decision.value,
                    error=str(exc),
                ),
            )
            return False

        return self._finish_terminal_follow_up_result(result)

    def register_child_order(
        self,
        child_client_order_id: str,
        parent_client_order_id: str,
    ) -> None:
        """Register a child order under a parent in the orderbook.
        
        Maintains bidirectional mappings and increments replacement count:
        - parent_order_ids[parent][orders] list contains child
        - child_order_ids[child] points to parent
        - Increments parent's current_order_replacement counter
        
        Args:
            child_client_order_id: The child order to register.
            parent_client_order_id: The parent order to register under.
        Returns:
            None
        
        Example:
            >>> engine.register_child_order('child_123', 'parent_123')
            >>> # Now child_123 is tracked as child of parent_123 and count is incremented
        """
        # Contract guard: never register a phantom child. Passing None
        # here would consume a replacement slot and corrupt child linkage.
        if child_client_order_id is None:
            self.log_message(
                "error",
                self.build_event_log_payload(
                    "register_child_order_rejected_null_child",
                    parent_client_order_id=parent_client_order_id,
                    child_client_order_id=None,
                ),
            )
            return

        # Flag to track if this is a new registration
        is_new_child = False
        registered_now = False
        
        with self.orderbook_lock:
            # Ensure parent entry exists
            if parent_client_order_id not in self.orderbook.parent_order_ids:
                self.orderbook.parent_order_ids[parent_client_order_id] = {
                    "orders": [],
                    "target_movement": {"movement": 0, "type": "P"},
                    "max_order_replacement": getattr(
                        self.orderbook,
                        "default_max_order_replacement",
                        DEFAULT_MAX_ORDER_REPLACEMENT,
                    ),
                    "current_order_replacement": 0,
                }
            
            # Add child to parent's orders list if not already there
            if child_client_order_id not in self.orderbook.parent_order_ids[parent_client_order_id]["orders"]:
                self.orderbook.parent_order_ids[parent_client_order_id]["orders"].append(child_client_order_id)
                registered_now = True

                # Generic placement discovery retains its existing durable
                # increment. Terminal children bypass this method entirely:
                # their lineage and budget are already one DB transaction.
                self.orderbook.parent_order_ids[parent_client_order_id]["current_order_replacement"] += 1
                is_new_child = True
            
            # Map child to parent
            self.orderbook.child_order_ids[child_client_order_id] = parent_client_order_id
        
        # âœ… ONLY increment in database if this is actually a new child registration
        # CRITICAL: Do not increment if child was already registered - prevents duplicate counts
        if is_new_child:
            new_count = self.parent_persistence.increment_order_parent_replacement_count(
                parent_client_order_id
            )
            
            if new_count is not None:
                self.log_message(
                "order",
                self.build_event_log_payload(
                    "child_order_registered",
                    parent_client_order_id=parent_client_order_id,
                    child_client_order_id=child_client_order_id,
                    new_replacement_count=new_count,
                ),
            )
        else:
            if not registered_now:
                # âš ï¸ REGRESSION DETECTOR: register_child_order() was called for a (child, parent) pair
                # that was already registered. This is almost always a bug â€” most likely a duplicate
                # call site in the event handling path. The DB increment is correctly skipped here,
                # but surface the duplicate so the offending caller can be fixed.
                self.log_message(
                    "warning",
                    self.build_event_log_payload(
                        "child_order_register_duplicate_skipped",
                        parent_client_order_id=parent_client_order_id,
                        child_client_order_id=child_client_order_id,
                        details={
                            "reason": "child_already_registered_under_parent",
                            "action": "db_increment_skipped",
                        },
                    ),
                )

    def _update_dashboard_order_status(self, client_order_id: str, order: dict, status: str) -> None:
        """Update dashboard with current order status.
        
        Extracts order details and pushes to dashboard, plus logs the update.
        
        Args:
            client_order_id: The order's client order ID.
            order: Order data dict.
            status: Order status (OPEN, CANCELLED, FILLED, FAILED, etc.).
        
        Returns:
            None
        
        Example:
            >>> self._update_dashboard_order_status('order_123', order_data, 'FILLED')
        """
        order_side = resolve_order_side(order)
        order_size = resolve_order_size(order)
        filled_size = safe_float(order.get("filled_size"), default=0.0)
        
        # Push to dashboard
        self.projection_sink.publish_order_update(client_order_id, {
            "order_id": order.get("id", client_order_id),
            "client_order_id": client_order_id,
            "product_id": order.get("product_id"),
            "side": order_side,
            "size": order_size,
            "price": order.get("limit_price"),
            "filled_size": filled_size,
            "status": status,
        })
        
        # Log the update
        product_id = order.get("product_id", "UNKNOWN")
        if status == OrderStatus.FAILED:
            self.projection_sink.publish_log_entry(
                "ERROR",
                f"Order FAILED: {product_id} {order_side} - "
                "Check account balance/margin",
            )
        elif status == OrderStatus.OPEN:
            self.projection_sink.publish_log_entry(
                "INFO",
                f"Order OPEN: {product_id} {order_side} {order_size}",
            )
        elif status == OrderStatus.CANCELLED:
            self.projection_sink.publish_log_entry(
                "INFO",
                f"Order CANCELLED: {product_id} {order_side} {order_size}",
            )
        elif status == OrderStatus.FILLED:
            self.projection_sink.publish_log_entry(
                "INFO",
                f"Order FILLED: {product_id} {order_side} {order_size}",
            )

    def _is_external_order(self, client_order_id: str) -> bool:
        """Check if an order is external (not created by our engine).
        
        External orders are ones placed directly via Coinbase UI or API,
        not by our automated order engine.

        Resolution order:
            1. If the cached parent entry carries ``externally_created=True``
               (set by :meth:`_ensure_order_parent_row_exists`) â†’ external.
            2. Otherwise, an order we have no record of (neither parent nor
               child in the in-memory orderbook) is external. This is the
               legacy path retained for callers that look up COIDs we have
               not yet hoisted into the cache.
        
        Args:
            client_order_id: The order's client order ID.
        
        Returns:
            True if order is external (not in our orderbook), False if it's ours.
        
        Example:
            >>> if self._is_external_order('order_123'):
            ...     # Just track it, don't create follow-ups
        """
        with self.orderbook_lock:
            cached = self.orderbook.parent_order_ids.get(client_order_id)
            if cached is not None:
                return bool(cached.get("externally_created", False))
            in_child_cache = client_order_id in self.orderbook.child_order_ids
        return not in_child_cache

    def _handle_external_order_tracking(
        self,
        client_order_id: str,
        order: dict,
        event_type: str,
        processed_flag_name: str = None,
    ) -> bool:
        """Track external orders (for record-keeping, no follow-ups).
        
        For external orders that we didn't create:
        - Creates a parent entry for tracking purposes
        - Logs the event with appropriate context
        - Completes follow-up processing to prevent retries
        
        Args:
            client_order_id: The order's client order ID.
            order: Order data dict.
            event_type: Type of event ('cancelled' or 'filled').
            processed_flag_name: Flag dict name for completion ('cancelled' or 'filled').
        
        Returns:
            True (indicating we handled this external order and should return early).
        
        Example:
            >>> if self._handle_external_order_tracking('order_123', order, 'cancelled', 'cancelled'):
            ...     return  # Already handled
        """
        # Create a parent entry for tracking purposes only
        with self.orderbook_lock:
            is_parent, parent_client_order_id = self.resolve_parent_client_order_id(
                client_order_id,
                order=order,
                create_parent=True,
                status=event_type.upper(),
                externally_created=True,
            )
        
        # Log the external order event
        event_name = f"external_order_{event_type}"
        self.log_message(
            "order",
            self.build_follow_up_log_payload(
                event_name,
                source_order=order,
                parent_client_order_id=parent_client_order_id,
                details={"reason": "external_order_no_follow_up"},
            ),
        )
        
        # Complete processing to prevent follow-up retries
        if processed_flag_name:
            self.complete_follow_up_processing(processed_flag_name, client_order_id)
            self.orderbook.discard_completed_follow_up(
                processed_flag_name,
                client_order_id,
            )

        # The database marker now owns replay classification.  Retaining the
        # process-local parent entry for every terminal external order creates
        # an unbounded shared-account history cache.
        with self.orderbook_lock:
            cached = self.orderbook.parent_order_ids.get(client_order_id)
            if cached and cached.get("externally_created"):
                self.orderbook.parent_order_ids.pop(client_order_id, None)
        
        return True

    def build_follow_up_log_payload(
        self,
        event: str,
        source_order: dict = None,
        parent_client_order_id: str = None,
        parent_target_movement = None,
        new_order: dict = None,
        attempted_new_order: dict = None,
        details: dict = None,
    ) -> dict:
        """Build structured log payload for follow-up order events.
        
        Args:
            event: Event name.
            source_order: Original order that triggered follow-up.
            parent_client_order_id: Parent order ID.
            parent_target_movement: Parent order's target movement percentage.
            new_order: Newly placed order data.
            attempted_new_order: Order data if placement failed.
            details: Additional details dict.
        
        Returns:
            Structured log payload dict.
        
        Example:
            >>> payload = engine.build_follow_up_log_payload(
            ...     'follow_up_order_placed',
            ...     source_order=order,
            ...     new_order={'client_order_id': 'new_123'}
            ... )
        """
        payload = {"event": event}

        if parent_client_order_id is not None:
            payload["parent_client_order_id"] = parent_client_order_id

        if parent_target_movement is not None:
            payload["parent_target_movement"] = parent_target_movement

        if source_order is not None:
            payload["source"] = self.build_order_log_context(source_order)

        if new_order is not None:
            payload["new"] = new_order

        if attempted_new_order is not None:
            payload["attempted_new"] = attempted_new_order

        if details:
            payload["details"] = details

        return payload

    def on_open(self) -> None:
        """Callback when websocket connection opens.
        
        Returns:
            None
        """
        self.log_message("connection", "Connection Opened!")

    @staticmethod
    def _ticker_products_in_event(event: Dict[str, Any]) -> List[str]:
        """Return valid product IDs represented by one ticker event envelope."""

        tickers = event.get("tickers") if isinstance(event, dict) else None
        if not isinstance(tickers, list):
            return []
        return [
            str(product_id)
            for ticker in tickers
            if isinstance(ticker, dict)
            for product_id in (ticker.get("product_id"),)
            if product_id
        ]

    @staticmethod
    def _ticker_event_time(event: Dict[str, Any]) -> Optional[float]:
        """Return a comparable UTC timestamp for one internal ticker envelope."""

        if not isinstance(event, dict):
            return None
        value = event.get(_COINBASE_MESSAGE_TIMESTAMP_KEY)
        if not isinstance(value, str) or not value:
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.utcoffset() is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()

    def _get_ticker_ingress_lock(self) -> threading.Lock:
        """Lazily support focused tests that construct a bare engine."""

        lock = getattr(self, "_ticker_ingress_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._ticker_ingress_lock = lock
        return lock

    def _enqueue_ticker_event_with_recovery(
        self,
        channel: str,
        queued_event: Dict[str, Any],
    ) -> tuple[int, Dict[str, int]]:
        """Enqueue a ticker or replace a full backlog with one reset boundary.

        The newest candidate by Coinbase envelope time is retained (the
        current event wins ties or absent timestamps). Every discarded event
        is counted by product and attached to the retained envelope; the ticker
        worker publishes those reset markers to the stealth scheduler before
        publishing the retained tickers.
        """

        ticker_queue = self.event_queue[channel]
        with self._get_ticker_ingress_lock():
            try:
                ticker_queue.put_nowait(queued_event)
                return 0, {}
            except Full:
                discarded_events = []
                while True:
                    try:
                        discarded_events.append(ticker_queue.get_nowait())
                    except Empty:
                        break
                    else:
                        ticker_queue.task_done()

                candidates = [*discarded_events, queued_event]
                candidate_event_times = [
                    self._ticker_event_time(candidate)
                    for candidate in candidates
                ]
                retained_index = max(
                    range(len(candidates)),
                    key=lambda index: (
                        candidate_event_times[index] is not None,
                        candidate_event_times[index]
                        if candidate_event_times[index] is not None
                        else float("-inf"),
                        index,
                    ),
                )
                retained_event = candidates[retained_index]

                reset_counts: Dict[str, int] = {}
                for candidate_index, discarded_event in enumerate(candidates):
                    inherited_reset_counts = (
                        discarded_event.get(
                            _TICKER_CONTINUITY_RESET_COUNTS_KEY,
                            {},
                        )
                        if isinstance(discarded_event, dict)
                        else {}
                    )
                    if isinstance(inherited_reset_counts, dict):
                        for product_id, inherited_count in (
                            inherited_reset_counts.items()
                        ):
                            if (
                                product_id
                                and isinstance(inherited_count, int)
                                and not isinstance(inherited_count, bool)
                                and inherited_count > 0
                            ):
                                normalized_product_id = str(product_id)
                                reset_counts[normalized_product_id] = (
                                    reset_counts.get(normalized_product_id, 0)
                                    + inherited_count
                                )
                    if candidate_index == retained_index:
                        continue
                    for product_id in self._ticker_products_in_event(
                        discarded_event
                    ):
                        reset_counts[product_id] = (
                            reset_counts.get(product_id, 0) + 1
                        )
                if reset_counts:
                    retained_event[_TICKER_CONTINUITY_RESET_COUNTS_KEY] = (
                        reset_counts
                    )

                # Producers are serialized by _ticker_ingress_lock and the
                # backlog was just drained, so this non-blocking put cannot
                # legitimately fail.  Let an impossible failure surface.
                ticker_queue.put_nowait(retained_event)
                return len(discarded_events), reset_counts

    def _ensure_user_stream_state(self) -> None:
        """Lazily install the processor for narrow reducer-only test engines."""

        self._get_user_feed_processor()

    def _get_user_feed_processor(self) -> UserFeedProcessor:
        processor = self.__dict__.get("_user_feed_processor")
        if processor is None:
            processor = UserFeedProcessor(
                self,
                max_pending=getattr(self, "queue_maxsize", 10_000),
                clock=lambda: monotonic(),
            )
            self.__dict__["_user_feed_processor"] = processor
        return processor

    def get_user_feed_metrics(self) -> dict:
        """Return the processor's coherent operational metrics snapshot."""

        return self._get_user_feed_processor().snapshot_metrics()

    @property
    def _user_feed_lock(self):
        return self._get_user_feed_processor()._user_feed_lock

    @property
    def _user_reducer_lock(self):
        return self._get_user_feed_processor()._user_reducer_lock

    @property
    def _user_generation_condition(self):
        return self._get_user_feed_processor()._user_generation_condition

    @property
    def _user_feed_phase(self):
        return self._get_user_feed_processor()._user_feed_phase

    @_user_feed_phase.setter
    def _user_feed_phase(self, value) -> None:
        self._get_user_feed_processor()._user_feed_phase = value

    @property
    def _user_stream_generation(self):
        return self._get_user_feed_processor()._user_stream_generation

    @property
    def _user_last_sequence_num(self):
        return self._get_user_feed_processor()._user_last_sequence_num

    @property
    def _user_last_envelope_payload(self):
        return self._get_user_feed_processor()._user_last_envelope_payload

    @property
    def _user_bootstrap_orders(self):
        return self._get_user_feed_processor()._user_bootstrap_orders

    @_user_bootstrap_orders.setter
    def _user_bootstrap_orders(self, value) -> None:
        self._get_user_feed_processor()._user_bootstrap_orders = value

    @property
    def _user_bootstrap_metadata(self):
        return self._get_user_feed_processor()._user_bootstrap_metadata

    @_user_bootstrap_metadata.setter
    def _user_bootstrap_metadata(self, value) -> None:
        self._get_user_feed_processor()._user_bootstrap_metadata = value

    @property
    def _user_bootstrap_deadline_monotonic(self):
        return self._get_user_feed_processor()._user_bootstrap_deadline_monotonic

    @_user_bootstrap_deadline_monotonic.setter
    def _user_bootstrap_deadline_monotonic(self, value) -> None:
        self._get_user_feed_processor()._user_bootstrap_deadline_monotonic = value

    @property
    def _user_stream_reconnect_event(self):
        return self._get_user_feed_processor()._user_stream_reconnect_event

    @property
    def _user_generation_inflight(self):
        return self._get_user_feed_processor()._user_generation_inflight

    @property
    def _user_order_dispatcher(self):
        return self._get_user_feed_processor().dispatcher

    @_user_order_dispatcher.setter
    def _user_order_dispatcher(self, value) -> None:
        self._get_user_feed_processor().dispatcher = value

    def _configured_private_channels(self) -> Tuple[str, ...]:
        """Return channels owned by the single authenticated connection."""

        explicit = getattr(self.subscription, "private_channels", None)
        if isinstance(explicit, (list, tuple)):
            return tuple(dict.fromkeys(explicit))

        channels = tuple(getattr(self.subscription, "channels", ()) or ())
        payload_channels = tuple(
            channel for channel in channels if channel in _PRIVATE_CHANNELS
        )
        if not payload_channels:
            return ()
        return tuple(
            channel
            for channel in channels
            if channel in _PRIVATE_CHANNELS
            or channel == ChannelType.HEARTBEATS.value
        )

    def _configured_public_channels(self) -> Tuple[str, ...]:
        """Return channels owned by each redundant market-data connection."""

        explicit = getattr(self.subscription, "public_channels", None)
        if isinstance(explicit, (list, tuple)):
            return tuple(dict.fromkeys(explicit))

        channels = tuple(getattr(self.subscription, "channels", ()) or ())
        return tuple(channel for channel in channels if channel not in _PRIVATE_CHANNELS)

    def _configured_event_channels(self) -> Tuple[str, ...]:
        """Return the single deduplicated worker/queue channel union."""

        public_channels = self._configured_public_channels()
        private_channels = self._configured_private_channels()
        has_explicit_roles = any(
            isinstance(
                getattr(self.subscription, attribute, None),
                (list, tuple),
            )
            for attribute in ("public_channels", "private_channels")
        )
        if has_explicit_roles:
            return tuple(dict.fromkeys(public_channels + private_channels))
        channels = tuple(getattr(self.subscription, "channels", ()) or ())
        return tuple(dict.fromkeys(channels))

    def _private_reducer_queue_channel(self) -> Optional[str]:
        """Return the one local queue that preserves private connection order."""

        private_channels = self._configured_private_channels()
        for channel in (
            ChannelType.USER.value,
            ChannelType.FUTURES_BALANCE_SUMMARY.value,
            ChannelType.HEARTBEATS.value,
        ):
            if channel in private_channels:
                return channel
        return None

    def _configured_websocket_connection_count(self) -> int:
        public_count = (
            self.websocket_thread_maximum
            if self._configured_public_channels()
            else 0
        )
        private_count = 1 if self._configured_private_channels() else 0
        return public_count + private_count

    def _begin_user_stream_generation(
        self,
        reconnect_event: Optional[threading.Event] = None,
    ) -> int:
        return self._get_user_feed_processor()._begin_user_stream_generation(
            reconnect_event
        )

    def _mark_user_stream_desynchronized(
        self,
        *,
        generation: Optional[int],
        reason: str,
        **details,
    ) -> bool:
        return self._get_user_feed_processor()._mark_user_stream_desynchronized(
            generation=generation,
            reason=reason,
            **details,
        )

    def _check_user_bootstrap_timeout(self) -> bool:
        return self._get_user_feed_processor()._check_user_bootstrap_timeout()

    def on_user_message(self, msg: str, *, generation: int) -> None:
        self._get_user_feed_processor().on_user_message(
            msg,
            generation=generation,
        )

    def process_user_envelope(self, envelope: UserStreamEnvelope) -> None:
        self._get_user_feed_processor().process_user_envelope(envelope)

    def process_private_envelope(self, envelope: UserStreamEnvelope) -> None:
        self._get_user_feed_processor().process_private_envelope(envelope)

    def _process_user_positions_safely(self, event: dict) -> None:
        self._get_user_feed_processor()._process_user_positions_safely(event)

    def _validate_complete_user_order(self, order: dict) -> List[str]:
        return self._get_user_feed_processor()._validate_complete_user_order(
            order
        )

    def _process_dispatched_user_order(
        self,
        generation: int,
        order: dict,
        observation_metadata: OrderObservationMetadata,
    ) -> None:
        self._get_user_feed_processor()._process_dispatched_user_order(
            generation,
            order,
            observation_metadata,
        )

    def _dispatch_live_user_orders(
        self,
        event: dict,
        *,
        dispatch_async: bool,
        generation: int,
        require_complete_rows: bool,
        sequence_num: Optional[int] = None,
        exchange_timestamp: Optional[str] = None,
        wire_event_type: Optional[str] = None,
        observation_source: ExecutionObservationSource = (
            ExecutionObservationSource.WS_USER
        ),
        pending_live_orders: Optional[
            List[tuple[dict, OrderObservationMetadata]]
        ] = None,
    ) -> bool:
        return self._get_user_feed_processor()._dispatch_live_user_orders(
            event,
            dispatch_async=dispatch_async,
            generation=generation,
            require_complete_rows=require_complete_rows,
            sequence_num=sequence_num,
            exchange_timestamp=exchange_timestamp,
            wire_event_type=wire_event_type,
            observation_source=observation_source,
            pending_live_orders=pending_live_orders,
        )

    def _dispatch_validated_user_orders(
        self,
        valid_orders: List[tuple[dict, OrderObservationMetadata]],
        *,
        dispatch_async: bool,
        generation: int,
    ) -> bool:
        return self._get_user_feed_processor()._dispatch_validated_user_orders(
            valid_orders,
            dispatch_async=dispatch_async,
            generation=generation,
        )

    def on_message(self, msg: str) -> None:
        """Process incoming websocket message.
        
        Parses JSON, deduplicates events using EventBridge, and enqueues for processing.
        
        Args:
            msg: Raw websocket message (JSON string).
        
        Returns:
            None
        """
        ticker_envelope_received_monotonic = monotonic()
        try:
            json_msg = json.loads(msg)
            channel = json_msg.get("channel")
            message_timestamp = json_msg.get("timestamp")

            if any((
                "events" not in json_msg,
                channel == ChannelType.SUBSCRIPTIONS.value,
                not channel,
                channel in _PRIVATE_CHANNELS,
                channel not in self.event_queue,
            )):
                return

            for event in json_msg["events"]:
                queued_event = deepcopy(event)
                # Atomic claim: under EventProcessor's dedup lock, check all
                # buckets and add to the current bucket in one step. This
                # prevents the fan-out race where N WSClient threads all
                # observe "new" for the same payload and all enqueue it.
                # The legacy is_duplicate_event/mark_event_seen pair was
                # racy across threads â€” do not reintroduce it here.
                if not self.evt_bridge.claim_event(queued_event):
                    continue

                if channel == ChannelType.TICKER.value:
                    # Coinbase envelope and local receipt metadata are
                    # socket-specific. Attach both only after the payload wins
                    # the atomic fan-out claim so redundant public sockets
                    # retain one event identity.
                    if message_timestamp is not None:
                        queued_event[_COINBASE_MESSAGE_TIMESTAMP_KEY] = (
                            message_timestamp
                        )
                    queued_event[_TICKER_RECEIVED_MONOTONIC_KEY] = (
                        ticker_envelope_received_monotonic
                    )

                try:
                    if channel == ChannelType.TICKER.value:
                        discarded_count, reset_counts = (
                            self._enqueue_ticker_event_with_recovery(
                                channel,
                                queued_event,
                            )
                        )
                        if discarded_count:
                            self.log_message(
                                "warning",
                                self.build_event_log_payload(
                                    "ticker_event_queue_recovered",
                                    channel=channel,
                                    discarded_event_count=discarded_count,
                                    continuity_reset_counts=reset_counts,
                                ),
                            )
                    else:
                        self.event_queue[channel].put(
                            queued_event,
                            timeout=0.01,
                        )

                except Full:
                    self.log_message(
                        "warning",
                        self.build_event_log_payload(
                            "event_queue_full",
                            channel=channel,
                            **self.include_debug_fields(dropped_event=event),
                        ),
                    )

        except Exception as e:
            self.log_message(
                "error",
                self.build_event_log_payload(
                    "websocket_message_processing_exception",
                    error=str(e),
                    raw_message=msg,
                ),
            )

    def process_user_event(
        self,
        event: dict,
        *,
        dispatch_async: bool = False,
        generation: Optional[int] = None,
        sequence_num: Optional[int] = None,
        exchange_timestamp: Optional[str] = None,
        wire_event_type: Optional[str] = None,
        pending_live_orders: Optional[
            List[tuple[dict, OrderObservationMetadata]]
        ] = None,
    ) -> None:
        """Reduce one authenticated event without conflating wire and status.

        Direct calls remain synchronous for compatibility. Production private
        envelopes pass ``dispatch_async=True`` after ordered bootstrap
        reduction, which preserves FIFO per ``client_order_id``.
        """

        self._ensure_user_stream_state()
        if not isinstance(event, dict):
            self.log_message(
                "event",
                self.build_event_log_payload("user_event_ignored"),
            )
            return

        event_type = str(event.get("type") or "").lower()
        wire_types = {
            WebSocketEventType.SNAPSHOT.value,
            WebSocketEventType.UPDATE.value,
            WebSocketEventType.PATCH.value,
        }
        legacy_types = {
            OrderStatus.OPEN.value.lower(),
            OrderStatus.FILLED.value.lower(),
            OrderStatus.CANCELLED.value.lower(),
        }
        if event_type not in wire_types | legacy_types:
            self.log_message(
                "event",
                self.build_event_log_payload(
                    "user_event_ignored",
                    event_type=event_type or None,
                    **self.include_debug_fields(received_event=event),
                ),
            )
            return

        if (
            event_type in wire_types
            and "orders" not in event
            and "positions" not in event
        ):
            self._mark_user_stream_desynchronized(
                generation=generation,
                reason="invalid_user_event_payload",
                event_type=event_type,
            )
            return

        with self._user_feed_lock:
            active_generation = self._user_stream_generation
        if generation is None:
            generation = active_generation
        if generation != active_generation:
            return

        # Position snapshots are an independent member of the authenticated
        # event. Process them before the order reducer so an order-protocol
        # failure cannot suppress a valid position update.
        self._process_user_positions_safely(event)

        if event_type in wire_types and "orders" not in event:
            return

        if event_type in legacy_types:
            self._dispatch_live_user_orders(
                event,
                dispatch_async=dispatch_async,
                generation=generation,
                require_complete_rows=False,
                sequence_num=sequence_num,
                exchange_timestamp=exchange_timestamp,
                wire_event_type=wire_event_type or event_type,
                pending_live_orders=pending_live_orders,
            )
            return

        completed_snapshot = None
        protocol_failure = None
        protocol_failure_details = {}
        dispatch_live = False
        with self._user_feed_lock:
            if generation != self._user_stream_generation:
                return
            phase = self._user_feed_phase

            if event_type == WebSocketEventType.SNAPSHOT.value:
                if phase == UserFeedPhase.DESYNCHRONIZED:
                    return
                if phase in (
                    UserFeedPhase.AWAITING_SNAPSHOT,
                    UserFeedPhase.LIVE,
                ):
                    self._user_bootstrap_orders = {}
                    self._user_bootstrap_metadata = {}
                    self._user_feed_phase = UserFeedPhase.BOOTSTRAPPING
                    self._user_bootstrap_deadline_monotonic = (
                        monotonic() + _USER_BOOTSTRAP_TIMEOUT_SECONDS
                    )
                phase = self._user_feed_phase
            elif phase == UserFeedPhase.AWAITING_SNAPSHOT:
                protocol_failure = "delta_before_initial_snapshot"
            elif phase == UserFeedPhase.DESYNCHRONIZED:
                return

            if protocol_failure is None:
                phase = self._user_feed_phase
                if phase == UserFeedPhase.BOOTSTRAPPING:
                    if "orders" in event:
                        page_orders = event.get("orders")
                        if not isinstance(page_orders, list):
                            protocol_failure = "invalid_bootstrap_orders_payload"
                        else:
                            for order in page_orders:
                                invalid_fields = (
                                    self._validate_complete_user_order(order)
                                )
                                if invalid_fields:
                                    protocol_failure = (
                                        "incomplete_bootstrap_order_row"
                                    )
                                    protocol_failure_details = {
                                        "client_order_id": (
                                            order.get("client_order_id")
                                            if isinstance(order, dict)
                                            else None
                                        ),
                                        "missing_fields": invalid_fields,
                                    }
                                    break
                                client_order_id = order["client_order_id"]
                                existing = self._user_bootstrap_orders.get(
                                    client_order_id
                                )
                                if existing is not None and existing != order:
                                    protocol_failure = (
                                        "conflicting_duplicate_bootstrap_order"
                                    )
                                    break
                                if existing is None:
                                    self._user_bootstrap_orders[
                                        client_order_id
                                    ] = deepcopy(order)
                                    self._user_bootstrap_metadata[
                                        client_order_id
                                    ] = OrderObservationMetadata(
                                        source=(
                                            ExecutionObservationSource
                                            .WS_SNAPSHOT
                                        ),
                                        generation=generation,
                                        sequence_num=sequence_num,
                                        exchange_timestamp=(
                                            exchange_timestamp
                                        ),
                                        wire_event_type=(
                                            wire_event_type or event_type
                                        ),
                                    )

                            if (
                                protocol_failure is None
                                and len(page_orders) < _USER_SNAPSHOT_PAGE_SIZE
                            ):
                                completed_snapshot = [
                                    (
                                        snapshot_order,
                                        self._user_bootstrap_metadata[
                                            client_order_id
                                        ],
                                    )
                                    for client_order_id, snapshot_order
                                    in self._user_bootstrap_orders.items()
                                ]
                                self._user_bootstrap_orders = {}
                                self._user_bootstrap_metadata = {}
                                self._user_bootstrap_deadline_monotonic = None
                                self._user_feed_phase = UserFeedPhase.LIVE
                elif phase == UserFeedPhase.LIVE:
                    dispatch_live = event_type in {
                        WebSocketEventType.UPDATE.value,
                        WebSocketEventType.PATCH.value,
                    }

        if protocol_failure is not None:
            self._mark_user_stream_desynchronized(
                generation=generation,
                reason=protocol_failure,
                event_type=event_type,
                **protocol_failure_details,
            )
            return

        if completed_snapshot is not None:
            snapshot_orders = [
                order for order, _metadata in completed_snapshot
            ]
            # Compare the complete venue set against prior belief before the
            # side-effect-free in-memory hydration changes that belief.
            self.snapshot_drift_check(
                {
                    order["client_order_id"]
                    for order in snapshot_orders
                },
                source="ws_user_snapshot",
            )
            self._hydrate_orderbook_from_ws_snapshot(snapshot_orders)
            try:
                for snapshot_order, metadata in completed_snapshot:
                    normalized_snapshot = deepcopy(snapshot_order)
                    normalized_snapshot["product_type"] = (
                        self.normalize_product_type(normalized_snapshot)
                    )
                    client_order_id = str(
                        normalized_snapshot["client_order_id"]
                    )
                    with self._get_coid_handler_lock(client_order_id):
                        self._ensure_order_parent_row_exists(
                            normalized_snapshot
                        )
                        self._record_execution_observation(
                            normalized_snapshot,
                            metadata,
                            allow_automation=False,
                            raw_payload=snapshot_order,
                        )
            except Exception as exc:
                get_runtime_controller().request_pause()
                self._mark_user_stream_desynchronized(
                    generation=generation,
                    reason="snapshot_observation_persistence_failed",
                    error=str(exc),
                )
                return

        if dispatch_live:
            self._dispatch_live_user_orders(
                event,
                dispatch_async=dispatch_async,
                generation=generation,
                require_complete_rows=True,
                sequence_num=sequence_num,
                exchange_timestamp=exchange_timestamp,
                wire_event_type=wire_event_type or event_type,
                pending_live_orders=pending_live_orders,
            )

    def process_futures_balance_summary_event(self, event: dict) -> None:
        """Process futures balance summary event and update fee regime state."""
        if not self.fee_manager:
            return

        if not isinstance(event, dict):
            return

        fcm_balance_summary = event.get("fcm_balance_summary")
        if isinstance(fcm_balance_summary, dict):
            self.fee_manager.update_margin_window_from_summary(fcm_balance_summary)

    def snapshot_drift_check(
        self,
        ws_client_order_ids,
        *,
        source: str = "ws_user_snapshot",
    ) -> dict:
        """Compare a venue-reported set of open ``client_order_id`` values
        against what is currently in the in-memory orderbook and log any
        drift.

        Read-only by design. The live update path remains the only writer
        to ``self.orderbook.order``; this method is a continuous self-check
        intended to surface dropped WebSocket frames or missed
        reconnect-snapshot deltas without mutating engine state.

        Logged drift cases:
          * ``ws_only`` â€” venue reports the order is open but our in-memory
            orderbook has no record of it. Most common cause: the WS
            connection dropped after the order was placed but before the
            OPEN delta arrived.
          * ``in_memory_only`` â€” we believe the order is open but the
            venue's snapshot does not include it. Most common cause: a
            FILLED or CANCELLED delta was dropped during a reconnect.

        Args:
            ws_client_order_ids: Iterable of ``client_order_id`` strings
                from the WS snapshot frame.
            source: Free-form label written into log records so multiple
                callers (e.g. WS snapshot, periodic auditor, manual
                operator probe) are distinguishable in audit queries.

        Returns:
            Dict with counts: ``{"ws_only": [...], "in_memory_only": [...],
            "in_sync_count": int, "source": source}``.
        """
        ws_ids = {coid for coid in ws_client_order_ids if coid}

        # Snapshot in-memory state under the lock, including each entry's
        # last-known status / product / cumulative_quantity so the drift
        # log can identify *what* the orphan actually is (leaked FILLED,
        # stuck OPEN, never-confirmed placement, etc.) instead of just
        # surfacing a bare client_order_id.
        #
        # Apples-to-apples principle: the venue's open-orders snapshot
        # only contains orders the exchange currently considers open
        # (OPEN, plus legacy synthetic UPDATE compatibility). Comparing it
        # ever stored â€” including transient PENDING/CANCEL_QUEUED entries
        # mid-placement and terminal FILLED/CANCELLED/FAILED entries
        # awaiting bookkeeping cleanup â€” produces guaranteed false
        # positives. Filter the in-memory side to the same population
        # the WS snapshot is reporting on. Eviction (in process_user_order)
        # still bounds memory, but is no longer racing this check.
        _OPEN_ON_VENUE = {
            OrderStatus.OPEN.value,
            OrderStatus.UPDATE.value,
        }
        with self.orderbook_lock:
            all_state = {
                coid: dict(self.orderbook.order.get(coid) or {})
                for coid in self.orderbook.order.keys()
            }

        def _norm(s):
            return (s or "").upper() if isinstance(s, str) else s

        in_memory_state = {
            coid: {
                "status": data.get("status"),
                "product_id": data.get("product_id"),
                "cumulative_quantity": data.get("cumulative_quantity"),
                "leaves_quantity": data.get("leaves_quantity"),
                "creation_time": data.get("creation_time"),
            }
            for coid, data in all_state.items()
        }
        in_memory_ids = {
            coid
            for coid, data in all_state.items()
            if _norm(data.get("status")) in _OPEN_ON_VENUE
        }

        ws_only = sorted(ws_ids - in_memory_ids)
        in_memory_only = sorted(in_memory_ids - ws_ids)
        in_sync_count = len(ws_ids & in_memory_ids)

        report = {
            "source": source,
            "ws_only": ws_only,
            "in_memory_only": in_memory_only,
            "in_sync_count": in_sync_count,
            "ws_count": len(ws_ids),
            "in_memory_count": len(in_memory_ids),
        }

        if ws_only or in_memory_only:
            # Dedup gate: repeated snapshots or reconnect checks can carry
            # the same drift state. Hash the drift contents and skip
            # emission when the signature matches the previously-emitted
            # one for this source. The first observation of a new drift
            # state always emits.
            signature = (
                "drift",
                tuple(ws_only),
                tuple(in_memory_only),
            )
            with self._snapshot_drift_emit_lock:
                if self._snapshot_drift_last_signature.get(source) == signature:
                    return report
                self._snapshot_drift_last_signature[source] = signature

            self.log_message(
                "warning",
                self.build_event_log_payload(
                    "snapshot_drift_detected",
                    source=source,
                    ws_only_count=len(ws_only),
                    in_memory_only_count=len(in_memory_only),
                    in_sync_count=in_sync_count,
                ),
            )
            for coid in ws_only:
                self.log_message(
                    "warning",
                    self.build_event_log_payload(
                        "snapshot_drift_ws_only",
                        source=source,
                        client_order_id=coid,
                    ),
                )
            for coid in in_memory_only:
                detail = in_memory_state.get(coid, {})
                self.log_message(
                    "warning",
                    self.build_event_log_payload(
                        "snapshot_drift_in_memory_only",
                        source=source,
                        client_order_id=coid,
                        in_memory_status=detail.get("status"),
                        product_id=detail.get("product_id"),
                        cumulative_quantity=detail.get("cumulative_quantity"),
                        leaves_quantity=detail.get("leaves_quantity"),
                        creation_time=detail.get("creation_time"),
                    ),
                )
        else:
            # Same dedup approach for the clean case: only emit when
            # the source transitions out of a drifted state (or on
            # first ever observation).
            signature = ("clean",)
            with self._snapshot_drift_emit_lock:
                if self._snapshot_drift_last_signature.get(source) == signature:
                    return report
                self._snapshot_drift_last_signature[source] = signature

            self.log_message(
                "info",
                self.build_event_log_payload(
                    "snapshot_drift_clean",
                    source=source,
                    in_sync_count=in_sync_count,
                ),
            )

        return report

    def _hydrate_orderbook_from_ws_snapshot(self, snapshot_orders) -> None:
        """Reconcile in-memory ``orderbook.order`` with a venue WS snapshot.

        The venue's user-channel SNAPSHOT frame is the authoritative view of
        every open order at the exchange. Without this hydration step the
        in-memory orderbook starts empty at engine boot and is only ever
        populated by live deltas, so:

        * cold start: the first SNAPSHOT trips ``snapshot_drift_detected``
          for every currently-open order at the venue (guaranteed noise).
        * reconnect: any delta missed during the disconnect window stays
          missed — we never observe the corrective state.

        Strategy: snapshot is canonical. For each snapshot order:
          - not in memory → insert minimal record;
          - changed cumulative/status fields → merge the snapshot fields; and
          - a changed status additionally emits
            ``snapshot_overrode_in_memory_status`` for audit.

        Only the small set of fields the drift check and downstream readers
        care about is written. Snapshot rows use the dedicated provisional
        observation merge after this in-memory hydration; they are not routed
        through the live-order lifecycle projection path.
        """
        if not snapshot_orders:
            return

        _MINIMAL_FIELDS = (
            "client_order_id",
            "order_id",
            "status",
            "product_id",
            "product_type",
            "order_side",
            "side",
            "cumulative_quantity",
            "leaves_quantity",
            "filled_value",
            "filled_size",
            "creation_time",
            "outstanding_hold_amount",
        )

        inserted = 0
        overwritten = 0
        with self.orderbook_lock:
            for order in snapshot_orders:
                coid = order.get("client_order_id")
                if not coid:
                    continue
                existing = self.orderbook.order.get(coid)
                minimal = {k: order.get(k) for k in _MINIMAL_FIELDS if k in order}

                if existing is None:
                    self.orderbook.order[coid] = minimal
                    inserted += 1
                    continue

                existing_status = existing.get("status")
                snapshot_status = order.get("status")
                changed_fields = {
                    key: value
                    for key, value in minimal.items()
                    if existing.get(key) != value
                }
                if not changed_fields:
                    continue

                if existing_status != snapshot_status:
                    # Status disagreement: venue wins, but record the override
                    # so an operator can investigate why our in-memory belief
                    # diverged.
                    self.log_message(
                        "warning",
                        self.build_event_log_payload(
                            "snapshot_overrode_in_memory_status",
                            client_order_id=coid,
                            in_memory_status=existing_status,
                            snapshot_status=snapshot_status,
                            product_id=order.get("product_id"),
                        ),
                    )
                # Merge minimal fields over the existing record to preserve
                # any additional bookkeeping fields populated by other code
                # paths (e.g. internal flags) while letting the venue's
                # status / qty win.
                merged = dict(existing)
                merged.update(changed_fields)
                self.orderbook.order[coid] = merged
                overwritten += 1

        if inserted or overwritten:
            self.log_message(
                "info",
                self.build_event_log_payload(
                    "orderbook_hydrated_from_ws_snapshot",
                    inserted_count=inserted,
                    overwritten_count=overwritten,
                    snapshot_size=len(snapshot_orders),
                ),
            )

    def process_user_snapshot(self, snapshot: dict) -> None:
        """Process position snapshot from websocket.
        
        Updates in-memory futures positions.
        
        Flow:
        1. Call PRE-hooks on RAW snapshot
        2. Call normalizers (can enrich with computed fields)
        3. Process positions and update orderbook
        4. Call POST-hooks on NORMALIZED snapshot
        
        Args:
            snapshot: Event dict with 'positions' key.
        
        Returns:
            None
        """
        # Step 1: Call pre-processor hooks for snapshot (on raw data)
        self.websocket_hooks.call_pre_snapshot(snapshot)
        
        # Step 2: Call normalizers to transform/enrich snapshot
        self.websocket_hooks.call_snapshot_normalizers(snapshot)
        
        # Step 3: Process positions
        for _, items in snapshot["positions"].items():
            if not items:
                continue

            for item in items:
                with self.orderbook_lock:
                    self.orderbook.positions["FUTURE"][item["product_id"]] = {
                        "side": item["side"].upper(),
                        "number_of_contracts": item["number_of_contracts"],
                        "realized_pnl": item["realized_pnl"],
                        "unrealized_pnl": item["unrealized_pnl"],
                        "entry_price": item["entry_price"],
                    }

                self.log_message(
                    "snapshot",
                    self.build_event_log_payload(
                        "futures_position_snapshot_updated",
                        product_id=item["product_id"],
                        position=self.orderbook.positions["FUTURE"][item["product_id"]],
                    ),
                )
        
        # Step 4: Call post-processor hooks for snapshot
        self.websocket_hooks.call_post_snapshot(snapshot)

    def process_user_order(
        self,
        order: dict,
        *,
        observation_metadata: Optional[OrderObservationMetadata] = None,
    ) -> None:
        """Persist one provisional order observation and project its status.

        Authenticated user rows are not individual executions and terminal
        delivery is not a completeness barrier.  This path may update
        nonterminal placement state and operator projections, but exact fills,
        terminal persistence, rearm, and follow-up effects are owned by
        :class:`ExecutionReconciler` after REST convergence.
        """
        raw_order = deepcopy(order)
        client_order_id = order.get("client_order_id")
        if not client_order_id:
            raise OrderProcessingError(
                "user order is missing client_order_id"
            )
        client_order_id = str(client_order_id)

        status = order.get("status")

        # Step 1: Call PRE-hooks on RAW order (before any normalization)
        # This allows extensions to see Coinbase fields as-is
        self.websocket_hooks.call_pre_order_status(status, order)

        # Step 2: Normalize order
        normalized_order = deepcopy(order)
        normalized_order["product_type"] = self.normalize_product_type(normalized_order)
        
        # Call extensible order normalizers (can modify fields, add computed values, etc.)
        self.websocket_hooks.call_order_normalizers(normalized_order)
        self._sync_stealth_exchange_order_id(normalized_order)

        normalized_status = str(
            normalized_order.get("status") or ""
        ).upper()
        try:
            status_enum = OrderStatus(normalized_status)
        except ValueError:
            self.log_message(
                "warning",
                self.build_event_log_payload(
                    "unrecognized_order_status",
                    status=normalized_status or None,
                    source=self.build_order_log_context(normalized_order),
                ),
            )
            return

        metadata = observation_metadata or OrderObservationMetadata(
            source=ExecutionObservationSource.WS_USER,
            generation=None,
            sequence_num=None,
            exchange_timestamp=None,
            wire_event_type=None,
        )

        terminal_statuses = {
            OrderStatus.FILLED,
            OrderStatus.CANCELLED,
            OrderStatus.FAILED,
            OrderStatus.EXPIRED,
        }
        tombstoned_nonterminal = bool(
            normalized_status
            in self._TOMBSTONED_REARM_NONTERMINAL_STATUSES
            and self.stealth_order_bridge
            and self.stealth_order_bridge.is_anchor_rearm_placement_tombstoned(
                client_order_id,
                exchange_order_id=normalized_order.get("order_id"),
            )
        )
        status_projection_complete = True
        coid_lock = self._get_coid_handler_lock(client_order_id)
        with coid_lock:
            self._ensure_order_parent_row_exists(normalized_order)
            if (
                status_enum not in terminal_statuses
                and not tombstoned_nonterminal
            ):
                with self.orderbook_lock:
                    self.orderbook.order[client_order_id] = normalized_order

            if (
                status_enum not in terminal_statuses
                and not tombstoned_nonterminal
            ):
                status_projection_complete = (
                    self._try_persist_execution_unit_order_status(
                        normalized_order
                    )
                )
            try:
                self._record_execution_observation(
                    normalized_order,
                    metadata,
                    allow_automation=(
                        status_projection_complete
                        and not tombstoned_nonterminal
                    ),
                    raw_payload=raw_order,
                )
            except Exception:
                get_runtime_controller().request_pause()
                raise

        # Exact REST reconciliation can observe terminal cancellation before a
        # buffered websocket OPEN/UPDATE/PENDING row reaches this FIFO.  Once
        # authenticated cancellation has tombstoned that placement, suppress
        # only nonterminal replays before they can resurrect orderbook,
        # progress, child-parent, or dashboard state.  Corrected terminal
        # FILLED/CANCELLED rows must continue through the canonical path.
        if tombstoned_nonterminal:
            self.log_message(
                "warning",
                self.build_event_log_payload(
                    "tombstoned_anchor_rearm_nonterminal_replay_ignored",
                    client_order_id=client_order_id,
                    exchange_order_id=normalized_order.get("order_id"),
                    status=normalized_status,
                ),
            )
            return

        if status_enum is OrderStatus.SNAPSHOT:
            return
        if status_enum is OrderStatus.CANCEL_QUEUED:
            return
        if status_enum is OrderStatus.PENDING:
            return
        if status_enum is OrderStatus.QUEUED:
            return
        if status_enum is OrderStatus.EDIT_QUEUED:
            return
        if status_enum is OrderStatus.OPEN:
            self._update_dashboard_order_status(
                client_order_id,
                normalized_order,
                status_enum,
            )
            self.websocket_hooks.call_post_order_status(
                status_enum,
                normalized_order,
            )
            return
        if status_enum is OrderStatus.UPDATE:
            self._update_dashboard_order_status(
                client_order_id,
                normalized_order,
                status_enum,
            )
            self.websocket_hooks.call_post_order_status(
                status_enum,
                normalized_order,
            )
            return

        if status_enum is OrderStatus.FAILED:
            self.log_message(
                "error",
                self.build_event_log_payload(
                    "order_failed",
                    source=self.build_order_log_context(normalized_order),
                    **self.include_debug_fields(raw_order=normalized_order),
                ),
            )
        elif status_enum is OrderStatus.EXPIRED:
            self.log_message(
                "warning",
                self.build_event_log_payload(
                    "order_expired",
                    source=self.build_order_log_context(normalized_order),
                ),
            )
        else:
            self.log_message(
                "order",
                self.build_event_log_payload(
                    "terminal_order_observed_provisional",
                    source=self.build_order_log_context(normalized_order),
                    status=status_enum.value,
                    note=(
                        "Awaiting two complete authoritative REST passes "
                        "before terminal effects."
                    ),
                ),
            )

        # Terminal user-channel rows are evidence, not lifecycle authority.
        # Keep the last exact/nonterminal projection intact until the REST
        # reconciler releases a stable terminal summary.
        self.websocket_hooks.call_post_order_status(
            status_enum,
            normalized_order,
        )

    def _sync_stealth_exchange_order_id(self, order: dict) -> None:
        """Backfill exchange_order_id for stealth audit rows when websocket data arrives."""
        if not self.stealth_order_bridge:
            return

        client_order_id = order.get("client_order_id")
        exchange_order_id = order.get("order_id")
        if not client_order_id or not exchange_order_id:
            return

        try:
            self.stealth_order_bridge.sync_exchange_order_id_for_placed_order(
                client_order_id,
                exchange_order_id,
            )
        except Exception as exc:
            self.log_message(
                "warning",
                self.build_event_log_payload(
                    "stealth_exchange_order_id_sync_failed",
                    source=self.build_order_log_context(order),
                    error=str(exc),
                ),
            )

    def _resolve_placement_execution_owner_id(
        self,
        placement_client_order_id: str,
    ) -> Optional[str]:
        """Return accepted-placement evidence for a logical owner.

        The durable ``order_parent.execution_owner_client_order_id`` relation
        is authoritative for status projection. The accepted-placement index
        is a runtime cross-check when available; it may legitimately lag a
        pre-REST websocket event and is never used as a root fallback.
        """

        if not self.stealth_order_bridge:
            return None
        stealth_manager = getattr(
            self.stealth_order_bridge,
            "stealth_manager",
            None,
        )
        finder = getattr(
            stealth_manager,
            "find_stealth_order_by_placed_order_id",
            None,
        )
        if not callable(finder):
            return None

        try:
            owner = finder(placement_client_order_id)
        except Exception as exc:
            self.log_message(
                "warning",
                self.build_event_log_payload(
                    "placement_execution_owner_lookup_failed",
                    client_order_id=placement_client_order_id,
                    error=str(exc),
                ),
            )
            return None
        if owner is None:
            return None
        if not isinstance(owner, dict):
            self.log_message(
                "warning",
                self.build_event_log_payload(
                    "placement_execution_owner_invalid",
                    client_order_id=placement_client_order_id,
                    reason="owner record is not a dictionary",
                ),
            )
            return None

        raw_owner_id = owner.get("stealth_order_id")
        owner_id = (
            raw_owner_id.strip()
            if isinstance(raw_owner_id, str)
            else ""
        )
        if not owner_id:
            self.log_message(
                "warning",
                self.build_event_log_payload(
                    "placement_execution_owner_invalid",
                    client_order_id=placement_client_order_id,
                    reason="owner record has no stealth_order_id",
                ),
            )
            return None
        return owner_id

    def _try_persist_execution_unit_order_status(
        self,
        normalized_order: Dict[str, Any],
    ) -> bool:
        """Persist guarded status, pausing without suppressing factual ingest."""

        client_order_id = str(normalized_order["client_order_id"])
        status = normalized_order.get("status")
        try:
            return self._persist_execution_unit_order_status(
                client_order_id,
                status,
            )
        except Exception as error:
            get_runtime_controller().request_pause()
            self.log_message(
                "error",
                self.build_event_log_payload(
                    "database_order_status_update_failed",
                    error=str(error),
                    source=self.build_order_log_context(normalized_order),
                    note=(
                        "Runtime paused and strategy origination suppressed; "
                        "factual fill and audit ingestion continues."
                    ),
                    **self.include_debug_fields(raw_order=normalized_order),
                ),
            )
            return False

    def _persist_execution_unit_order_status(
        self,
        placement_client_order_id: str,
        status: Any,
    ) -> bool:
        """Persist exact placement truth plus its guarded execution owner."""

        expected_owner_id = self._resolve_placement_execution_owner_id(
            placement_client_order_id
        )
        persisted_status = (
            status.value if isinstance(status, OrderStatus) else status
        )
        result = self.parent_persistence.update_order_parent_execution_statuses(
            placement_client_order_id,
            persisted_status,
            expected_execution_owner_client_order_id=expected_owner_id,
        )
        if not isinstance(result, dict):
            raise OrderProcessingError(
                "guarded order_parent status update returned an invalid result"
            )

        placement_updated = result.get("placement_updated") is True
        owner_required = result.get("execution_owner_required") is True
        owner_updated = result.get("execution_owner_updated") is True
        owner_valid = result.get("execution_owner_valid") is True
        if placement_updated and (
            not owner_required
            or (owner_valid and owner_updated)
        ):
            return True

        get_runtime_controller().request_pause()
        self.log_message(
            "error",
            self.build_event_log_payload(
                "placement_execution_owner_guard_failed",
                client_order_id=placement_client_order_id,
                expected_execution_owner_client_order_id=expected_owner_id,
                guard_result=result,
                note=(
                    "Exact placement truth was retained when possible; "
                    "runtime paused and strategy origination suppressed."
                ),
            ),
        )
        return False

    @staticmethod
    def _classify_persisted_parent_row(
        parent_order: Dict[str, Any],
    ) -> Tuple[str, Optional[str]]:
        """Normalize one flat order_parent row into identity and root link."""

        raw_client_order_id = parent_order.get("client_order_id")
        client_order_id = (
            str(raw_client_order_id).strip()
            if raw_client_order_id is not None
            else ""
        )
        if not client_order_id:
            raise OrderProcessingError(
                "persisted order_parent row has no client_order_id"
            )

        raw_parent_order_id = parent_order.get("parent_order_id")
        parent_order_id = (
            str(raw_parent_order_id).strip()
            if raw_parent_order_id is not None
            else ""
        ) or None
        if parent_order_id == client_order_id:
            raise OrderProcessingError(
                "persisted order_parent row links to itself: "
                f"{client_order_id}"
            )
        return client_order_id, parent_order_id

    @staticmethod
    def _build_persisted_parent_cache_entry(
        parent_order: Dict[str, Any],
        *,
        orders: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Build the canonical in-memory entry for one persisted root row."""

        max_replacements = parent_order.get("max_order_replacement")
        current_replacements = parent_order.get("current_order_replacement")
        return {
            "parent_id": parent_order.get("id"),
            "orders": list(orders or []),
            "target_movement": {
                "movement": safe_float(
                    parent_order.get("target_movement"),
                    default=0.0,
                ),
                "type": (
                    parent_order.get("target_movement_type")
                    or TargetMovementType.PERCENTAGE.value
                ),
            },
            "max_order_replacement": int(
                DEFAULT_MAX_ORDER_REPLACEMENT
                if max_replacements is None
                else max_replacements
            ),
            "current_order_replacement": int(
                0 if current_replacements is None else current_replacements
            ),
            "externally_created": bool(
                parent_order.get("externally_created", False)
            ),
        }

    def _seed_parent_order_cache_from_db(
        self,
        client_order_id: str,
    ) -> bool:
        """Hydrate in-memory parent metadata for stealth orders already persisted at creation."""
        cached_as_parent = self.is_parent_order(client_order_id)
        cached_as_child = self.is_child_order(client_order_id)
        if cached_as_parent and cached_as_child:
            raise OrderProcessingError(
                "cached order is classified as both root and child: "
                f"{client_order_id}"
            )
        if cached_as_parent or cached_as_child:
            return True
        parent_order = self.parent_persistence.get_parent_order(client_order_id)
        if not parent_order:
            return False

        persisted_client_order_id, db_parent_link = (
            self._classify_persisted_parent_row(parent_order)
        )
        if persisted_client_order_id != str(client_order_id):
            raise OrderProcessingError(
                "persisted order_parent lookup returned the wrong row: "
                f"requested={client_order_id}, returned={persisted_client_order_id}"
            )

        # If the persisted row is itself a child (parent_order_id set), validate
        # its direct root and register this COID as a child under it.
        # Otherwise downstream lookups (is_parent_order / status routing)
        # mis-classify it as a root and update the wrong order_parent row.
        if db_parent_link:
            root_client_order_id = db_parent_link
            root_entry = None
            with self.orderbook_lock:
                if root_client_order_id in self.orderbook.child_order_ids:
                    raise OrderProcessingError(
                        "persisted hierarchy is not flat: "
                        f"child={client_order_id}, linked_row={root_client_order_id}"
                    )
                root_entry = self.orderbook.parent_order_ids.get(
                    root_client_order_id
                )

            if root_entry is None:
                root_order = self.parent_persistence.get_parent_order(
                    root_client_order_id
                )
                if not root_order:
                    raise OrderProcessingError(
                        "persisted child row references a missing strategy root: "
                        f"child={client_order_id}, root={root_client_order_id}"
                    )
                persisted_root_id, nested_parent_id = (
                    self._classify_persisted_parent_row(root_order)
                )
                if persisted_root_id != root_client_order_id:
                    raise OrderProcessingError(
                        "persisted strategy-root lookup returned the wrong row: "
                        f"requested={root_client_order_id}, "
                        f"returned={persisted_root_id}"
                    )
                if nested_parent_id is not None:
                    raise OrderProcessingError(
                        "persisted hierarchy is not flat: "
                        f"child={client_order_id}, "
                        f"linked_row={root_client_order_id}, "
                        f"strategy_root={nested_parent_id}"
                    )
                root_entry = self._build_persisted_parent_cache_entry(
                    root_order
                )

            # Register the in-memory child link WITHOUT touching the DB
            # replacement counter â€” the row already reflects its persisted
            # state and re-incrementing here would double-count on every
            # restart / reconcile pass.
            with self.orderbook_lock:
                if root_client_order_id in self.orderbook.child_order_ids:
                    raise OrderProcessingError(
                        "persisted hierarchy is not flat: "
                        f"child={client_order_id}, linked_row={root_client_order_id}"
                    )
                root_entry = self.orderbook.parent_order_ids.setdefault(
                    root_client_order_id,
                    root_entry,
                )
                if client_order_id in self.orderbook.parent_order_ids:
                    raise OrderProcessingError(
                        "cached order is classified as both root and child: "
                        f"{client_order_id}"
                    )
                if client_order_id not in root_entry.setdefault("orders", []):
                    root_entry["orders"].append(client_order_id)
                self.orderbook.child_order_ids[
                    client_order_id
                ] = root_client_order_id
            return True

        with self.orderbook_lock:
            existing_orders = self.orderbook.parent_order_ids.get(
                client_order_id,
                {},
            ).get("orders", [])
            self.orderbook.parent_order_ids[client_order_id] = (
                self._build_persisted_parent_cache_entry(
                    parent_order,
                    orders=existing_orders,
                )
            )
        return True

    def _get_coid_handler_lock(self, client_order_id: str) -> threading.Lock:
        """Return the per-COID handler lock, creating it on first access.

        The weak map is protected by a small guard lock so get-or-create is
        atomic. A caller holds a strong reference for the whole critical
        section; after all callers leave, inactive unique-COID locks can be
        reclaimed instead of accumulating for process lifetime.
        """
        with self._coid_handler_locks_guard:
            lock = self._coid_handler_locks.get(client_order_id)
            if lock is None:
                lock = threading.Lock()
                self._coid_handler_locks[client_order_id] = lock
            return lock

    def _ensure_order_parent_row_exists(self, normalized_order: dict) -> None:
        """Idempotently guarantee an ``order_parent`` row exists for this COID.

        Why this exists:
            The legacy progress foreign key requires that an
            ``order_parent`` row already be present before any watermark
            upsert. Ensure the row before processing WS watermark deltas
            for externally placed orders.

        Behaviour:
            - Already tracked (parent or child in memory) â†’ no-op.
            - Persisted in DB but not yet cached â†’ hydrate cache, no-op.
            - Genuinely unknown â†’ insert via
              :meth:`resolve_parent_client_order_id` and tag the cache
              entry ``externally_created=True`` so :meth:`_is_external_order`
              still routes the order to the external-tracking path
              downstream.

        Args:
            normalized_order: Normalised WS order dict; must contain
                ``client_order_id``. May lack a ``status`` (e.g. snapshot)
                in which case the parent is inserted with whatever status
                the payload reports, defaulting to ``OPEN``.
        """
        client_order_id = normalized_order.get("client_order_id")
        if not client_order_id:
            return

        if self.is_parent_order(client_order_id) or self.is_child_order(client_order_id):
            return  # Already tracked in memory â€” FK precondition satisfied.

        if self._seed_parent_order_cache_from_db(client_order_id):
            return  # Persisted in DB but not yet cached â€” hydrate and done.

        # Genuinely unknown order. Insert the parent row idempotently so
        # the watermark upsert that follows can satisfy the FK.
        self.resolve_parent_client_order_id(
            client_order_id,
            order=normalized_order,
            create_parent=True,
            status=normalized_order.get("status"),
            externally_created=True,
        )

    def apply_position_update(self, order_template: dict) -> None:
        """Apply position update from order template to orderbook.
        
        Args:
            order_template: Template dict (may have 'position_update' key).
        
        Returns:
            None
        """
        position_update = order_template.get("position_update")
        if not position_update:
            return
        with self.orderbook_lock:
            apply_calculated_position_update(self.orderbook.positions, position_update)
            
            # Push position updates to dashboard
            for product_id, position_data in self.orderbook.positions.items():
                self.projection_sink.publish_position_update(product_id, {
                    "product_id": product_id,
                    "type": position_data.get("type", "UNKNOWN"),
                    "amount": position_data.get("amount", 0),
                    "entry_price": position_data.get("entry_price", 0),
                    "current_value": position_data.get("current_value", 0),
                    "entry_cost": position_data.get("entry_cost", 0),
                })

    def compute_order_template(
        self,
        client_order_id: str,
        target_movement: dict = None,
        *,
        authoritative_size: Optional[float] = None,
        authoritative_price: Optional[float] = None,
    ) -> dict:
        """Compute follow-up order template for a given order.
        
        Args:
            client_order_id: Order to compute template for.
            target_movement: Optional override for profit target.
        
        Returns:
            Order template dict or {} if computation fails.
        
        Example:
            >>> template = engine.compute_order_template('order_123')
            >>> print(template['start_price'])
        """
        snapshot = self.get_orderbook_snapshot()
        order = snapshot["order"].get(client_order_id)
        if not order:
            return {}

        if self.normalize_product_type(order) == ProductType.FUTURE:
            product_id = order.get("product_id")
            if product_id not in snapshot.get("positions", {}).get("FUTURE", {}):
                self.refresh_positions_if_needed(product_id)
                snapshot = self.get_orderbook_snapshot()

        return calculate_new_order_move_from_snapshot(
            snapshot,
            order_id=client_order_id,
            target_movement=target_movement,
            authoritative_size=authoritative_size,
            authoritative_price=authoritative_price,
        )

    def resolve_parent_target_movement(self, parent_client_order_id: str) -> dict:
        """Get the current root profit target from canonical persistence.
        
        Args:
            parent_client_order_id: Parent order ID.
        
        Returns:
            Dict with 'type' and 'movement' keys, or None if parent not found.
        """
        with self.orderbook_lock:
            actual_parent_id = parent_client_order_id
            if self._is_child_order_unlocked(parent_client_order_id):
                actual_parent_id = self._get_parent_of_child_unlocked(
                    parent_client_order_id
                )
            parent = self.orderbook.parent_order_ids.get(actual_parent_id, {})
            cached_target = deepcopy(parent.get("target_movement"))

        target_movement = None
        root_row = None
        root_row_loaded = False
        try:
            root_row = self.parent_persistence.get_parent_order(actual_parent_id)
        except Exception as exc:
            self.log_message(
                "warning",
                self.build_event_log_payload(
                    "parent_target_movement_lookup_failed",
                    parent_client_order_id=actual_parent_id,
                    error=str(exc),
                ),
            )
        else:
            root_row_loaded = True
            if not isinstance(root_row, dict):
                root_row = None
            if root_row is not None:
                movement = safe_float(
                    root_row.get("target_movement"), default=0.0
                )
                movement_type = root_row.get("target_movement_type")
                target_movement = (
                    {"movement": movement, "type": str(movement_type)}
                    if movement > 0 and movement_type
                    else None
                )

        if not root_row_loaded or root_row is None:
            target_movement = cached_target

        if not target_movement:
            return target_movement

        if target_movement.get("type") != TargetMovementType.PERCENTAGE.value:
            return target_movement

        product_id = None
        with self.orderbook_lock:
            parent_order = self.orderbook.order.get(actual_parent_id, {})
            if isinstance(parent_order, dict):
                product_id = parent_order.get("product_id")

        if self.fee_manager:
            movement_value = safe_float(target_movement.get("movement"), default=0.0)
            adaptive_multiplier = self.fee_manager.get_target_movement_multiplier(product_id)
            target_movement["movement"] = movement_value * adaptive_multiplier

        return target_movement

    def resolve_parent_replacement_state(self, parent_client_order_id: str) -> dict:
        """Get current and max replacement counts for a parent order.
        
        Args:
            parent_client_order_id: Parent order ID (or child ID, will be resolved).
        
        Returns:
            Dict with 'max_order_replacement' and 'current_order_replacement' keys.
        """
        with self.orderbook_lock:
            # If this is a child ID, resolve to the actual parent
            actual_parent_id = parent_client_order_id
            if self._is_child_order_unlocked(parent_client_order_id):
                actual_parent_id = self._get_parent_of_child_unlocked(parent_client_order_id)
            
            parent = self.orderbook.parent_order_ids.get(actual_parent_id, {})

            return {
                "max_order_replacement": int(parent.get("max_order_replacement", 0)),
                "current_order_replacement": int(parent.get("current_order_replacement", 0)),
            }

    def can_create_follow_up_order(self, parent_client_order_id: str) -> tuple:
        """Check if a follow-up order can be created for a parent.
        
        Compares current replacement count vs max allowed.
        
        Args:
            parent_client_order_id: Parent order ID.
        
        Returns:
            Tuple (can_create: bool, details: dict).
        
        Example:
            >>> can_create, details = engine.can_create_follow_up_order('parent_123')
            >>> if can_create:
            ...     # Place follow-up order
        """
        replacement_state = self.resolve_parent_replacement_state(parent_client_order_id)
        max_order_replacement = replacement_state["max_order_replacement"]
        current_order_replacement = replacement_state["current_order_replacement"]

        details = {
            "current_order_replacement": current_order_replacement,
            "max_order_replacement": max_order_replacement,
        }
        return current_order_replacement < max_order_replacement, details

    def handle_cancelled_order(
        self,
        order: dict,
        *,
        execution_summary: AuthoritativeExecutionSummary,
    ) -> bool:
        """Handle one REST-converged cancellation through a durable decision."""

        if execution_summary.status is not OrderStatus.CANCELLED:
            raise OrderProcessingError(
                "cancelled handler requires an exact CANCELLED summary"
            )
        exact_context = self._authoritative_decision_context(
            execution_summary
        )

        def record_final(
            decision: TerminalFollowUpDecision,
            **context: Any,
        ) -> bool:
            return self._record_final_terminal_follow_up(
                origin,
                decision,
                context={**exact_context, **context},
            )

        client_order_id = str(order["client_order_id"])
        kind = FollowUpKind.CANCELLED
        if not self.claim_follow_up_processing(kind, client_order_id):
            self.log_message(
                "warning",
                self.build_follow_up_log_payload(
                    "follow_up_already_claimed",
                    source_order=order,
                    details={
                        "reason": "cancelled_order_follow_up_already_claimed"
                    },
                ),
            )
            return False

        original_stealth_order = None
        if self.stealth_order_bridge:
            original_stealth_order = (
                self.stealth_order_bridge.stealth_manager
                .find_stealth_order_by_placed_order_id(client_order_id)
            )
        if original_stealth_order:
            self._register_stealth_placement_under_root(
                client_order_id,
                original_stealth_order,
            )

        is_external_order = self._is_external_order(client_order_id)
        origin = self._terminal_follow_up_origin(
            order=order,
            kind=kind,
            original_stealth_order=original_stealth_order,
        )
        if is_external_order and original_stealth_order is None:
            self._handle_external_order_tracking(
                client_order_id,
                order,
                "cancelled",
                processed_flag_name=None,
            )
            return record_final(
                TerminalFollowUpDecision.EXTERNAL_ORDER,
                reason="external_order_no_follow_up",
            )

        if original_stealth_order is None:
            get_runtime_controller().request_pause()
            self.release_follow_up_processing(kind, client_order_id)
            self.log_message(
                "error",
                self.build_follow_up_log_payload(
                    "terminal_follow_up_missing_stealth_owner",
                    source_order=order,
                    details={
                        "reason": "managed_cancel_has_no_stealth_owner"
                    },
                ),
            )
            return False

        replayed = self._replay_existing_terminal_follow_up(origin)
        if replayed is not None:
            return replayed

        if StealthOrderManager.is_operator_cancel_requested(
            original_stealth_order
        ):
            return record_final(
                TerminalFollowUpDecision.OPERATOR_STOPPED,
                reason="durable_operator_stop_marker",
            )

        execution_persisted = self.stealth_order_bridge.update_execution(
            stealth_order_id=original_stealth_order["stealth_order_id"],
            executed_size=float(execution_summary.filled_size),
            order_status=StealthOrderStatus.CANCELLED.value,
            placement_client_order_id=client_order_id,
        )
        if execution_persisted is False:
            self.release_follow_up_processing(kind, client_order_id)
            return False

        with self.orderbook_lock:
            should_replace_cancelled = (
                self.orderbook.should_replace[OrderStatus.CANCELLED.value]
                is True
            )
        if not should_replace_cancelled:
            return record_final(
                TerminalFollowUpDecision.POLICY_DISABLED,
                reason="cancelled_replacement_policy_disabled",
            )

        is_parent, parent_client_order_id = (
            self.resolve_parent_client_order_id(client_order_id)
        )
        if is_parent and parent_client_order_id:
            completed_move = self.cancelled_move_persistence.get_order_move(
                parent_client_order_id
            )
            if completed_move:
                return record_final(
                    TerminalFollowUpDecision.ROOT_MOVED,
                    move_id=completed_move.get("id"),
                    new_parent_client_order_id=completed_move.get(
                        "new_parent_client_order_id"
                    ),
                )

            if self.cancelled_move_persistence.has_pending_move(
                parent_client_order_id
            ):
                try:
                    move_result = (
                        self._new_move_manager()
                        .execute_pending_move_for_order(
                            parent_client_order_id
                        )
                    )
                except Exception as exc:
                    self.release_follow_up_processing(
                        kind,
                        client_order_id,
                    )
                    self.log_message(
                        "error",
                        {
                            "event": "pending_move_execution_exception",
                            "original_parent_client_order_id": (
                                parent_client_order_id
                            ),
                            "error": str(exc),
                        },
                    )
                    return False

                if not move_result["success"]:
                    self.release_follow_up_processing(
                        kind,
                        client_order_id,
                    )
                    self.log_message(
                        "warning",
                        {
                            "event": "pending_move_execution_failed",
                            "original_parent_client_order_id": (
                                parent_client_order_id
                            ),
                            "error": move_result.get("error"),
                            "message": move_result.get("message"),
                        },
                    )
                    return False

                self.log_message(
                    "order",
                    {
                        "event": "pending_move_auto_executed",
                        "original_parent_client_order_id": (
                            parent_client_order_id
                        ),
                        "new_parent_client_order_id": move_result[
                            "new_parent_client_order_id"
                        ],
                        "trigger": "cancelled_order",
                    },
                )
                return record_final(
                    TerminalFollowUpDecision.ROOT_MOVED,
                    move_id=move_result.get("move_id"),
                    new_parent_client_order_id=move_result.get(
                        "new_parent_client_order_id"
                    ),
                )

        order_template = self.compute_order_template(
            client_order_id,
            authoritative_size=float(execution_summary.remaining_size),
        )
        if not order_template:
            self.log_message(
                "warning",
                self.build_follow_up_log_payload(
                    "follow_up_template_compute_failed",
                    source_order=order,
                    parent_client_order_id=parent_client_order_id,
                    details={
                        "reason": (
                            "cancelled_order_follow_up_template_compute_failed"
                        )
                    },
                ),
            )
            self.release_follow_up_processing(kind, client_order_id)
            return False

        try:
            result = (
                self.stealth_order_bridge
                .create_follow_up_stealth_order(
                    terminal_follow_up_origin=origin,
                    original_stealth_order_id=original_stealth_order[
                        "stealth_order_id"
                    ],
                    side=order_template["side"],
                    total_size=order_template["order_base_size"],
                    limit_price=float(order_template["start_price"]),
                    reveal_condition={
                        "type": "time_delay",
                        "delay_seconds": 0,
                    },
                    follow_up_reveal_direction=(
                        FollowUpRevealDirection.SAME.value
                    ),
                    reveal_pricing_policy=None,
                    notes="Auto follow-up from cancelled order",
                    decision_context=exact_context,
                )
            )
        except Exception as exc:
            get_runtime_controller().request_pause()
            self.release_follow_up_processing(kind, client_order_id)
            self.log_message(
                "error",
                {
                    "event": (
                        "stealth_follow_up_creation_failed_on_cancel"
                    ),
                    "error": str(exc),
                    "parent_id": parent_client_order_id,
                    "client_order_id": client_order_id,
                },
            )
            return False

        if result is None:
            return record_final(
                TerminalFollowUpDecision.OPERATOR_STOPPED,
                reason="operator_stop_won_source_lock",
            )

        result_published = self._finish_terminal_follow_up_result(result)
        if (
            result_published
            and result.decision is TerminalFollowUpDecision.CHILD_CREATED
        ):
            self.log_message(
                "order",
                {
                    "event": "stealth_follow_up_created_on_cancel",
                    "stealth_follow_up_id": (
                        result.follow_up_client_order_id
                    ),
                    "parent_id": parent_client_order_id,
                    "product_id": order_template["product_id"],
                    "side": order_template["side"],
                    "replayed": result.replayed,
                },
            )
        return result_published

    def _new_move_manager(self):
        """Build the cancelled-parent move workflow with required capabilities."""

        from business.move_manager import MoveManager

        return MoveManager(
            self.orderbook,
            persistence=self.cancelled_move_persistence,
        )

    def move_cancelled_order(
        self,
        original_parent_client_order_id: str,
        new_order_details: dict,
        *,
        manual_move_command_id: str,
        reason: str = "cancelled_move",
        notes: str = None
    ) -> dict:
        """Move a cancelled parent order to a new parent order.
        
        Instead of creating a child order, this replaces the parent/child relationship
        by creating a completely new parent order. The original parent remains in the
        database for audit purposes, and the move is recorded in order_moves table.
        
        Args:
            original_parent_client_order_id: The client_order_id of the parent to move.
            manual_move_command_id: Stable caller-generated UUID used to replay
                this exact manual command safely.
            new_order_details: Dict with new parent configuration (product_id, side, size,
                             price, target_movement, target_movement_type, max_order_replacement).
            reason: Reason for the move (default 'cancelled_move').
            notes: Optional additional context.
        
        Returns:
            Dict with move result:
            {
                "success": bool,
                "message": str,
                "new_parent_client_order_id": str or None,
                "error": str or None
            }
            
        Example:
            >>> result = engine.move_cancelled_order(
            ...     original_parent_client_order_id="old_parent_uuid",
            ...     manual_move_command_id="b388b8b9-c4f0-4ac9-ae66-4aee9d4f4248",
            ...     new_order_details={
            ...         "product_id": "BTC-USDC",
            ...         "side": "BUY",
            ...         "size": 1.0,
            ...         "price": 42500.0,
            ...         "target_movement": 0.005
            ...     },
            ...     reason="user_cancelled_and_moved"
            ... )
        """
        try:
            move_manager = self._new_move_manager()
            result = move_manager.move_order(
                original_parent_client_order_id=original_parent_client_order_id,
                new_order_details=new_order_details,
                manual_move_command_id=manual_move_command_id,
                reason=reason,
                notes=notes
            )
            
            if result["success"]:
                self.log_message(
                    "order",
                    {
                        "event": (
                            "order_move_replayed"
                            if result.get("replayed")
                            else "order_moved"
                        ),
                        "manual_move_command_id": manual_move_command_id,
                        "original_parent_client_order_id": original_parent_client_order_id,
                        "new_parent_client_order_id": result["new_parent_client_order_id"],
                        "move_id": result["move_id"],
                        "reason": reason,
                        "product_id": new_order_details.get("product_id"),
                        "side": new_order_details.get("side"),
                        "price": new_order_details.get("price"),
                        "notes": notes
                    }
                )
            else:
                self.log_message(
                    "warning",
                    {
                        "event": "order_move_failed",
                        "manual_move_command_id": manual_move_command_id,
                        "original_parent_client_order_id": original_parent_client_order_id,
                        "reason": reason,
                        "error": result.get("error"),
                        "message": result.get("message")
                    }
                )
            
            return result
            
        except Exception as e:
            error_msg = f"Exception during order move: {str(e)}"
            self.log_message(
                "error",
                {
                    "event": "order_move_exception",
                    "original_parent_client_order_id": original_parent_client_order_id,
                    "error": error_msg
                }
            )
            return {
                "success": False,
                "message": error_msg,
                "new_parent_client_order_id": None,
                "error": error_msg
            }

    def _register_default_fill_hook(self) -> None:
        """Register the default hook for logging committed exact fills.
        
        This hook runs only after the authoritative fill row commits.
        It's registered as a non-blocking post-fill hook.
        
        Returns:
            None
        """
        def default_post_fill_hook(
            fill_data: dict,
            exchange_entry_id: str,
        ) -> None:
            """Default post-fill hook: log the recorded fill."""
            try:
                self.log_message(
                    "info",
                    f"[LOT-TRACK] Fill hook recorded: {exchange_entry_id} {fill_data.get('side')} {fill_data.get('quantity')} {fill_data.get('instrument')} @ {fill_data.get('price')}, fees={fill_data.get('fees')}, client_order={fill_data.get('client_order_id')}"
                )
            except Exception as e:
                # Log but don't fail - this is non-blocking
                self.log_message("warning", f"[LOT-TRACK] Failed to log fill: {e}")
        
        if self.fill_event_hooks:
            self.fill_event_hooks.register_post_fill(default_post_fill_hook)

    def handle_filled_order(
        self,
        execution_summary: AuthoritativeExecutionSummary,
    ) -> bool:
        """Handle one REST-converged fill through a durable first decision."""

        if execution_summary.status is not OrderStatus.FILLED:
            raise OrderProcessingError(
                "filled handler requires an exact FILLED summary"
            )
        order = self._authoritative_order_payload(execution_summary)
        exact_context = self._authoritative_decision_context(
            execution_summary
        )

        def record_final(
            decision: TerminalFollowUpDecision,
            **context: Any,
        ) -> bool:
            return self._record_final_terminal_follow_up(
                origin,
                decision,
                context={**exact_context, **context},
            )

        client_order_id = str(order["client_order_id"])
        kind = FollowUpKind.FILLED
        if not self.claim_follow_up_processing(kind, client_order_id):
            self.log_message(
                "warning",
                self.build_follow_up_log_payload(
                    "follow_up_already_claimed",
                    source_order=order,
                    details={
                        "reason": "filled_order_follow_up_already_claimed"
                    },
                ),
            )
            return False

        original_stealth_order = None
        if self.stealth_order_bridge:
            original_stealth_order = (
                self.stealth_order_bridge.stealth_manager
                .find_stealth_order_by_placed_order_id(client_order_id)
            )
        if original_stealth_order:
            self._register_stealth_placement_under_root(
                client_order_id,
                original_stealth_order,
            )
            execution_persisted = self.stealth_order_bridge.update_execution(
                stealth_order_id=original_stealth_order[
                    "stealth_order_id"
                ],
                executed_size=float(execution_summary.filled_size),
                order_status=StealthOrderStatus.EXECUTED.value,
                placement_client_order_id=client_order_id,
            )
            if execution_persisted is False:
                self.release_follow_up_processing(kind, client_order_id)
                return False

        is_external_order = self._is_external_order(client_order_id)
        origin = self._terminal_follow_up_origin(
            order=order,
            kind=kind,
            original_stealth_order=original_stealth_order,
        )
        if is_external_order and original_stealth_order is None:
            self._handle_external_order_tracking(
                client_order_id,
                order,
                "filled",
                processed_flag_name=None,
            )
            return record_final(
                TerminalFollowUpDecision.EXTERNAL_ORDER,
                reason="external_order_no_follow_up",
            )

        if original_stealth_order is None:
            get_runtime_controller().request_pause()
            self.release_follow_up_processing(kind, client_order_id)
            self.log_message(
                "error",
                self.build_follow_up_log_payload(
                    "terminal_follow_up_missing_stealth_owner",
                    source_order=order,
                    details={
                        "reason": "managed_fill_has_no_stealth_owner"
                    },
                ),
            )
            return False

        replayed = self._replay_existing_terminal_follow_up(origin)
        if replayed is not None:
            return replayed

        if StealthOrderManager.is_operator_cancel_requested(
            original_stealth_order
        ):
            return record_final(
                TerminalFollowUpDecision.OPERATOR_STOPPED,
                reason="durable_operator_stop_marker",
            )

        with self.orderbook_lock:
            should_replace_filled = (
                self.orderbook.should_replace[OrderStatus.FILLED.value]
                is True
            )
        if not should_replace_filled:
            return record_final(
                TerminalFollowUpDecision.POLICY_DISABLED,
                reason="filled_replacement_policy_disabled",
            )

        parent_client_order_id = origin.root_client_order_id
        self._seed_parent_order_cache_from_db(parent_client_order_id)

        can_replace, replacement_details = (
            self.can_create_follow_up_order(parent_client_order_id)
        )
        if not can_replace:
            self.log_message(
                "order",
                self.build_follow_up_log_payload(
                    "follow_up_replacement_cap_bypassed_post_fill",
                    source_order=order,
                    parent_client_order_id=parent_client_order_id,
                    details={
                        **replacement_details,
                        "reason": "post_fill_profit_taking_bypasses_cap",
                    },
                ),
            )

        target_movement = self.resolve_parent_target_movement(
            parent_client_order_id
        )
        order_template = self.compute_order_template(
            client_order_id,
            target_movement=target_movement,
            authoritative_size=float(execution_summary.filled_size),
            authoritative_price=float(
                execution_summary.weighted_average_price
            ),
        )
        if not order_template:
            self.log_message(
                "warning",
                self.build_follow_up_log_payload(
                    "follow_up_template_compute_failed",
                    source_order=order,
                    parent_client_order_id=parent_client_order_id,
                    details={
                        "reason": (
                            "filled_order_follow_up_template_compute_failed"
                        )
                    },
                ),
            )
            self.release_follow_up_processing(kind, client_order_id)
            return False

        filled_price = float(execution_summary.weighted_average_price)
        follow_up_price = float(order_template["start_price"])
        order_side = resolve_order_side(order) or OrderSide.BUY.value
        order_size = float(order_template["order_base_size"])
        product_id = order.get("product_id")
        self.log_message(
            "info",
            {
                "event": "profitability_check_debug",
                "filled_price": filled_price,
                "follow_up_price": follow_up_price,
                "parent_side": order_side,
                "product_id": product_id,
            },
        )

        if self.profit_validator:
            try:
                will_be_post_only = (
                    self.stealth_order_bridge.stealth_manager
                    ._resolve_post_only_from_policy(
                        reveal_pricing_policy=(
                            original_stealth_order.get(
                                "reveal_pricing_policy"
                            )
                        ),
                        reveal_condition=original_stealth_order.get(
                            "reveal_condition_json"
                        ),
                    )
                )
            except Exception:
                will_be_post_only = False

            profit_result = self.profit_validator.is_profitable(
                filled_price=filled_price,
                follow_up_price=follow_up_price,
                side=order_side,
                order_size=order_size,
                product_id=product_id,
                triggered_by_fill=True,
                post_only=will_be_post_only,
            )
            if not profit_result["is_profitable"]:
                self.log_message(
                    "warning",
                    {
                        "event": "follow_up_order_skipped_unprofitable",
                        "parent_client_order_id": (
                            parent_client_order_id
                        ),
                        "product_id": product_id,
                        "filled_price": filled_price,
                        "follow_up_price": follow_up_price,
                        "gross_profit": profit_result.get(
                            "gross_profit",
                            0,
                        ),
                        "total_fees": profit_result.get(
                            "total_fees",
                            0,
                        ),
                        "net_profit": profit_result.get(
                            "net_profit",
                            0,
                        ),
                    },
                )
                return record_final(
                    TerminalFollowUpDecision.UNPROFITABLE,
                    filled_price=filled_price,
                    follow_up_price=follow_up_price,
                    gross_profit=profit_result.get(
                        "gross_profit",
                        0,
                    ),
                    total_fees=profit_result.get(
                        "total_fees",
                        0,
                    ),
                    net_profit=profit_result.get(
                        "net_profit",
                        0,
                    ),
                )

        fill_price = filled_price
        self.stealth_order_bridge.stealth_manager.publish_market_data(
            str(product_id),
            {
                "product_id": product_id,
                "price": fill_price,
                "bid": fill_price,
                "ask": fill_price,
                "volume_1m": 0,
                "time": get_local_now(),
                "source": "synthetic_follow_up_seed",
            },
        )

        try:
            result = (
                self.stealth_order_bridge
                .create_follow_up_stealth_order(
                    terminal_follow_up_origin=origin,
                    original_stealth_order_id=original_stealth_order[
                        "stealth_order_id"
                    ],
                    side=order_template["side"],
                    total_size=order_size,
                    limit_price=follow_up_price,
                    reveal_pricing_policy=None,
                    notes="Auto follow-up from stealth order reveal",
                    decision_context=exact_context,
                )
            )
        except Exception as exc:
            get_runtime_controller().request_pause()
            self.release_follow_up_processing(kind, client_order_id)
            self.log_message(
                "error",
                {
                    "event": "stealth_follow_up_creation_failed",
                    "error": str(exc),
                    "original_stealth_order_id": (
                        original_stealth_order.get(
                            "stealth_order_id"
                        )
                    ),
                    "client_order_id": client_order_id,
                },
            )
            return False

        if result is None:
            return record_final(
                TerminalFollowUpDecision.OPERATOR_STOPPED,
                reason="operator_stop_won_source_lock",
            )

        result_published = self._finish_terminal_follow_up_result(result)
        if (
            result_published
            and result.decision is TerminalFollowUpDecision.CHILD_CREATED
        ):
            created_follow_up = (
                self.stealth_order_bridge.stealth_manager
                .in_memory_orders.get(
                    result.follow_up_client_order_id,
                    {},
                )
            )
            self.log_message(
                "order",
                {
                    "event": "stealth_follow_up_created",
                    "stealth_follow_up_id": (
                        result.follow_up_client_order_id
                    ),
                    "parent_stealth_id": original_stealth_order[
                        "stealth_order_id"
                    ],
                    "parent_target_movement": (
                        {
                            "movement": created_follow_up.get(
                                "target_movement"
                            ),
                            "type": created_follow_up.get(
                                "target_movement_type"
                            ),
                        }
                        if created_follow_up.get("target_movement")
                        else None
                    ),
                    "product_id": product_id,
                    "side": order_template["side"],
                    "follow_up_size": order_size,
                    "reveal_condition": created_follow_up.get(
                        "reveal_condition_json"
                    ),
                    "follow_up_reveal_direction": (
                        created_follow_up.get(
                            "follow_up_reveal_direction"
                        )
                    ),
                    "replayed": result.replayed,
                },
            )

        return result_published

    def build_parent_child_order_ids_snapshot(self) -> tuple:
        """Build a validated flat hierarchy from persisted order_parent rows.

        Root rows and linked rows are mutually exclusive in the returned
        caches. The persisted replacement counters are copied as-is; hydration
        never derives strategy budget consumption from the number of children.

        Returns:
            Tuple (parent_order_ids_dict, child_order_ids_dict).
        """
        parent_order_ids: Dict[str, Dict[str, Any]] = {}
        child_order_ids: Dict[str, str] = {}
        rows_by_client_order_id: Dict[str, Dict[str, Any]] = {}
        links_by_client_order_id: Dict[str, Optional[str]] = {}
        excluded_client_order_ids = set()

        for parent in self.parent_persistence.get_parent_orders():
            client_order_id, parent_order_id = (
                self._classify_persisted_parent_row(parent)
            )
            if client_order_id in rows_by_client_order_id:
                raise OrderProcessingError(
                    "duplicate persisted order_parent client_order_id: "
                    f"{client_order_id}"
                )
            rows_by_client_order_id[client_order_id] = parent
            links_by_client_order_id[client_order_id] = parent_order_id

            # Terminal external rows remain durable audit/FK history, but they
            # own no follow-up lineage and must not be reloaded into the
            # process-local parent cache after terminal cleanup.
            if (
                bool(parent.get("externally_created", False))
                and parent.get("status")
                in {
                    OrderStatus.CANCELLED.value,
                    OrderStatus.FILLED.value,
                    OrderStatus.FAILED.value,
                    OrderStatus.EXPIRED.value,
                }
            ):
                excluded_client_order_ids.add(client_order_id)

        # First pass: only rows with no persisted parent link are strategy
        # roots. Linked rows must never also appear in parent_order_ids.
        for client_order_id, parent in rows_by_client_order_id.items():
            if client_order_id in excluded_client_order_ids:
                continue
            if links_by_client_order_id[client_order_id] is None:
                parent_order_ids[client_order_id] = (
                    self._build_persisted_parent_cache_entry(parent)
                )

        # Second pass: every linked row must point directly to a retained root.
        # Reject the entire snapshot on corruption so load_parent_child_order_ids
        # keeps the last known-good pair of maps.
        for child_client_order_id, root_client_order_id in (
            links_by_client_order_id.items()
        ):
            if (
                child_client_order_id in excluded_client_order_ids
                or root_client_order_id is None
            ):
                continue
            if root_client_order_id not in rows_by_client_order_id:
                raise OrderProcessingError(
                    "persisted child row references a missing strategy root: "
                    f"child={child_client_order_id}, root={root_client_order_id}"
                )
            if root_client_order_id in excluded_client_order_ids:
                raise OrderProcessingError(
                    "persisted child row references an excluded strategy root: "
                    f"child={child_client_order_id}, root={root_client_order_id}"
                )
            nested_parent_id = links_by_client_order_id[root_client_order_id]
            if nested_parent_id is not None:
                raise OrderProcessingError(
                    "persisted hierarchy is not flat: "
                    f"child={child_client_order_id}, "
                    f"linked_row={root_client_order_id}, "
                    f"strategy_root={nested_parent_id}"
                )
            if root_client_order_id not in parent_order_ids:
                raise OrderProcessingError(
                    "persisted child row has no retained strategy root: "
                    f"child={child_client_order_id}, root={root_client_order_id}"
                )

            parent_order_ids[root_client_order_id]["orders"].append(
                child_client_order_id
            )
            child_order_ids[child_client_order_id] = root_client_order_id

        overlap = set(parent_order_ids).intersection(child_order_ids)
        if overlap:
            raise OrderProcessingError(
                "persisted rows were classified as both roots and children: "
                f"{sorted(overlap)}"
            )

        return parent_order_ids, child_order_ids

    # Fields inside ``parent_order_ids[coid]`` whose value is a list whose
    # ORDER IS NOT SEMANTICALLY MEANINGFUL. The two writers — the
    # in-memory ``register_child_order`` path (WS arrival order) and the
    # DB-rehydrated ``build_parent_child_order_ids_snapshot`` path (SQL
    # order) — produce these lists in different orders for the same
    # underlying state. Comparing them as ordered lists produces phantom
    # drift on every reconciler tick. Compare as multisets instead.
    _PARENT_FIELDS_WITH_SET_SEMANTICS = frozenset({"orders"})

    @classmethod
    def _field_values_equivalent(cls, field: str, a: Any, b: Any) -> bool:
        """Compare two field values, treating set-semantics fields as multisets."""
        if (
            field in cls._PARENT_FIELDS_WITH_SET_SEMANTICS
            and isinstance(a, list)
            and isinstance(b, list)
        ):
            return sorted(a) == sorted(b)
        return a == b

    @classmethod
    def _parents_equivalent(cls, a: Dict[str, Any], b: Dict[str, Any]) -> bool:
        """Compare two parent dicts, normalizing set-semantics fields."""
        if a.keys() != b.keys():
            return False
        return all(cls._field_values_equivalent(k, a[k], b[k]) for k in a)

    @classmethod
    def _parent_maps_equivalent(
        cls,
        a: Dict[str, Dict[str, Any]],
        b: Dict[str, Dict[str, Any]],
    ) -> bool:
        """Compare two parent_order_ids maps, normalizing set-semantics fields."""
        if a.keys() != b.keys():
            return False
        return all(cls._parents_equivalent(a[k], b[k]) for k in a)

    def _build_reconcile_diff_diagnostic(
        self,
        old_parents: Dict[str, Any],
        new_parents: Dict[str, Any],
        old_children: Dict[str, Any],
        new_children: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Capture a one-shot, throttled diff of reconciler drift.

        Returns ``None`` when the diagnostic is suppressed (recently
        emitted). Otherwise returns a payload describing the FIRST 3
        differing parents (full field diff per parent) plus added/
        removed parent counts and child-mapping deltas. The intent is
        to identify whether persistent drift is field-shape mismatch
        (bootstrap vs DB-rehydrated entries) vs real state advancement.

        Throttle: 1 emit per ~1 hour. Drift seen every reconciler tick
        (~every 30s) would otherwise flood logs.
        """
        import time

        now = time.monotonic()
        if (
            self._reconcile_diff_last_emit_monotonic is not None
            and now - self._reconcile_diff_last_emit_monotonic < 3600.0
        ):
            return None

        old_keys = set(old_parents.keys())
        new_keys = set(new_parents.keys())
        added = sorted(new_keys - old_keys)
        removed = sorted(old_keys - new_keys)
        common = old_keys & new_keys

        # Bootstrap detection: an empty in-memory map being populated for
        # the first time is NOT drift â€” it's expected hydration. Don't
        # burn the throttle on it; we want the throttle to fire on the
        # first REAL drift event (parents_modified > 0 or post-bootstrap
        # additions/removals).
        is_bootstrap = (
            len(old_keys) == 0
            and len(new_keys) > 0
            and len(removed) == 0
        )
        if is_bootstrap:
            return None

        differing: List[Dict[str, Any]] = []
        for coid in sorted(common):
            old_v = old_parents[coid]
            new_v = new_parents[coid]
            if self._parents_equivalent(old_v, new_v):
                continue
            # Build per-field diff (limit to top-level keys; nested
            # dicts compared as opaque values for diagnostic clarity).
            field_diffs: Dict[str, Any] = {}
            all_fields = set(old_v.keys()) | set(new_v.keys())
            for f in sorted(all_fields):
                ov = old_v.get(f, "<MISSING>")
                nv = new_v.get(f, "<MISSING>")
                if self._field_values_equivalent(f, ov, nv):
                    continue
                field_diffs[f] = {
                    "in_memory": repr(ov),
                    "in_memory_type": type(ov).__name__,
                    "from_db": repr(nv),
                    "from_db_type": type(nv).__name__,
                }
            if not field_diffs:
                # All differences were order-only on set-semantics
                # fields; not real drift.
                continue
            differing.append({
                "client_order_id": coid,
                "field_diffs": field_diffs,
            })
            if len(differing) >= 3:
                break

        # Child-mapping delta (just counts; usually less interesting
        # than parent shape mismatch).
        child_added = len(set(new_children.keys()) - set(old_children.keys()))
        child_removed = len(set(old_children.keys()) - set(new_children.keys()))
        child_remapped = sum(
            1 for k, v in new_children.items()
            if k in old_children and old_children[k] != v
        )

        self._reconcile_diff_last_emit_monotonic = now

        return {
            "summary": {
                "parents_added": len(added),
                "parents_removed": len(removed),
                "parents_modified": sum(
                    1 for k in common
                    if not self._parents_equivalent(old_parents[k], new_parents[k])
                ),
                "child_mappings_added": child_added,
                "child_mappings_removed": child_removed,
                "child_mappings_remapped": child_remapped,
            },
            "added_parent_sample": added[:3],
            "removed_parent_sample": removed[:3],
            "differing_parents_sample": differing,
            "throttle": "1_emit_per_hour",
        }

    def load_parent_child_order_ids(self, force_log: bool = False) -> bool:
        """Load parent/child order mappings from database into orderbook.
        
        Args:
            force_log: Whether to log reconciliation event.
        
        Returns:
            True if state changed, False if already in sync.
        """
        if force_log:
            self.log_message(
                "reconcile",
                self.build_event_log_payload("parent_child_reconcile_started"),
            )

        try:
            new_parent_order_ids, new_child_order_ids = self.build_parent_child_order_ids_snapshot()
        except Exception as e:
            self.log_message(
                "error",
                self.build_event_log_payload(
                    "build_parent_child_snapshot_failed",
                    error=str(e),
                ),
            )
            return False

        loaded_parent_count = len(new_parent_order_ids)
        loaded_child_count = len(new_child_order_ids)

        with self.orderbook_lock:
            if all((
                self._parent_maps_equivalent(
                    self.orderbook.parent_order_ids, new_parent_order_ids
                ),
                self.orderbook.child_order_ids == new_child_order_ids,
            )):
                if force_log:
                    self.log_message(
                        "reconcile",
                        self.build_event_log_payload(
                            "parent_child_reconcile_in_sync",
                            parent_count=loaded_parent_count,
                            child_count=loaded_child_count,
                        ),
                    )
                return False

            # Replace both link maps atomically so readers cannot observe
            # half-replaced parent/child state. Capture a throttled diff
            # between cached linkage and the DB-rehydrated snapshot; the
            # diagnostic suppresses itself for about an hour after each emit.
            diff_payload = self._build_reconcile_diff_diagnostic(
                self.orderbook.parent_order_ids,
                new_parent_order_ids,
                self.orderbook.child_order_ids,
                new_child_order_ids,
            )

            self.orderbook.atomic_replace_links(
                new_parent_order_ids,
                new_child_order_ids,
            )

        if diff_payload is not None:
            self.log_message(
                "reconcile",
                self.build_event_log_payload(
                    "parent_child_reconcile_drift_diagnostic",
                    **diff_payload,
                ),
            )

        # Suppress the per-cycle status line when counts are unchanged
        # (see ``_last_reconciled_counts`` init for rationale). Always
        # emit when the operator forced a log, when this is the first
        # ever emit, or when the drift diagnostic just fired (so the
        # success line provides context for the diagnostic).
        current_counts = (loaded_parent_count, loaded_child_count)
        should_emit_status = (
            force_log
            or diff_payload is not None
            or self._last_reconciled_counts != current_counts
        )
        if should_emit_status:
            self._last_reconciled_counts = current_counts
            self.log_message(
                "reconcile",
                self.build_event_log_payload(
                    "parent_child_reconciled",
                    parent_count=loaded_parent_count,
                    child_count=loaded_child_count,
                ),
            )
        return True

    def reconcile_parent_child_order_ids_periodically(self, interval_seconds: int = 30) -> None:
        """Periodically load parent/child orders from database.
        
        Runs in daemon thread. Loops until ``self._shutdown_event`` is set,
        using ``Event.wait`` for the inter-iteration delay so a shutdown
        request wakes the loop immediately rather than waiting out the full
        ``interval_seconds`` interval.
        
        Args:
            interval_seconds: Sleep duration between syncs (default 30).
        
        Returns:
            None
        """
        while not self._shutdown_event.is_set():
            try:
                self.load_parent_child_order_ids(force_log=False)
            except Exception as e:
                self.log_message(
                    "error",
                    self.build_event_log_payload(
                        "periodic_parent_child_reconcile_error",
                        error=str(e),
                    ),
                )
            if self._shutdown_event.wait(timeout=interval_seconds):
                return

    def rotate_seen_events_buckets(self) -> None:
        """Periodically rotate event deduplication hash buckets using EventBridge.
        
        Runs in daemon thread. Loops until ``self._shutdown_event`` is set,
        using ``Event.wait`` for the rotation interval so shutdown wakes the
        loop immediately.
        
        Returns:
            None
        """
        while not self._shutdown_event.is_set():
            # Use EventBridge to rotate dedup buckets
            self.evt_bridge.rotate_dedup_buckets()
            if self._shutdown_event.wait(timeout=self.max_rotate_seen_events_bucket_seconds):
                return

    def generate_process_event_worker(self, channel: str) -> callable:
        """Generate an event worker function for a specific channel.
        
        Returns a callable that processes events from the channel's queue
        in an infinite loop.
        
        Args:
            channel: Channel name ('ticker', 'user', 'heartbeats').
        
        Returns:
            Callable worker function.
        
        Example:
            >>> worker = engine.generate_process_event_worker('user')
            >>> thread = threading.Thread(target=worker, daemon=True)
            >>> thread.start()
        """
        def worker() -> None:
            while not self._shutdown_event.is_set():
                if (
                    channel == ChannelType.USER.value
                    and self._check_user_bootstrap_timeout()
                ):
                    continue
                try:
                    event = self.event_queue[channel].get(
                        timeout=self._worker_queue_poll_seconds,
                    )
                except Empty:
                    # No event within the poll window: re-check the
                    # shutdown flag and continue polling.
                    continue
                try:
                    if channel == ChannelType.TICKER.value:
                        message_timestamp = event.get(
                            _COINBASE_MESSAGE_TIMESTAMP_KEY
                        )
                        try:
                            ticker_received_monotonic = float(
                                event[_TICKER_RECEIVED_MONOTONIC_KEY]
                            )
                        except (KeyError, TypeError, ValueError):
                            # Compatibility for synthetic/internal queue
                            # producers that predate the private receipt field.
                            ticker_received_monotonic = monotonic()
                        continuity_reset_counts = event.get(
                            _TICKER_CONTINUITY_RESET_COUNTS_KEY,
                            {},
                        )
                        if (
                            self.stealth_order_bridge
                            and isinstance(continuity_reset_counts, dict)
                        ):
                            for reset_product_id, discarded_count in (
                                continuity_reset_counts.items()
                            ):
                                self.stealth_order_bridge.publish_market_continuity_reset(
                                    str(reset_product_id),
                                    discarded_event_count=int(discarded_count),
                                    event_time=message_timestamp,
                                )
                        with self.ticker_lock:
                            self.log_message(
                                "ticker",
                                self.build_event_log_payload(
                                    "ticker_event_received",
                                    **self.include_debug_fields(received_event=event),
                                ),
                            )
                            for tickr in event["tickers"]:
                                product_id = tickr.get("product_id")
                                trading_product_id = (
                                    self.orderbook.get_trading_product_id(product_id)
                                )

                                # Publish the websocket snapshot at the front
                                # of local ticker handling.  Dashboard/metrics
                                # work below must not add latency to stealth
                                # condition decisions.
                                if self.stealth_order_bridge and product_id:
                                    disposition = (
                                        self.stealth_order_bridge.publish_ticker_update(
                                            product_id,
                                            tickr,
                                            event_time=message_timestamp,
                                        )
                                    )
                                    if disposition == (
                                        TickerPublicationDisposition.STALE_INVALIDATION
                                    ):
                                        # The bridge queued this observation
                                        # only to disprove an existing hold.
                                        # It is not current market state for
                                        # any downstream consumer.
                                        continue

                                self.ticker[tickr["product_id"]] = tickr

                                # Broadcast to price chart
                                price = float(tickr.get("price", 0))
                                if price > 0 and product_id:
                                    # Pass the upstream Coinbase tick
                                    # ``time`` so dashboard consumers
                                    # can detect hostâ†”CB clock skew
                                    # (engine-host vs Coinbase feed).
                                    self.projection_sink.publish_ticker(
                                        product_id,
                                        price,
                                        cb_time=(
                                            message_timestamp
                                            or tickr.get("time")
                                        ),
                                    )
                                # Record bid/ask for spread monitor
                                best_bid = float(tickr.get("best_bid", 0))
                                best_ask = float(tickr.get("best_ask", 0))
                                if best_bid > 0 and best_ask > 0 and product_id:
                                    self.projection_sink.record_spread(
                                        product_id,
                                        best_bid,
                                        best_ask,
                                    )

                                # Persist a downsampled copy for market analysis.
                                # Best-effort: throttled to <=1 row/s/product
                                # by the recorder; any DB error is logged inside
                                # record() and never raised.
                                tick_recorder = _get_market_tick_recorder()
                                if tick_recorder is not None and product_id and price > 0:
                                    tick_recorder.record(
                                        product_id=product_id,
                                        price=price,
                                        best_bid=best_bid if best_bid > 0 else None,
                                        best_ask=best_ask if best_ask > 0 else None,
                                    )

                                # Fold into the in-memory Fibonacci-window
                                # tracker consumed by dashboard state snapshots.
                                # Pure in-process; no I/O.
                                if MARKET_METRICS_AVAILABLE and price > 0 and product_id:
                                    metrics_tracker = _get_market_metrics_tracker()
                                    if metrics_tracker is not None:
                                        metrics_tracker.record(
                                            product_id=trading_product_id or product_id,
                                            price=price,
                                        )

                                # Feed adaptive volume regime in FeeManager.
                                if self.fee_manager and trading_product_id:
                                    self.fee_manager.update_volume_signal(
                                        trading_product_id,
                                        safe_float(tickr.get("volume_24_h"), default=0.0),
                                    )

                                # Anchor deadlines are merely marked due on the
                                # stealth decision worker.  Execute their
                                # canonical manager path only here, in response
                                # to this live ticker, after latency-sensitive
                                # condition publication has already occurred.
                                if self.stealth_order_bridge and product_id:
                                    self.stealth_order_bridge.process_due_anchor_repricing(
                                        product_id,
                                        tickr,
                                        event_time=message_timestamp,
                                        received_monotonic=(
                                            ticker_received_monotonic
                                        ),
                                    )

                    elif channel == ChannelType.USER.value:
                        self.log_message(
                            "user",
                            self.build_event_log_payload(
                                "user_event_received",
                                **self.include_debug_fields(received_event=event),
                            ),
                        )
                        if isinstance(event, UserStreamEnvelope):
                            self.process_private_envelope(event)
                        else:
                            # Compatibility for internal/tests producers that
                            # still place one already-reduced event on the
                            # queue. Production private ingress always retains
                            # the complete envelope above.
                            self.process_user_event(event)

                    elif channel == ChannelType.FUTURES_BALANCE_SUMMARY.value:
                        if isinstance(event, UserStreamEnvelope):
                            self.process_private_envelope(event)
                        else:
                            self.process_futures_balance_summary_event(event)

                    elif (
                        channel == ChannelType.HEARTBEATS.value
                        and isinstance(event, UserStreamEnvelope)
                    ):
                        self.process_private_envelope(event)

                finally:
                    self.event_queue[channel].task_done()

        return worker

    def _run_websocket_connection(
        self,
        *,
        sdk_client_factory: Callable[..., Any],
        channels: Tuple[str, ...],
        on_open: Callable[[], None],
        on_message: Callable[[str], None],
        reconnect_event: Optional[threading.Event] = None,
        retry: Optional[bool] = None,
        reconnect_on_close: bool = False,
    ) -> bool:
        """Own one SDK client lifecycle for either public or private data."""

        # A worker committed immediately before stop may not have entered its
        # target yet. Refuse connection setup once the shared stop intent is
        # already visible.
        if self._shutdown_event.is_set() or not channels:
            return False

        # Create SDK client and wrap with our abstraction
        sdk_kwargs = dict(
            verbose=True,
            api_key=self.api_key,
            api_secret=self.api_secret,
            on_open=on_open,
            on_message=on_message,
        )
        if retry is not None:
            sdk_kwargs["retry"] = retry
        sdk_client = sdk_client_factory(**sdk_kwargs)
        ws_client = CoinbaseWebSocketClient(sdk_client)

        connection_attempted = False
        should_reconnect = False
        try:
            if self._shutdown_event.is_set():
                return False
            # The wrapper marks itself connected before the SDK open call.
            # Record ownership first so a partial/failed open is still closed.
            connection_attempted = True
            ws_client.connect()
            if self._shutdown_event.is_set():
                return False
            ws_client.subscribe(
                products=self.subscription.product_ids,
                channels=channels,
            )

            while not self._shutdown_event.is_set():
                if reconnect_event is not None and reconnect_event.is_set():
                    should_reconnect = True
                    break
                if ws_client.sleep_with_exception_check(1):
                    break
        except WSClientConnectionClosedException as e:
            should_reconnect = reconnect_on_close
            self.log_message(
                "connection",
                self.build_event_log_payload(
                    "websocket_connection_closed",
                    error=str(e),
                ),
            )
        finally:
            if connection_attempted:
                try:
                    ws_client.disconnect()
                except Exception as exc:
                    # A cleanup failure must not mask the connect/subscribe
                    # failure that caused this worker to unwind.
                    try:
                        self.log_message(
                            "warning",
                            self.build_event_log_payload(
                                "websocket_disconnect_failed",
                                error=str(exc),
                            ),
                        )
                    except Exception:
                        pass

        return should_reconnect

    def connect_to_websocket(self) -> None:
        """Own one redundant public market-data websocket connection."""

        self._run_websocket_connection(
            sdk_client_factory=WSClient,
            channels=self._configured_public_channels(),
            on_open=self.on_open,
            on_message=self.on_message,
        )

    def connect_to_user_websocket(self) -> None:
        """Own the sole authenticated user stream and its generations."""

        channels = self._configured_private_channels()
        if self._shutdown_event.is_set() or not channels:
            return

        while not self._shutdown_event.is_set():
            reconnect_event = threading.Event()
            generation_ref = {"value": None}

            def user_on_open() -> None:
                generation_ref["value"] = self._begin_user_stream_generation(
                    reconnect_event
                )
                self.on_open()

            def user_on_message(message: str) -> None:
                generation = generation_ref["value"]
                if generation is None:
                    return
                self.on_user_message(message, generation=generation)

            try:
                should_reconnect = self._run_websocket_connection(
                    sdk_client_factory=WSUserClient,
                    channels=channels,
                    on_open=user_on_open,
                    on_message=user_on_message,
                    reconnect_event=reconnect_event,
                    retry=False,
                    reconnect_on_close=True,
                )
            except Exception as exc:
                generation = generation_ref["value"]
                if generation is not None:
                    self._mark_user_stream_desynchronized(
                        generation=generation,
                        reason="user_connection_exception",
                        error=str(exc),
                    )
                self.log_message(
                    "error",
                    self.build_event_log_payload(
                        "user_websocket_connection_exception",
                        error=str(exc),
                    ),
                )
                should_reconnect = True

            if self._shutdown_event.is_set() or not should_reconnect:
                return

            generation = generation_ref["value"]
            if generation is not None:
                self._mark_user_stream_desynchronized(
                    generation=generation,
                    reason="user_connection_restarting",
                )
            if self._shutdown_event.wait(timeout=0.25):
                return

    def start_background_threads(self) -> None:
        """Run one-shot preparation and publish owned workers fail closed."""

        with self._lifecycle_lock:
            if (
                self._shutdown_event.is_set()
                or get_runtime_controller().is_stopping()
            ):
                raise RuntimeError(
                    "OrderEngine background startup refused after stop"
                )
            if self._startup_claimed:
                raise RuntimeError(
                    "OrderEngine background startup has already been attempted"
                )
            self._startup_claimed = True

        try:
            self._start_background_threads_unlocked()
            with self._lifecycle_lock:
                if self._shutdown_event.is_set():
                    raise RuntimeError(
                        "OrderEngine background startup interrupted by stop"
                    )
                self._background_threads_started = True
        except Exception:
            self.stop()
            raise

    def _raise_if_background_startup_stopped(self, stage: str) -> None:
        """Abort preparation once sticky engine stop intent is visible."""

        with self._lifecycle_lock:
            if (
                self._shutdown_event.is_set()
                or get_runtime_controller().is_stopping()
            ):
                raise RuntimeError(
                    "OrderEngine background startup interrupted during "
                    f"{stage}"
                )

    def _commit_startup_activation(
        self,
        name: str,
        start: Callable[[], Any],
    ) -> Any:
        """Commit one bounded component start against sticky stop intent."""

        with self._lifecycle_lock:
            if (
                self._shutdown_event.is_set()
                or get_runtime_controller().is_stopping()
            ):
                raise RuntimeError(
                    f"OrderEngine refused {name} activation after stop"
                )
            return start()

    def _start_owned_thread(
        self,
        *,
        name: str,
        target: Callable[..., Any],
        kwargs: Optional[Dict[str, Any]] = None,
        daemon: bool = True,
    ) -> threading.Thread:
        """Construct a thread, then publish only its bounded ``start`` call."""

        thread = threading.Thread(
            name=name,
            target=target,
            kwargs=kwargs or {},
            daemon=daemon,
        )
        self._commit_startup_activation(name, thread.start)
        return thread

    def _start_background_threads_unlocked(self) -> None:
        """Prepare state and commit all background worker activations.

        Despite the compatibility name, this method is intentionally called
        without holding ``_lifecycle_lock``. Only bounded activation calls use
        :meth:`_commit_startup_activation`; DB and REST preparation remain
        interruptible by a concurrent stop request.
        
        Initializes parent/child order mappings, then launches:
        - Reconciliation thread
        - Deduplication rotation thread
        - Channel workers (ticker, user, heartbeats)
        - Websocket threads
        - Status monitoring thread
        
        Returns:
            None
        """
        self.load_parent_child_order_ids(force_log=True)
        self._raise_if_background_startup_stopped("parent/child hydration")
        self._commit_startup_activation(
            "execution-reconciler",
            self.execution_reconciler.start,
        )
        self._raise_if_background_startup_stopped(
            "execution reconciler startup"
        )

        # Publish the explicit non-operational STARTING state. Readiness is
        # published only after the required launch sequence below returns.
        self._publish_engine_status(event_queue_depth=0)

        # Initialise the market-tick recorder + retention sweeper. Idempotent;
        # safe to call repeatedly. Tickers won't be persisted until this runs,
        # so it must happen before the channel workers start below.
        if MARKET_TICK_RECORDER_AVAILABLE:
            try:
                recorder = _init_market_tick_recorder(start_sweeper=False)
                self._market_tick_recorder = recorder
                self._commit_startup_activation(
                    "market-tick-retention",
                    recorder.start_retention_sweeper,
                )
            except Exception as e:
                self.log_message(
                    "warning",
                    f"market_tick recorder failed to initialise: {e}",
                )

        self._raise_if_background_startup_stopped("market-tick recorder startup")

        # Hotpoint Auto-Replicate: restart-rebuild the rate-limiter from
        # `order_parent` rows + start the decay sweeper. Both are best-effort;
        # failures degrade the feature, never abort engine startup.
        self._start_hotpoint_background()
        self._raise_if_background_startup_stopped("hotpoint background startup")

        # Decision-support warm-up: replay persisted ticks into the
        # in-memory Fibonacci/standard-window tracker so the longer
        # windows (1d, 7d) have something to show from the first
        # broadcast. Runs in a daemon thread so a slow / large
        # market_tick query never delays engine startup. Safe even
        # before the first live tick because tracker.record() is
        # idempotent and order-tolerant.
        if MARKET_METRICS_AVAILABLE:
            def _warm_load_metrics() -> None:
                try:
                    from business.market_metrics import (
                        warm_load_from_market_tick,
                    )
                    n = warm_load_from_market_tick()
                    if n:
                        self.log_message(
                            "info",
                            f"market_metrics warm-load: replayed {n} rows",
                        )
                except Exception as e:
                    self.log_message(
                        "warning",
                        f"market_metrics warm-load failed: {e}",
                    )

            self._start_owned_thread(
                target=_warm_load_metrics,
                name="market-metrics-warmload",
                daemon=True,
            )

        self._start_owned_thread(
            name="parent_child_reconcile_thread",
            target=self.reconcile_parent_child_order_ids_periodically,
            kwargs={"interval_seconds": 30},
            daemon=True,
        )
        
        # Start status monitoring thread
        self._start_owned_thread(
            name="dashboard_status_monitor",
            target=self._monitor_engine_status,
            daemon=True,
        )

        self._start_owned_thread(
            name="rotate_seen_events_buckets_thread",
            target=self.rotate_seen_events_buckets,
            daemon=True,
        )

        for channel in self._configured_event_channels():
            self._start_owned_thread(
                name=f"{channel}_worker",
                target=self.generate_process_event_worker(channel),
                daemon=True,
            )
        
        # Publish the hourly worker under the short lifecycle boundary, then
        # perform the immediate Coinbase refresh without holding
        # that boundary. A stop can therefore return while REST is blocked;
        # the post-refresh checkpoint prevents any later websocket launch.
        if not self._commit_startup_activation(
            "fee-manager-refresher",
            self.fee_manager.start_periodic_refresh,
        ):
            raise RuntimeError("Fee manager startup refused after stop")
        self._raise_if_background_startup_stopped(
            "before initial fee refresh"
        )
        self.fee_manager.refresh_now()
        self._raise_if_background_startup_stopped("initial fee refresh")

        if self._configured_public_channels():
            for websocket in range(self.websocket_thread_maximum):
                self._start_owned_thread(
                    name=f"websocket_thread_{websocket}",
                    target=self.connect_to_websocket,
                    daemon=True,
                )

        if self._configured_private_channels():
            self._start_owned_thread(
                name="user_websocket_thread",
                target=self.connect_to_user_websocket,
                daemon=True,
            )

        self._raise_if_background_startup_stopped("websocket worker startup")

    def _monitor_engine_status(self) -> None:
        """Monitor and broadcast engine status periodically to dashboard.
        
        Runs in background thread, updates event queue depth every 5 seconds.
        Exits when ``self._shutdown_event`` is set.
        
        Returns:
            None
        """
        while not self._shutdown_event.is_set():
            try:
                # Calculate total events in all queues
                total_queue_depth = sum(q.qsize() for q in self.event_queue.values())
                
                self._publish_engine_status(
                    event_queue_depth=total_queue_depth
                )
            except Exception as e:
                self.log_message("error", self.build_event_log_payload(
                    "dashboard_status_update_failed",
                    error=str(e),
                ))
            if self._shutdown_event.wait(timeout=5):
                return

    def _build_engine_status_payload(self, event_queue_depth: int) -> dict:
        """Build non-lifecycle dashboard telemetry.

        ``running`` and ``engine_state`` are deliberately added only by
        :meth:`_publish_engine_status`, at the serialized commit boundary.
        """
        payload = {
            "threads_active": (
                2
                + len(self._configured_event_channels())
                + self._configured_websocket_connection_count()
            ),
            "event_queue_depth": event_queue_depth,
            "user_feed": self.get_user_feed_metrics(),
        }

        if not self.fee_manager:
            return payload

        try:
            fee_info = self.fee_manager.get_fee_info()
            payload.update({
                "taker_fee_rate": fee_info.get("taker_fee_rate"),
                "effective_fee_rate": fee_info.get("profit_validation_fee_rate"),
                "target_movement_factor": fee_info.get("target_movement_factor"),
                "fee_regime_factor": fee_info.get("fee_regime_factor"),
                "volume_ratio": fee_info.get("volume_ratio"),
                "overnight_margin_active": fee_info.get("overnight_margin_active"),
                "margin_window_type": fee_info.get("margin_window_type"),
            })
        except Exception:
            # Keep status updates resilient if fee telemetry is temporarily unavailable.
            pass

        return payload

    def _publish_engine_status(self, event_queue_depth: int) -> dict:
        """Commit one lifecycle-consistent dashboard status snapshot.

        Fee telemetry is prepared outside the lifecycle lock. The lifecycle
        fields are then recomputed at the publication boundary so a snapshot
        built before ``stop`` can never overwrite its terminal status with a
        stale ``running=True`` value.
        """

        payload = self._build_engine_status_payload(event_queue_depth)
        return self._commit_engine_status(payload)

    def _commit_engine_status(self, payload: Dict[str, Any]) -> dict:
        """Own the single serialized lifecycle-status publication path."""

        payload = dict(payload)
        with self._lifecycle_lock:
            controller = get_runtime_controller()
            engine_state, is_admitting, _is_stopping = (
                controller.lifecycle_snapshot()
            )
            running = (
                self._background_threads_started
                and not self._shutdown_event.is_set()
                and is_admitting
            )
            payload.update({
                "running": running,
                "engine_state": engine_state.value,
            })
            if (
                not self._background_threads_started
                or self._shutdown_event.is_set()
            ):
                payload["threads_active"] = 0
            self.projection_sink.publish_engine_status(payload)
        return payload

    def prepare_for_global_drain(self) -> None:
        """Close incomplete startup without reversing normal drain order.

        During startup, the sticky event prevents any later worker activation.
        Once all workers have launched, they remain available for fills and
        cancellations until the earlier stealth producer hook has returned;
        the later full :meth:`stop` hook then closes them. In both cases the
        dashboard immediately receives the controller's DRAINING state.
        """

        with self._lifecycle_lock:
            if not self._background_threads_started:
                self._shutdown_event.set()
            try:
                # The projection merges partial payloads. For a fully
                # started engine, preserve its worker count until stop(); for
                # incomplete startup, _commit_engine_status forces it to zero.
                self._commit_engine_status({})
            except Exception:
                # Dashboard telemetry must never prevent startup quiesce.
                pass

    def request_stop(self) -> None:
        """Publish unconditional local stop intent without running cleanup."""

        with self._lifecycle_lock:
            self._shutdown_event.set()
            try:
                self._commit_engine_status({"threads_active": 0})
            except Exception:
                # Dashboard telemetry must never prevent component quiesce.
                pass

    def stop(self) -> None:
        """Signal cooperative shutdown to all engine background threads.
        
        Idempotent and safe for concurrent lifecycle threads, including the
        runtime controller's drain orchestrator. A Python signal handler must
        delegate here rather than re-entering an interrupted thread. Ordinary
        engine workers are daemon threads and are not joined because:
        
        - Periodic loops use ``self._shutdown_event.wait`` and return on the
          next iteration boundary (within their poll interval).
        - Event workers use ``Queue.get(timeout=...)`` and re-check the flag
          within ``self._worker_queue_poll_seconds``.
        - The websocket loop checks the flag every second.
        
        Caller should also gate any in-flight work via the runtime controller
        so the drain waits for outstanding fill processing / DB writes before
        the process exits.
        """
        # Publish sticky stop intent under the same short lock used by worker
        # activation. Cleanup then runs outside it, so DB/REST preparation can
        # never make the runtime drain wait for this hook.
        # Status monitor publications use request_stop's commit boundary and
        # recompute lifecycle fields at commit time. Therefore a stale
        # pre-stop payload can only publish before its false status, never
        # afterward as running.
        self.request_stop()

        with self._stop_cleanup_lock:
            # Every component stop is idempotent. Reattempt each one on a
            # subsequent call so a transient exception or bounded join does
            # not permanently suppress cleanup from the canonical drain.
            try:
                self.execution_reconciler.stop()
            except Exception:
                pass
            try:
                sweeper = getattr(self, "_hotpoint_decay_sweeper", None)
                if sweeper is not None:
                    sweeper.stop(timeout=5)
            except Exception:
                pass
            try:
                recorder = getattr(self, "_market_tick_recorder", None)
                if recorder is not None:
                    recorder.stop()
            except Exception:
                pass
            try:
                dispatcher = getattr(self, "_user_order_dispatcher", None)
                if dispatcher is not None:
                    dispatcher.close()
            except Exception:
                pass
            try:
                self.event_executor.shutdown(wait=False, cancel_futures=False)
            except Exception:
                pass
            try:
                if getattr(self, "fee_manager", None) is not None:
                    stop = getattr(self.fee_manager, "stop", None)
                    if callable(stop):
                        stop()
            except Exception:
                pass

    def run_forever(
        self,
        *,
        on_background_threads_started: Optional[Callable[[], None]] = None,
    ) -> None:
        """Start all background threads and loop until shutdown is signalled.
        
        Call this to launch the trading engine. Blocks until
        ``self._shutdown_event`` is set (typically by ``stop()`` invoked from
        a signal handler or the runtime controller's drain orchestrator).
        
        Returns:
            None
        
        Production startup is owned by ``main.py``. Embedded callers must
        reproduce its reconciliation/activation barrier and provide
        ``on_background_threads_started`` to publish runtime readiness.
        """
        try:
            self.start_background_threads()
            if on_background_threads_started is not None:
                self._commit_startup_activation(
                    "startup-readiness",
                    on_background_threads_started,
                )
                readiness_status = self._publish_engine_status(
                    event_queue_depth=0
                )
                controller = get_runtime_controller()
                if (
                    not self._shutdown_event.is_set()
                    and controller.state
                    in (EngineState.RUNNING, EngineState.PAUSED)
                ):
                    self.projection_sink.publish_log_entry(
                        "INFO",
                        "Trading engine startup complete "
                        f"({readiness_status['engine_state']})",
                    )
        except Exception:
            # A partial worker launch must be torn down even when startup
            # fails before the readiness callback can run.
            self.stop()
            raise
        # Block on the shutdown event instead of busy-sleeping. Returns
        # promptly when ``stop()`` is called.
        #
        # IMPORTANT: an unbounded ``Event.wait()`` is uninterruptible by
        # SIGINT on Windows (the underlying ``WaitForSingleObject`` call
        # is not waked by a console Ctrl+C), which prevents Python's
        # signal handler from running and makes the process appear
        # deadlocked. Polling with a short timeout lets the interpreter
        # service signals between waits without measurably wasting CPU.
        while not self._shutdown_event.wait(timeout=0.5):
            pass
