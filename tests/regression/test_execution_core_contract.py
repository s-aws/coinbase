"""Contract coverage for the transport-neutral execution boundary."""

from dataclasses import FrozenInstanceError
from datetime import datetime
from contextlib import contextmanager
import inspect
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import dashboard_server
import main
from business import order_event_stream
from bridges.stealth_order_bridge import StealthOrderBridge
from core.enums import (
    EngineState,
    OrderSide,
    StealthMoveReason,
    StealthOrderStatus,
    TargetMovementType,
)
from core.execution_core import (
    CancelStealthOrderRequest,
    CreateStealthOrderRequest,
    CreateStealthOrderSpanRequest,
    ExecutionCore,
    ExecutionRecoveryBinding,
    ImportStealthOrdersRequest,
    MoveRevealedStealthOrderRequest,
    PlanStealthOrderSpanRequest,
    RehideStealthOrderRequest,
    RepriceStealthOrderRequest,
    ResolveExecutionQuarantineRequest,
    ReviewExecutionQuarantineRequest,
    UpdatePriceConditionRequest,
    UpdateRootReplacementLimitRequest,
    UpdateRootTargetRequest,
)
from core.execution_ports import (
    NO_OP_ORDER_PLACEMENT_HOOKS,
    NO_OP_WEBSOCKET_HOOKS,
)
from core.models import StealthMoveResult
from core.order_engine import OrderEngine
from core.runtime_controller import (
    INFLIGHT_APPLICATION_COMMAND,
    INFLIGHT_APPLICATION_MAINTENANCE,
    INFLIGHT_APPLICATION_WIND_DOWN,
    INFLIGHT_EXECUTION_RECOVERY,
    RuntimeController,
)
from core.stealth_order_manager import StealthOrderManager
from integration.fill_event_hooks import FillEventHookRegistry


pytestmark = pytest.mark.regression

ROOT_CLIENT_ORDER_ID = "6ea0b885-84b6-49ca-b7be-dfea7e0659d3"
SECOND_CLIENT_ORDER_ID = "5d5d24ee-6aec-4d5a-b6ba-1bc1f5696946"
PLACEMENT_CLIENT_ORDER_ID = "900f4219-657c-4a89-b7fc-305cf1926836"


class _RuntimeLifecycleStub:
    def __init__(self) -> None:
        self.state = EngineState.RUNNING

    def lifecycle_snapshot(self) -> tuple[EngineState, bool, bool]:
        return (
            self.state,
            self.state is EngineState.RUNNING,
            self.state in {EngineState.DRAINING, EngineState.STOPPED},
        )

    def admission_interlocks_snapshot(self):
        return ()

    def request_pause(self) -> bool:
        if self.state is not EngineState.RUNNING:
            return False
        self.state = EngineState.PAUSED
        return True

    def resume(self) -> bool:
        if self.state is not EngineState.PAUSED:
            return False
        self.state = EngineState.RUNNING
        return True

    def startup_pause_pending(self) -> bool:
        return False

    def inflight_snapshot(self) -> dict[str, int]:
        return {}

    def total_inflight(self) -> int:
        return 0

    def begin_shutdown_drain(self, _timeout_seconds: float) -> EngineState:
        state_before = self.state
        self.state = EngineState.DRAINING
        return state_before

    @contextmanager
    def track_admitted_inflight(self, _category: str):
        if self.state is not EngineState.RUNNING:
            from core.runtime_controller import EngineNotAdmittingError

            raise EngineNotAdmittingError(self.state, _category)
        yield
    @contextmanager
    def track_maintenance_inflight(self, _category: str):
        if self.state not in {EngineState.RUNNING, EngineState.PAUSED}:
            from core.runtime_controller import EngineNotAdmittingError

            raise EngineNotAdmittingError(self.state, _category)
        yield

    @contextmanager
    def track_paused_maintenance_inflight(self, _category: str):
        if self.state is not EngineState.PAUSED:
            from core.runtime_controller import EngineNotAdmittingError

            raise EngineNotAdmittingError(self.state, _category)
        yield

    @contextmanager
    def track_inflight(self, _category: str):
        if self.state is EngineState.STOPPED:
            from core.runtime_controller import EngineNotAdmittingError

            raise EngineNotAdmittingError(self.state, _category)
        yield


class _LifecycleDeliveryStub:
    def snapshot_health(self):
        return {"worker_running": True, "storage_available": True}

    def requeue_quarantined(self, event_id):
        return Mock(event_id=event_id)


class _ExecutionRecoveryStub:
    def snapshot_execution_recovery_health(self):
        return {
            "storage_available": True,
            "blocking_count": 0,
            "quarantines": [],
            "last_error": None,
            "captured_at": "2026-12-01T10:00:00+00:00",
        }

    def review_execution_quarantine(self, _client_order_id):
        raise AssertionError("unexpected execution quarantine review")

    def resolve_execution_quarantine(
        self,
        _client_order_id,
        _review_digest,
    ):
        raise AssertionError("unexpected execution quarantine resolution")


def test_order_engine_parent_persistence_surface_is_explicit_and_flat() -> None:
    signature = inspect.signature(OrderEngine)

    assert "parent_persistence" in signature.parameters
    assert "db_module" not in signature.parameters
    assert not hasattr(OrderEngine, "child_order_already_exists")
    assert not hasattr(OrderEngine, "adopt_child_to_new_parent")


def _manager_with_nested_orders() -> StealthOrderManager:
    manager = object.__new__(StealthOrderManager)
    parent_persistence = Mock(name="parent_persistence")
    parent_persistence.get_parent_orders_by_client_ids.return_value = [{
        "client_order_id": ROOT_CLIENT_ORDER_ID,
        "target_movement": 0.01,
        "target_movement_type": TargetMovementType.PERCENTAGE.value,
        "max_order_replacement": 4,
    }]
    manager._stealth_parent_persistence = parent_persistence
    manager.logger = Mock(name="manager_logger")
    manager.in_memory_orders = {
        ROOT_CLIENT_ORDER_ID: {
            "stealth_order_id": ROOT_CLIENT_ORDER_ID,
            "status": StealthOrderStatus.HIDDEN.value,
            "product_id": "BTC-USD",
            "created_at": datetime(2026, 11, 27, 1, 2, 3),
            "reveal_condition_json": {
                "type": "price_threshold",
                "price_threshold": 90_000.0,
            },
            "sizing_strategy_json": {
                "type": "fixed",
                "steps": [0.1, 0.2],
            },
            "revealed_orders": [
                {
                    "client_order_id": PLACEMENT_CLIENT_ORDER_ID,
                    "metadata": {"attempt": 1},
                }
            ],
        },
        SECOND_CLIENT_ORDER_ID: {
            "stealth_order_id": SECOND_CLIENT_ORDER_ID,
            "status": StealthOrderStatus.EXECUTED.value,
            "product_id": "ETH-USD",
            "reveal_condition_json": {"type": "immediate"},
            "revealed_orders": [],
        },
    }
    return manager


