"""Canonical composition root for the Coinbase trading runtime.

Importing this module is passive. ``main()`` is the only supported process
entrypoint and explicitly loads configuration, constructs live adapters,
wires application components, and crosses the reconciliation/readiness gate::

    python -m main
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from typing import Any, Mapping, Optional

from bridges.stealth_order_bridge import StealthOrderBridge
from business.market_metrics import (
    MarketMetricsTracker,
    warm_load_from_market_tick,
)
from business.market_tick_recorder import MarketTickRecorder
from business.public_market_data import PublicMarketDataComponent
from business.stealth_lifecycle_delivery import (
    StealthLifecycleDispatcher,
    StealthLifecycleWakeSignal,
)
from business.stealth_placement_recovery import StealthPlacementRecovery
from configuration import (
    ProductConfiguration,
    RuntimeSettings,
    Subscription,
    build_persisted_product_document,
    load_runtime_settings,
    persist_product_configuration,
)
from core.constants import get_derivatives_per_side_fee
from core.enums import (
    EngineState,
    ExecutionReconciliationReason,
    ProductType,
)
from core.execution_core import ExecutionCore, ExecutionRecoveryBinding
from core.exceptions import CoinbaseAPIError
from core.order_engine import OrderEngine
from core.orderbook import OrderBook
from core.periodic_reconciler import PeriodicReconciler
from core.runtime_controller import RuntimeController, get_runtime_controller
from core.startup_reconciler import (
    ReconciliationOrderStatusReader,
    run_startup_reconciliation,
)
from core.stealth_order_manager import StealthOrderManager
from dashboard_server import (
    DashboardExecutionProjectionSink,
    OperatorWebSocketTransport,
)
from database import order as order_db
from database.execution_persistence import DatabaseOrderPersistenceAdapter
from database.market_data_persistence import (
    DatabaseMarketDataPersistenceAdapter,
)
from external.runtime import (
    build_rest_client,
    build_websocket_client_factory,
    fetch_futures_positions,
    fetch_products,
)
from external.websocket_connection import run_websocket_connection
from integration.order_placement_hooks import (
    get_global_placement_hook_registry,
)
from integration.fill_event_hooks import (
    get_global_fill_event_hook_registry,
)
from integration.websocket_hooks import get_global_hook_registry
from logging_service import set_backend
from order import (
    configure_runtime_dependencies as configure_order_runtime_dependencies,
)
from operator_projection import OperatorProjectionStore
from operator_api.access import OperatorAccessPolicy
from operator_api.static_assets import OperatorStaticAssets


logger = logging.getLogger(__name__)

_TRUE_ENV_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_ENV_VALUES = frozenset({"0", "false", "no", "off"})

_DEFAULT_PROFIT_TARGETS = {
    ProductType.SPOT.value: {"BUY": 0.001, "SELL": 0.001},
    ProductType.FUTURE.value: {"BUY": 0.001, "SELL": 0.001},
    "BIP-20DEC30-CDE": {"BUY": 0.001, "SELL": 0.001},
}


@dataclass(frozen=True)
class ApplicationRuntime:
    """Fully wired resources owned by one invocation of ``main()``."""

    settings: RuntimeSettings
    rest_client: Any
    orderbook: OrderBook
    stealth_manager: StealthOrderManager
    stealth_bridge: StealthOrderBridge
    stealth_placement_recovery: StealthPlacementRecovery
    stealth_lifecycle_delivery: StealthLifecycleDispatcher
    execution_core: ExecutionCore
    reconciliation_order_status_reader: ReconciliationOrderStatusReader
    operator_projection: OperatorProjectionStore
    operator_transport: OperatorWebSocketTransport
    engine: OrderEngine
    public_market_data: PublicMarketDataComponent
    controller: RuntimeController


def _read_strict_boolean_env(
    name: str,
    *,
    default: bool,
    environ: Optional[Mapping[str, str]] = None,
) -> bool:
    """Read one boolean environment variable with an explicit safe default."""

    source = os.environ if environ is None else environ
    configured_value = source.get(name)
    if configured_value is None or not configured_value.strip():
        return default

    raw_value = configured_value.strip().lower()
    if raw_value in _TRUE_ENV_VALUES:
        return True
    if raw_value in _FALSE_ENV_VALUES:
        return False
    raise RuntimeError(
        f"{name} must be unset/empty or one of "
        f"{sorted(_TRUE_ENV_VALUES | _FALSE_ENV_VALUES)}, got {raw_value!r}"
    )


def _raise_if_startup_is_stopping(controller: Any, stage: str) -> None:
    """Prevent a completed blocking stage from reviving a shutdown startup."""

    if controller.is_stopping():
        raise RuntimeError(
            f"Startup aborted during {stage}: engine state is "
            f"{controller.state.value}"
        )


def _mandatory_fee_offsets(
    products: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, float]]:
    """Build the legacy round-trip fixed-fee price offsets once."""

    offsets: dict[str, dict[str, float]] = {}
    for product_id, product in products.items():
        product_type = str(product.get("product_type") or "").upper()
        if product_type == ProductType.FUTURE.value:
            details = product.get("future_product_details")
            contract_size = (
                details.get("contract_size", 1)
                if isinstance(details, Mapping)
                else 1
            )
            try:
                normalized_contract_size = float(contract_size)
            except (TypeError, ValueError):
                normalized_contract_size = 1.0
            if normalized_contract_size <= 0:
                normalized_contract_size = 1.0
            fee = (
                2.0 * get_derivatives_per_side_fee(product_id)
            ) / normalized_contract_size
        else:
            fee = 0.0
        offsets[product_id] = {"mandatory_fee_per_contract": fee}
    return offsets


def _load_startup_products(
    rest_client: Any,
    product_configuration: ProductConfiguration,
) -> dict[str, dict[str, Any]]:
    """Prefer one live catalog fetch and fail over to the cached snapshot."""

    try:
        products = fetch_products(
            rest_client,
            product_configuration.catalog_product_ids,
        )
        if not products:
            raise RuntimeError("Coinbase returned an empty product catalog")
    except Exception as exc:
        if isinstance(exc, CoinbaseAPIError) and exc.status_code == 404:
            raise RuntimeError(
                "Coinbase reported a configured product as missing"
            ) from exc
        products = product_configuration.local_products()
        logger.warning(
            "Coinbase product refresh unavailable during startup; using "
            "cached products.json metadata (%s)",
            type(exc).__name__,
        )
        _require_configured_products(products, product_configuration)
        return products

    _require_configured_products(products, product_configuration)
    try:
        persist_product_configuration(
            products,
            spot_product_ids=product_configuration.spot_product_ids,
            derivatives_product_ids=(
                product_configuration.derivatives_product_ids
            ),
            ticker_to_trading=product_configuration.ticker_to_trading,
            default_spot_product_id=(
                product_configuration.default_spot_product_id
            ),
            path=product_configuration.path,
        )
    except Exception:
        # The live in-memory catalog remains usable; persistence is a cache.
        logger.warning(
            "Live product catalog loaded but products.json persistence failed",
            exc_info=True,
        )
    return products


def _require_configured_products(
    products: Mapping[str, Mapping[str, Any]],
    product_configuration: ProductConfiguration,
) -> None:
    """Fail closed when a required source or execution product is unusable."""

    required = product_configuration.catalog_product_ids
    missing = [product_id for product_id in required if product_id not in products]
    disabled = [
        product_id
        for product_id in required
        if product_id in products
        and products[product_id].get("trading_disabled") is not False
    ]
    if not missing and not disabled:
        return

    details = []
    if missing:
        details.append("missing=" + ",".join(missing))
    if disabled:
        details.append("disabled_or_unknown=" + ",".join(disabled))
    raise RuntimeError(
        "Configured product topology is unavailable; " + "; ".join(details)
    )


def _load_startup_positions(rest_client: Any) -> dict[str, dict[str, Any]]:
    """Load futures positions without making catalog startup unavailable."""

    try:
        return fetch_futures_positions(rest_client)
    except Exception as exc:
        logger.error(
            "Coinbase futures positions unavailable during startup; starting "
            "with an empty position snapshot (%s)",
            type(exc).__name__,
        )
        return {}


def build_application_runtime(settings: RuntimeSettings) -> ApplicationRuntime:
    """Construct and wire every live application resource explicitly."""

    rest_client = build_rest_client(settings.api_key, settings.api_secret)
    websocket_client_factory = build_websocket_client_factory(
        settings.api_key,
        settings.api_secret,
    )
    stealth_lifecycle_wake_signal = StealthLifecycleWakeSignal()
    execution_persistence = DatabaseOrderPersistenceAdapter(
        order_db.DB_CLIENT,
        lifecycle_wake_notifier=stealth_lifecycle_wake_signal,
    )
    market_data_persistence = DatabaseMarketDataPersistenceAdapter(
        order_db.DB_CLIENT
    )
    market_metrics_tracker = MarketMetricsTracker()
    market_tick_recorder = MarketTickRecorder(market_data_persistence)
    subscription = Subscription.from_products(settings.products)
    products = _load_startup_products(rest_client, settings.products)
    positions = _load_startup_positions(rest_client)
    orderbook = OrderBook(
        products=products,
        profit=_DEFAULT_PROFIT_TARGETS,
        mandatory_fee_per_contract=_mandatory_fee_offsets(products),
        should_replace={"FILLED": True, "CANCELLED": True},
        positions={ProductType.FUTURE.value: positions},
        ticker_to_trading=settings.products.ticker_to_trading,
    )

    websocket_hooks = get_global_hook_registry()
    fill_event_hooks = get_global_fill_event_hook_registry()
    placement_hooks = get_global_placement_hook_registry()
    stealth_manager = StealthOrderManager(
        stealth_order_persistence=execution_persistence,
        stealth_parent_persistence=execution_persistence,
        stealth_placement_persistence=execution_persistence,
        terminal_follow_up_persistence=execution_persistence,
        order_placement_hooks=placement_hooks,
        rest_client=rest_client,
        product_metadata_reader=orderbook.get_product_metadata,
    )
    stealth_bridge = StealthOrderBridge(
        stealth_manager,
        None,
        rest_client=rest_client,
        trading_product_resolver=orderbook.get_trading_product_id,
        span_parent_order_reader=execution_persistence,
    )
    stealth_placement_recovery = StealthPlacementRecovery(
        persistence=execution_persistence,
        rest_client=rest_client,
    )
    stealth_lifecycle_delivery = StealthLifecycleDispatcher(
        persistence=execution_persistence,
        wake_signal=stealth_lifecycle_wake_signal,
    )
    controller = get_runtime_controller()
    execution_recovery = ExecutionRecoveryBinding()
    execution_core = ExecutionCore(
        runtime_controller=controller,
        stealth_commands=stealth_bridge,
        stealth_queries=stealth_bridge,
        stealth_lifecycle_delivery=stealth_lifecycle_delivery,
        execution_recovery=execution_recovery,
        execution_product_ids=settings.products.product_ids,
    )
    product_document = build_persisted_product_document(
        products,
        spot_product_ids=settings.products.spot_product_ids,
        derivatives_product_ids=settings.products.derivatives_product_ids,
        ticker_to_trading=settings.products.ticker_to_trading,
        default_spot_product_id=settings.products.default_spot_product_id,
    )
    execution_product_ids = settings.products.product_ids
    operator_projection = OperatorProjectionStore(
        stealth_reader=execution_core,
        product_catalog={
            "derivatives": product_document["derivatives"],
            "spot": product_document["spot"],
            "default_spot_product_id": product_document[
                "default_spot_product_id"
            ],
            "metadata": {
                product_id: product_document["metadata"][product_id]
                for product_id in execution_product_ids
            },
        },
        market_metrics_reader=market_metrics_tracker,
    )
    operator_access_policy = OperatorAccessPolicy(
        allowed_tailscale_logins=(
            settings.operator_allowed_tailscale_logins
        ),
        allowed_origins=settings.operator_allowed_origins,
        internal_health_token=(
            settings.operator_internal_health_token
        ),
    )
    static_assets = OperatorStaticAssets(
        access_policy=operator_access_policy,
    )
    operator_transport = OperatorWebSocketTransport(
        execution_core=execution_core,
        operator_projection=operator_projection,
        static_assets=static_assets,
        access_policy=operator_access_policy,
        host=settings.dashboard_host,
        port=settings.dashboard_port,
        state_publish_interval_seconds=(
            settings.dashboard_state_publish_interval_seconds
        ),
    )
    projection_sink = DashboardExecutionProjectionSink(operator_transport)
    engine = OrderEngine(
        orderbook=orderbook,
        parent_persistence=execution_persistence,
        execution_reconciliation_persistence=execution_persistence,
        hotpoint_persistence=execution_persistence,
        event_stream_persistence=execution_persistence,
        cancelled_move_persistence=execution_persistence,
        terminal_follow_up_persistence=execution_persistence,
        private_websocket_client_builder=(
            websocket_client_factory.create_private
        ),
        websocket_connection_runner=run_websocket_connection,
        product_ids=subscription.private_product_ids,
        private_channels=subscription.private_channels,
        order_post_only=settings.order_post_only,
        stealth_order_bridge=stealth_bridge,
        websocket_hooks=websocket_hooks,
        fill_event_hooks=fill_event_hooks,
        order_placement_hooks=placement_hooks,
        projection_sink=projection_sink,
        rest_client=rest_client,
        futures_positions_reader=lambda: fetch_futures_positions(rest_client),
    )
    execution_recovery.bind(engine)
    public_market_data = PublicMarketDataComponent(
        product_ids=subscription.public_product_ids,
        public_channels=subscription.public_channels,
        websocket_client_builder=websocket_client_factory.create_public,
        websocket_connection_runner=run_websocket_connection,
        strategy_sink=stealth_bridge,
        projection_sink=projection_sink,
        trading_product_resolver=orderbook.get_trading_product_id,
        volume_signal_writer=engine.fee_manager.update_volume_signal,
        market_tick_recorder=market_tick_recorder,
        market_metrics_tracker=market_metrics_tracker,
        market_metrics_warm_loader=lambda: warm_load_from_market_tick(
            market_metrics_tracker,
            market_data_persistence,
        ),
    )
    stealth_bridge.order_engine = engine
    stealth_manager.profit_validator = engine.profit_validator

    configure_order_runtime_dependencies(
        execution_core=execution_core,
        product_metadata_reader=orderbook.get_product_metadata,
    )

    return ApplicationRuntime(
        settings=settings,
        rest_client=rest_client,
        orderbook=orderbook,
        stealth_manager=stealth_manager,
        stealth_bridge=stealth_bridge,
        stealth_placement_recovery=stealth_placement_recovery,
        stealth_lifecycle_delivery=stealth_lifecycle_delivery,
        execution_core=execution_core,
        reconciliation_order_status_reader=execution_persistence,
        operator_projection=operator_projection,
        operator_transport=operator_transport,
        engine=engine,
        public_market_data=public_market_data,
        controller=controller,
    )


def _run_reconciled_engine(
    *,
    stealth_bridge: StealthOrderBridge,
    controller: Any,
    engine: OrderEngine,
    public_market_data: PublicMarketDataComponent,
    rest_client: Any,
    reconciliation_order_status_reader: ReconciliationOrderStatusReader,
) -> None:
    """Cross the startup safety barrier, then run the engine."""

    report = run_startup_reconciliation(
        rest_client=rest_client,
        order_status_reader=reconciliation_order_status_reader,
        fail_on_drift=False,
    )
    if report is None:
        raise RuntimeError(
            "Startup reconciliation could not verify exchange/local state"
        )

    exchange_open_client_order_ids = sorted({
        *report.in_sync,
        *report.unknown_to_local,
        *report.open_on_exchange_terminal_locally,
    })
    engine.reconcile_authoritative_execution_startup(
        exchange_open_client_order_ids
    )

    _raise_if_startup_is_stopping(controller, "startup reconciliation")
    stealth_bridge.activate_decisions()
    _raise_if_startup_is_stopping(controller, "stealth decision activation")

    def _route_periodic_drift(periodic_report) -> None:
        drift_work = (
            (
                periodic_report.closed_on_exchange_open_locally,
                ExecutionReconciliationReason.STARTUP_CLOSED,
            ),
            (
                periodic_report.open_on_exchange_terminal_locally,
                ExecutionReconciliationReason.OPEN_STATUS_CONTRADICTION,
            ),
        )
        for client_order_ids, reason in drift_work:
            for client_order_id in client_order_ids:
                if engine.request_authoritative_execution(
                    client_order_id,
                    reason=reason,
                ):
                    continue
                controller.request_pause()

    periodic_reconciler = PeriodicReconciler(
        rest_client=rest_client,
        order_status_reader=reconciliation_order_status_reader,
        on_report=_route_periodic_drift,
    )
    if not controller.start_startup_component(
        "periodic_reconciler",
        periodic_reconciler.start,
        periodic_reconciler.stop,
    ):
        raise RuntimeError(
            "Periodic reconciliation startup refused in engine state "
            f"{controller.state.value}"
        )

    _raise_if_startup_is_stopping(controller, "periodic reconciliation startup")

    def _publish_startup_readiness() -> None:
        public_market_data.start()
        if controller.complete_startup():
            return
        raise RuntimeError(
            "Startup readiness publication refused in engine state "
            f"{controller.state.value}"
        )

    engine.run_forever(
        on_background_threads_started=_publish_startup_readiness,
    )


def _install_shutdown_signal_handlers(controller: Any) -> None:
    """Install bounded graceful-shutdown handlers for this controller."""

    import signal as _signal

    def _shutdown_signal_handler(signum, _frame):
        controller.request_shutdown_from_signal()
        signame = (
            _signal.Signals(signum).name
            if signum in _signal.Signals.__members__.values()
            else str(signum)
        )
        logger.warning("Received %s; initiating graceful shutdown", signame)
        from threading import Thread as _Thread

        _Thread(
            target=controller.drain_and_stop,
            kwargs={"timeout_seconds": 30.0},
            daemon=False,
            name="signal-shutdown-drain",
        ).start()

    for signal_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        candidate = getattr(_signal, signal_name, None)
        if candidate is None:
            continue
        try:
            _signal.signal(candidate, _shutdown_signal_handler)
        except (ValueError, OSError) as exc:
            logger.debug("Could not install handler for %s: %s", signal_name, exc)


def _run_application(
    *,
    start_paused: bool,
    stealth_bridge: StealthOrderBridge,
    stealth_placement_recovery: StealthPlacementRecovery,
    stealth_lifecycle_delivery: StealthLifecycleDispatcher,
    controller: Any,
    engine: OrderEngine,
    public_market_data: PublicMarketDataComponent,
    rest_client: Any,
    reconciliation_order_status_reader: ReconciliationOrderStatusReader,
    operator_transport: OperatorWebSocketTransport,
) -> None:
    """Own the startup barrier from passive hydration to readiness."""

    if controller.state is not EngineState.STARTING:
        raise RuntimeError(
            "Application startup requires a fresh STARTING runtime controller; "
            f"found {controller.state.value}"
        )

    if start_paused and not controller.request_pause():
        raise RuntimeError("Could not latch ENGINE_START_PAUSED during startup")

    controller.register_stop_hook(
        "order_engine_quiesce",
        engine.prepare_for_global_drain,
    )
    controller.register_stop_hook(
        "public_market_data",
        public_market_data.stop,
    )
    controller.register_stop_hook("stealth_bridge", stealth_bridge.stop)
    controller.register_stop_hook("order_engine", engine.stop)

    try:
        _install_shutdown_signal_handlers(controller)
        stealth_placement_recovery.recover_startup()
        _raise_if_startup_is_stopping(
            controller,
            "stealth placement-attempt recovery",
        )
        if not controller.start_startup_component(
            "stealth_lifecycle_delivery",
            stealth_lifecycle_delivery.start,
            stealth_lifecycle_delivery.stop,
        ):
            raise RuntimeError(
                "Stealth lifecycle delivery startup refused in engine state "
                f"{controller.state.value}"
            )
        _raise_if_startup_is_stopping(
            controller,
            "stealth lifecycle delivery",
        )
        stealth_bridge.start()
        _raise_if_startup_is_stopping(controller, "stealth bridge hydration")

        operator_transport.start()
        _run_reconciled_engine(
            stealth_bridge=stealth_bridge,
            controller=controller,
            engine=engine,
            public_market_data=public_market_data,
            rest_client=rest_client,
            reconciliation_order_status_reader=(
                reconciliation_order_status_reader
            ),
        )
    finally:
        try:
            # A normal ``run_forever`` return means its blocking engine owner
            # has stopped. Join an already-running administrative drain or
            # initiate the same canonical drain if the loop exited unexpectedly.
            controller.drain_and_stop(timeout_seconds=30.0)
        finally:
            # Operator ingress remains available for wind-down commands through
            # DRAINING and closes only after the controller publishes STOPPED.
            operator_transport.stop()


def main(*, environ: Optional[Mapping[str, str]] = None) -> None:
    """Load settings, compose one runtime, and run it until shutdown."""

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    source = os.environ if environ is None else environ
    settings = load_runtime_settings(environ=source)
    runtime = build_application_runtime(settings)
    set_backend(runtime.operator_transport.publish_log_entry)

    _run_application(
        start_paused=_read_strict_boolean_env(
            "ENGINE_START_PAUSED",
            default=True,
            environ=source,
        ),
        stealth_bridge=runtime.stealth_bridge,
        stealth_placement_recovery=runtime.stealth_placement_recovery,
        stealth_lifecycle_delivery=runtime.stealth_lifecycle_delivery,
        controller=runtime.controller,
        engine=runtime.engine,
        public_market_data=runtime.public_market_data,
        rest_client=runtime.rest_client,
        reconciliation_order_status_reader=(
            runtime.reconciliation_order_status_reader
        ),
        operator_transport=runtime.operator_transport,
    )


if __name__ == "__main__":
    main()
