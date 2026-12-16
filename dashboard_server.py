"""Lightweight WebSocket server for trading engine dashboard.

Provides real-time order updates, engine status, and manual order placement.
Runs as a separate thread alongside the main trading engine.

Runtime resources are installed by ``main.py``. Importing this transport does
not read environment variables, create exchange clients, or start a partial
trading runtime. Browser endpoints remain documented in
``genai_data/CONFIGURATION.md``.
"""
import asyncio
import json
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from time import monotonic
from threading import Event, Lock, Thread, current_thread
from types import MappingProxyType
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    Mapping,
    Optional,
    Protocol,
    Set,
)
import websockets
from websockets.server import WebSocketServerProtocol

# Use custom logging service
from calculation.formatter import safe_bid_ask_spread
from business.stealth_creation_policy import (
    StealthCreationPolicyValidationError,
)
from business.execution_reconciliation import (
    ExecutionEvidenceConflict,
    IncompleteExecutionEvidence,
)
from business.stealth_order_span import StealthSpanValidationError
from logging_service import get_logger
from core.enums import (
    EngineState,
    FollowUpRevealDirection,
    OperatorConnectionKind,
    OperatorErrorReason,
    OperatorNotificationMethod,
    OperatorOutcome,
    OperatorRpcErrorCode,
    OperatorRpcMethod,
    OrderSide,
    RevealPricingPolicy,
    RepricingReferenceSource,
    StealthMoveReason,
    StealthOrderStatus,
    StealthSpanResultStatus,
    TargetMovementType,
)
from core.execution_core import (
    CancelStealthOrderRequest,
    CreateStealthOrderRequest,
    CreateStealthOrderSpanRequest,
    ExecutionCore,
    ImportStealthOrdersRequest,
    MoveRevealedStealthOrderRequest,
    PlanStealthOrderSpanRequest,
    RehideStealthOrderRequest,
    RepriceStealthOrderRequest,
    ResolveExecutionQuarantineRequest,
    ReviewExecutionQuarantineRequest,
    ShutdownRuntimeRequest,
    UpdatePriceConditionRequest,
    UpdateRootReplacementLimitRequest,
    UpdateRootTargetRequest,
)
from core.models import RepricingPolicy
from operator_api.protocol import (
    STEALTH_EXPORT_SCHEMA,
    STEALTH_EXPORT_VERSION,
    OperatorRpcError,
    OperatorRpcRequest,
    decode_request,
    encode_error,
    encode_notification,
    encode_success,
)
from operator_api.access import (
    OperatorAccessPolicy,
    OperatorAccessRejected,
    OperatorPrincipal,
)
from operator_api.static_assets import OperatorStaticAssets
from operator_projection import OperatorProjectionStore

# Stealth-order statuses considered "active" for export. Derived from the
# canonical StealthOrderStatus enum by excluding terminal states (EXECUTED,
# CANCELLED) — anything else represents a live order whose configuration we
# want to be able to back up and replay. REVEALED is included: the root is
# placed on the exchange but not yet filled, so re-importing after a wipe
# must recreate it. Use enum values so export tracks the lifecycle contract.
_TERMINAL_STEALTH_STATUSES = frozenset({
    StealthOrderStatus.EXECUTED.value,
    StealthOrderStatus.CANCELLED.value,
    StealthOrderStatus.ERROR.value,
})
_ACTIVE_STEALTH_STATUSES = frozenset(
    s.value for s in StealthOrderStatus if s.value not in _TERMINAL_STEALTH_STATUSES
)

# Fields on the in-memory stealth order that map back to the canonical create
# request. Listing them explicitly avoids leaking runtime-only state
# (revealed_orders, executed_size, anchor state, etc.) into the export payload.
_EXPORT_FIELDS = (
    "product_id",
    "side",
    "total_size",
    "limit_price",
    "reveal_condition_json",       # → reveal_condition
    "reveal_pricing_policy",
    "sizing_strategy_json",        # → sizing_strategy
    "follow_up_reveal_direction",
    "notes",
    "max_order_replacements",
    "target_movement",
    "target_movement_type",
    "anchor_repricing_policy_json",  # → anchor_repricing_policy
    "enable_hotpoint_replication",
)

logger = get_logger("DashboardServer")

# Dashboard delivery is a lossy latest-state view. Trading state remains
# authoritative in the engine/database, so queuing one full snapshot per
# mutation only creates stale work during bursts. Keep one state publisher
# active, retain one dirty bit for a follow-up snapshot, and bound every
# client send so a stalled browser cannot retain messages indefinitely.
_DASHBOARD_CLIENT_SEND_TIMEOUT_SECONDS = 2.0
_DASHBOARD_CLIENT_CLOSE_TIMEOUT_SECONDS = 0.5
_DASHBOARD_START_TIMEOUT_SECONDS = 5.0
_DASHBOARD_STOP_TIMEOUT_SECONDS = 5.0
_DASHBOARD_ACTIVE_REQUEST_DRAIN_TIMEOUT_SECONDS = 3.0
_DASHBOARD_MAX_BROWSER_CONNECTIONS = 4
_DASHBOARD_MAX_MESSAGE_BYTES = 8 * 1024 * 1024
_DASHBOARD_MAX_QUEUED_MESSAGES = 8
_DASHBOARD_REQUEST_RATE_LIMIT = 60
_DASHBOARD_REQUEST_RATE_WINDOW_SECONDS = 10.0
_DASHBOARD_THREAD_JOIN_TIMEOUT_SECONDS = (
    _DASHBOARD_ACTIVE_REQUEST_DRAIN_TIMEOUT_SECONDS
    + _DASHBOARD_STOP_TIMEOUT_SECONDS
    + 1.0
)