def _bridge_for(manager: StealthOrderManager) -> StealthOrderBridge:
    bridge = object.__new__(StealthOrderBridge)
    bridge.stealth_manager = manager
    return bridge


def test_runtime_admin_commands_return_immutable_typed_results() -> None:
    runtime = _RuntimeLifecycleStub()
    execution_core = ExecutionCore(
        runtime_controller=runtime,
        stealth_commands=_bridge_for(_manager_with_nested_orders()),
        stealth_queries=_bridge_for(_manager_with_nested_orders()),
        stealth_lifecycle_delivery=_LifecycleDeliveryStub(),
        execution_recovery=_ExecutionRecoveryStub(),
        execution_product_ids=("BTC-USDC", "BTC-USD"),
    )

    initial = execution_core.runtime_status()
    paused = execution_core.pause_runtime()
    duplicate_pause = execution_core.pause_runtime()
    resumed = execution_core.resume_runtime()

    assert initial.state is EngineState.RUNNING
    assert initial.is_admitting is True
    assert initial.is_stopping is False
    assert initial.startup_pause_pending is False
    assert dict(initial.inflight) == {}
    assert initial.total_inflight == 0
    assert initial.execution_reconciliation["blocking_count"] == 0
    assert initial.captured_at.tzinfo is not None
    assert paused.accepted is True
    assert paused.runtime.state is EngineState.PAUSED
    assert paused.runtime.is_admitting is False
    assert duplicate_pause.accepted is False
    assert duplicate_pause.runtime.state is EngineState.PAUSED
    assert resumed.accepted is True
    assert resumed.runtime.state is EngineState.RUNNING

    with pytest.raises(FrozenInstanceError):
        paused.accepted = False


def test_stealth_query_is_enum_filtered_and_deeply_detached() -> None:
    manager = _manager_with_nested_orders()
    execution_core = ExecutionCore(
        runtime_controller=_RuntimeLifecycleStub(),
        stealth_commands=_bridge_for(manager),
        stealth_queries=_bridge_for(manager),
        stealth_lifecycle_delivery=_LifecycleDeliveryStub(),
        execution_recovery=_ExecutionRecoveryStub(),
        execution_product_ids=("BTC-USDC", "BTC-USD"),
    )

    hidden = execution_core.snapshot_stealth_orders(
        StealthOrderStatus.HIDDEN
    )

    assert set(hidden) == {ROOT_CLIENT_ORDER_ID}
    assert hidden[ROOT_CLIENT_ORDER_ID]["stealth_order_id"] == (
        ROOT_CLIENT_ORDER_ID
    )

    hidden[ROOT_CLIENT_ORDER_ID]["reveal_condition_json"][
        "price_threshold"
    ] = 1.0
    hidden[ROOT_CLIENT_ORDER_ID]["sizing_strategy_json"]["steps"].append(
        0.3
    )
    hidden[ROOT_CLIENT_ORDER_ID]["revealed_orders"][0]["metadata"][
        "attempt"
    ] = 99

    authoritative = manager.in_memory_orders[ROOT_CLIENT_ORDER_ID]
    assert authoritative["reveal_condition_json"]["price_threshold"] == (
        90_000.0
    )
    assert authoritative["sizing_strategy_json"]["steps"] == [0.1, 0.2]
    assert authoritative["revealed_orders"][0]["metadata"]["attempt"] == 1

    with pytest.raises(TypeError, match="StealthOrderStatus"):
        execution_core.snapshot_stealth_orders("HIDDEN")


def test_serializable_orders_are_detached_from_authoritative_state() -> None:
    manager = _manager_with_nested_orders()

    serialized = manager.get_serializable_orders()

    assert serialized[ROOT_CLIENT_ORDER_ID]["created_at"] == (
        "2026-11-27T01:02:03"
    )
    serialized[ROOT_CLIENT_ORDER_ID]["reveal_condition_json"][
        "price_threshold"
    ] = 1.0
    serialized[ROOT_CLIENT_ORDER_ID]["revealed_orders"][0]["metadata"][
        "attempt"
    ] = 99

    authoritative = manager.in_memory_orders[ROOT_CLIENT_ORDER_ID]
    assert authoritative["reveal_condition_json"]["price_threshold"] == (
        90_000.0
    )
    assert authoritative["revealed_orders"][0]["metadata"]["attempt"] == 1


def test_operator_projection_routes_through_execution_core_and_is_detached() -> None:
    manager = _manager_with_nested_orders()
    bridge = _bridge_for(manager)
    execution_core = ExecutionCore(
        runtime_controller=_RuntimeLifecycleStub(),
        stealth_commands=bridge,
        stealth_queries=bridge,
        stealth_lifecycle_delivery=_LifecycleDeliveryStub(),
        execution_recovery=_ExecutionRecoveryStub(),
        execution_product_ids=("BTC-USDC", "BTC-USD"),
    )

    projection = execution_core.snapshot_stealth_order_projection()

    assert projection[ROOT_CLIENT_ORDER_ID]["target_movement"] == 0.01
    assert projection[ROOT_CLIENT_ORDER_ID]["max_order_replacements"] == 4
    manager._stealth_parent_persistence.get_parent_orders_by_client_ids.assert_called_once_with(
        (ROOT_CLIENT_ORDER_ID, SECOND_CLIENT_ORDER_ID)
    )
    projection[ROOT_CLIENT_ORDER_ID]["max_order_replacements"] = 99
    assert "max_order_replacements" not in manager.in_memory_orders[
        ROOT_CLIENT_ORDER_ID
    ]


