"""Security contracts for remote browser operator ingress."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from http import HTTPStatus
from unittest.mock import AsyncMock, Mock

import pytest

import dashboard_server
from configuration import load_runtime_settings
from core.enums import (
    EngineState,
    OperatorConnectionKind,
    OperatorErrorReason,
    OperatorRpcErrorCode,
    OperatorRpcMethod,
)
from core.execution_core import RuntimeStatusSnapshot
from operator_api.access import (
    OPERATOR_INTERNAL_HEALTH_HEADER,
    OPERATOR_ORIGIN_HEADER,
    TAILSCALE_USER_LOGIN_HEADER,
    OperatorAccessPolicy,
    OperatorAccessRejected,
    browser_test_policy,
)
from operator_projection import OperatorProjectionStore
from tests.regression.operator_rpc_test_support import (
    browser_test_principal,
    operator_transport,
    rpc_error,
    rpc_request,
)


pytestmark = pytest.mark.regression


def _lifecycle_delivery() -> dict[str, object]:
    return {
        "worker_running": True,
        "storage_available": True,
        "status_counts": {
            "PENDING": 0,
            "LEASED": 0,
            "RETRY": 0,
            "DELIVERED": 0,
            "QUARANTINED": 0,
        },
        "total_undelivered": 0,
        "oldest_undelivered_at": None,
        "quarantines": [],
        "last_success_at": None,
        "last_error": None,
        "captured_at": "2026-12-01T12:00:00+00:00",
    }


def _core() -> Mock:
    core = Mock(name="execution_core")
    core.runtime_status.return_value = RuntimeStatusSnapshot(
        state=EngineState.PAUSED,
        is_admitting=False,
        is_stopping=False,
        startup_pause_pending=False,
        inflight={},
        total_inflight=0,
        lifecycle_delivery=_lifecycle_delivery(),
        execution_reconciliation={
            "storage_available": True,
            "blocking_count": 0,
            "quarantines": [],
            "last_error": None,
            "captured_at": "2026-12-01T12:00:00+00:00",
        },
        captured_at=datetime.now(timezone.utc),
    )
    return core


def _projection() -> OperatorProjectionStore:
    stealth_reader = Mock(name="stealth_reader")
    stealth_reader.snapshot_stealth_order_projection.return_value = {}
    metrics_reader = Mock(name="metrics_reader")
    metrics_reader.snapshot.return_value = {}
    return OperatorProjectionStore(
        stealth_reader=stealth_reader,
        product_catalog={
            "derivatives": [],
            "spot": [],
            "default_spot_product_id": None,
            "metadata": {},
        },
        market_metrics_reader=metrics_reader,
    )


def test_runtime_listener_is_unconditionally_loopback_only(tmp_path) -> None:
    products = tmp_path / "products.json"
    products.write_text("{}", encoding="utf-8")

    settings = load_runtime_settings(
        environ={"HOSTNAME": "100.67.27.6"},
        products_path=products,
    )

    assert settings.dashboard_host == "127.0.0.1"
    with pytest.raises(ValueError, match="must be 127.0.0.1"):
        load_runtime_settings(
            environ={"DASHBOARD_SERVER_HOST": "0.0.0.0"},
            products_path=products,
        )
    with pytest.raises(ValueError, match="between 1 and 65535"):
        load_runtime_settings(
            environ={"DASHBOARD_SERVER_PORT": "0"},
            products_path=products,
        )


def test_access_policy_requires_complete_exact_https_configuration() -> None:
    with pytest.raises(ValueError, match="requires both"):
        OperatorAccessPolicy(
            allowed_tailscale_logins=("operator@example.test",),
        )
    with pytest.raises(ValueError, match="exact HTTPS origins"):
        OperatorAccessPolicy(
            allowed_tailscale_logins=("operator@example.test",),
            allowed_origins=("http://console.example.test",),
        )
    with pytest.raises(ValueError, match="at least 32"):
        OperatorAccessPolicy(internal_health_token="short")


def test_tailscale_browser_authentication_is_identity_and_origin_bound() -> None:
    policy = browser_test_policy()
    headers = {
        TAILSCALE_USER_LOGIN_HEADER: "OPERATOR@example.test",
        OPERATOR_ORIGIN_HEADER: "https://console.example.test",
    }

    principal = policy.authorize_websocket(headers)

    assert principal.kind is OperatorConnectionKind.TAILSCALE_BROWSER
    assert principal.requires_bootstrap is True
    assert OperatorRpcMethod.RUNTIME_RESUME in principal.allowed_methods
    assert OperatorRpcMethod.RUNTIME_PAUSE not in principal.allowed_methods
    assert OperatorRpcMethod.RUNTIME_SHUTDOWN not in principal.allowed_methods
    with pytest.raises(OperatorAccessRejected) as missing_identity:
        policy.authorize_http({})
    assert missing_identity.value.status is HTTPStatus.UNAUTHORIZED
    with pytest.raises(OperatorAccessRejected) as wrong_origin:
        policy.authorize_websocket({
            TAILSCALE_USER_LOGIN_HEADER: "operator@example.test",
            OPERATOR_ORIGIN_HEADER: "https://attacker.example.test",
        })
    assert wrong_origin.value.status is HTTPStatus.FORBIDDEN


def test_internal_health_credential_is_status_only_and_not_browser_usable() -> None:
    policy = browser_test_policy()
    token_headers = {OPERATOR_INTERNAL_HEALTH_HEADER: "h" * 32}

    principal = policy.authorize_websocket(token_headers)

    assert principal.kind is OperatorConnectionKind.INTERNAL_HEALTH
    assert principal.allowed_methods == frozenset({
        OperatorRpcMethod.RUNTIME_STATUS,
    })
    with pytest.raises(OperatorAccessRejected) as browser_reuse:
        policy.authorize_websocket({
            **token_headers,
            OPERATOR_ORIGIN_HEADER: "https://console.example.test",
        })
    assert browser_reuse.value.status is HTTPStatus.FORBIDDEN


def test_browser_must_bootstrap_and_cannot_call_hidden_runtime_methods() -> None:
    core = _core()
    transport = operator_transport(core, _projection())
    websocket = Mock(send=AsyncMock())
    principal = browser_test_principal()
    transport.connected_clients.add(websocket)
    transport.bootstrap_pending_clients.add(websocket)

    async def exercise() -> None:
        await transport.handle_client_message(
            websocket,
            rpc_request(OperatorRpcMethod.RUNTIME_STATUS),
            principal,
        )
        await transport.handle_client_message(
            websocket,
            rpc_request(OperatorRpcMethod.RUNTIME_PAUSE),
            principal,
        )

    asyncio.run(exercise())

    responses = [
        json.loads(call.args[0])
        for call in websocket.send.await_args_list
    ]
    bootstrap_error = rpc_error(responses[0])
    assert bootstrap_error["code"] == int(
        OperatorRpcErrorCode.APPLICATION_REJECTED
    )
    assert bootstrap_error["data"]["reason"] == (
        OperatorErrorReason.PRECONDITION_FAILED.value
    )
    hidden_method_error = rpc_error(responses[1])
    assert hidden_method_error["code"] == int(
        OperatorRpcErrorCode.METHOD_NOT_FOUND
    )
    core.request_pause.assert_not_called()


def test_browser_bootstrap_advertises_only_authorized_methods() -> None:
    transport = operator_transport(_core(), _projection())
    websocket = Mock(send=AsyncMock())
    principal = browser_test_principal()
    transport.connected_clients.add(websocket)
    transport.bootstrap_pending_clients.add(websocket)

    asyncio.run(transport.handle_client_message(
        websocket,
        rpc_request(OperatorRpcMethod.SESSION_BOOTSTRAP),
        principal,
    ))

    response = json.loads(websocket.send.await_args_list[0].args[0])
    methods = set(response["result"]["capabilities"]["methods"])
    assert OperatorRpcMethod.RUNTIME_RESUME.value in methods
    assert OperatorRpcMethod.RUNTIME_PAUSE.value not in methods
    assert OperatorRpcMethod.RUNTIME_SHUTDOWN.value not in methods
    assert websocket not in transport.bootstrap_pending_clients


def test_request_rate_limit_closes_the_authenticated_connection() -> None:
    policy = browser_test_policy()
    principal = policy.authorize_websocket({
        OPERATOR_INTERNAL_HEALTH_HEADER: "h" * 32,
    })
    transport = operator_transport(_core(), _projection())
    websocket = Mock(send=AsyncMock(), close=AsyncMock())

    async def exercise() -> None:
        for _ in range(dashboard_server._DASHBOARD_REQUEST_RATE_LIMIT + 1):
            await transport.handle_client_message(
                websocket,
                rpc_request(OperatorRpcMethod.RUNTIME_STATUS),
                principal,
            )

    asyncio.run(exercise())

    assert websocket.send.await_count == (
        dashboard_server._DASHBOARD_REQUEST_RATE_LIMIT
    )
    websocket.close.assert_awaited_once_with(
        code=1008,
        reason="Operator request rate exceeded",
    )


def test_transport_rejects_any_non_loopback_bind() -> None:
    with pytest.raises(ValueError, match="must bind 127.0.0.1"):
        dashboard_server.OperatorWebSocketTransport(
            execution_core=Mock(),
            operator_projection=Mock(),
            static_assets=Mock(),
            access_policy=browser_test_policy(),
            host="100.67.27.6",
            port=8765,
            state_publish_interval_seconds=0.25,
        )