# Ticker consumers need the newest price for each product, not every stale
# relay attempt. The pending map therefore has a fixed upper bound equal to
# the configured product count even when a client is slower than Coinbase.
class OperatorWebSocketTransport:
    """One explicitly composed operator WebSocket transport instance.

    The transport owns WebSocket sessions, fanout queues, its event loop,
    background tasks, and thread lifecycle. Authoritative application and
    strategy behavior remain behind ``ExecutionCore``; bounded presentation
    state remains in the injected ``OperatorProjectionStore``.
    """

    def __init__(
        self,
        *,
        execution_core: ExecutionCore,
        operator_projection: OperatorProjectionStore,
        static_assets: OperatorStaticAssets,
        access_policy: OperatorAccessPolicy,
        host: str,
        port: int,
        state_publish_interval_seconds: float,
    ) -> None:
        if execution_core is None:
            raise ValueError("execution_core is required")
        if operator_projection is None:
            raise ValueError("operator_projection is required")
        if static_assets is None:
            raise ValueError("static_assets is required")
        if access_policy is None:
            raise ValueError("access_policy is required")
        if str(host) != "127.0.0.1":
            raise ValueError(
                "operator transport must bind 127.0.0.1; use Tailscale "
                "Serve for remote access"
            )

        self.execution_core = execution_core
        self.operator_projection = operator_projection
        self.static_assets = static_assets
        self.access_policy = access_policy
        self.host = str(host)
        self.port = int(port)
        self.state_publish_interval_seconds = max(
            0.01,
            float(state_publish_interval_seconds),
        )

        # These collections are event-loop-owned. Cross-thread publishers use
        # the scheduling locks and the client-presence Event below rather than
        # mutating either collection.
        self.connected_clients: Set[WebSocketServerProtocol] = set()
        self.bootstrap_pending_clients: Set[WebSocketServerProtocol] = set()
        self.client_principals: Dict[
            WebSocketServerProtocol,
            OperatorPrincipal,
        ] = {}
        self.request_rate_windows: Dict[str, deque[float]] = {}
        self.has_clients = Event()

        self.state_publish_lock = Lock()
        self.state_publish_scheduled = False
        self.state_publish_dirty = False

        self.ticker_publish_lock = Lock()
        self.ticker_publish_scheduled = False
        self.pending_ticker_updates: Dict[str, Dict[str, Any]] = {}

        self.spread_lock = Lock()
        self.spread_data: Dict[str, Dict[str, Any]] = {}

        self.lifecycle_lock = Lock()
        self.ready = Event()
        self.stopping = Event()
        self.startup_error: Optional[BaseException] = None
        self.server_event_loop: Optional[asyncio.AbstractEventLoop] = None
        self.server: Any = None
        self.thread: Optional[Thread] = None
        self.async_stop_event: Optional[asyncio.Event] = None
        self.active_requests_zero: Optional[asyncio.Event] = None
        self.active_request_count = 0
        self.background_tasks: Set[asyncio.Task[Any]] = set()

    def start(self) -> None:
        """Bind the listener and return only after startup succeeds."""

        with self.lifecycle_lock:
            if self.thread is not None and self.thread.is_alive():
                return
            if self.stopping.is_set():
                raise RuntimeError("Operator WebSocket transport cannot restart")
            self.ready.clear()
            self.startup_error = None
            self.thread = Thread(
                target=self._run_thread,
                daemon=True,
                name="operator-websocket-transport",
            )
            thread = self.thread

        try:
            thread.start()
        except BaseException:
            self.stopping.set()
            raise

        if not self.ready.wait(_DASHBOARD_START_TIMEOUT_SECONDS):
            self.stop()
            raise RuntimeError(
                "Operator WebSocket listener did not become ready within "
                f"{_DASHBOARD_START_TIMEOUT_SECONDS:.1f}s"
            )
        if self.startup_error is not None:
            thread.join(timeout=_DASHBOARD_STOP_TIMEOUT_SECONDS)
            raise RuntimeError(
                f"Could not bind operator WebSocket listener at "
                f"ws://{self.host}:{self.port}"
            ) from self.startup_error

    def stop(self) -> None:
        """Cooperatively stop this instance and join its retained thread."""

        self.stopping.set()
        loop = self.server_event_loop
        stop_event = self.async_stop_event
        if loop is not None and stop_event is not None:
            try:
                loop.call_soon_threadsafe(stop_event.set)
            except RuntimeError:
                pass

        thread = self.thread
        if thread is None or thread is current_thread():
            return
        thread.join(timeout=_DASHBOARD_THREAD_JOIN_TIMEOUT_SECONDS)
        if thread.is_alive():
            logger.warning(
                "Operator WebSocket transport did not stop within %.1fs; "
                "daemon-thread process-exit fallback remains active",
                _DASHBOARD_THREAD_JOIN_TIMEOUT_SECONDS,
            )

    def _run_thread(self) -> None:
        try:
            asyncio.run(_run_transport(self))
        except BaseException as exc:
            if not self.ready.is_set():
                self.startup_error = exc
            elif not self.stopping.is_set():
                logger.exception("Operator WebSocket transport failed")
        finally:
            self.ready.set()

    async def handle_client_message(
        self,
        websocket: WebSocketServerProtocol,
        message: str,
        principal: OperatorPrincipal,
    ) -> None:
        if not self._request_rate_allowed(principal):
            logger.warning(
                "Operator request rate exceeded kind=%s identity=%s",
                principal.kind.value,
                principal.identifier,
            )
            await websocket.close(
                code=1008,
                reason="Operator request rate exceeded",
            )
            return
        self.active_request_count += 1
        if self.active_requests_zero is not None:
            self.active_requests_zero.clear()
        try:
            await _handle_client_message(
                self,
                websocket,
                message,
                principal,
            )
        finally:
            self.active_request_count -= 1
            if (
                self.active_request_count == 0
                and self.active_requests_zero is not None
            ):
                self.active_requests_zero.set()

    def _request_rate_allowed(
        self,
        principal: OperatorPrincipal,
    ) -> bool:
        now = monotonic()
        cutoff = now - _DASHBOARD_REQUEST_RATE_WINDOW_SECONDS
        window = self.request_rate_windows.setdefault(
            principal.rate_limit_key,
            deque(),
        )
        while window and window[0] <= cutoff:
            window.popleft()
        if len(window) >= _DASHBOARD_REQUEST_RATE_LIMIT:
            return False
        window.append(now)
        return True

    def publish_order_update(
        self,
        client_order_id: str,
        order_data: Dict[str, Any],
    ) -> None:
        self.operator_projection.update_order(client_order_id, order_data)
        _trigger_broadcast(self)

    def publish_position_update(
        self,
        product_id: str,
        position_data: Dict[str, Any],
    ) -> None:
        self.operator_projection.update_position(product_id, position_data)
        _trigger_broadcast(self)

    def publish_engine_status(self, status_data: Dict[str, Any]) -> None:
        self.operator_projection.update_engine_status(status_data)
        _trigger_broadcast(self)

    def publish_log_entry(
        self,
        level: str,
        message: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.operator_projection.add_log_entry(level, message, context)
        _trigger_broadcast(self)

    def publish_ticker(
        self,
        product_id: str,
        price: float,
        price_24h: Optional[float] = None,
        cb_time: Any = None,
        *,
        source_product_id: Optional[str] = None,
    ) -> None:
        _broadcast_ticker(
            self,
            product_id,
            price,
            price_24h=price_24h,
            cb_time=cb_time,
            source_product_id=source_product_id,
        )

    def record_spread(
        self,
        product_id: str,
        bid: float,
        ask: float,
        *,
        source_product_id: Optional[str] = None,
    ) -> None:
        _record_spread_tick(
            self,
            product_id,
            bid,
            ask,
            source_product_id=source_product_id,
        )


def _build_market_metrics_payload(
    transport: OperatorWebSocketTransport,
) -> Dict[str, Any]:
    """Snapshot the in-memory Fibonacci-window tracker for broadcast.

    Returns ``{}`` if the tracker is unavailable or empty so consumers
    can treat the field as always-present-but-possibly-empty (the same
    contract as ``stealth_orders``).
    """
    return transport.operator_projection.snapshot_market_metrics()


def _discard_dashboard_client(
    transport: OperatorWebSocketTransport,
    websocket: WebSocketServerProtocol,
) -> None:
    """Remove one socket from transport and notification eligibility."""

    transport.connected_clients.discard(websocket)
    transport.bootstrap_pending_clients.discard(websocket)
    transport.client_principals.pop(websocket, None)
    if not transport.connected_clients:
        transport.has_clients.clear()


async def _register_client(
    transport: OperatorWebSocketTransport,
    websocket: WebSocketServerProtocol,
    principal: OperatorPrincipal,
) -> None:
    """Register a socket behind the initial-bootstrap notification barrier."""

    transport.client_principals[websocket] = principal
    if principal.kind is OperatorConnectionKind.TAILSCALE_BROWSER:
        transport.connected_clients.add(websocket)
        transport.bootstrap_pending_clients.add(websocket)
        transport.has_clients.set()
    logger.info(
        "Operator client connected kind=%s identity=%s browser_clients=%d",
        principal.kind.value,
        principal.identifier,
        len(transport.connected_clients),
    )


def _load_products_payload(
    transport: OperatorWebSocketTransport,
) -> Dict[str, Any]:
    """Return the product catalog composed into the live runtime."""

    return transport.operator_projection.snapshot_products()


def _runtime_status_payload(
    transport: OperatorWebSocketTransport,
) -> Dict[str, Any]:
    """Return the application boundary's authoritative runtime projection."""

    status = transport.execution_core.runtime_status()
    return {
        "engine_state": status.state.value,
        "is_admitting": status.is_admitting,
        "is_stopping": status.is_stopping,
        "startup_pause_pending": status.startup_pause_pending,
        "admission_interlocks": [
            reason.value for reason in status.admission_interlocks
        ],
        "inflight": dict(status.inflight),
        "total_inflight": status.total_inflight,
        "lifecycle_delivery": dict(status.lifecycle_delivery),
        "execution_reconciliation": dict(
            status.execution_reconciliation
        ),
        "timestamp": status.captured_at.isoformat(),
    }


async def _unregister_client(
    transport: OperatorWebSocketTransport,
    websocket: WebSocketServerProtocol,
) -> None:
    """Unregister a disconnected client."""
    principal = transport.client_principals.get(websocket)
    _discard_dashboard_client(transport, websocket)
    logger.info(
        "Operator client disconnected kind=%s identity=%s browser_clients=%d",
        principal.kind.value if principal is not None else "unknown",
        principal.identifier if principal is not None else "unknown",
        len(transport.connected_clients),
    )


async def _send_dashboard_message(
    transport: OperatorWebSocketTransport,
    client: WebSocketServerProtocol,
    message: str,
) -> None:
    """Send one dashboard message without allowing an unbounded stall."""

    try:
        await asyncio.wait_for(
            client.send(message),
            timeout=_DASHBOARD_CLIENT_SEND_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        _discard_dashboard_client(transport, client)
        logger.warning("Dropping dashboard client after send timeout")
        try:
            await asyncio.wait_for(
                client.close(
                    code=1013,
                    reason="Dashboard client could not keep up",
                ),
                timeout=_DASHBOARD_CLIENT_CLOSE_TIMEOUT_SECONDS,
            )
        except Exception:
            pass
        raise
    except websockets.exceptions.ConnectionClosed:
        _discard_dashboard_client(transport, client)
        raise
    except Exception as exc:
        _discard_dashboard_client(transport, client)
        logger.debug(f"Dashboard client broadcast failed: {exc}")
        raise


async def _send_dashboard_notification(
    transport: OperatorWebSocketTransport,
    client: WebSocketServerProtocol,
    message: str,
) -> bool:
    """Send a notification only after this socket completes bootstrap."""

    if (
        client not in transport.connected_clients
        or client in transport.bootstrap_pending_clients
    ):
        return False
    await _send_dashboard_message(transport, client, message)
    return True


async def _broadcast_dashboard_message(
    transport: OperatorWebSocketTransport,
    message: str,
) -> None:
    """Fan one serialized message out through the bounded send path."""

    for client in transport.connected_clients.copy():
        try:
            await _send_dashboard_notification(transport, client, message)
        except Exception:
            # One dead or lagging browser must not block other clients.
            pass


def _normalize_stealth_orders_for_operator(
    orders: Dict[str, Any],
) -> Dict[str, Any]:
    """Translate legacy manager identity fields into the wire contract."""

    normalized: Dict[str, Any] = {}
    for map_client_order_id, raw_order in orders.items():
        if not isinstance(raw_order, dict):
            normalized[map_client_order_id] = raw_order
            continue
        order = deepcopy(raw_order)
        client_order_id = order.pop(
            "stealth_order_id",
            order.get("client_order_id") or map_client_order_id,
        )
        order["client_order_id"] = client_order_id
        if "parent_order_id" in order:
            order["parent_client_order_id"] = order.pop(
                "parent_order_id"
            )
        revealed_orders = order.get("revealed_orders")
        if isinstance(revealed_orders, list):
            for reveal_event in revealed_orders:
                if not isinstance(reveal_event, dict):
                    continue
                if "placed_order_id" in reveal_event:
                    placement_client_order_id = reveal_event.pop(
                        "placed_order_id"
                    )
                    if "placement_client_order_id" not in reveal_event:
                        reveal_event["placement_client_order_id"] = (
                            placement_client_order_id
                        )
        normalized[str(client_order_id)] = order
    return normalized


def _build_state_update_message(
    transport: OperatorWebSocketTransport,
) -> str:
    """Capture one internally consistent runtime projection notification."""

    raw_stealth_orders = (
        transport.operator_projection.snapshot_stealth_orders()
    )
    normalized_stealth_orders = _normalize_stealth_orders_for_operator(
        raw_stealth_orders
    )
    runtime_status = _runtime_status_payload(transport)
    state_snapshot = transport.operator_projection.snapshot_state(
        stealth_orders=normalized_stealth_orders
    )
    state_snapshot["engine_status"].update(runtime_status)
    return encode_notification(
        OperatorNotificationMethod.RUNTIME_PROJECTION,
        {
            "state": state_snapshot,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )


async def _async_broadcast_state(
    transport: OperatorWebSocketTransport,
) -> None:
    """Broadcast one full latest-state snapshot to every current client."""

    message = _build_state_update_message(transport)
    await _broadcast_dashboard_message(transport, message)


async def _drain_state_broadcasts(
    transport: OperatorWebSocketTransport,
) -> None:
    """Publish rate-limited latest state while coalescing burst mutations."""

    while True:
        # The authenticated feed may deliver hundreds of distinct order
        # transitions per second. Waiting for one short UI frame batches those
        # transitions into a single latest-state snapshot instead of repeatedly
        # serializing and transmitting the same bounded order history.
        await asyncio.sleep(transport.state_publish_interval_seconds)

        # Mutations received before this point are represented by the snapshot
        # we are about to build. A mutation during serialization or send sets
        # the bit again and earns exactly one follow-up snapshot.
        with transport.state_publish_lock:
            transport.state_publish_dirty = False

        try:
            await _async_broadcast_state(transport)
        except Exception:
            logger.exception("Dashboard state broadcast failed")

        with transport.state_publish_lock:
            if transport.state_publish_dirty:
                continue
            transport.state_publish_scheduled = False
            return


def _trigger_broadcast(transport: OperatorWebSocketTransport) -> None:
    """Mark state dirty and schedule at most one publisher coroutine."""

    loop = transport.server_event_loop
    if (
        not loop
        or transport.stopping.is_set()
        or not transport.has_clients.is_set()
    ):
        return

    with transport.state_publish_lock:
        transport.state_publish_dirty = True
        if transport.state_publish_scheduled:
            return
        transport.state_publish_scheduled = True

    coroutine = _drain_state_broadcasts(transport)
    try:
        asyncio.run_coroutine_threadsafe(coroutine, loop)
    except Exception as exc:
        coroutine.close()
        with transport.state_publish_lock:
            transport.state_publish_scheduled = False
        logger.error(f"Failed to trigger dashboard state broadcast: {exc}")


async def _broadcast_state(
    transport: OperatorWebSocketTransport,
    websocket: Optional[WebSocketServerProtocol] = None,
) -> None:
    """Broadcast current engine state to all connected clients."""
    if websocket:
        await _send_dashboard_notification(
            transport,
            websocket,
            _build_state_update_message(transport),
        )
    else:
        await _async_broadcast_state(transport)


def _create_stealth_order_request(
    order: Dict[str, Any],
    *,
    force_root: bool = False,
) -> CreateStealthOrderRequest:
    """Parse one dashboard payload into the typed application contract."""

    reveal_policy = order.get("reveal_pricing_policy")
    target_type = order.get(
        "target_movement_type",
        TargetMovementType.PERCENTAGE.value,
    )
    follow_up_direction = order.get(
        "follow_up_reveal_direction",
        FollowUpRevealDirection.OPPOSITE.value,
    )
    return CreateStealthOrderRequest(
        client_order_id=order["client_order_id"],
        product_id=str(order["product_id"]),
        side=OrderSide(str(order["side"]).upper()),
        total_size=float(order["total_size"]),
        limit_price=float(order["limit_price"]),
        reveal_condition=order["reveal_condition"],
        reveal_pricing_policy=(
            RevealPricingPolicy(reveal_policy)
            if reveal_policy is not None
            else None
        ),
        sizing_strategy=order.get("sizing_strategy", {}),
        parent_client_order_id=(
            None if force_root else order.get("parent_client_order_id")
        ),
        follow_up_reveal_direction=FollowUpRevealDirection(
            follow_up_direction
        ),
        notes=str(order.get("notes", "")),
        max_order_replacements=order.get("max_order_replacements"),
        target_movement=float(order.get("target_movement", 0.002)),
        target_movement_type=TargetMovementType(target_type),
        anchor_repricing_policy=order.get("anchor_repricing_policy"),
        enable_hotpoint_replication=bool(
            order.get("enable_hotpoint_replication", False)
        ),
    )


def _admitted_value(
    transport: OperatorWebSocketTransport,
    outcome: Any,
) -> Any:
    """Return a guarded value or raise a structured lifecycle error."""

    rejection = outcome.rejection
    if rejection is None:
        return outcome.value

    if rejection.state is EngineState.STARTING:
        rejection_message = (
            "Engine startup is still completing; this command is not "
            "accepted yet."
        )
    elif rejection.state in {EngineState.DRAINING, EngineState.STOPPED}:
        rejection_message = (
            f"Engine is {rejection.state.value}; shutdown has closed this "
            "command boundary."
        )
    else:
        rejection_message = (
            f"Engine is {rejection.state.value}; new orders are not "
            f"being accepted. Resume the engine to place new orders."
        )
    transport.publish_log_entry(
        "WARNING",
        "Rejected operator command: engine state "
        f"{rejection.state.value}",
    )
    raise OperatorRpcError(
        OperatorRpcErrorCode.ENGINE_NOT_ADMITTING,
        rejection_message,
        reason=OperatorErrorReason.ENGINE_NOT_ADMITTING,
        data={
            "engine_state": rejection.state.value,
            "category": rejection.category,
            "retryable": rejection.state is EngineState.PAUSED,
        },
    )


@dataclass(frozen=True)
class _RpcDispatchResult:
    payload: Dict[str, Any]
    broadcast_runtime: bool = False
    broadcast_stealth_orders: bool = False


_RpcHandler = Callable[
    [OperatorWebSocketTransport, Dict[str, Any]],
    Awaitable[_RpcDispatchResult],
]


def _encode_rpc_error_response(
    request_id: Optional[str],
    error: OperatorRpcError,
) -> str:
    """Encode an error, falling back if application evidence is not JSON-safe."""

    try:
        return encode_error(request_id, error)
    except Exception:
        logger.exception("Operator RPC error evidence was not serializable")
        fallback = OperatorRpcError(
            OperatorRpcErrorCode.INTERNAL_ERROR,
            "Internal operator RPC error",
            reason=OperatorErrorReason.INDETERMINATE,
            data={"retryable": False},
        )
        return encode_error(request_id, fallback)


def _rpc_result(
    payload: Optional[Dict[str, Any]] = None,
    *,
    outcome: OperatorOutcome = OperatorOutcome.SUCCEEDED,
    broadcast_runtime: bool = False,
    broadcast_stealth_orders: bool = False,
) -> _RpcDispatchResult:
    result = dict(payload or {})
    result["outcome"] = outcome.value
    return _RpcDispatchResult(
        payload=result,
        broadcast_runtime=broadcast_runtime,
        broadcast_stealth_orders=broadcast_stealth_orders,
    )


async def _publish_requested_rpc_projections(
    transport: OperatorWebSocketTransport,
    dispatch_result: _RpcDispatchResult,
) -> None:
    """Best-effort each projection requested by a completed RPC handler."""

    if dispatch_result.broadcast_runtime:
        try:
            await _broadcast_state(transport)
        except Exception:
            logger.exception(
                "Operator RPC runtime projection publication failed"
            )

    if dispatch_result.broadcast_stealth_orders:
        try:
            await _broadcast_stealth_orders_projection(transport)
        except Exception:
            logger.exception(
                "Operator RPC stealth-order projection publication failed"
            )


def _rpc_application_error(
    message: str,
    *,
    reason: OperatorErrorReason,
    code: Optional[OperatorRpcErrorCode] = None,
    data: Optional[Dict[str, Any]] = None,
) -> OperatorRpcError:
    resolved_code = code
    if resolved_code is None:
        resolved_code = (
            OperatorRpcErrorCode.INVALID_PARAMS
            if reason is OperatorErrorReason.INVALID_PARAMS
            else OperatorRpcErrorCode.APPLICATION_REJECTED
        )
    return OperatorRpcError(
        resolved_code,
        message,
        reason=reason,
        data=data,
    )


async def _rpc_session_bootstrap(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    del params
    raw_stealth_orders = (
        transport.operator_projection.snapshot_stealth_orders()
    )
    stealth_projection = _stealth_orders_snapshot_payload(
        transport,
        raw_stealth_orders
    )
    dashboard_state = transport.operator_projection.snapshot_state(
        stealth_orders=stealth_projection["orders"]
    )
    runtime_status = _runtime_status_payload(transport)
    dashboard_state["engine_status"].update(runtime_status)
    return _rpc_result({
        "protocol_version": 1,
        "server_time": datetime.now(timezone.utc).isoformat(),
        "capabilities": {
            "methods": [
                method.value
                for method in sorted(
                    transport.access_policy.browser_methods,
                    key=lambda item: item.value,
                )
            ],
            "notifications": [
                method.value for method in OperatorNotificationMethod
            ],
            "client_notifications": False,
            "batch_requests": False,
            "generic_idempotent_replay": False,
        },
        "runtime": runtime_status,
        "products": _load_products_payload(transport),
        "stealth_orders": stealth_projection,
        "dashboard_state": dashboard_state,
    })


async def _rpc_runtime_status(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    del params
    return _rpc_result(_runtime_status_payload(transport))


async def _rpc_stealth_lifecycle_requeue(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    """Requeue one exact quarantined lifecycle projection event."""

    event_id = params["event_id"]
    try:
        result = transport.execution_core.requeue_stealth_lifecycle_event(
            event_id
        )
    except ValueError as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.PRECONDITION_FAILED,
            data={"event_id": event_id, "retryable": False},
        ) from exc
    except Exception as exc:
        raise _rpc_application_error(
            f"Failed to requeue lifecycle event: {exc}",
            reason=OperatorErrorReason.OPERATION_FAILED,
            code=OperatorRpcErrorCode.APPLICATION_FAILED,
            data={"event_id": event_id, "retryable": False},
        ) from exc
    transport.publish_log_entry(
        "INFO",
        "Stealth lifecycle requeue "
        f"event_id={result.event_id} status={result.delivery_status.value} "
        f"changed={result.changed}",
    )
    return _rpc_result(
        {
            "event_id": result.event_id,
            "client_order_id": result.client_order_id,
            "delivery_status": result.delivery_status.value,
            "changed": result.changed,
        }
    )


async def _rpc_runtime_pause(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    del params
    transition = transport.execution_core.pause_runtime()
    changed = transition.accepted
    if changed:
        if transition.runtime.state is EngineState.STARTING:
            transport.publish_log_entry(
                "WARNING",
                "Engine pause requested during startup via operator RPC",
            )
        else:
            transport.publish_log_entry(
                "WARNING",
                "Engine paused via operator RPC",
            )
    return _rpc_result(
        {
            "changed": changed,
            "engine_state": transition.runtime.state.value,
            "startup_pause_pending": (
                transition.runtime.startup_pause_pending
            ),
        },
        broadcast_runtime=True,
    )


async def _rpc_runtime_resume(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    del params
    try:
        transition = transport.execution_core.resume_runtime()
    except ValueError as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.PRECONDITION_FAILED,
            data={"retryable": True},
        ) from exc
    changed = transition.accepted
    if changed:
        transport.publish_log_entry("INFO", "Engine resumed via operator RPC")
    return _rpc_result(
        {
            "changed": changed,
            "engine_state": transition.runtime.state.value,
            "startup_pause_pending": (
                transition.runtime.startup_pause_pending
            ),
        },
        broadcast_runtime=True,
    )


def _paused_recovery_value(outcome: Any) -> Any:
    """Require the exact PAUSED-only execution-recovery boundary."""

    if outcome.rejection is None:
        return outcome.value
    raise _rpc_application_error(
        "Execution recovery is available only while the runtime is PAUSED",
        reason=OperatorErrorReason.PRECONDITION_FAILED,
        data={
            "engine_state": outcome.rejection.state.value,
            "category": outcome.rejection.category,
            "retryable": outcome.rejection.state is EngineState.RUNNING,
        },
    )


async def _rpc_execution_quarantine_review(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    """Return digest-bound evidence without changing local state."""

    client_order_id = params["client_order_id"]
    try:
        review = _paused_recovery_value(
            transport.execution_core.review_execution_quarantine(
                ReviewExecutionQuarantineRequest(
                    client_order_id=client_order_id
                )
            )
        )
    except OperatorRpcError:
        raise
    except (ExecutionEvidenceConflict, IncompleteExecutionEvidence) as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.PRECONDITION_FAILED,
            data={
                "client_order_id": client_order_id,
                "retryable": isinstance(exc, IncompleteExecutionEvidence),
            },
        ) from exc
    except (KeyError, ValueError) as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.PRECONDITION_FAILED,
            data={
                "client_order_id": client_order_id,
                "retryable": False,
            },
        ) from exc
    except Exception as exc:
        raise _rpc_application_error(
            f"Failed to review execution quarantine: {exc}",
            reason=OperatorErrorReason.OPERATION_FAILED,
            code=OperatorRpcErrorCode.APPLICATION_FAILED,
            data={
                "client_order_id": client_order_id,
                "retryable": False,
            },
        ) from exc

    work_item = review.context.work_item
    summary = review.summary
    return _rpc_result({
        "client_order_id": work_item.client_order_id,
        "exchange_order_id": work_item.exchange_order_id,
        "product_id": work_item.product_id,
        "side": work_item.side.value,
        "size": str(summary.intended_size),
        "original_limit_price": str(work_item.venue_accepted_price),
        "revised_limit_price": str(summary.accepted_limit_price),
        "status": summary.status.value,
        "settled": summary.settled,
        "filled_size": str(summary.filled_size),
        "weighted_average_price": str(summary.weighted_average_price),
        "total_commission": str(summary.total_commission),
        "fill_count": summary.fill_count,
        "replace_accept_timestamp": (
            review.replace_accept_timestamp.isoformat()
        ),
        "venue_evidence_digest": review.venue_evidence_digest,
        "fill_set_digest": summary.fill_set_digest,
        "review_digest": review.review_digest,
        "reviewed_at": review.reviewed_at.isoformat(),
    })


async def _rpc_execution_quarantine_resolve(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    """Confirm one unchanged reviewed recovery and queue reconciliation."""

    client_order_id = params["client_order_id"]
    try:
        resolution = _paused_recovery_value(
            transport.execution_core.resolve_execution_quarantine(
                ResolveExecutionQuarantineRequest(
                    client_order_id=client_order_id,
                    review_digest=params["review_digest"],
                )
            )
        )
    except OperatorRpcError:
        raise
    except (ExecutionEvidenceConflict, IncompleteExecutionEvidence) as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.PRECONDITION_FAILED,
            data={
                "client_order_id": client_order_id,
                "retryable": isinstance(exc, IncompleteExecutionEvidence),
            },
        ) from exc
    except (KeyError, ValueError) as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.PRECONDITION_FAILED,
            data={
                "client_order_id": client_order_id,
                "retryable": False,
            },
        ) from exc
    except Exception as exc:
        raise _rpc_application_error(
            f"Failed to resolve execution quarantine: {exc}",
            reason=OperatorErrorReason.OPERATION_FAILED,
            code=OperatorRpcErrorCode.APPLICATION_FAILED,
            data={
                "client_order_id": client_order_id,
                "retryable": False,
            },
        ) from exc

    transport.publish_log_entry(
        "WARNING",
        "Reviewed execution recovery accepted "
        f"client_order_id={resolution.client_order_id} "
        f"revision={resolution.venue_revision}",
    )
    return _rpc_result(
        {
            "client_order_id": resolution.client_order_id,
            "review_digest": resolution.review_digest,
            "changed": resolution.changed,
            "sync_status": resolution.sync_status.value,
            "effect_status": resolution.effect_status.value,
            "venue_revision": resolution.venue_revision,
            "reconciliation_queued": (
                resolution.reconciliation_queued
            ),
        },
        outcome=OperatorOutcome.ACCEPTED_PENDING,
        broadcast_runtime=True,
    )


async def _rpc_runtime_shutdown(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    try:
        result = transport.execution_core.shutdown_runtime(
            ShutdownRuntimeRequest(
                timeout_seconds=params.get("timeout_seconds", 30.0)
            )
        )
    except ValueError as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.INVALID_PARAMS,
            data={
                "fields": [{
                    "path": "timeout_seconds",
                    "message": str(exc),
                    "rule": "runtime_validation",
                }],
                "retryable": False,
            },
        ) from exc

    transport.publish_log_entry(
        "WARNING",
        "Engine shutdown requested "
        f"(timeout={result.timeout_seconds}s)",
    )
    return _rpc_result(
        {
            "accepted": True,
            "timeout_seconds": result.timeout_seconds,
            "engine_state_before": result.state_before.value,
        },
        outcome=OperatorOutcome.ACCEPTED_PENDING,
        broadcast_runtime=True,
    )


async def _rpc_stealth_list(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    del params
    return _rpc_result(_stealth_orders_snapshot_payload(transport))


async def _rpc_stealth_export(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    del params

    try:
        orders = transport.operator_projection.snapshot_stealth_orders()
        exported: list[dict[str, Any]] = []
        for client_order_id, order in orders.items():
            if not isinstance(order, dict):
                continue
            if order.get("parent_order_id"):
                continue
            status = str(order.get("status") or "").upper()
            if status not in _ACTIVE_STEALTH_STATUSES:
                continue

            serialized = deepcopy(order)

            payload: dict[str, Any] = {
                "client_order_id": client_order_id,
            }
            for source_key in _EXPORT_FIELDS:
                if source_key not in serialized:
                    continue
                if source_key == "reveal_condition_json":
                    destination_key = "reveal_condition"
                elif source_key == "sizing_strategy_json":
                    destination_key = "sizing_strategy"
                elif source_key == "anchor_repricing_policy_json":
                    destination_key = "anchor_repricing_policy"
                else:
                    destination_key = source_key
                payload[destination_key] = serialized[source_key]
            exported.append(payload)

        document = {
            "schema": STEALTH_EXPORT_SCHEMA,
            "version": STEALTH_EXPORT_VERSION,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "count": len(exported),
            "orders": exported,
        }
        transport.publish_log_entry(
            "INFO",
            f"Exported {len(exported)} active stealth orders for backup",
        )
        return _rpc_result({"document": document})
    except OperatorRpcError:
        raise
    except Exception as exc:
        logger.exception("Failed to export active stealth orders")
        raise _rpc_application_error(
            f"Export failed: {exc}",
            reason=OperatorErrorReason.OPERATION_FAILED,
            code=OperatorRpcErrorCode.APPLICATION_FAILED,
            data={"retryable": False},
        ) from exc


def _normalize_import_order(
    entry: Dict[str, Any],
    *,
    document_version: int,
) -> Dict[str, Any]:
    normalized = dict(entry)
    if document_version == 1:
        if "client_order_id" not in normalized:
            normalized["client_order_id"] = normalized.pop(
                "stealth_order_id",
                None,
            )
        normalized.pop("parent_order_id", None)
        normalized["enable_hotpoint_replication"] = False
    return normalized


async def _rpc_stealth_import(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    core = transport.execution_core
    document = params["document"]
    document_version = int(document.get("version", 1))
    if document_version == STEALTH_EXPORT_VERSION:
        if document.get("schema") != STEALTH_EXPORT_SCHEMA:
            raise _rpc_application_error(
                "Version 2 import requires the canonical stealth export schema",
                reason=OperatorErrorReason.INVALID_PARAMS,
                data={
                    "fields": [{
                        "path": "document.schema",
                        "message": (
                            f"expected {STEALTH_EXPORT_SCHEMA!r}"
                        ),
                        "rule": "const",
                    }],
                    "retryable": False,
                },
            )
    elif document_version != 1:
        raise _rpc_application_error(
            f"Unsupported stealth export version: {document_version}",
            reason=OperatorErrorReason.INVALID_PARAMS,
            data={"retryable": False},
        )

    orders_to_import = document["orders"]
    declared_count = document.get("count")
    if (
        declared_count is not None
        and int(declared_count) != len(orders_to_import)
    ):
        raise _rpc_application_error(
            "Import document count does not match orders length",
            reason=OperatorErrorReason.INVALID_PARAMS,
            data={
                "fields": [{
                    "path": "document.count",
                    "message": "must equal len(document.orders)",
                    "rule": "consistency",
                }],
                "retryable": False,
            },
        )

    warnings: list[str] = []
    if document_version == 1:
        warnings.append(
            "Version 1 backup imported with "
            "enable_hotpoint_replication=false because that field was not "
            "preserved by the old export format."
        )

    parsed_orders: list[CreateStealthOrderRequest] = []
    parsed_indexes: list[int] = []
    preflight_errors: dict[int, dict[str, Any]] = {}
    for index, entry in enumerate(orders_to_import):
        if not isinstance(entry, dict):
            preflight_errors[index] = {
                "succeeded": False,
                "error": "entry is not an object",
            }
            continue
        normalized = _normalize_import_order(
            entry,
            document_version=document_version,
        )
        try:
            if not normalized.get("client_order_id"):
                raise ValueError("client_order_id is required")
            parsed_orders.append(
                _create_stealth_order_request(
                    normalized,
                    force_root=True,
                )
            )
            parsed_indexes.append(index)
        except Exception as exc:
            preflight_errors[index] = {
                "succeeded": False,
                "requested_client_order_id": normalized.get(
                    "client_order_id"
                ),
                "product_id": normalized.get("product_id"),
                "side": normalized.get("side"),
                "error": str(exc),
            }

    import_result = _admitted_value(
        transport,
        core.import_stealth_orders(
            ImportStealthOrdersRequest(orders=tuple(parsed_orders))
        )
    )
    results_by_index = dict(preflight_errors)
    for index, result in zip(parsed_indexes, import_result.orders):
        results_by_index[index] = {
            "succeeded": result.succeeded,
            "requested_client_order_id": (
                result.requested_client_order_id
            ),
            "client_order_id": result.client_order_id,
            "product_id": result.product_id,
            "side": result.side.value,
            "error": result.error,
        }

    results = [
        results_by_index[index]
        for index in range(len(orders_to_import))
    ]
    success_count = import_result.imported_count
    total = len(orders_to_import)
    transport.publish_log_entry(
        "INFO",
        f"Imported {success_count}/{total} stealth orders",
    )
    return _rpc_result(
        {
            "imported": success_count,
            "total": total,
            "results": results,
            "warnings": warnings,
        },
        outcome=(
            OperatorOutcome.SUCCEEDED
            if success_count == total
            else OperatorOutcome.PARTIAL
        ),
        broadcast_stealth_orders=success_count > 0,
    )


async def _rpc_stealth_create_span(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    core = transport.execution_core
    span_id = params.get("span_id")
    try:
        result = _admitted_value(
            transport,
            core.create_stealth_order_span(
                CreateStealthOrderSpanRequest(span=params)
            )
        )
    except OperatorRpcError:
        raise
    except StealthSpanValidationError as exc:
        raise _rpc_application_error(
            f"Invalid stealth order span: {exc}",
            reason=OperatorErrorReason.INVALID_PARAMS,
            data={"span_id": span_id, "retryable": False},
        ) from exc
    except Exception as exc:
        logger.exception("Failed to create stealth order span")
        raise _rpc_application_error(
            f"Stealth order span creation failed: {exc}",
            reason=OperatorErrorReason.OPERATION_FAILED,
            code=OperatorRpcErrorCode.APPLICATION_FAILED,
            data={"span_id": span_id, "retryable": False},
        ) from exc

    status = result.get("status")
    if status == StealthSpanResultStatus.ERROR.value:
        raise _rpc_application_error(
            result.get("error") or "Stealth span creation failed",
            reason=OperatorErrorReason.OPERATION_FAILED,
            code=OperatorRpcErrorCode.APPLICATION_FAILED,
            data={"span_result": result, "retryable": False},
        )
    outcome = (
        OperatorOutcome.PARTIAL
        if status == StealthSpanResultStatus.PARTIAL.value
        else OperatorOutcome.SUCCEEDED
    )
    transport.publish_log_entry(
        "INFO" if outcome is OperatorOutcome.SUCCEEDED else "WARNING",
        "Stealth order span "
        f"{status}: {result.get('created_count', 0)} created, "
        f"{result.get('existing_count', 0)} existing, "
        f"{result.get('failed_count', 0)} failed",
    )
    return _rpc_result(
        {"span": result},
        outcome=outcome,
        broadcast_stealth_orders=True,
    )


async def _rpc_stealth_plan_span(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    """Return the canonical span preview without runtime admission or writes."""

    span_id = params.get("span_id")
    try:
        plan = transport.execution_core.plan_stealth_order_span(
            PlanStealthOrderSpanRequest(span=params)
        )
    except (StealthSpanValidationError, ValueError) as exc:
        raise _rpc_application_error(
            f"Invalid stealth order span: {exc}",
            reason=OperatorErrorReason.INVALID_PARAMS,
            data={"span_id": span_id, "retryable": False},
        ) from exc
    except Exception as exc:
        logger.exception("Failed to plan stealth order span")
        raise _rpc_application_error(
            f"Stealth order span planning failed: {exc}",
            reason=OperatorErrorReason.OPERATION_FAILED,
            code=OperatorRpcErrorCode.APPLICATION_FAILED,
            data={"span_id": span_id, "retryable": False},
        ) from exc
    return _rpc_result({"span": plan})


async def _rpc_stealth_create(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    core = transport.execution_core
    try:
        client_order_id = _admitted_value(
            transport,
            core.create_stealth_order(
                _create_stealth_order_request(params)
            )
        )
        client_order_id = str(client_order_id)
        projected_orders = _normalize_stealth_orders_for_operator(
            transport.operator_projection.snapshot_stealth_orders()
        )
        transport.publish_log_entry(
            "INFO",
            "Stealth order created: "
            f"{params['product_id']} {params['side']} "
            f"{params['total_size']}",
        )
        return _rpc_result(
            {
                "client_order_id": client_order_id,
                "order": projected_orders.get(client_order_id),
            },
            broadcast_stealth_orders=True,
        )
    except OperatorRpcError:
        raise
    except StealthCreationPolicyValidationError as exc:
        raise _rpc_application_error(
            f"Invalid stealth order policy: {exc}",
            reason=OperatorErrorReason.INVALID_PARAMS,
            data={
                "client_order_id": params.get("client_order_id"),
                "retryable": False,
            },
        ) from exc
    except Exception as exc:
        logger.exception("Failed to create stealth order")
        raise _rpc_application_error(
            f"Failed to create order: {exc}",
            reason=OperatorErrorReason.OPERATION_FAILED,
            code=OperatorRpcErrorCode.APPLICATION_FAILED,
            data={
                "client_order_id": params.get("client_order_id"),
                "retryable": False,
            },
        ) from exc


async def _rpc_stealth_cancel(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    client_order_id = params["client_order_id"]
    try:
        result = _admitted_value(
            transport,
            transport.execution_core.cancel_stealth_order(
                CancelStealthOrderRequest(
                    client_order_id=client_order_id,
                )
            )
        )
    except OperatorRpcError:
        raise
    except Exception as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.OPERATION_FAILED,
            code=OperatorRpcErrorCode.APPLICATION_FAILED,
            data={
                "client_order_id": client_order_id,
                "retryable": False,
            },
        ) from exc

    response = {
        "client_order_id": result.client_order_id,
        "accepted": result.accepted,
        "exchange_cancel_pending": result.exchange_cancel_pending,
        "order": result.order,
        "message": result.message,
    }
    if result.error is not None:
        response["error"] = result.error
    order = response["order"]
    if isinstance(order, dict):
        response["order"] = _normalize_stealth_orders_for_operator({
            client_order_id: order,
        })[client_order_id]
    if not result.accepted:
        raise _rpc_application_error(
            result.error or result.message,
            reason=OperatorErrorReason.PRECONDITION_FAILED,
            data={
                **response,
                "retryable": False,
            },
        )
    return _rpc_result(
        response,
        outcome=(
            OperatorOutcome.ACCEPTED_PENDING
            if response["exchange_cancel_pending"]
            else OperatorOutcome.SUCCEEDED
        ),
        broadcast_stealth_orders=True,
    )


async def _rpc_stealth_rehide(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    client_order_id = params["client_order_id"]
    core = transport.execution_core
    try:
        accepted = _admitted_value(
            transport,
            core.rehide_stealth_order(
                RehideStealthOrderRequest(
                    client_order_id=client_order_id
                )
            )
        )
    except OperatorRpcError:
        raise
    except Exception as exc:
        raise _rpc_application_error(
            f"Rehide not accepted: {exc}",
            reason=OperatorErrorReason.PRECONDITION_FAILED,
            data={
                "client_order_id": client_order_id,
                "retryable": False,
            },
        ) from exc
    if not accepted:
        raise _rpc_application_error(
            "Rehide request was not accepted; refresh the order and retry",
            reason=OperatorErrorReason.PRECONDITION_FAILED,
            data={
                "client_order_id": client_order_id,
                "retryable": False,
            },
        )

    message = (
        "Rehide requested; exchange withdrawal confirmation is pending. "
        "The same order may reveal again when its condition is satisfied."
    )
    transport.publish_log_entry(
        "INFO",
        f"Stealth order rehide requested: {client_order_id}",
    )
    return _rpc_result(
        {
            "client_order_id": client_order_id,
            "accepted": True,
            "message": message,
        },
        outcome=OperatorOutcome.ACCEPTED_PENDING,
        broadcast_stealth_orders=True,
    )


async def _rpc_stealth_reprice_now(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    client_order_id = params["client_order_id"]
    core = transport.execution_core
    try:
        processed = _admitted_value(
            transport,
            core.reprice_stealth_order_now(
                RepriceStealthOrderRequest(
                    client_order_id=client_order_id
                )
            )
        )
    except OperatorRpcError:
        raise
    except KeyError as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.NOT_FOUND,
            data={
                "client_order_id": client_order_id,
                "retryable": False,
            },
        ) from exc
    except ValueError as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.PRECONDITION_FAILED,
            data={
                "client_order_id": client_order_id,
                "retryable": False,
            },
        ) from exc
    except Exception as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.OPERATION_FAILED,
            code=OperatorRpcErrorCode.APPLICATION_FAILED,
            data={
                "client_order_id": client_order_id,
                "retryable": False,
            },
        ) from exc

    transport.publish_log_entry(
        "INFO",
        "Manual reprice triggered for "
        f"{client_order_id}: processed={processed}",
    )
    return _rpc_result(
        {
            "client_order_id": client_order_id,
            "processed": processed,
        },
        broadcast_stealth_orders=True,
    )


async def _rpc_stealth_move_revealed(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    from core.exceptions import StealthMoveError

    client_order_id = params["client_order_id"]
    core = transport.execution_core
    reason = (
        StealthMoveReason(params["reason"])
        if params.get("reason")
        else None
    )
    movement_type = (
        TargetMovementType(params["new_target_movement_type"])
        if params.get("new_target_movement_type") is not None
        else None
    )

    try:
        move_result = _admitted_value(
            transport,
            core.move_revealed_stealth_order(
                MoveRevealedStealthOrderRequest(
                    client_order_id=client_order_id,
                    new_limit_price=float(params["new_limit_price"]),
                    new_target_movement=params.get(
                        "new_target_movement"
                    ),
                    new_target_movement_type=movement_type,
                    reason=reason,
                    notes=params.get("notes"),
                )
            )
        )
        plan = move_result.plan
        result = move_result.result
    except OperatorRpcError:
        raise
    except StealthMoveError as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.OPERATION_FAILED,
            code=OperatorRpcErrorCode.APPLICATION_FAILED,
            data={
                "client_order_id": client_order_id,
                "stage": exc.stage,
                "retryable": False,
            },
        ) from exc
    except Exception as exc:
        logger.exception("move_revealed_stealth_order crashed")
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.INDETERMINATE,
            code=OperatorRpcErrorCode.APPLICATION_INDETERMINATE,
            data={
                "client_order_id": client_order_id,
                "stage": "unknown",
                "retryable": False,
            },
        ) from exc

    transport.publish_log_entry(
        "INFO",
        f"Stealth order moved: {client_order_id} "
        f"@ {plan.new_configured_limit_price} "
        f"(new placement_client_order_id: "
        f"{result.new_placement_client_order_id}, "
        f"new exchange_order_id: {result.new_exchange_order_id})",
    )
    return _rpc_result(
        {
            "client_order_id": client_order_id,
            "old_exchange_order_id": plan.old_exchange_order_id,
            "new_placement_client_order_id": (
                result.new_placement_client_order_id
            ),
            "new_exchange_order_id": result.new_exchange_order_id,
            "new_submitted_price": result.new_submitted_price,
        },
        broadcast_stealth_orders=True,
    )


async def _rpc_stealth_update_price_condition(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    client_order_id = params["client_order_id"]
    threshold = float(params["price_threshold"])
    hold_seconds = params.get("hold_duration_seconds")
    try:
        result = _admitted_value(
            transport,
            transport.execution_core.update_price_condition(
                UpdatePriceConditionRequest(
                    client_order_id=client_order_id,
                    price_threshold=threshold,
                    hold_duration_seconds=hold_seconds,
                )
            )
        )
        transport.publish_log_entry(
            "INFO",
            f"Stealth threshold updated: {client_order_id} -> "
            f"{threshold}"
            + (
                f", hold={hold_seconds}s"
                if hold_seconds is not None
                else ""
            ),
        )
        return _rpc_result(
            {
                "client_order_id": result.client_order_id,
                "price_threshold": result.price_threshold,
                "hold_duration_seconds": result.hold_duration_seconds,
                "affected_conditions": {
                    affected_id: dict(condition)
                    for affected_id, condition in (
                        result.affected_conditions.items()
                    )
                },
            },
            broadcast_stealth_orders=True,
        )
    except OperatorRpcError:
        raise
    except KeyError as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.NOT_FOUND,
            data={
                "client_order_id": client_order_id,
                "retryable": False,
            },
        ) from exc
    except ValueError as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.PRECONDITION_FAILED,
            data={
                "client_order_id": client_order_id,
                "retryable": False,
            },
        ) from exc
    except Exception as exc:
        logger.exception(
            "Failed to update stealth price condition for %s",
            client_order_id,
        )
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.OPERATION_FAILED,
            code=OperatorRpcErrorCode.APPLICATION_FAILED,
            data={
                "client_order_id": client_order_id,
                "retryable": False,
            },
        ) from exc


async def _rpc_strategy_update_target(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    parent_client_order_id = params["parent_client_order_id"]
    target_movement = float(params["target_movement"])
    target_movement_type = TargetMovementType(
        params["target_movement_type"]
    )
    try:
        result = _admitted_value(
            transport,
            transport.execution_core.update_root_target(
                UpdateRootTargetRequest(
                    parent_client_order_id=parent_client_order_id,
                    target_movement=target_movement,
                    target_movement_type=target_movement_type,
                )
            )
        )
        transport.publish_log_entry(
            "INFO",
            "Parent order target_movement updated: "
            f"{parent_client_order_id} = {target_movement}"
            f"{target_movement_type.value}",
        )
        return _rpc_result(
            {
                "parent_client_order_id": result.parent_client_order_id,
                "target_movement": result.target_movement,
                "target_movement_type": result.target_movement_type.value,
            },
            broadcast_stealth_orders=True,
        )
    except OperatorRpcError:
        raise
    except KeyError as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.NOT_FOUND,
            data={
                "parent_client_order_id": parent_client_order_id,
                "retryable": False,
            },
        ) from exc
    except ValueError as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.PRECONDITION_FAILED,
            data={
                "parent_client_order_id": parent_client_order_id,
                "retryable": False,
            },
        ) from exc
    except Exception as exc:
        raise _rpc_application_error(
            f"Failed to update parent target movement: {exc}",
            reason=OperatorErrorReason.OPERATION_FAILED,
            code=OperatorRpcErrorCode.APPLICATION_FAILED,
            data={
                "parent_client_order_id": parent_client_order_id,
                "retryable": False,
            },
        ) from exc


async def _rpc_stealth_clear_all(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    del params
    try:
        result = _admitted_value(
            transport,
            transport.execution_core.clear_stealth_orders()
        )
        if not result.success:
            if result.blocked:
                raise _rpc_application_error(
                    "No records deleted. " + result.message,
                    reason=OperatorErrorReason.PRECONDITION_FAILED,
                    data={
                        "cleared": False,
                        "exchange_cancel_pending": (
                            result.exchange_cancel_pending
                        ),
                        "in_memory_cancelled": (
                            result.in_memory_cancelled
                        ),
                        "in_memory_cancel_failures": (
                            result.in_memory_cancel_failures
                        ),
                        "retryable": True,
                    },
                )
            raise _rpc_application_error(
                "Failed to clear orders: "
                f"{result.error or result.message}",
                reason=OperatorErrorReason.OPERATION_FAILED,
                code=OperatorRpcErrorCode.APPLICATION_FAILED,
                data={"retryable": False},
            )

        transport.publish_log_entry(
            "INFO",
            f"All stealth orders cleared - {result.rows_deleted} "
            f"DB rows, {result.in_memory_cancelled} in-memory cancelled, "
            f"{result.in_memory_cancel_failures} cancel failures",
        )
        return _rpc_result(
            {
                "rows_deleted": result.rows_deleted,
                "in_memory_cancelled": result.in_memory_cancelled,
                "in_memory_cancel_failures": (
                    result.in_memory_cancel_failures
                ),
                "message": result.message,
            },
            broadcast_stealth_orders=True,
        )
    except OperatorRpcError:
        raise
    except Exception as exc:
        logger.exception("Failed to clear stealth orders")
        raise _rpc_application_error(
            f"Failed to clear orders: {exc}",
            reason=OperatorErrorReason.OPERATION_FAILED,
            code=OperatorRpcErrorCode.APPLICATION_FAILED,
            data={"retryable": False},
        ) from exc


async def _rpc_strategy_update_replacement_limit(
    transport: OperatorWebSocketTransport,
    params: Dict[str, Any],
) -> _RpcDispatchResult:
    parent_client_order_id = params["parent_client_order_id"]
    max_order_replacements = int(params["max_order_replacements"])
    try:
        result = _admitted_value(
            transport,
            transport.execution_core.update_root_replacement_limit(
                UpdateRootReplacementLimitRequest(
                    parent_client_order_id=parent_client_order_id,
                    max_order_replacements=max_order_replacements,
                )
            )
        )
        transport.publish_log_entry(
            "INFO",
            "Parent replacement limit updated: "
            f"{result.parent_client_order_id} = "
            f"{result.max_order_replacements}",
        )
        return _rpc_result(
            {
                "parent_client_order_id": result.parent_client_order_id,
                "max_order_replacements": (
                    result.max_order_replacements
                ),
            },
            broadcast_stealth_orders=True,
        )
    except OperatorRpcError:
        raise
    except KeyError as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.NOT_FOUND,
            data={
                "parent_client_order_id": parent_client_order_id,
                "retryable": False,
            },
        ) from exc
    except ValueError as exc:
        raise _rpc_application_error(
            str(exc),
            reason=OperatorErrorReason.PRECONDITION_FAILED,
            data={
                "parent_client_order_id": parent_client_order_id,
                "retryable": False,
            },
        ) from exc
    except Exception as exc:
        raise _rpc_application_error(
            f"Failed to update root replacement limit: {exc}",
            reason=OperatorErrorReason.OPERATION_FAILED,
            code=OperatorRpcErrorCode.APPLICATION_FAILED,
            data={
                "parent_client_order_id": parent_client_order_id,
                "retryable": False,
            },
        ) from exc


_RPC_HANDLERS: Mapping[OperatorRpcMethod, _RpcHandler] = MappingProxyType({
    OperatorRpcMethod.SESSION_BOOTSTRAP: _rpc_session_bootstrap,
    OperatorRpcMethod.RUNTIME_STATUS: _rpc_runtime_status,
    OperatorRpcMethod.RUNTIME_PAUSE: _rpc_runtime_pause,
    OperatorRpcMethod.RUNTIME_RESUME: _rpc_runtime_resume,
    OperatorRpcMethod.RUNTIME_SHUTDOWN: _rpc_runtime_shutdown,
    OperatorRpcMethod.EXECUTION_QUARANTINE_REVIEW: (
        _rpc_execution_quarantine_review
    ),
    OperatorRpcMethod.EXECUTION_QUARANTINE_RESOLVE: (
        _rpc_execution_quarantine_resolve
    ),
    OperatorRpcMethod.STEALTH_LIFECYCLE_REQUEUE: (
        _rpc_stealth_lifecycle_requeue
    ),
    OperatorRpcMethod.STEALTH_LIST: _rpc_stealth_list,
    OperatorRpcMethod.STEALTH_EXPORT: _rpc_stealth_export,
    OperatorRpcMethod.STEALTH_IMPORT: _rpc_stealth_import,
    OperatorRpcMethod.STEALTH_CREATE: _rpc_stealth_create,
    OperatorRpcMethod.STEALTH_PLAN_SPAN: _rpc_stealth_plan_span,
    OperatorRpcMethod.STEALTH_CREATE_SPAN: _rpc_stealth_create_span,
    OperatorRpcMethod.STEALTH_CANCEL: _rpc_stealth_cancel,
    OperatorRpcMethod.STEALTH_REHIDE: _rpc_stealth_rehide,
    OperatorRpcMethod.STEALTH_REPRICE_NOW: _rpc_stealth_reprice_now,
    OperatorRpcMethod.STEALTH_MOVE_REVEALED: (
        _rpc_stealth_move_revealed
    ),
    OperatorRpcMethod.STEALTH_UPDATE_PRICE_CONDITION: (
        _rpc_stealth_update_price_condition
    ),
    OperatorRpcMethod.STEALTH_CLEAR_ALL: _rpc_stealth_clear_all,
    OperatorRpcMethod.STRATEGY_UPDATE_TARGET: (
        _rpc_strategy_update_target
    ),
    OperatorRpcMethod.STRATEGY_UPDATE_REPLACEMENT_LIMIT: (
        _rpc_strategy_update_replacement_limit
    ),
})


async def _activate_bootstrapped_client(
    transport: OperatorWebSocketTransport,
    websocket: WebSocketServerProtocol,
) -> None:
    """Send fresh catch-up, then open live notifications after bootstrap."""

    if websocket not in transport.connected_clients:
        return

    catch_up_notifications = (
        (
            "runtime",
            lambda: _build_state_update_message(transport),
        ),
        (
            "stealth-order",
            lambda: encode_notification(
                OperatorNotificationMethod.STEALTH_ORDERS_PROJECTION,
                _stealth_orders_snapshot_payload(transport),
            ),
        ),
    )
    for projection_name, build_message in catch_up_notifications:
        if websocket not in transport.connected_clients:
            return
        try:
            await _send_dashboard_message(
                transport,
                websocket,
                build_message(),
            )
        except Exception:
            logger.exception(
                "Bootstrap succeeded but %s catch-up publication failed",
                projection_name,
            )

    if websocket in transport.connected_clients:
        transport.bootstrap_pending_clients.discard(websocket)


async def _handle_client_message(
    transport: OperatorWebSocketTransport,
    websocket: WebSocketServerProtocol,
    message: str,
    principal: OperatorPrincipal,
) -> None:
    """Decode, dispatch, and answer one correlated operator request."""

    request: OperatorRpcRequest | None = None
    try:
        request = decode_request(message)
        if request.method not in principal.allowed_methods:
            logger.warning(
                "Rejected unauthorized operator method kind=%s identity=%s "
                "method=%s",
                principal.kind.value,
                principal.identifier,
                request.method.value,
            )
            raise OperatorRpcError(
                OperatorRpcErrorCode.METHOD_NOT_FOUND,
                "Operator method is not available to this connection",
                request_id=request.request_id,
            )
        if (
            principal.requires_bootstrap
            and websocket in transport.bootstrap_pending_clients
            and request.method is not OperatorRpcMethod.SESSION_BOOTSTRAP
        ):
            logger.warning(
                "Rejected pre-bootstrap operator request identity=%s "
                "method=%s",
                principal.identifier,
                request.method.value,
            )
            raise OperatorRpcError(
                OperatorRpcErrorCode.APPLICATION_REJECTED,
                "Operator session must complete bootstrap before requests",
                request_id=request.request_id,
                reason=OperatorErrorReason.PRECONDITION_FAILED,
                data={"retryable": True},
            )
        handler_function = _RPC_HANDLERS[request.method]
        dispatch_result = await handler_function(transport, request.params)
    except OperatorRpcError as exc:
        request_id = (
            request.request_id
            if request is not None
            else exc.request_id
        )
        await _send_dashboard_message(
            transport,
            websocket,
            _encode_rpc_error_response(request_id, exc),
        )
        return
    except Exception as exc:
        logger.exception("Unhandled operator RPC failure")
        error = OperatorRpcError(
            OperatorRpcErrorCode.INTERNAL_ERROR,
            "Internal operator RPC error",
            reason=OperatorErrorReason.INDETERMINATE,
            data={"retryable": False},
        )
        await _send_dashboard_message(
            transport,
            websocket,
            _encode_rpc_error_response(
                request.request_id if request is not None else None,
                error,
            ),
        )
        return

    try:
        response_message = encode_success(
            request.request_id,
            request.method,
            dispatch_result.payload,
        )
    except Exception:
        # A mutating handler may already have completed. Treat a producer-side
        # contract or serialization defect as indeterminate and never retry it
        # automatically.
        logger.exception(
            "Operator RPC result violated its contract or was not serializable"
        )
        error = OperatorRpcError(
            OperatorRpcErrorCode.INTERNAL_ERROR,
            "Internal operator RPC error",
            reason=OperatorErrorReason.INDETERMINATE,
            data={"retryable": False},
        )
        await _send_dashboard_message(
            transport,
            websocket,
            _encode_rpc_error_response(request.request_id, error),
        )
        await _publish_requested_rpc_projections(transport, dispatch_result)
        return

    await _send_dashboard_message(
        transport,
        websocket,
        response_message,
    )

    if request.method is OperatorRpcMethod.SESSION_BOOTSTRAP:
        await _activate_bootstrapped_client(transport, websocket)

    await _publish_requested_rpc_projections(transport, dispatch_result)


async def _connection_handler(
    transport: OperatorWebSocketTransport,
    websocket: WebSocketServerProtocol,
    path: str,
) -> None:
    """Main WebSocket connection handler."""
    del path
    if transport.stopping.is_set():
        await websocket.close(code=1001, reason="Runtime stopped")
        return
    try:
        principal = transport.access_policy.authorize_websocket(
            websocket.request_headers
        )
    except OperatorAccessRejected:
        logger.warning("Rejected unauthenticated operator WebSocket")
        await websocket.close(code=1008, reason="Operator access denied")
        return
    if (
        principal.kind is OperatorConnectionKind.TAILSCALE_BROWSER
        and len(transport.connected_clients)
        >= _DASHBOARD_MAX_BROWSER_CONNECTIONS
    ):
        logger.warning(
            "Rejected operator browser connection limit identity=%s",
            principal.identifier,
        )
        await websocket.close(
            code=1013,
            reason="Operator browser connection limit reached",
        )
        return
    await _register_client(transport, websocket, principal)

    try:
        async for message in websocket:
            if transport.stopping.is_set():
                await websocket.close(code=1001, reason="Runtime stopped")
                break
            if transport.client_principals.get(websocket) is not principal:
                await websocket.close(
                    code=1008,
                    reason="Operator session is no longer active",
                )
                break
            if not isinstance(message, str):
                await websocket.close(
                    code=1003,
                    reason="Operator protocol requires text messages",
                )
                break
            await transport.handle_client_message(
                websocket,
                message,
                principal,
            )
    except websockets.exceptions.ConnectionClosed:
        pass
    finally:
        await _unregister_client(transport, websocket)


async def _async_broadcast_ticker(
    transport: OperatorWebSocketTransport,
    ticker_data: Dict[str, Any],
) -> None:
    """Broadcast one latest-per-product ticker update."""
    message = encode_notification(
        OperatorNotificationMethod.MARKET_TICKER,
        {
            "ticker": ticker_data,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )
    await _broadcast_dashboard_message(transport, message)


async def _drain_ticker_broadcasts(
    transport: OperatorWebSocketTransport,
) -> None:
    """Drain bounded latest-per-product ticker updates."""

    while True:
        with transport.ticker_publish_lock:
            updates = tuple(transport.pending_ticker_updates.values())
            transport.pending_ticker_updates.clear()

        for ticker_data in updates:
            await _async_broadcast_ticker(transport, ticker_data)

        with transport.ticker_publish_lock:
            if transport.pending_ticker_updates:
                continue
            transport.ticker_publish_scheduled = False
            return


def _broadcast_ticker(
    transport: OperatorWebSocketTransport,
    product_id: str,
    price: float,
    price_24h: float = None,
    cb_time: Any = None,
    *,
    source_product_id: Optional[str] = None,
):
    """Broadcast ticker/price update to all connected chart clients.

    Args:
        product_id: The product ID (e.g., 'BTC-USDC')
        price: Current price
        price_24h: Price 24 hours ago (optional, for % change calculation)
        cb_time: Coinbase upstream ticker time (ISO-8601 string from the
            Coinbase WS payload, e.g. ``"2026-05-01T16:07:21.234567Z"``,
            or a numeric epoch). Optional. When provided, the broadcast
            payload carries an extra ``cb_time_ms`` field so chart
            consumers can detect clock skew between this host and the
            authoritative Coinbase tick time. Silently dropped on parse
            failure — telemetry must never block a price broadcast.

    Example:
        >>> transport.publish_ticker('BTC-USDC', 42500.50, 41200.00,
        ...                  cb_time='2026-05-01T16:07:21.234567Z')
    """
    loop = transport.server_event_loop
    if loop is None or transport.stopping.is_set():
        # Server not started yet or stopping, silently skip
        return
    
    if not transport.has_clients.is_set():
        # No clients connected, nothing to broadcast
        return
    
    try:
        # NOTE: ``time`` field below is the legacy server-relay clock.
        # It is computed from ``datetime.utcnow().timestamp()`` which is
        # bugged on non-UTC hosts (naive UTC datetime gets reinterpreted
        # as local time before epoch conversion). We keep emitting it
        # for back-compat with the 8 dashboards that compensate for
        # that bug client-side via ``getTimezoneOffset()``.
        # ``server_time_ms`` (added below) is the honest tz-aware
        # equivalent — chart consumers should prefer it.
        ticker_data = {
            "product_id": product_id,
            "source_product_id": source_product_id or product_id,
            "price": float(price),
            "time": datetime.utcnow().timestamp(),
            # New (additive) fields for clock-skew detection. Both are
            # epoch milliseconds, both true UTC.
            "server_time_ms": int(
                datetime.now(timezone.utc).timestamp() * 1000
            ),
        }

        if price_24h is not None:
            ticker_data["price_24h"] = float(price_24h)

        # Best-effort parse of the upstream Coinbase tick time. Chart
        # uses this to compute (server_time_ms − cb_time_ms), which is
        # the host↔Coinbase-feed skew the operator actually cares about.
        if cb_time is not None:
            cb_ms = _coerce_cb_time_to_epoch_ms(cb_time)
            if cb_ms is not None:
                ticker_data["cb_time_ms"] = cb_ms

        with transport.ticker_publish_lock:
            transport.pending_ticker_updates[product_id] = ticker_data
            if transport.ticker_publish_scheduled:
                return
            transport.ticker_publish_scheduled = True

        coroutine = _drain_ticker_broadcasts(transport)
        try:
            asyncio.run_coroutine_threadsafe(coroutine, loop)
        except Exception:
            coroutine.close()
            with transport.ticker_publish_lock:
                transport.ticker_publish_scheduled = False
            raise
    except Exception as e:
        logger.debug(f"Failed to broadcast ticker: {e}")


def _coerce_cb_time_to_epoch_ms(value: Any) -> Optional[int]:
    """Best-effort parse of a Coinbase tick ``time`` value to epoch ms.

    Accepts:
      * ISO-8601 with trailing ``Z`` or numeric offset
        (e.g. ``"2026-05-01T16:07:21.234567Z"``)
      * float / int seconds since epoch (already true UTC)
      * float / int milliseconds since epoch

    Returns ``None`` on any parse failure — telemetry is best-effort.
    """
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            v = float(value)
            # Heuristic: anything past 1e12 is already milliseconds
            # (year 2001 in seconds, year 33658 in ms — unambiguous).
            return int(v if v > 1e12 else v * 1000)
        if isinstance(value, str):
            s = value.strip()
            if not s:
                return None
            # ``fromisoformat`` accepts ``Z`` suffix from Python 3.11+;
            # handle older inputs by normalising.
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                # Naive ISO string — assume UTC (Coinbase's contract).
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp() * 1000)
    except (ValueError, TypeError, OverflowError):
        return None
    return None


def _record_spread_tick(
    transport: OperatorWebSocketTransport,
    product_id: str,
    bid: float,
    ask: float,
    *,
    source_product_id: Optional[str] = None,
) -> None:
    """Record a bid/ask tick for spread monitoring.
    
    Args:
        product_id: The product ID (e.g., 'BTC-USDC')
        bid: Best bid price
        ask: Best ask price
    
    Example:
        >>> transport.record_spread('BTC-USDC', 42500.00, 42501.50)
    """

    if safe_bid_ask_spread(bid, ask) is None:
        return

    with transport.spread_lock:
        if product_id not in transport.spread_data:
            transport.spread_data[product_id] = {
                'bid_total': 0.0,
                'ask_total': 0.0,
                'sample_count': 0,
                'last_window': datetime.utcnow().timestamp(),
                'source_product_id': source_product_id or product_id,
            }

        data = transport.spread_data[product_id]
        data['source_product_id'] = source_product_id or product_id
        data['bid_total'] += float(bid)
        data['ask_total'] += float(ask)
        data['sample_count'] += 1


class _DashboardProjectionPublisher(Protocol):
    """Narrow publication capability exposed to execution components."""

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

    def publish_ticker(
        self,
        product_id: str,
        price: float,
        price_24h: Optional[float] = None,
        cb_time: Any = None,
        *,
        source_product_id: Optional[str] = None,
    ) -> None: ...

    def record_spread(
        self,
        product_id: str,
        bid: float,
        ask: float,
        *,
        source_product_id: Optional[str] = None,
    ) -> None: ...


class DashboardExecutionProjectionSink:
    """Narrow execution adapter over one operator transport publisher.

    The wrapper prevents ``OrderEngine`` and public market data from receiving
    the transport's command, session, or lifecycle capabilities.
    """

    def __init__(self, publisher: _DashboardProjectionPublisher) -> None:
        if publisher is None:
            raise ValueError("publisher is required")
        self._publisher = publisher

    def publish_order_update(
        self,
        client_order_id: str,
        order_data: Dict[str, Any],
    ) -> None:
        self._publisher.publish_order_update(client_order_id, order_data)

    def publish_position_update(
        self,
        product_id: str,
        position_data: Dict[str, Any],
    ) -> None:
        self._publisher.publish_position_update(product_id, position_data)

    def publish_engine_status(self, status_data: Dict[str, Any]) -> None:
        self._publisher.publish_engine_status(status_data)

    def publish_log_entry(
        self,
        level: str,
        message: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._publisher.publish_log_entry(level, message, context)

    def publish_ticker(
        self,
        product_id: str,
        price: float,
        price_24h: Optional[float] = None,
        cb_time: Any = None,
        *,
        source_product_id: Optional[str] = None,
    ) -> None:
        self._publisher.publish_ticker(
            product_id,
            price,
            price_24h=price_24h,
            cb_time=cb_time,
            source_product_id=source_product_id,
        )

    def record_spread(
        self,
        product_id: str,
        bid: float,
        ask: float,
        *,
        source_product_id: Optional[str] = None,
    ) -> None:
        self._publisher.record_spread(
            product_id,
            bid,
            ask,
            source_product_id=source_product_id,
        )


def _take_spread_snapshot(
    transport: OperatorWebSocketTransport,
) -> list:
    """Return and reset the current spread window in bounded memory."""

    snapshot = []
    with transport.spread_lock:
        for product_id, data in transport.spread_data.items():
            sample_count = int(data['sample_count'])
            if sample_count <= 0:
                continue

            avg_bid = data['bid_total'] / sample_count
            avg_ask = data['ask_total'] / sample_count
            snapshot.append({
                'product_id': product_id,
                'source_product_id': data['source_product_id'],
                'bid': round(avg_bid, 8),
                'ask': round(avg_ask, 8),
                'mid': round((avg_bid + avg_ask) / 2, 8),
            })

            data['bid_total'] = 0.0
            data['ask_total'] = 0.0
            data['sample_count'] = 0
            data['last_window'] = datetime.utcnow().timestamp()
    return snapshot


async def _async_broadcast_spread(
    transport: OperatorWebSocketTransport,
    spread_snapshot: list,
) -> None:
    """Async version of broadcast_spread for scheduling from event loop."""
    message = encode_notification(
        OperatorNotificationMethod.MARKET_SPREAD_SNAPSHOT,
        {
            "spreads": spread_snapshot,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )
    await _broadcast_dashboard_message(transport, message)


def _stealth_orders_snapshot_payload(
    transport: OperatorWebSocketTransport,
    orders_snapshot: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build the fresh canonical stealth-order projection."""

    if orders_snapshot is None:
        orders_snapshot = (
            transport.operator_projection.snapshot_stealth_orders()
        )
    return {
        "orders": _normalize_stealth_orders_for_operator(
            orders_snapshot
        ),
        "repricing_stats": _calculate_repricing_statistics(
            orders_snapshot
        ),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


async def _send_stealth_orders_snapshot(
    transport: OperatorWebSocketTransport,
    websocket: WebSocketServerProtocol,
) -> None:
    """Send the current canonical stealth-order projection notification."""
    try:
        await _send_dashboard_notification(
            transport,
            websocket,
            encode_notification(
                OperatorNotificationMethod.STEALTH_ORDERS_PROJECTION,
                _stealth_orders_snapshot_payload(transport),
            ),
        )
    except Exception as e:
        logger.error(f"Failed to send stealth orders snapshot: {e}")


async def _broadcast_stealth_orders_projection(
    transport: OperatorWebSocketTransport,
) -> None:
    """Broadcast the current canonical stealth-order projection."""

    await _broadcast_dashboard_message(
        transport,
        encode_notification(
            OperatorNotificationMethod.STEALTH_ORDERS_PROJECTION,
            _stealth_orders_snapshot_payload(transport),
        )
    )


def _calculate_repricing_statistics(orders: Dict[str, Any]) -> Dict[str, Any]:
    """Calculate repricing statistics from stealth orders.
    
    Returns:
        {
            "active_repricing_count": int,
            "total_reprices_executed": int,
            "breakdown_by_source": {
                <RepricingReferenceSource value>: int,
                ...
            },
        }
    """
    active_count = 0
    total_executed = 0
    breakdown: Dict[str, int] = {s.value: 0 for s in RepricingReferenceSource}

    for order_data in orders.values():
        if not isinstance(order_data, dict):
            continue

        # Build typed view of the policy. Disabled policies short-circuit
        # without touching any field except ``enabled``.
        policy = RepricingPolicy.from_dict(order_data.get("anchor_repricing_policy_json"))
        if not policy.enabled:
            continue

        active_count += 1

        # Count reprices executed from state
        state = order_data.get("anchor_repricing_state_json") or {}
        history = state.get("reprice_history") or []
        total_executed += len(history)

        # Breakdown by reference source
        breakdown[policy.reference_price_source.value] += 1
    
    return {
        "active_repricing_count": active_count,
        "total_reprices_executed": total_executed,
        "breakdown_by_source": breakdown,
    }


async def _stealth_orders_refresh_loop(
    transport: OperatorWebSocketTransport,
) -> None:
    """Publish a fresh authoritative projection every 30 seconds."""
    while True:
        try:
            await asyncio.sleep(30)
            await _broadcast_stealth_orders_projection(transport)
        except Exception as e:
            logger.debug(f"Stealth orders refresh loop error: {e}")


async def _spread_broadcast_loop(
    transport: OperatorWebSocketTransport,
) -> None:
    """Background task to broadcast spread snapshots every second."""
    while True:
        try:
            await asyncio.sleep(1)
            snapshot = _take_spread_snapshot(transport)
            if snapshot and transport.connected_clients:
                await _async_broadcast_spread(transport, snapshot)
        except Exception as e:
            logger.debug(f"Spread broadcast loop error: {e}")


async def _run_transport(transport: OperatorWebSocketTransport) -> None:
    """Own one transport event loop from successful bind through cleanup."""

    loop = asyncio.get_running_loop()
    transport.server_event_loop = loop
    transport.async_stop_event = asyncio.Event()
    transport.active_requests_zero = asyncio.Event()
    transport.active_requests_zero.set()

    async def connection_handler(
        websocket: WebSocketServerProtocol,
        path: str,
    ) -> None:
        await _connection_handler(transport, websocket, path)

    logger.info(
        "Starting operator WebSocket server on ws://%s:%s",
        transport.host,
        transport.port,
    )

    try:
        transport.server = await websockets.serve(
            connection_handler,
            transport.host,
            transport.port,
            process_request=transport.static_assets.process_request,
            origins=[
                *sorted(transport.access_policy.allowed_origins),
                None,
            ],
            compression=None,
            max_size=_DASHBOARD_MAX_MESSAGE_BYTES,
            max_queue=_DASHBOARD_MAX_QUEUED_MESSAGES,
            server_header=None,
        )
        transport.background_tasks = {
            asyncio.create_task(_spread_broadcast_loop(transport)),
            asyncio.create_task(_stealth_orders_refresh_loop(transport)),
        }
        logger.info(
            "Operator WebSocket server bound at ws://%s:%s",
            transport.host,
            transport.port,
        )
        transport.ready.set()
        if transport.stopping.is_set():
            transport.async_stop_event.set()

        await transport.async_stop_event.wait()

        if (
            transport.active_request_count
            and transport.active_requests_zero is not None
        ):
            try:
                await asyncio.wait_for(
                    transport.active_requests_zero.wait(),
                    timeout=(
                        _DASHBOARD_ACTIVE_REQUEST_DRAIN_TIMEOUT_SECONDS
                    ),
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "Closing operator transport with %d active request(s)",
                    transport.active_request_count,
                )

        transport.server.close()
        try:
            await asyncio.wait_for(
                transport.server.wait_closed(),
                timeout=_DASHBOARD_STOP_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            logger.warning("Timed out waiting for operator clients to close")
    finally:
        for task in tuple(transport.background_tasks):
            task.cancel()
        if transport.background_tasks:
            await asyncio.gather(
                *transport.background_tasks,
                return_exceptions=True,
            )
        transport.background_tasks.clear()
        transport.connected_clients.clear()
        transport.bootstrap_pending_clients.clear()
        transport.client_principals.clear()
        transport.request_rate_windows.clear()
        transport.has_clients.clear()
        with transport.state_publish_lock:
            transport.state_publish_dirty = False
            transport.state_publish_scheduled = False
        with transport.ticker_publish_lock:
            transport.pending_ticker_updates.clear()
            transport.ticker_publish_scheduled = False
        with transport.spread_lock:
            transport.spread_data.clear()
        transport.server = None
        transport.async_stop_event = None
        transport.active_requests_zero = None
        transport.server_event_loop = None


if __name__ == "__main__":
    raise SystemExit(
        "dashboard_server.py is an embedded transport. Start the trading "
        "runtime with: python -m main"
    )