def test_main_composes_one_execution_core_from_existing_owners(
    monkeypatch,
) -> None:
    rest_client = object()
    db_client = object()
    orderbook = Mock(name="orderbook")
    manager = Mock(name="stealth_manager")
    bridge = Mock(name="stealth_bridge")
    engine = Mock(name="engine")
    engine.profit_validator = object()
    engine.fee_manager = Mock(name="fee_manager")
    public_market_data = Mock(name="public_market_data")
    websocket_hooks = object()
    fill_event_hooks = object()
    placement_hooks = object()
    projection_sink = object()
    operator_transport = Mock(name="operator_transport")
    operator_projection = Mock(name="operator_projection")
    operator_projection_factory = Mock(
        name="OperatorProjectionStore",
        return_value=operator_projection,
    )
    static_assets = Mock(name="operator_static_assets")
    static_assets_factory = Mock(
        name="OperatorStaticAssets",
        return_value=static_assets,
    )
    access_policy = Mock(name="operator_access_policy")
    access_policy_factory = Mock(
        name="OperatorAccessPolicy",
        return_value=access_policy,
    )
    manager_factory = Mock(
        name="StealthOrderManager",
        return_value=manager,
    )
    bridge_factory = Mock(name="StealthOrderBridge", return_value=bridge)
    engine_factory = Mock(name="OrderEngine", return_value=engine)
    public_market_data_factory = Mock(
        name="PublicMarketDataComponent",
        return_value=public_market_data,
    )
    projection_sink_factory = Mock(
        name="DashboardExecutionProjectionSink",
        return_value=projection_sink,
    )
    operator_transport_factory = Mock(
        name="OperatorWebSocketTransport",
        return_value=operator_transport,
    )
    execution_persistence = object()
    persistence_factory = Mock(
        name="DatabaseOrderPersistenceAdapter",
        return_value=execution_persistence,
    )
    market_data_persistence = object()
    market_data_persistence_factory = Mock(
        name="DatabaseMarketDataPersistenceAdapter",
        return_value=market_data_persistence,
    )
    market_metrics_tracker = Mock(name="market_metrics_tracker")
    market_metrics_tracker_factory = Mock(
        name="MarketMetricsTracker",
        return_value=market_metrics_tracker,
    )
    market_tick_recorder = object()
    market_tick_recorder_factory = Mock(
        name="MarketTickRecorder",
        return_value=market_tick_recorder,
    )
    warm_load_market_metrics = Mock(
        name="warm_load_from_market_tick",
        return_value=7,
    )
    websocket_client_factory = Mock(name="websocket_client_factory")
    websocket_factory_builder = Mock(
        name="build_websocket_client_factory",
        return_value=websocket_client_factory,
    )
    futures_positions = object()
    fetch_futures_positions = Mock(
        name="fetch_futures_positions",
        return_value=futures_positions,
    )
    controller = Mock(name="runtime_controller")
    lifecycle_delivery = Mock(name="lifecycle_delivery")
    lifecycle_delivery_factory = Mock(
        name="StealthLifecycleDispatcher",
        return_value=lifecycle_delivery,
    )
    lifecycle_wake_signal = object()
    lifecycle_wake_signal_factory = Mock(
        name="StealthLifecycleWakeSignal",
        return_value=lifecycle_wake_signal,
    )
    execution_core = object()
    execution_core_factory = Mock(
        name="ExecutionCore",
        return_value=execution_core,
    )
    configure_order = Mock(name="configure_order_runtime_dependencies")
    subscription = SimpleNamespace(
        public_product_ids=("BTC-USD",),
        private_product_ids=("BTC-USDC",),
        public_channels=("heartbeats", "ticker"),
        private_channels=("heartbeats", "user"),
    )
    subscription_type = Mock(name="Subscription")
    subscription_type.from_products.return_value = subscription
    websocket_connection_runner = Mock(name="websocket_connection_runner")

    settings = SimpleNamespace(
        api_key="test-key",
        api_secret="test-secret",
        products=SimpleNamespace(
            spot_product_ids=(),
            derivatives_product_ids=(),
            product_ids=(),
            ticker_to_trading={},
            default_spot_product_id=None,
        ),
        order_post_only=True,
        dashboard_host="127.0.0.1",
        dashboard_port=8765,
        dashboard_state_publish_interval_seconds=1.0,
        operator_allowed_tailscale_logins=("operator@example.test",),
        operator_allowed_origins=("https://console.example.test",),
        operator_internal_health_token="h" * 32,
    )

    monkeypatch.setattr(main, "build_rest_client", Mock(return_value=rest_client))
    monkeypatch.setattr(
        main,
        "build_websocket_client_factory",
        websocket_factory_builder,
    )
    monkeypatch.setattr(main, "order_db", SimpleNamespace(DB_CLIENT=db_client))
    monkeypatch.setattr(
        main,
        "DatabaseOrderPersistenceAdapter",
        persistence_factory,
    )
    monkeypatch.setattr(
        main,
        "DatabaseMarketDataPersistenceAdapter",
        market_data_persistence_factory,
    )
    monkeypatch.setattr(
        main,
        "MarketMetricsTracker",
        market_metrics_tracker_factory,
    )
    monkeypatch.setattr(
        main,
        "MarketTickRecorder",
        market_tick_recorder_factory,
    )
    monkeypatch.setattr(
        main,
        "warm_load_from_market_tick",
        warm_load_market_metrics,
    )
    monkeypatch.setattr(main, "_load_startup_products", Mock(return_value={}))
    monkeypatch.setattr(main, "_load_startup_positions", Mock(return_value={}))
    monkeypatch.setattr(main, "OrderBook", Mock(return_value=orderbook))
    monkeypatch.setattr(
        main,
        "get_global_placement_hook_registry",
        Mock(return_value=placement_hooks),
    )
    monkeypatch.setattr(
        main,
        "get_global_hook_registry",
        Mock(return_value=websocket_hooks),
    )
    monkeypatch.setattr(
        main,
        "get_global_fill_event_hook_registry",
        Mock(return_value=fill_event_hooks),
    )
    monkeypatch.setattr(
        main,
        "DashboardExecutionProjectionSink",
        projection_sink_factory,
    )
    monkeypatch.setattr(
        main,
        "OperatorWebSocketTransport",
        operator_transport_factory,
    )
    monkeypatch.setattr(
        main,
        "OperatorProjectionStore",
        operator_projection_factory,
    )
    monkeypatch.setattr(main, "OperatorStaticAssets", static_assets_factory)
    monkeypatch.setattr(main, "OperatorAccessPolicy", access_policy_factory)
    monkeypatch.setattr(
        main,
        "fetch_futures_positions",
        fetch_futures_positions,
    )
    monkeypatch.setattr(main, "StealthOrderManager", manager_factory)
    monkeypatch.setattr(
        main,
        "StealthOrderBridge",
        bridge_factory,
    )
    monkeypatch.setattr(main, "OrderEngine", engine_factory)
    monkeypatch.setattr(
        main,
        "PublicMarketDataComponent",
        public_market_data_factory,
    )
    monkeypatch.setattr(
        main,
        "run_websocket_connection",
        websocket_connection_runner,
    )
    monkeypatch.setattr(main, "Subscription", subscription_type)
    monkeypatch.setattr(
        main,
        "get_runtime_controller",
        Mock(return_value=controller),
    )
    monkeypatch.setattr(main, "ExecutionCore", execution_core_factory)
    monkeypatch.setattr(
        main,
        "StealthLifecycleDispatcher",
        lifecycle_delivery_factory,
    )
    monkeypatch.setattr(
        main,
        "StealthLifecycleWakeSignal",
        lifecycle_wake_signal_factory,
    )
    monkeypatch.setattr(
        main,
        "configure_order_runtime_dependencies",
        configure_order,
    )

    runtime = main.build_application_runtime(settings)

    operator_projection_factory.assert_called_once_with(
        stealth_reader=execution_core,
        product_catalog={
            "derivatives": [],
            "spot": [],
            "default_spot_product_id": None,
            "metadata": {},
        },
        market_metrics_reader=market_metrics_tracker,
    )
    operator_transport_factory.assert_called_once_with(
        execution_core=execution_core,
        operator_projection=operator_projection,
        static_assets=static_assets,
        access_policy=access_policy,
        host="127.0.0.1",
        port=8765,
        state_publish_interval_seconds=1.0,
    )
    access_policy_factory.assert_called_once_with(
        allowed_tailscale_logins=("operator@example.test",),
        allowed_origins=("https://console.example.test",),
        internal_health_token="h" * 32,
    )
    static_assets_factory.assert_called_once_with(
        access_policy=access_policy,
    )
    projection_sink_factory.assert_called_once_with(operator_transport)
    lifecycle_wake_signal_factory.assert_called_once_with()
    persistence_factory.assert_called_once_with(
        db_client,
        lifecycle_wake_notifier=lifecycle_wake_signal,
    )
    market_data_persistence_factory.assert_called_once_with(db_client)
    market_metrics_tracker_factory.assert_called_once_with()
    market_tick_recorder_factory.assert_called_once_with(
        market_data_persistence
    )
    websocket_factory_builder.assert_called_once_with(
        "test-key",
        "test-secret",
    )
    manager_factory.assert_called_once_with(
        stealth_order_persistence=execution_persistence,
        stealth_parent_persistence=execution_persistence,
        stealth_placement_persistence=execution_persistence,
        terminal_follow_up_persistence=execution_persistence,
        order_placement_hooks=placement_hooks,
        rest_client=rest_client,
        product_metadata_reader=orderbook.get_product_metadata,
    )
    bridge_factory.assert_called_once_with(
        manager,
        None,
        rest_client=rest_client,
        trading_product_resolver=orderbook.get_trading_product_id,
        span_parent_order_reader=execution_persistence,
    )
    engine_factory.assert_called_once()
    engine_arguments = dict(engine_factory.call_args.kwargs)
    futures_positions_reader = engine_arguments.pop(
        "futures_positions_reader"
    )
    assert engine_arguments == {
        "orderbook": orderbook,
        "parent_persistence": execution_persistence,
        "execution_reconciliation_persistence": execution_persistence,
        "hotpoint_persistence": execution_persistence,
        "event_stream_persistence": execution_persistence,
        "cancelled_move_persistence": execution_persistence,
        "terminal_follow_up_persistence": execution_persistence,
        "private_websocket_client_builder": (
            websocket_client_factory.create_private
        ),
        "websocket_connection_runner": websocket_connection_runner,
        "product_ids": subscription.private_product_ids,
        "private_channels": subscription.private_channels,
        "order_post_only": True,
        "stealth_order_bridge": bridge,
        "websocket_hooks": websocket_hooks,
        "fill_event_hooks": fill_event_hooks,
        "order_placement_hooks": placement_hooks,
        "projection_sink": projection_sink,
        "rest_client": rest_client,
    }
    assert futures_positions_reader() is futures_positions
    public_market_data_factory.assert_called_once()
    market_data_arguments = dict(
        public_market_data_factory.call_args.kwargs
    )
    market_metrics_warm_loader = market_data_arguments.pop(
        "market_metrics_warm_loader"
    )
    assert market_data_arguments == {
        "product_ids": subscription.public_product_ids,
        "public_channels": subscription.public_channels,
        "websocket_client_builder": websocket_client_factory.create_public,
        "websocket_connection_runner": websocket_connection_runner,
        "strategy_sink": bridge,
        "projection_sink": projection_sink,
        "trading_product_resolver": orderbook.get_trading_product_id,
        "volume_signal_writer": engine.fee_manager.update_volume_signal,
        "market_tick_recorder": market_tick_recorder,
        "market_metrics_tracker": market_metrics_tracker,
    }
    assert market_metrics_warm_loader() == 7
    warm_load_market_metrics.assert_called_once_with(
        market_metrics_tracker,
        market_data_persistence,
    )
    fetch_futures_positions.assert_called_once_with(rest_client)
    execution_core_factory.assert_called_once()
    execution_core_arguments = dict(
        execution_core_factory.call_args.kwargs
    )
    execution_recovery = execution_core_arguments.pop("execution_recovery")
    assert execution_core_arguments == {
        "runtime_controller": controller,
        "stealth_commands": bridge,
        "stealth_queries": bridge,
        "stealth_lifecycle_delivery": lifecycle_delivery,
        "execution_product_ids": (),
    }
    assert isinstance(execution_recovery, ExecutionRecoveryBinding)
    assert execution_recovery._bound() is engine
    lifecycle_delivery_factory.assert_called_once_with(
        persistence=execution_persistence,
        wake_signal=lifecycle_wake_signal,
    )
    assert runtime.execution_core is execution_core
    assert runtime.reconciliation_order_status_reader is execution_persistence
    assert runtime.operator_projection is operator_projection
    assert runtime.operator_transport is operator_transport
    assert runtime.controller is controller
    assert runtime.stealth_bridge is bridge
    assert runtime.stealth_lifecycle_delivery is lifecycle_delivery
    assert runtime.public_market_data is public_market_data
    assert bridge.order_engine is engine
    assert manager.profit_validator is engine.profit_validator
    configure_order.assert_called_once_with(
        execution_core=execution_core,
        product_metadata_reader=orderbook.get_product_metadata,
    )


