"""Operator commands retain cancellation truth until exchange confirmation."""

import asyncio
import json
from threading import Lock
from threading import RLock
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import dashboard_server
from bridges.stealth_order_bridge import StealthOrderBridge
from core.enums import (
    EngineState,
    OperatorRpcErrorCode,
    OperatorRpcMethod,
    StealthOrderStatus,
)
from core.execution_core import ExecutionCore, ExecutionRecoveryBinding
from core.runtime_controller import RuntimeController
from core.stealth_order_manager import StealthOrderManager
from tests.regression.operator_rpc_test_support import (
    operator_transport,
    rpc_error,
    rpc_request,
    rpc_result,
)


pytestmark = pytest.mark.regression
SID = "203e541b-4801-4e21-b947-4d1ba6e3a465"
PLACEMENT = "8a2a834d-12aa-4151-9b3e-0a9b947e15df"


@pytest.fixture
def command_case(monkeypatch):
    order = {
        "stealth_order_id": SID,
        "status": StealthOrderStatus.REVEALED.value,
        "revealed_size": 2.0, "executed_size": 0.0,
        "anchor_repricing_state_json": {
            "active_placement_client_order_id": PLACEMENT,
            "active_exchange_order_id": "exchange-test",
        },
    }
    orders = {SID: order}
    index = {PLACEMENT: order}
    manager = object.__new__(StealthOrderManager)
    manager.in_memory_orders = orders
    manager._placed_order_index = index
    manager._creation_lock = RLock()
    manager._orders_cache_lock = RLock()

    def cancel(sid, reason):
        current = orders[sid]
        current["status"] = StealthOrderStatus.CANCELLED.value
        current["anchor_repricing_state_json"]["operator_cancel_requested_at"] = "2026-09-18T12:00:00"
        return True

    manager.cancel_stealth_order = Mock(side_effect=cancel)
    clear = Mock(
        return_value={
            "success": True,
            "rows_deleted": 1,
            "message": "Cleared",
        }
    )
    manager._stealth_order_persistence = SimpleNamespace(
        clear_settled_stealth_orders=clear,
    )
    bridge = object.__new__(StealthOrderBridge)
    bridge.stealth_manager = manager
    bridge._order_action_locks_guard = Lock()
    bridge._order_action_locks = {}
    controller = RuntimeController()
    assert controller.complete_startup() is True
    assert controller.request_pause() is True
    execution_core = ExecutionCore(
        runtime_controller=controller,
        stealth_commands=bridge,
        stealth_queries=bridge,
        stealth_lifecycle_delivery=Mock(
            snapshot_health=Mock(return_value={})
        ),
        execution_recovery=ExecutionRecoveryBinding(),
        execution_product_ids=("BTC-USDC", "BTC-USD"),
    )
    websocket = Mock(send=AsyncMock())
    transport = operator_transport(execution_core)
    transport.connected_clients.add(websocket)
    monkeypatch.setattr(
        dashboard_server,
        "_broadcast_stealth_orders_projection",
        AsyncMock(),
    )

    def invoke(method, params=None):
        with asyncio.Runner() as runner:
            runner.run(transport.handle_client_message(
                websocket,
                rpc_request(method, params),
            ))
        return json.loads(websocket.send.await_args_list[-1].args[0])

    return SimpleNamespace(
        order=order,
        orders=orders,
        manager=manager,
        bridge=bridge,
        clear=clear,
        invoke=invoke,
    )


def test_managed_cancel_routes_to_bridge_and_reports_pending_while_paused(command_case):
    case = command_case

    response = rpc_result(case.invoke(
        OperatorRpcMethod.STEALTH_CANCEL,
        {"client_order_id": SID},
    ))

    case.manager.cancel_stealth_order.assert_called_once_with(
        SID,
        "user_cancelled",
    )
    assert response["accepted"] is True
    assert response["exchange_cancel_pending"] is True
    assert response["order"]["client_order_id"] == SID
    assert "stealth_order_id" not in response["order"]
    assert response["order"]["status"] == StealthOrderStatus.CANCELLED.value
    assert "pending" in response["message"].lower()


