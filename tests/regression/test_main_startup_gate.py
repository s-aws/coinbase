"""Fail-closed startup ordering for stealth decision activation."""

import threading
from queue import Queue

from unittest.mock import Mock, call, patch

import pytest

import main
import core.order_engine as order_engine_module
from business.public_market_data import PublicMarketDataComponent
from core import startup_reconciler
from core.enums import (
    EngineState,
    ExecutionReconciliationReason,
    UserFeedPhase,
)
from core.exceptions import WebSocketConnectionError
from core.runtime_controller import RuntimeController
from external.websocket_connection import run_websocket_connection


pytestmark = pytest.mark.regression


TEST_REST_CLIENT = object()


class _OrderStatusReader:
    def __init__(self, statuses=None, error=None):
        self.statuses = dict(statuses or {})
        self.error = error
        self.calls = 0

    def list_reconciliation_order_statuses(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return dict(self.statuses)


TEST_ORDER_STATUS_READER = _OrderStatusReader()


def _bare_order_engine() -> main.OrderEngine:
    """Build only the lifecycle surface needed by deterministic race tests."""

    engine = object.__new__(main.OrderEngine)
    engine._lifecycle_lock = threading.RLock()
    engine._startup_claimed = False
    engine._background_threads_started = False
    engine._stop_cleanup_lock = threading.Lock()
    engine._shutdown_event = threading.Event()
    engine._worker_queue_poll_seconds = 0.01
    engine._hotpoint_decay_sweeper = None
    engine.execution_reconciler = Mock(name="execution_reconciler")
    engine.event_executor = Mock(name="event_executor")
    engine.fee_manager = None
    engine.projection_sink = Mock(name="projection_sink")
    engine.product_ids = ()
    engine.private_channels = ()
    engine._private_websocket_client_builder = Mock(
        name="private_websocket_client_builder"
    )
    engine._websocket_connection_runner = Mock(
        name="websocket_connection_runner"
    )
    return engine


def _actors():
    bridge = Mock(name="bridge")
    controller = Mock(name="controller")
    controller.state = EngineState.STARTING
    controller.is_stopping.return_value = False
    controller.complete_startup.return_value = True
    controller.start_startup_component.side_effect = (
        lambda _name, start, _stop: (start(), True)[1]
    )
    engine = Mock(name="engine")
    public_market_data = Mock(name="public_market_data")
    return bridge, controller, engine, public_market_data


def _reconciliation_report():
    return startup_reconciler.ReconciliationReport()


def test_unavailable_reconciliation_result_blocks_activation_and_engine(
    monkeypatch,
) -> None:
    bridge, controller, engine, public_market_data = _actors()
    periodic_factory = Mock(name="PeriodicReconciler")
    monkeypatch.setattr(main, "run_startup_reconciliation", Mock(return_value=None))
    monkeypatch.setattr(main, "PeriodicReconciler", periodic_factory)

    with pytest.raises(RuntimeError, match="could not verify"):
        main._run_reconciled_engine(
            stealth_bridge=bridge,
            controller=controller,
            engine=engine,
            public_market_data=public_market_data,
            rest_client=TEST_REST_CLIENT,
            reconciliation_order_status_reader=TEST_ORDER_STATUS_READER,
        )

    bridge.activate_decisions.assert_not_called()
    periodic_factory.assert_not_called()
    engine.run_forever.assert_not_called()
    controller.complete_startup.assert_not_called()


def test_reconciliation_exception_blocks_activation_and_engine(monkeypatch) -> None:
    bridge, controller, engine, public_market_data = _actors()
    reconcile = Mock(side_effect=RuntimeError("REST unavailable"))
    periodic_factory = Mock(name="PeriodicReconciler")
    monkeypatch.setattr(main, "run_startup_reconciliation", reconcile)
    monkeypatch.setattr(main, "PeriodicReconciler", periodic_factory)

    with pytest.raises(RuntimeError, match="REST unavailable"):
        main._run_reconciled_engine(
            stealth_bridge=bridge,
            controller=controller,
            engine=engine,
            public_market_data=public_market_data,
            rest_client=TEST_REST_CLIENT,
            reconciliation_order_status_reader=TEST_ORDER_STATUS_READER,
        )

    bridge.activate_decisions.assert_not_called()
    periodic_factory.assert_not_called()
    engine.run_forever.assert_not_called()
    controller.complete_startup.assert_not_called()


def test_activation_failure_blocks_periodic_reconciler_and_engine(monkeypatch) -> None:
    bridge, controller, engine, public_market_data = _actors()
    bridge.activate_decisions.side_effect = RuntimeError("scheduler failed")
    periodic_factory = Mock(name="PeriodicReconciler")
    monkeypatch.setattr(
        main,
        "run_startup_reconciliation",
        Mock(return_value=_reconciliation_report()),
    )
    monkeypatch.setattr(main, "PeriodicReconciler", periodic_factory)

    with pytest.raises(RuntimeError, match="scheduler failed"):
        main._run_reconciled_engine(
            stealth_bridge=bridge,
            controller=controller,
            engine=engine,
            public_market_data=public_market_data,
            rest_client=TEST_REST_CLIENT,
            reconciliation_order_status_reader=TEST_ORDER_STATUS_READER,
        )

    periodic_factory.assert_not_called()
    engine.run_forever.assert_not_called()
    controller.complete_startup.assert_not_called()


def test_successful_startup_crosses_each_gate_in_order(monkeypatch) -> None:
    events = []
    bridge, controller, engine, public_market_data = _actors()
    startup_reconciliation = Mock(
        side_effect=lambda **_kwargs: (
            events.append("reconcile") or _reconciliation_report()
        )
    )
    periodic_reconciler = Mock(name="periodic_reconciler")
    periodic_factory = Mock(
        name="PeriodicReconciler",
        return_value=periodic_reconciler,
    )
    monkeypatch.setattr(
        main,
        "run_startup_reconciliation",
        startup_reconciliation,
    )
    monkeypatch.setattr(main, "PeriodicReconciler", periodic_factory)
    bridge.activate_decisions.side_effect = lambda: events.append("activate")
    engine.reconcile_authoritative_execution_startup.side_effect = (
        lambda _open_ids: events.append("authoritative_execution")
    )
    def start_startup_component(_name, start, _stop):
        events.append("register_periodic_stop")
        start()
        return True

    controller.start_startup_component.side_effect = start_startup_component
    periodic_reconciler.start.side_effect = lambda: events.append("periodic_start")
    controller.complete_startup.side_effect = (
        lambda: events.append("complete_startup") or True
    )
    public_market_data.start.side_effect = (
        lambda: events.append("public_market_data_started")
    )

    def run_forever(*, on_background_threads_started):
        events.append("background_threads_started")
        on_background_threads_started()
        events.append("engine_wait")

    engine.run_forever.side_effect = run_forever

    main._run_reconciled_engine(
        stealth_bridge=bridge,
        controller=controller,
        engine=engine,
        public_market_data=public_market_data,
        rest_client=TEST_REST_CLIENT,
        reconciliation_order_status_reader=TEST_ORDER_STATUS_READER,
    )

    assert events == [
        "reconcile",
        "authoritative_execution",
        "activate",
        "register_periodic_stop",
        "periodic_start",
        "background_threads_started",
        "public_market_data_started",
        "complete_startup",
        "engine_wait",
    ]
    periodic_factory.assert_called_once()
    startup_reconciliation.assert_called_once_with(
        rest_client=TEST_REST_CLIENT,
        order_status_reader=TEST_ORDER_STATUS_READER,
        fail_on_drift=False,
    )
    assert periodic_factory.call_args.kwargs["rest_client"] is TEST_REST_CLIENT
    assert (
        periodic_factory.call_args.kwargs["order_status_reader"]
        is TEST_ORDER_STATUS_READER
    )
    assert callable(periodic_factory.call_args.kwargs["on_report"])
    route_periodic_drift = periodic_factory.call_args.kwargs["on_report"]
    engine.request_authoritative_execution.reset_mock()
    route_periodic_drift(
        startup_reconciler.ReconciliationReport(
            closed_on_exchange_open_locally=["closed-local"],
            open_on_exchange_terminal_locally=["open-terminal-local"],
        )
    )
    assert engine.request_authoritative_execution.call_args_list == [
        call(
            "closed-local",
            reason=ExecutionReconciliationReason.STARTUP_CLOSED,
        ),
        call(
            "open-terminal-local",
            reason=(
                ExecutionReconciliationReason.OPEN_STATUS_CONTRADICTION
            ),
        ),
    ]
    controller.start_startup_component.assert_called_once_with(
        "periodic_reconciler",
        periodic_reconciler.start,
        periodic_reconciler.stop,
    )


@pytest.mark.parametrize(
    ("start_paused", "expected_state"),
    (
        (False, EngineState.RUNNING),
        (True, EngineState.PAUSED),
    ),
)
def test_application_exposes_dashboard_only_inside_starting_barrier(
    monkeypatch,
    start_paused,
    expected_state,
) -> None:
    events = []
    controller = RuntimeController()
    bridge = Mock(name="bridge")
    engine = Mock(name="engine")
    public_market_data = Mock(name="public_market_data")
    operator_transport = Mock(name="operator_transport")
    placement_recovery = Mock(name="placement_recovery")
    lifecycle_delivery = Mock(name="lifecycle_delivery")
    periodic = Mock(name="periodic")

    bridge.start.side_effect = lambda: events.append("bridge_hydrated")
    placement_recovery.recover_startup.side_effect = lambda: events.append(
        "placement_attempts_recovered"
    )
    lifecycle_delivery.start.side_effect = lambda: events.append(
        "lifecycle_delivery_started"
    )
    bridge.activate_decisions.side_effect = lambda: events.append("decisions_active")
    periodic.start.side_effect = lambda: events.append("periodic_started")
    monkeypatch.setattr(
        main,
        "_install_shutdown_signal_handlers",
        lambda _controller: events.append("signals_installed"),
    )

    def start_dashboard():
        assert controller.state is EngineState.STARTING
        assert controller.is_admitting() is False
        events.append("dashboard_exposed")

    def reconcile(**_kwargs):
        assert controller.state is EngineState.STARTING
        events.append("reconciled")
        return _reconciliation_report()

    def run_forever(*, on_background_threads_started):
        assert controller.state is EngineState.STARTING
        events.append("background_threads_started")
        on_background_threads_started()
        events.append(f"ready_{controller.state.value}")

    operator_transport.start.side_effect = start_dashboard
    operator_transport.stop.side_effect = lambda: (
        events.append("dashboard_stopped")
        if controller.state is EngineState.STOPPED
        else pytest.fail("operator transport stopped before runtime STOPPED")
    )
    monkeypatch.setattr(main, "run_startup_reconciliation", reconcile)
    monkeypatch.setattr(main, "PeriodicReconciler", Mock(return_value=periodic))
    engine.run_forever.side_effect = run_forever
    engine.reconcile_authoritative_execution_startup.side_effect = (
        lambda _open_ids: events.append("authoritative_execution")
    )
    public_market_data.start.side_effect = (
        lambda: events.append("public_market_data_started")
    )

    main._run_application(
        start_paused=start_paused,
        stealth_bridge=bridge,
        stealth_placement_recovery=placement_recovery,
        stealth_lifecycle_delivery=lifecycle_delivery,
        controller=controller,
        engine=engine,
        public_market_data=public_market_data,
        rest_client=TEST_REST_CLIENT,
        reconciliation_order_status_reader=TEST_ORDER_STATUS_READER,
        operator_transport=operator_transport,
    )

    assert events == [
        "signals_installed",
        "placement_attempts_recovered",
        "lifecycle_delivery_started",
        "bridge_hydrated",
        "dashboard_exposed",
        "reconciled",
        "authoritative_execution",
        "decisions_active",
        "periodic_started",
        "background_threads_started",
        "public_market_data_started",
        f"ready_{expected_state.value}",
        "dashboard_stopped",
    ]
    assert controller.state is EngineState.STOPPED
    assert controller.is_admitting() is False
    operator_transport.stop.assert_called_once_with()


def test_signal_intent_closes_admission_before_drain_thread_runs(
    monkeypatch,
) -> None:
    import signal

    controller = RuntimeController()
    registered_handlers = {}
    dormant_thread = Mock(name="dormant_drain_thread")

    def register(signum, handler):
        registered_handlers[signum] = handler

    monkeypatch.setattr(signal, "signal", register)
    monkeypatch.setattr(threading, "Thread", Mock(return_value=dormant_thread))
    main._install_shutdown_signal_handlers(controller)

    registered_handlers[signal.SIGINT](signal.SIGINT, None)

    dormant_thread.start.assert_called_once_with()
    assert controller.state is EngineState.DRAINING
    assert controller.is_stopping() is True
    assert controller.is_admitting() is False
    assert controller.complete_startup() is False
    assert controller.state is EngineState.DRAINING


def test_admin_pause_during_reconciliation_survives_readiness(monkeypatch) -> None:
    controller = RuntimeController()
    bridge = Mock(name="bridge")
    engine = Mock(name="engine")
    public_market_data = Mock(name="public_market_data")
    operator_transport = Mock(name="operator_transport")

    monkeypatch.setattr(main, "_install_shutdown_signal_handlers", Mock())
    monkeypatch.setattr(
        main,
        "run_startup_reconciliation",
        lambda **_kwargs: (
            controller.request_pause() and _reconciliation_report()
        ),
    )
    monkeypatch.setattr(main, "PeriodicReconciler", Mock(return_value=Mock()))
    engine.run_forever.side_effect = (
        lambda *, on_background_threads_started: on_background_threads_started()
    )

    main._run_application(
        start_paused=False,
        stealth_bridge=bridge,
        stealth_placement_recovery=Mock(name="placement_recovery"),
        stealth_lifecycle_delivery=Mock(name="lifecycle_delivery"),
        controller=controller,
        engine=engine,
        public_market_data=public_market_data,
        rest_client=TEST_REST_CLIENT,
        reconciliation_order_status_reader=TEST_ORDER_STATUS_READER,
        operator_transport=operator_transport,
    )

    assert controller.state is EngineState.STOPPED
    assert controller.is_admitting() is False
    operator_transport.stop.assert_called_once_with()


def test_startup_failure_drains_every_started_component(monkeypatch) -> None:
    controller = RuntimeController()
    bridge = Mock(name="bridge")
    engine = Mock(name="engine")
    public_market_data = Mock(name="public_market_data")
    operator_transport = Mock(name="operator_transport")
    stop_order = []
    engine.prepare_for_global_drain.side_effect = (
        lambda: stop_order.append("engine_quiesce")
    )
    public_market_data.stop.side_effect = (
        lambda: stop_order.append("public_market_data")
    )
    bridge.stop.side_effect = lambda: stop_order.append("stealth_bridge")
    engine.stop.side_effect = lambda: stop_order.append("order_engine")

    monkeypatch.setattr(main, "_install_shutdown_signal_handlers", Mock())
    monkeypatch.setattr(
        main,
        "run_startup_reconciliation",
        Mock(side_effect=RuntimeError("REST unavailable")),
    )

    with pytest.raises(RuntimeError, match="REST unavailable"):
        main._run_application(
            start_paused=False,
            stealth_bridge=bridge,
            stealth_placement_recovery=Mock(name="placement_recovery"),
            stealth_lifecycle_delivery=Mock(name="lifecycle_delivery"),
            controller=controller,
            engine=engine,
            public_market_data=public_market_data,
            rest_client=TEST_REST_CLIENT,
            reconciliation_order_status_reader=TEST_ORDER_STATUS_READER,
            operator_transport=operator_transport,
        )

    assert controller.state is EngineState.STOPPED
    public_market_data.stop.assert_called_once_with()
    bridge.stop.assert_called_once_with()
    engine.stop.assert_called_once_with()
    assert stop_order == [
        "engine_quiesce",
        "public_market_data",
        "stealth_bridge",
        "order_engine",
    ]
    operator_transport.start.assert_called_once_with()
    operator_transport.stop.assert_called_once_with()
    bridge.activate_decisions.assert_not_called()
    engine.run_forever.assert_not_called()


def test_hydration_failure_never_exposes_dashboard_or_later_stages(
    monkeypatch,
) -> None:
    controller = RuntimeController()
    bridge = Mock(name="bridge")
    engine = Mock(name="engine")
    public_market_data = Mock(name="public_market_data")
    operator_transport = Mock(name="operator_transport")
    bridge.start.side_effect = RuntimeError("hydration failed")
    reconcile = Mock(name="run_startup_reconciliation")
    periodic_factory = Mock(name="PeriodicReconciler")

    monkeypatch.setattr(main, "_install_shutdown_signal_handlers", Mock())
    monkeypatch.setattr(main, "run_startup_reconciliation", reconcile)
    monkeypatch.setattr(main, "PeriodicReconciler", periodic_factory)

    with pytest.raises(RuntimeError, match="hydration failed"):
        main._run_application(
            start_paused=False,
            stealth_bridge=bridge,
            stealth_placement_recovery=Mock(name="placement_recovery"),
            stealth_lifecycle_delivery=Mock(name="lifecycle_delivery"),
            controller=controller,
            engine=engine,
            public_market_data=public_market_data,
            rest_client=TEST_REST_CLIENT,
            reconciliation_order_status_reader=TEST_ORDER_STATUS_READER,
            operator_transport=operator_transport,
        )

    assert controller.state is EngineState.STOPPED
    operator_transport.start.assert_not_called()
    operator_transport.stop.assert_called_once_with()
    reconcile.assert_not_called()
    bridge.activate_decisions.assert_not_called()
    periodic_factory.assert_not_called()
    engine.run_forever.assert_not_called()
    public_market_data.stop.assert_called_once_with()
    bridge.stop.assert_called_once_with()
    engine.stop.assert_called_once_with()


def test_background_thread_start_failure_never_publishes_readiness(
    monkeypatch,
) -> None:
    controller = RuntimeController()
    bridge = Mock(name="bridge")
    engine = Mock(name="engine")
    public_market_data = Mock(name="public_market_data")
    operator_transport = Mock(name="operator_transport")
    periodic = Mock(name="periodic")

    monkeypatch.setattr(main, "_install_shutdown_signal_handlers", Mock())
    monkeypatch.setattr(
        main,
        "run_startup_reconciliation",
        Mock(return_value=_reconciliation_report()),
    )
    monkeypatch.setattr(main, "PeriodicReconciler", Mock(return_value=periodic))
    engine.run_forever.side_effect = RuntimeError("worker start failed")

    with pytest.raises(RuntimeError, match="worker start failed"):
        main._run_application(
            start_paused=False,
            stealth_bridge=bridge,
            stealth_placement_recovery=Mock(name="placement_recovery"),
            stealth_lifecycle_delivery=Mock(name="lifecycle_delivery"),
            controller=controller,
            engine=engine,
            public_market_data=public_market_data,
            rest_client=TEST_REST_CLIENT,
            reconciliation_order_status_reader=TEST_ORDER_STATUS_READER,
            operator_transport=operator_transport,
        )

    assert controller.state is EngineState.STOPPED
    public_market_data.stop.assert_called_once_with()
    bridge.stop.assert_called_once_with()
    engine.stop.assert_called_once_with()
    periodic.stop.assert_called_once_with()
    operator_transport.stop.assert_called_once_with()


def test_shutdown_before_worker_readiness_cannot_reopen_admission(
    monkeypatch,
) -> None:
    controller = RuntimeController()
    bridge = Mock(name="bridge")
    engine = Mock(name="engine")
    public_market_data = Mock(name="public_market_data")
    monkeypatch.setattr(
        main,
        "run_startup_reconciliation",
        Mock(return_value=_reconciliation_report()),
    )
    monkeypatch.setattr(main, "PeriodicReconciler", Mock(return_value=Mock()))

    def run_forever(*, on_background_threads_started):
        controller.request_shutdown()
        try:
            on_background_threads_started()
        except Exception:
            engine.stop()
            raise

    engine.run_forever.side_effect = run_forever

    with pytest.raises(RuntimeError, match="readiness publication refused"):
        main._run_reconciled_engine(
            stealth_bridge=bridge,
            controller=controller,
            engine=engine,
            public_market_data=public_market_data,
            rest_client=TEST_REST_CLIENT,
            reconciliation_order_status_reader=TEST_ORDER_STATUS_READER,
        )

    assert controller.state is EngineState.DRAINING
    assert controller.is_admitting() is False
    engine.stop.assert_called_once_with()


def test_startup_exception_finishes_drain_even_if_state_is_already_draining(
    monkeypatch,
) -> None:
    controller = RuntimeController()
    bridge = Mock(name="bridge")
    engine = Mock(name="engine")
    public_market_data = Mock(name="public_market_data")
    operator_transport = Mock(name="operator_transport")

    monkeypatch.setattr(main, "_install_shutdown_signal_handlers", Mock())
    monkeypatch.setattr(
        main,
        "run_startup_reconciliation",
        Mock(return_value=_reconciliation_report()),
    )
    monkeypatch.setattr(main, "PeriodicReconciler", Mock(return_value=Mock()))

    def fail_after_shutdown_request(*, on_background_threads_started):
        del on_background_threads_started
        controller.request_shutdown()
        raise RuntimeError("startup interrupted")

    engine.run_forever.side_effect = fail_after_shutdown_request

    with pytest.raises(RuntimeError, match="startup interrupted"):
        main._run_application(
            start_paused=False,
            stealth_bridge=bridge,
            stealth_placement_recovery=Mock(name="placement_recovery"),
            stealth_lifecycle_delivery=Mock(name="lifecycle_delivery"),
            controller=controller,
            engine=engine,
            public_market_data=public_market_data,
            rest_client=TEST_REST_CLIENT,
            reconciliation_order_status_reader=TEST_ORDER_STATUS_READER,
            operator_transport=operator_transport,
        )

    assert controller.state is EngineState.STOPPED
    public_market_data.stop.assert_called_once_with()
    bridge.stop.assert_called_once_with()
    engine.stop.assert_called_once_with()
    operator_transport.stop.assert_called_once_with()


def test_order_engine_callback_runs_only_after_background_start() -> None:
    engine = _bare_order_engine()
    events = []
    engine.start_background_threads = lambda: events.append("background")
    engine._publish_engine_status = Mock(
        return_value={"engine_state": EngineState.STARTING.value}
    )

    def publish_readiness():
        events.append("callback")
        engine._shutdown_event.set()

    engine.run_forever(
        on_background_threads_started=publish_readiness,
    )

    assert events == ["background", "callback"]


def test_order_engine_start_failure_stops_partial_launch_before_readiness() -> None:
    engine = _bare_order_engine()
    engine._start_background_threads_unlocked = Mock(
        side_effect=RuntimeError("worker start failed")
    )
    readiness = Mock(name="readiness")

    with pytest.raises(RuntimeError, match="worker start failed"):
        engine.run_forever(on_background_threads_started=readiness)

    readiness.assert_not_called()
    assert engine._shutdown_event.is_set()
    assert engine.event_executor.shutdown.call_count == 2
    engine.event_executor.shutdown.assert_called_with(
        wait=False,
        cancel_futures=False,
    )


def test_order_engine_pre_stopped_launch_never_starts_or_publishes() -> None:
    engine = _bare_order_engine()
    engine._shutdown_event.set()
    engine._start_background_threads_unlocked = Mock(name="worker_launch")
    readiness = Mock(name="readiness")

    with pytest.raises(RuntimeError, match="refused after stop"):
        engine.run_forever(on_background_threads_started=readiness)

    engine._start_background_threads_unlocked.assert_not_called()
    readiness.assert_not_called()


def test_order_engine_stop_returns_while_startup_preparation_is_blocked() -> None:
    engine = _bare_order_engine()
    preparation_entered = threading.Event()
    release_preparation = threading.Event()
    readiness = Mock(name="readiness")
    startup_errors = []

    def blocked_preparation() -> None:
        preparation_entered.set()
        assert release_preparation.wait(timeout=1.0)

    engine._start_background_threads_unlocked = blocked_preparation

    def run() -> None:
        try:
            engine.run_forever(on_background_threads_started=readiness)
        except Exception as exc:
            startup_errors.append(exc)

    runner = threading.Thread(target=run)
    runner.start()
    assert preparation_entered.wait(timeout=1.0)

    stopper = threading.Thread(target=engine.stop)
    stopper.start()
    stopper.join(timeout=0.5)
    assert not stopper.is_alive()
    assert engine._shutdown_event.is_set()
    readiness.assert_not_called()

    release_preparation.set()
    runner.join(timeout=1.0)
    assert not runner.is_alive()
    assert len(startup_errors) == 1
    assert "interrupted by stop" in str(startup_errors[0])
    assert engine.event_executor.shutdown.call_count == 3
    engine.event_executor.shutdown.assert_called_with(
        wait=False,
        cancel_futures=False,
    )


def test_order_engine_background_startup_is_one_shot() -> None:
    engine = _bare_order_engine()
    launch = Mock(name="launch")
    engine._start_background_threads_unlocked = launch

    engine.start_background_threads()

    with pytest.raises(RuntimeError, match="already been attempted"):
        engine.start_background_threads()
    launch.assert_called_once_with()


def test_order_engine_stop_first_refuses_bounded_activation() -> None:
    engine = _bare_order_engine()
    activation = Mock(name="activation")
    engine.stop()

    with pytest.raises(RuntimeError, match="activation after stop"):
        engine._commit_startup_activation("synthetic-worker", activation)

    activation.assert_not_called()


def test_global_shutdown_quiesces_engine_before_blocked_bridge_cleanup(
    monkeypatch,
) -> None:
    controller = RuntimeController()
    engine = _bare_order_engine()
    bridge_stop_entered = threading.Event()
    release_bridge_stop = threading.Event()
    activation = Mock(name="activation")
    published_statuses = []

    def blocked_bridge_stop() -> None:
        bridge_stop_entered.set()
        assert release_bridge_stop.wait(timeout=1.0)

    controller.register_stop_hook(
        "order_engine_quiesce",
        engine.prepare_for_global_drain,
    )
    controller.register_stop_hook("stealth_bridge", blocked_bridge_stop)
    controller.register_stop_hook("order_engine", engine.stop)
    monkeypatch.setattr(
        order_engine_module,
        "get_runtime_controller",
        lambda: controller,
    )
    engine.projection_sink.publish_engine_status.side_effect = (
        lambda payload: published_statuses.append(dict(payload))
    )

    drainer = threading.Thread(
        target=lambda: controller.drain_and_stop(timeout_seconds=1.0)
    )
    drainer.start()
    assert bridge_stop_entered.wait(timeout=1.0)
    assert controller.state is EngineState.DRAINING
    assert engine._shutdown_event.is_set()
    assert published_statuses[-1] == {
        "running": False,
        "engine_state": EngineState.DRAINING.value,
        "threads_active": 0,
    }

    with pytest.raises(RuntimeError, match="activation after stop"):
        engine._commit_startup_activation("late-worker", activation)
    activation.assert_not_called()

    release_bridge_stop.set()
    drainer.join(timeout=1.0)
    assert not drainer.is_alive()
    assert controller.state is EngineState.STOPPED


def test_running_shutdown_preserves_engine_workers_until_bridge_stops(
    monkeypatch,
) -> None:
    controller = RuntimeController()
    assert controller.complete_startup() is True
    engine = _bare_order_engine()
    engine._background_threads_started = True
    bridge_stop_entered = threading.Event()
    release_bridge_stop = threading.Event()
    published_statuses = []

    def blocked_bridge_stop() -> None:
        bridge_stop_entered.set()
        assert release_bridge_stop.wait(timeout=1.0)

    controller.register_stop_hook(
        "order_engine_quiesce",
        engine.prepare_for_global_drain,
    )
    controller.register_stop_hook("stealth_bridge", blocked_bridge_stop)
    controller.register_stop_hook("order_engine", engine.stop)
    monkeypatch.setattr(
        order_engine_module,
        "get_runtime_controller",
        lambda: controller,
    )
    engine.projection_sink.publish_engine_status.side_effect = (
        lambda payload: published_statuses.append(dict(payload))
    )

    drainer = threading.Thread(
        target=lambda: controller.drain_and_stop(timeout_seconds=1.0)
    )
    drainer.start()
    assert bridge_stop_entered.wait(timeout=1.0)
    assert controller.state is EngineState.DRAINING
    assert not engine._shutdown_event.is_set()
    assert published_statuses[-1] == {
        "running": False,
        "engine_state": EngineState.DRAINING.value,
    }

    release_bridge_stop.set()
    drainer.join(timeout=1.0)
    assert not drainer.is_alive()
    assert engine._shutdown_event.is_set()
    assert published_statuses[-1]["threads_active"] == 0
    assert controller.state is EngineState.STOPPED


def test_order_engine_readiness_commit_precedes_concurrent_stop() -> None:
    engine = _bare_order_engine()
    engine.start_background_threads = Mock(name="background_start")
    readiness_entered = threading.Event()
    release_readiness = threading.Event()
    stop_returned = threading.Event()

    def readiness() -> None:
        readiness_entered.set()
        assert release_readiness.wait(timeout=1.0)

    runner = threading.Thread(
        target=lambda: engine.run_forever(
            on_background_threads_started=readiness
        )
    )
    runner.start()
    assert readiness_entered.wait(timeout=1.0)

    stopper = threading.Thread(
        target=lambda: (engine.stop(), stop_returned.set())
    )
    stopper.start()
    assert stop_returned.wait(timeout=0.05) is False

    release_readiness.set()
    assert stop_returned.wait(timeout=1.0)
    stopper.join(timeout=1.0)
    runner.join(timeout=1.0)
    assert not stopper.is_alive()
    assert not runner.is_alive()
    assert engine._shutdown_event.is_set()


def test_engine_status_counts_only_engine_owned_private_workers() -> None:
    engine = _bare_order_engine()
    engine.private_channels = ("heartbeats", "user")
    engine.get_user_feed_metrics = Mock(return_value={})

    payload = engine._build_engine_status_payload(event_queue_depth=3)

    # Two engine housekeeping workers, two private channel consumers, and
    # the sole private WebSocket. Public market workers have their own health.
    assert payload["threads_active"] == 5
    assert payload["event_queue_depth"] == 3


def test_engine_status_is_non_running_until_runtime_readiness(
    monkeypatch,
) -> None:
    controller = RuntimeController()
    engine = _bare_order_engine()
    engine._background_threads_started = True
    published = []
    monkeypatch.setattr(
        order_engine_module,
        "get_runtime_controller",
        lambda: controller,
    )
    engine.projection_sink.publish_engine_status.side_effect = (
        lambda payload: published.append(dict(payload))
    )

    engine._publish_engine_status(event_queue_depth=0)
    assert published[-1]["running"] is False
    assert published[-1]["engine_state"] == EngineState.STARTING.value

    assert controller.complete_startup() is True
    engine._publish_engine_status(event_queue_depth=0)
    assert published[-1]["running"] is True
    assert published[-1]["engine_state"] == EngineState.RUNNING.value

    assert controller.request_pause() is True
    engine._publish_engine_status(event_queue_depth=0)
    assert published[-1]["running"] is False
    assert published[-1]["engine_state"] == EngineState.PAUSED.value


@pytest.mark.parametrize(
    ("start_paused", "expected_state", "expected_running"),
    (
        (False, EngineState.RUNNING, True),
        (True, EngineState.PAUSED, False),
    ),
)
def test_run_forever_readiness_publishes_operational_status_once(
    monkeypatch,
    start_paused,
    expected_state,
    expected_running,
) -> None:
    controller = RuntimeController()
    if start_paused:
        assert controller.request_pause() is True
    engine = _bare_order_engine()
    engine.start_background_threads = lambda: setattr(
        engine,
        "_background_threads_started",
        True,
    )
    published = []
    logs = []
    readiness_published = threading.Event()
    readiness_logged = threading.Event()

    def update_status(payload) -> None:
        published.append(dict(payload))
        readiness_published.set()

    def add_log(level, message) -> None:
        logs.append((level, message))
        readiness_logged.set()

    monkeypatch.setattr(
        order_engine_module,
        "get_runtime_controller",
        lambda: controller,
    )
    engine.projection_sink.publish_engine_status.side_effect = update_status
    engine.projection_sink.publish_log_entry.side_effect = add_log

    runner = threading.Thread(
        target=lambda: engine.run_forever(
            on_background_threads_started=controller.complete_startup,
        )
    )
    runner.start()
    assert readiness_published.wait(timeout=1.0)
    assert readiness_logged.wait(timeout=1.0)

    assert controller.state is expected_state
    assert published == [{
        "threads_active": 2,
        "event_queue_depth": 0,
        "user_feed": {
            "generation": 0,
            "phase": UserFeedPhase.AWAITING_SNAPSHOT.value,
            "bootstrap_orders": 0,
            "generation_inflight": 0,
            "desynchronization_count": 0,
            "last_desynchronization": None,
            "queue_depth": 0,
            "dispatcher_pending": 0,
            "dispatcher_queues": 0,
            "dispatcher_active_keys": 0,
        },
        "running": expected_running,
        "engine_state": expected_state.value,
    }]
    assert logs == [(
        "INFO",
        f"Trading engine startup complete ({expected_state.value})",
    )]

    engine.stop()
    runner.join(timeout=1.0)
    assert not runner.is_alive()


def test_stop_cannot_be_overwritten_by_stale_monitor_status(
    monkeypatch,
) -> None:
    controller = RuntimeController()
    assert controller.complete_startup() is True
    engine = _bare_order_engine()
    engine._background_threads_started = True
    build_entered = threading.Event()
    release_build = threading.Event()
    published = []

    def blocked_build(_event_queue_depth):
        build_entered.set()
        assert release_build.wait(timeout=1.0)
        return {"threads_active": 4, "event_queue_depth": 0}

    engine._build_engine_status_payload = blocked_build
    monkeypatch.setattr(
        order_engine_module,
        "get_runtime_controller",
        lambda: controller,
    )
    engine.projection_sink.publish_engine_status.side_effect = (
        lambda payload: published.append(dict(payload))
    )

    monitor = threading.Thread(
        target=lambda: engine._publish_engine_status(event_queue_depth=0)
    )
    monitor.start()
    assert build_entered.wait(timeout=1.0)

    controller.request_shutdown()
    engine.stop()
    assert published[-1]["running"] is False

    release_build.set()
    monitor.join(timeout=1.0)

    assert not monitor.is_alive()
    assert published[-1]["running"] is False
    assert published[-1]["engine_state"] == EngineState.DRAINING.value
    assert all(payload["running"] is False for payload in published)


def test_order_engine_stop_retries_owned_component_cleanup(monkeypatch) -> None:
    controller = RuntimeController()
    engine = _bare_order_engine()
    fee_manager = Mock(name="fee_manager")
    fee_manager.stop.side_effect = [RuntimeError("first stop failed"), None]
    engine.fee_manager = fee_manager
    monkeypatch.setattr(
        order_engine_module,
        "get_runtime_controller",
        lambda: controller,
    )
    engine.stop()
    engine.stop()

    assert engine._shutdown_event.is_set()
    assert fee_manager.stop.call_count == 2
    assert engine.event_executor.shutdown.call_count == 2


def test_order_engine_stop_during_fee_refresh_prevents_private_websocket_start(
    monkeypatch,
) -> None:
    engine = _bare_order_engine()
    engine.load_parent_child_order_ids = Mock(return_value=True)
    engine._build_engine_status_payload = Mock(return_value={})
    engine._start_hotpoint_background = Mock()
    engine.reconcile_parent_child_order_ids_periodically = lambda **_kwargs: None
    engine._monitor_engine_status = lambda: None
    engine.private_channels = ("heartbeats",)
    engine.event_queue = {"heartbeats": Queue()}
    engine.connect_to_user_websocket = Mock(
        name="connect_to_user_websocket"
    )

    refresh_entered = threading.Event()
    release_refresh = threading.Event()
    fee_stopped = threading.Event()

    class BlockingFeeManager:
        def start_periodic_refresh(self):
            return True

        def refresh_now(self):
            refresh_entered.set()
            assert release_refresh.wait(timeout=1.0)
            return True

        def stop(self):
            fee_stopped.set()

    engine.fee_manager = BlockingFeeManager()
    started_names = []
    original_start_thread = engine._start_owned_thread

    def record_start(**kwargs):
        started_names.append(kwargs["name"])
        return original_start_thread(**kwargs)

    engine._start_owned_thread = record_start
    readiness = Mock(name="readiness")
    startup_errors = []

    def run() -> None:
        try:
            engine.run_forever(on_background_threads_started=readiness)
        except Exception as exc:
            startup_errors.append(exc)

    runner = threading.Thread(target=run)
    runner.start()
    assert refresh_entered.wait(timeout=1.0)
    assert "user_websocket_thread" not in started_names

    stopper = threading.Thread(target=engine.stop)
    stopper.start()
    stopper.join(timeout=0.5)
    assert not stopper.is_alive()
    assert fee_stopped.is_set()
    readiness.assert_not_called()

    release_refresh.set()
    runner.join(timeout=1.0)
    assert not runner.is_alive()
    assert len(startup_errors) == 1
    assert "initial fee refresh" in str(startup_errors[0])
    assert "user_websocket_thread" not in started_names
    engine.connect_to_user_websocket.assert_not_called()


def test_shutdown_after_fee_worker_commit_skips_initial_fee_rest(
    monkeypatch,
) -> None:
    controller = RuntimeController()
    engine = _bare_order_engine()
    engine.load_parent_child_order_ids = Mock(return_value=True)
    engine._build_engine_status_payload = Mock(return_value={})
    engine._start_hotpoint_background = Mock()
    engine.reconcile_parent_child_order_ids_periodically = lambda **_kwargs: None
    engine._monitor_engine_status = lambda: None
    engine.connect_to_user_websocket = Mock(
        name="connect_to_user_websocket"
    )
    engine.private_channels = ("heartbeats",)
    engine.event_queue = {"heartbeats": Queue()}

    fee_manager = Mock(name="fee_manager")

    def start_periodic_refresh() -> bool:
        controller.request_shutdown()
        return True

    fee_manager.start_periodic_refresh.side_effect = start_periodic_refresh
    engine.fee_manager = fee_manager

    monkeypatch.setattr(
        order_engine_module,
        "get_runtime_controller",
        lambda: controller,
    )
    with pytest.raises(RuntimeError, match="before initial fee refresh"):
        engine.start_background_threads()

    fee_manager.start_periodic_refresh.assert_called_once_with()
    fee_manager.refresh_now.assert_not_called()
    engine.connect_to_user_websocket.assert_not_called()


def _websocket_component() -> PublicMarketDataComponent:
    component = object.__new__(PublicMarketDataComponent)
    component._shutdown_event = threading.Event()
    component.product_ids = ("BTC-USDC",)
    component.public_channels = ("ticker",)
    component._websocket_client_builder = Mock(
        name="public_websocket_client_builder"
    )
    component._websocket_connection_runner = run_websocket_connection
    component.on_open = Mock(name="on_open")
    component.on_message = Mock(name="on_message")
    component.log_message = Mock(name="log_message")
    component.build_event_log_payload = Mock(return_value={})
    return component


def test_pre_stopped_websocket_worker_never_connects() -> None:
    component = _websocket_component()
    component._shutdown_event.set()

    component.connect_to_websocket()

    component._websocket_client_builder.assert_not_called()


def test_websocket_stop_after_connect_disconnects_without_subscribing() -> None:
    component = _websocket_component()
    wrapper = Mock(name="websocket_wrapper")
    wrapper.connect.side_effect = component._shutdown_event.set
    component._websocket_client_builder.return_value = wrapper

    component.connect_to_websocket()

    wrapper.connect.assert_called_once_with()
    wrapper.subscribe.assert_not_called()
    wrapper.disconnect.assert_called_once_with()


def test_websocket_normal_loop_exit_disconnects_owned_client() -> None:
    component = _websocket_component()
    wrapper = Mock(name="websocket_wrapper")
    wrapper.sleep_with_exception_check.side_effect = (
        lambda _duration: component._shutdown_event.set() or True
    )
    component._websocket_client_builder.return_value = wrapper

    component.connect_to_websocket()

    wrapper.connect.assert_called_once_with()
    wrapper.subscribe.assert_called_once_with(
        products=("BTC-USDC",),
        channels=("ticker",),
    )
    wrapper.disconnect.assert_called_once_with()


def test_websocket_connect_failure_is_logged_and_disconnects_at_shutdown() -> None:
    component = _websocket_component()
    wrapper = Mock(name="websocket_wrapper")

    def fail_connect() -> None:
        component._shutdown_event.set()
        raise RuntimeError("SDK open failed")

    wrapper.connect.side_effect = fail_connect
    component._websocket_client_builder.return_value = wrapper

    component.connect_to_websocket()

    wrapper.subscribe.assert_not_called()
    wrapper.disconnect.assert_called_once_with()
    component.log_message.assert_any_call("error", {})


def test_public_websocket_close_is_logged_and_disconnects() -> None:
    component = _websocket_component()
    wrapper = Mock(name="websocket_wrapper")

    def close_connection(_duration: float) -> None:
        component._shutdown_event.set()
        raise WebSocketConnectionError("public socket closed")

    wrapper.sleep_with_exception_check.side_effect = close_connection
    component._websocket_client_builder.return_value = wrapper

    component.connect_to_websocket()

    wrapper.disconnect.assert_called_once_with()
    component.log_message.assert_any_call("connection", {})


@pytest.mark.parametrize("value", ("1", "TRUE", "yes", "On"))
def test_engine_start_paused_truthy_values(monkeypatch, value) -> None:
    monkeypatch.setenv("ENGINE_START_PAUSED", value)
    assert main._read_strict_boolean_env(
        "ENGINE_START_PAUSED",
        default=True,
    ) is True


@pytest.mark.parametrize("value", ("0", "false", "NO", "off"))
def test_engine_start_paused_explicit_false_values(monkeypatch, value) -> None:
    monkeypatch.setenv("ENGINE_START_PAUSED", value)
    assert main._read_strict_boolean_env(
        "ENGINE_START_PAUSED",
        default=True,
    ) is False


@pytest.mark.parametrize("value", (None, "", "   "))
def test_engine_start_paused_unset_or_blank_uses_safe_default(
    monkeypatch,
    value,
) -> None:
    if value is None:
        monkeypatch.delenv("ENGINE_START_PAUSED", raising=False)
    else:
        monkeypatch.setenv("ENGINE_START_PAUSED", value)
    assert main._read_strict_boolean_env(
        "ENGINE_START_PAUSED",
        default=True,
    ) is True


def test_engine_start_paused_invalid_value_fails_closed(monkeypatch) -> None:
    monkeypatch.setenv("ENGINE_START_PAUSED", "sometimes")
    with pytest.raises(RuntimeError, match="ENGINE_START_PAUSED"):
        main._read_strict_boolean_env(
            "ENGINE_START_PAUSED",
            default=True,
        )


def test_local_open_query_failure_makes_reconciliation_unavailable(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        startup_reconciler,
        "_fetch_exchange_open_client_order_ids",
        lambda _rest_client: {"exchange-coid"},
    )
    order_status_reader = _OrderStatusReader(
        error=RuntimeError("local DB unavailable")
    )
    report = startup_reconciler.run_startup_reconciliation(
        rest_client=TEST_REST_CLIENT,
        order_status_reader=order_status_reader,
    )

    assert report is None
    assert order_status_reader.calls == 1


class _RestClient:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def list_orders(self, **kwargs):
        self.calls.append(dict(kwargs))
        return self.response


@pytest.mark.parametrize(
    "response",
    (
        None,
        {},
        {"success": False, "orders": []},
    ),
)
def test_malformed_exchange_response_cannot_be_treated_as_zero_open_orders(
    monkeypatch,
    response,
) -> None:
    rest_client = _RestClient(response)
    report = startup_reconciler.run_startup_reconciliation(
        rest_client=rest_client,
        order_status_reader=_OrderStatusReader(),
    )

    assert report is None


def test_explicit_empty_exchange_orders_list_is_authoritative() -> None:
    rest_client = _RestClient({"orders": []})

    assert startup_reconciler._fetch_exchange_open_client_order_ids(
        rest_client
    ) == set()


def test_exchange_open_orders_are_exhaustively_paginated(monkeypatch) -> None:
    class PagedRestClient:
        def __init__(self):
            self.calls = []
            self.pages = iter(
                (
                    {
                        "orders": [{"client_order_id": "coid-a"}],
                        "has_next": True,
                        "cursor": "cursor-1",
                    },
                    {
                        "orders": [{"client_order_id": "coid-b"}],
                        "has_next": False,
                        "cursor": None,
                    },
                )
            )

        def list_orders(self, **kwargs):
            self.calls.append(dict(kwargs))
            return next(self.pages)

    rest_client = PagedRestClient()
    assert startup_reconciler._fetch_exchange_open_client_order_ids(rest_client) == {
        "coid-a",
        "coid-b",
    }
    assert rest_client.calls == [
        {"order_status": ["OPEN"]},
        {"order_status": ["OPEN"], "cursor": "cursor-1"},
    ]


@pytest.mark.parametrize(
    "response",
    (
        {"orders": [], "has_next": True, "cursor": None},
        {"orders": [], "has_next": "true", "cursor": "cursor-1"},
    ),
)
def test_malformed_exchange_pagination_fails_closed(
    monkeypatch,
    response,
) -> None:
    rest_client = _RestClient(response)

    with pytest.raises(RuntimeError):
        startup_reconciler._fetch_exchange_open_client_order_ids(rest_client)