def test_dashboard_command_transport_has_no_owner_reach_through() -> None:
    source = inspect.getsource(dashboard_server)
    transport_signature = inspect.signature(
        dashboard_server.OperatorWebSocketTransport
    )
    projection_signature = inspect.signature(
        dashboard_server.DashboardExecutionProjectionSink
    )

    assert tuple(transport_signature.parameters) == (
        "execution_core",
        "operator_projection",
        "static_assets",
        "access_policy",
        "host",
        "port",
        "state_publish_interval_seconds",
    )
    assert tuple(projection_signature.parameters) == ("publisher",)

    forbidden_owner_reach_through = (
        "orderbook",
        "stealth_manager",
        "stealth_order_bridge",
        "runtime_controller",
        "get_runtime_controller",
        "rest_client",
        "database.order",
        "DB_CLIENT",
        "db_module",
        "._creation_lock",
        "._placed_order_index",
    )
    for forbidden_name in forbidden_owner_reach_through:
        assert forbidden_name not in source


def test_dashboard_projection_adapter_updates_composed_store(
) -> None:
    publisher = Mock(name="operator_transport_publisher")
    sink = dashboard_server.DashboardExecutionProjectionSink(publisher)

    sink.publish_order_update("client-order", {"status": "OPEN"})
    sink.publish_position_update("BTC-USD", {"amount": 1.0})
    sink.publish_engine_status({"running": True})
    sink.publish_log_entry("INFO", "ready", {"phase": "startup"})
    sink.publish_ticker("BTC-USD", 100.0, 95.0, "2026-11-27T00:00:00Z")
    sink.record_spread("BTC-USD", 99.0, 101.0)

    publisher.publish_order_update.assert_called_once_with(
        "client-order",
        {"status": "OPEN"},
    )
    publisher.publish_position_update.assert_called_once_with(
        "BTC-USD",
        {"amount": 1.0},
    )
    publisher.publish_engine_status.assert_called_once_with({"running": True})
    publisher.publish_log_entry.assert_called_once_with(
        "INFO",
        "ready",
        {"phase": "startup"},
    )
    publisher.publish_ticker.assert_called_once_with(
        "BTC-USD",
        100.0,
        price_24h=95.0,
        cb_time="2026-11-27T00:00:00Z",
        source_product_id=None,
    )
    publisher.record_spread.assert_called_once_with(
        "BTC-USD",
        99.0,
        101.0,
        source_product_id=None,
    )