def test_hidden_cancel_reports_no_exchange_confirmation_needed(command_case):
    case = command_case
    case.order.update(status=StealthOrderStatus.HIDDEN.value, revealed_size=0.0,
                      anchor_repricing_state_json={})

    response = rpc_result(case.invoke(
        OperatorRpcMethod.STEALTH_CANCEL,
        {"client_order_id": SID},
    ))

    assert response["accepted"] is True
    assert response["exchange_cancel_pending"] is False


def test_failed_cancel_is_not_success_and_publishes_retained_incomplete_exposure(command_case):
    case = command_case

    def incomplete(*_):
        case.order.update(status=StealthOrderStatus.CANCELLED.value, failure_reason="Missing placement identity")
        case.order["anchor_repricing_state_json"] = {"operator_cancel_requested_at": "2026-09-18T12:00:00"}
        return False

    case.manager.cancel_stealth_order.side_effect = incomplete
    response = rpc_error(case.invoke(
        OperatorRpcMethod.STEALTH_CANCEL,
        {"client_order_id": SID},
    ))

    assert response["code"] == int(OperatorRpcErrorCode.APPLICATION_REJECTED)
    assert response["data"]["accepted"] is False
    assert response["data"]["exchange_cancel_pending"] is True
    assert response["message"] == "Missing placement identity"
    assert response["data"]["order"]["client_order_id"] == SID
    assert "stealth_order_id" not in response["data"]["order"]


@pytest.mark.parametrize("accepted", [False, True])
def test_clear_all_retains_memory_and_durable_recovery_until_settled(command_case, accepted):
    case = command_case
    if not accepted:
        case.manager.cancel_stealth_order.side_effect = None
        case.manager.cancel_stealth_order.return_value = False

    response = rpc_error(case.invoke(OperatorRpcMethod.STEALTH_CLEAR_ALL))

    assert response["code"] == int(OperatorRpcErrorCode.APPLICATION_REJECTED)
    assert response["data"]["cleared"] is False
    assert response["data"]["exchange_cancel_pending"] is True
    assert SID in case.orders
    assert PLACEMENT in case.manager._placed_order_index
    case.clear.assert_not_called()


def test_clear_all_skips_settled_terminal_orders_and_clears_only_after_db_success(command_case):
    case = command_case
    case.order.update(status=StealthOrderStatus.EXECUTED.value, executed_size=2.0,
                      anchor_repricing_state_json={})

    response = rpc_result(case.invoke(OperatorRpcMethod.STEALTH_CLEAR_ALL))

    assert response["rows_deleted"] == 1
    case.manager.cancel_stealth_order.assert_not_called()
    case.clear.assert_called_once_with()
    assert case.orders == {}
    assert case.manager._placed_order_index == {}


def test_clear_all_defers_terminal_identity_free_quantity_to_durable_guard(
    command_case,
):
    case = command_case
    case.order.update(
        status=StealthOrderStatus.CANCELLED.value,
        failure_reason=(
            "Automation stopped; live cancellation identity requires "
            "reconciliation"
        ),
        anchor_repricing_state_json={
            "operator_cancel_requested_at": "2026-12-09T14:08:03+00:00",
        },
    )

    response = rpc_result(case.invoke(OperatorRpcMethod.STEALTH_CLEAR_ALL))

    assert response["rows_deleted"] == 1
    case.manager.cancel_stealth_order.assert_not_called()
    case.clear.assert_called_once_with()
    assert case.orders == {}
    assert case.manager._placed_order_index == {}


def test_database_refusal_leaves_memory_and_index_intact(command_case):
    case = command_case
    case.order.update(status=StealthOrderStatus.EXECUTED.value, executed_size=2.0,
                      anchor_repricing_state_json={})
    case.clear.return_value = {"success": False, "error": "Unresolved durable intent"}

    response = rpc_error(case.invoke(OperatorRpcMethod.STEALTH_CLEAR_ALL))

    assert response["code"] == int(OperatorRpcErrorCode.APPLICATION_FAILED)
    assert PLACEMENT in case.manager._placed_order_index