def test_event_stream_fill_subscriber_keeps_default_hook_order(
    monkeypatch,
) -> None:
    callback_order: list[str] = []

    class Publisher:
        enabled = True

        def __init__(self, _persistence):
            pass

        def set_fee_info_provider(self, _provider):
            pass

        def register_hook_integrations(
            self,
            *,
            websocket_hooks,
            fill_event_hooks,
            order_placement_hooks,
        ):
            assert websocket_hooks is NO_OP_WEBSOCKET_HOOKS
            assert order_placement_hooks is NO_OP_ORDER_PLACEMENT_HOOKS
            fill_event_hooks.register_post_fill(
                lambda _fill, _trade_id: callback_order.append("audit")
            )

    monkeypatch.setattr(
        order_event_stream,
        "OrderEventStreamPublisher",
        Publisher,
    )
    engine = object.__new__(OrderEngine)
    engine.parent_persistence = object()
    engine.fee_manager = SimpleNamespace(get_fee_info=lambda: {})
    engine.websocket_hooks = NO_OP_WEBSOCKET_HOOKS
    engine.fill_event_hooks = FillEventHookRegistry()
    engine.order_placement_hooks = NO_OP_ORDER_PLACEMENT_HOOKS
    engine.log_message = lambda _level, message: (
        callback_order.append("default")
        if "Fill hook recorded" in message
        else None
    )

    engine._register_default_fill_hook()
    engine._initialize_event_stream_integration(object())
    engine.fill_event_hooks.call_post_fill_hooks(
        {
            "side": "BUY",
            "quantity": 1.0,
            "instrument": "BTC-USD",
            "price": 100.0,
            "fees": 0.1,
            "client_order_id": "client-order",
        },
        "trade-id",
    )

    assert callback_order == ["default", "audit"]


def _originating_command_cases():
    create_request = CreateStealthOrderRequest(
        client_order_id=ROOT_CLIENT_ORDER_ID,
        product_id="BTC-USD",
        side=OrderSide.BUY,
        total_size=1.0,
        limit_price=100.0,
        reveal_condition={"type": "time_delay", "delay_seconds": 0},
    )
    return (
        (
            "create_stealth_order",
            lambda core: core.create_stealth_order(create_request),
        ),
        (
            "create_stealth_order_span",
            lambda core: core.create_stealth_order_span(
                CreateStealthOrderSpanRequest(
                    span={"span_id": "span-1", "product_id": "BTC-USD"}
                )
            ),
        ),
        (
            "create_stealth_order",
            lambda core: core.import_stealth_orders(
                ImportStealthOrdersRequest(orders=(create_request,))
            ),
        ),
        (
            "rehide_stealth_order",
            lambda core: core.rehide_stealth_order(
                RehideStealthOrderRequest(
                    client_order_id=ROOT_CLIENT_ORDER_ID
                )
            ),
        ),
        (
            "reprice_stealth_order_now",
            lambda core: core.reprice_stealth_order_now(
                RepriceStealthOrderRequest(
                    client_order_id=ROOT_CLIENT_ORDER_ID
                )
            ),
        ),
        (
            "move_revealed_stealth_order",
            lambda core: core.move_revealed_stealth_order(
                MoveRevealedStealthOrderRequest(
                    client_order_id=ROOT_CLIENT_ORDER_ID,
                    new_limit_price=101.0,
                    new_target_movement=0.003,
                    new_target_movement_type=TargetMovementType.PERCENTAGE,
                    reason=StealthMoveReason.MANUAL_USER_MOVE,
                )
            ),
        ),
    )


def _command_port() -> Mock:
    commands = Mock(name="stealth_commands")
    commands.create_stealth_order.return_value = ROOT_CLIENT_ORDER_ID
    commands.create_stealth_order_span.return_value = {
        "span_id": "span-1",
        "status": "success",
    }
    commands.rehide_stealth_order.return_value = True
    commands.reprice_stealth_order_now.return_value = 1
    commands.move_revealed_stealth_order.return_value = (
        SimpleNamespace(
            old_exchange_order_id="exchange-old",
            new_configured_limit_price=101.0,
        ),
        StealthMoveResult(
            new_placement_client_order_id=PLACEMENT_CLIENT_ORDER_ID,
            new_exchange_order_id="exchange-new",
            new_submitted_price=101.0,
        ),
    )
    commands.cancel_stealth_order_for_operator.return_value = {
        "client_order_id": ROOT_CLIENT_ORDER_ID,
        "accepted": True,
        "exchange_cancel_pending": False,
        "order": {"stealth_order_id": ROOT_CLIENT_ORDER_ID},
        "message": "Order cancelled; automation stopped.",
    }
    commands.clear_all_stealth_orders.return_value = {
        "success": True,
        "blocked": False,
        "rows_deleted": 1,
        "in_memory_cancelled": 0,
        "in_memory_cancel_failures": 0,
        "exchange_cancel_pending": False,
        "message": "Cleared",
    }
    commands.update_price_condition.return_value = {
        ROOT_CLIENT_ORDER_ID: {
            "type": "price_threshold",
            "price_threshold": 99.0,
        }
    }
    commands.update_root_target_movement.return_value = {
        "parent_client_order_id": ROOT_CLIENT_ORDER_ID,
        "target_movement": 0.01,
        "target_movement_type": TargetMovementType.PERCENTAGE.value,
    }
    commands.update_root_replacement_limit.return_value = {
        "parent_client_order_id": ROOT_CLIENT_ORDER_ID,
        "max_order_replacements": 4,
    }
    return commands


def _running_execution_core(
    commands: Mock,
) -> tuple[RuntimeController, ExecutionCore]:
    controller = RuntimeController()
    assert controller.complete_startup() is True
    return controller, ExecutionCore(
        runtime_controller=controller,
        stealth_commands=commands,
        stealth_queries=Mock(name="stealth_queries"),
        stealth_lifecycle_delivery=_LifecycleDeliveryStub(),
        execution_recovery=_ExecutionRecoveryStub(),
        execution_product_ids=("BTC-USDC", "BTC-USD"),
    )


def test_execution_recovery_is_paused_only_and_tracked() -> None:
    commands = _command_port()
    controller = RuntimeController()
    assert controller.complete_startup() is True
    recovery = Mock(name="execution_recovery")
    recovery.snapshot_execution_recovery_health.return_value = {
        "storage_available": True,
        "blocking_count": 1,
        "quarantines": [],
        "last_error": None,
        "captured_at": "2026-12-01T10:00:00+00:00",
    }
    review_value = object()
    resolution_value = object()

    def review(_client_order_id):
        assert controller.state is EngineState.PAUSED
        assert controller.inflight_snapshot() == {
            INFLIGHT_EXECUTION_RECOVERY: 1
        }
        return review_value

    def resolve(_client_order_id, _review_digest):
        assert controller.state is EngineState.PAUSED
        assert controller.inflight_snapshot() == {
            INFLIGHT_EXECUTION_RECOVERY: 1
        }
        return resolution_value

    recovery.review_execution_quarantine.side_effect = review
    recovery.resolve_execution_quarantine.side_effect = resolve
    execution_core = ExecutionCore(
        runtime_controller=controller,
        stealth_commands=commands,
        stealth_queries=Mock(name="stealth_queries"),
        stealth_lifecycle_delivery=_LifecycleDeliveryStub(),
        execution_recovery=recovery,
        execution_product_ids=("BTC-USDC",),
    )

    rejected = execution_core.review_execution_quarantine(
        ReviewExecutionQuarantineRequest(
            client_order_id=ROOT_CLIENT_ORDER_ID
        )
    )
    assert rejected.admitted is False
    recovery.review_execution_quarantine.assert_not_called()

    assert controller.request_pause() is True
    reviewed = execution_core.review_execution_quarantine(
        ReviewExecutionQuarantineRequest(
            client_order_id=ROOT_CLIENT_ORDER_ID
        )
    )
    resolved = execution_core.resolve_execution_quarantine(
        ResolveExecutionQuarantineRequest(
            client_order_id=ROOT_CLIENT_ORDER_ID,
            review_digest="a" * 64,
        )
    )

    assert reviewed.value is review_value
    assert resolved.value is resolution_value
    assert controller.total_inflight() == 0


def test_runtime_resume_fails_closed_for_execution_recovery() -> None:
    commands = _command_port()
    controller = RuntimeController()
    assert controller.complete_startup() is True
    assert controller.request_pause() is True
    recovery = Mock(name="execution_recovery")
    recovery.snapshot_execution_recovery_health.return_value = {
        "storage_available": True,
        "blocking_count": 1,
        "quarantines": [],
        "last_error": None,
        "captured_at": "2026-12-01T10:00:00+00:00",
    }
    execution_core = ExecutionCore(
        runtime_controller=controller,
        stealth_commands=commands,
        stealth_queries=Mock(name="stealth_queries"),
        stealth_lifecycle_delivery=_LifecycleDeliveryStub(),
        execution_recovery=recovery,
        execution_product_ids=("BTC-USDC",),
    )

    with pytest.raises(ValueError, match="recovery is unresolved"):
        execution_core.resume_runtime()

    assert controller.state is EngineState.PAUSED

    with controller.track_paused_maintenance_inflight(
        INFLIGHT_EXECUTION_RECOVERY
    ):
        recovery.snapshot_execution_recovery_health.return_value = {
            **recovery.snapshot_execution_recovery_health.return_value,
            "blocking_count": 0,
        }
        assert execution_core.resume_runtime().accepted is False
        assert controller.state is EngineState.PAUSED


def test_originating_order_rejects_public_source_alias() -> None:
    commands = _command_port()
    controller = RuntimeController()
    assert controller.complete_startup() is True
    execution_core = ExecutionCore(
        runtime_controller=controller,
        stealth_commands=commands,
        stealth_queries=Mock(name="stealth_queries"),
        stealth_lifecycle_delivery=_LifecycleDeliveryStub(),
        execution_recovery=_ExecutionRecoveryStub(),
        execution_product_ids=("BTC-USDC",),
    )
    request = CreateStealthOrderRequest(
        product_id="BTC-USD",
        side=OrderSide.BUY,
        total_size=1.0,
        limit_price=100.0,
        reveal_condition={"type": "time_delay", "delay_seconds": 0},
    )

    with pytest.raises(ValueError, match="not configured for execution"):
        execution_core.create_stealth_order(request)

    commands.create_stealth_order.assert_not_called()
    assert controller.total_inflight() == 0


def test_span_planning_is_read_only_and_available_while_stopped() -> None:
    commands = _command_port()
    queries = Mock(name="stealth_queries")
    queries.plan_stealth_order_span.return_value = {
        "span_id": ROOT_CLIENT_ORDER_ID,
        "orders": [{"client_order_id": SECOND_CLIENT_ORDER_ID}],
    }
    controller = RuntimeController()
    execution_core = ExecutionCore(
        runtime_controller=controller,
        stealth_commands=commands,
        stealth_queries=queries,
        stealth_lifecycle_delivery=_LifecycleDeliveryStub(),
        execution_recovery=_ExecutionRecoveryStub(),
        execution_product_ids=("BTC-USD",),
    )
    request_span = {
        "span_id": ROOT_CLIENT_ORDER_ID,
        "product_id": "BTC-USD",
    }

    result = execution_core.plan_stealth_order_span(
        PlanStealthOrderSpanRequest(span=request_span)
    )
    result["orders"][0]["client_order_id"] = "mutated"

    queries.plan_stealth_order_span.assert_called_once_with(request_span)
    assert (
        queries.plan_stealth_order_span.return_value["orders"][0][
            "client_order_id"
        ]
        == SECOND_CLIENT_ORDER_ID
    )
    commands.create_stealth_order_span.assert_not_called()
    assert controller.total_inflight() == 0


def test_single_creation_rejects_malformed_policy_before_command_port() -> None:
    commands = _command_port()
    _controller, execution_core = _running_execution_core(commands)
    request = CreateStealthOrderRequest(
        product_id="BTC-USD",
        side=OrderSide.BUY,
        total_size=1.0,
        limit_price=100.0,
        reveal_condition={"type": "mystery"},
    )

    with pytest.raises(ValueError, match="reveal_condition.type"):
        execution_core.create_stealth_order(request)

    commands.create_stealth_order.assert_not_called()


def test_single_creation_passes_canonical_detached_policies() -> None:
    commands = _command_port()
    _controller, execution_core = _running_execution_core(commands)
    reveal = {"type": "TIME_DELAY", "delay_seconds": "0"}
    sizing = {"type": "FIXED"}
    anchor = {"enabled": False}

    result = execution_core.create_stealth_order(
        CreateStealthOrderRequest(
            client_order_id=ROOT_CLIENT_ORDER_ID,
            product_id="BTC-USD",
            side=OrderSide.BUY,
            total_size=1.0,
            limit_price=100.0,
            reveal_condition=reveal,
            sizing_strategy=sizing,
            anchor_repricing_policy=anchor,
        )
    )
    reveal["delay_seconds"] = 10
    sizing["type"] = "adaptive"
    anchor["enabled"] = True

    assert result.value == ROOT_CLIENT_ORDER_ID
    call = commands.create_stealth_order.call_args.kwargs
    assert call["reveal_condition"] == {
        "type": "time_delay",
        "delay_seconds": 0,
        "jitter_seconds": 0,
    }
    assert call["sizing_strategy"] == {"type": "fixed"}
    assert call["anchor_repricing_policy"] == {"enabled": False}


def _maintenance_command_cases():
    return (
        (
            "update_price_condition",
            lambda core: core.update_price_condition(
                UpdatePriceConditionRequest(
                    client_order_id=ROOT_CLIENT_ORDER_ID,
                    price_threshold=99.0,
                )
            ),
        ),
        (
            "update_root_target_movement",
            lambda core: core.update_root_target(
                UpdateRootTargetRequest(
                    parent_client_order_id=ROOT_CLIENT_ORDER_ID,
                    target_movement=0.01,
                    target_movement_type=(
                        TargetMovementType.PERCENTAGE
                    ),
                )
            ),
        ),
        (
            "update_root_replacement_limit",
            lambda core: core.update_root_replacement_limit(
                UpdateRootReplacementLimitRequest(
                    parent_client_order_id=ROOT_CLIENT_ORDER_ID,
                    max_order_replacements=4,
                )
            ),
        ),
    )


@pytest.mark.parametrize(
    ("delegate_name", "invoke"),
    _maintenance_command_cases(),
)
def test_strategy_maintenance_is_available_while_paused(
    delegate_name,
    invoke,
) -> None:
    commands = _command_port()
    controller, execution_core = _running_execution_core(commands)
    assert controller.request_pause() is True

    outcome = invoke(execution_core)

    assert outcome.admitted is True
    getattr(commands, delegate_name).assert_called_once()
    assert controller.total_inflight() == 0


def test_shutdown_waits_when_strategy_maintenance_wins_atomic_guard() -> None:
    commands = _command_port()
    controller, execution_core = _running_execution_core(commands)
    entered = threading.Event()
    release = threading.Event()
    original = commands.update_root_target_movement.return_value

    def block(*_args, **_kwargs):
        entered.set()
        assert release.wait(timeout=2.0)
        return original

    commands.update_root_target_movement.side_effect = block
    command_thread = threading.Thread(
        target=lambda: execution_core.update_root_target(
            UpdateRootTargetRequest(
                parent_client_order_id=ROOT_CLIENT_ORDER_ID,
                target_movement=0.01,
                target_movement_type=TargetMovementType.PERCENTAGE,
            )
        )
    )
    command_thread.start()
    assert entered.wait(timeout=2.0)
    assert controller.inflight_snapshot() == {
        INFLIGHT_APPLICATION_MAINTENANCE: 1
    }

    controller.request_shutdown()
    drain_result = {}
    drain_thread = threading.Thread(
        target=lambda: drain_result.setdefault(
            "value",
            controller.drain_and_stop(timeout_seconds=2.0),
        )
    )
    drain_thread.start()
    drain_thread.join(timeout=0.05)

    assert drain_thread.is_alive() is True
    release.set()
    command_thread.join(timeout=2.0)
    drain_thread.join(timeout=2.0)

    assert command_thread.is_alive() is False
    assert drain_thread.is_alive() is False
    assert drain_result["value"].drained_clean is True
    assert controller.state is EngineState.STOPPED


@pytest.mark.parametrize(
    ("state", "transition"),
    (
        (EngineState.STARTING, None),
        (EngineState.DRAINING, "shutdown"),
        (EngineState.STOPPED, "stop"),
    ),
)
@pytest.mark.parametrize(
    ("delegate_name", "invoke"),
    _maintenance_command_cases(),
)
def test_strategy_maintenance_rejects_startup_and_shutdown_states(
    delegate_name,
    invoke,
    state,
    transition,
) -> None:
    commands = _command_port()
    controller = RuntimeController()
    if transition == "shutdown":
        controller.request_shutdown()
    elif transition == "stop":
        controller.drain_and_stop(timeout_seconds=0.0)
    assert controller.state is state
    execution_core = ExecutionCore(
        runtime_controller=controller,
        stealth_commands=commands,
        stealth_queries=Mock(name="stealth_queries"),
        stealth_lifecycle_delivery=_LifecycleDeliveryStub(),
        execution_recovery=_ExecutionRecoveryStub(),
        execution_product_ids=("BTC-USDC", "BTC-USD"),
    )

    outcome = invoke(execution_core)

    assert outcome.admitted is False
    assert outcome.rejection.state is state
    assert outcome.rejection.category == INFLIGHT_APPLICATION_MAINTENANCE
    getattr(commands, delegate_name).assert_not_called()


def test_wind_down_cancel_is_tracked_during_draining() -> None:
    commands = _command_port()
    controller, execution_core = _running_execution_core(commands)
    assert controller.request_shutdown() is True

    outcome = execution_core.cancel_stealth_order(
        CancelStealthOrderRequest(client_order_id=ROOT_CLIENT_ORDER_ID)
    )

    assert outcome.admitted is True
    assert outcome.value.accepted is True
    commands.cancel_stealth_order_for_operator.assert_called_once_with(
        ROOT_CLIENT_ORDER_ID,
        "user_cancelled",
    )
    assert controller.total_inflight() == 0


def test_wind_down_cancel_rejects_after_stopped() -> None:
    commands = _command_port()
    controller = RuntimeController()
    controller.drain_and_stop(timeout_seconds=0.0)
    execution_core = ExecutionCore(
        runtime_controller=controller,
        stealth_commands=commands,
        stealth_queries=Mock(name="stealth_queries"),
        stealth_lifecycle_delivery=_LifecycleDeliveryStub(),
        execution_recovery=_ExecutionRecoveryStub(),
        execution_product_ids=("BTC-USDC", "BTC-USD"),
    )

    outcome = execution_core.cancel_stealth_order(
        CancelStealthOrderRequest(client_order_id=ROOT_CLIENT_ORDER_ID)
    )

    assert outcome.admitted is False
    assert outcome.rejection.category == INFLIGHT_APPLICATION_WIND_DOWN
    commands.cancel_stealth_order_for_operator.assert_not_called()


@pytest.mark.parametrize(
    ("delegate_name", "invoke"),
    _originating_command_cases(),
)
@pytest.mark.parametrize("transition", ("pause", "shutdown"))
def test_lifecycle_transition_wins_before_every_originating_command(
    delegate_name,
    invoke,
    transition,
) -> None:
    commands = _command_port()
    controller, execution_core = _running_execution_core(commands)

    if transition == "pause":
        assert controller.request_pause() is True
        expected_state = EngineState.PAUSED
    else:
        assert controller.request_shutdown() is True
        expected_state = EngineState.DRAINING

    outcome = invoke(execution_core)

    assert outcome.admitted is False
    assert outcome.rejection is not None
    assert outcome.rejection.state is expected_state
    assert outcome.rejection.category == INFLIGHT_APPLICATION_COMMAND
    getattr(commands, delegate_name).assert_not_called()
    assert controller.total_inflight() == 0


@pytest.mark.parametrize(
    ("delegate_name", "invoke"),
    _originating_command_cases(),
)
def test_every_originating_command_may_finish_when_admission_wins(
    delegate_name,
    invoke,
) -> None:
    commands = _command_port()
    controller, execution_core = _running_execution_core(commands)
    entered = threading.Event()
    release = threading.Event()
    original = getattr(commands, delegate_name).return_value

    def block(*_args, **_kwargs):
        entered.set()
        assert release.wait(timeout=2.0)
        return original

    getattr(commands, delegate_name).side_effect = block
    captured = {}

    def run_command() -> None:
        try:
            captured["outcome"] = invoke(execution_core)
        except BaseException as exc:  # preserve worker evidence for assertion
            captured["error"] = exc

    worker = threading.Thread(target=run_command)
    worker.start()
    assert entered.wait(timeout=2.0)
    assert controller.inflight_snapshot() == {
        INFLIGHT_APPLICATION_COMMAND: 1
    }

    assert controller.request_pause() is True
    assert controller.state is EngineState.PAUSED
    assert controller.inflight_snapshot() == {
        INFLIGHT_APPLICATION_COMMAND: 1
    }

    release.set()
    worker.join(timeout=2.0)

    assert worker.is_alive() is False
    assert "error" not in captured
    assert captured["outcome"].admitted is True
    assert controller.total_inflight() == 0


def test_shutdown_drain_waits_for_an_admitted_application_command() -> None:
    commands = _command_port()
    controller, execution_core = _running_execution_core(commands)
    entered = threading.Event()
    release = threading.Event()

    def block_create(*_args, **_kwargs):
        entered.set()
        assert release.wait(timeout=2.0)
        return ROOT_CLIENT_ORDER_ID

    commands.create_stealth_order.side_effect = block_create
    request = _originating_command_cases()[0][1]
    command_thread = threading.Thread(
        target=lambda: request(execution_core)
    )
    command_thread.start()
    assert entered.wait(timeout=2.0)

    assert controller.request_shutdown() is True
    drain_result = {}
    drain_thread = threading.Thread(
        target=lambda: drain_result.setdefault(
            "value",
            controller.drain_and_stop(timeout_seconds=2.0),
        )
    )
    drain_thread.start()
    drain_thread.join(timeout=0.05)

    assert drain_thread.is_alive() is True
    assert controller.inflight_snapshot() == {
        INFLIGHT_APPLICATION_COMMAND: 1
    }

    release.set()
    command_thread.join(timeout=2.0)
    drain_thread.join(timeout=2.0)

    assert command_thread.is_alive() is False
    assert drain_thread.is_alive() is False
    assert drain_result["value"].drained_clean is True
    assert controller.state is EngineState.STOPPED
    assert controller.total_inflight() == 0


def test_originating_exception_releases_application_inflight_count() -> None:
    commands = _command_port()
    commands.create_stealth_order.side_effect = ValueError("forced failure")
    controller, execution_core = _running_execution_core(commands)
    invoke = _originating_command_cases()[0][1]

    with pytest.raises(ValueError, match="forced failure"):
        invoke(execution_core)

    assert controller.total_inflight() == 0
