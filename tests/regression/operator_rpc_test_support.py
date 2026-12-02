"""Small helpers for exercising the strict operator JSON-RPC boundary."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import dashboard_server
from core.enums import OperatorConnectionKind, OperatorRpcMethod
from operator_api.access import (
    OPERATOR_ORIGIN_HEADER,
    TAILSCALE_USER_LOGIN_HEADER,
    OperatorPrincipal,
    browser_test_policy,
)


class _StaticAssetsStub:
    async def process_request(self, _path, _request_headers):
        return None


def rpc_request(
    method: OperatorRpcMethod,
    params: dict[str, Any] | None = None,
    *,
    request_id: str | None = None,
) -> str:
    correlation_id = request_id or str(uuid4())
    UUID(correlation_id)
    return json.dumps({
        "jsonrpc": "2.0",
        "id": correlation_id,
        "method": method.value,
        "params": params or {},
    })


def rpc_result(payload: dict[str, Any]) -> dict[str, Any]:
    assert payload["jsonrpc"] == "2.0"
    assert isinstance(payload["id"], str)
    assert "error" not in payload
    return payload["result"]


def rpc_error(payload: dict[str, Any]) -> dict[str, Any]:
    assert payload["jsonrpc"] == "2.0"
    assert "result" not in payload
    return payload["error"]


def operator_transport(
    execution_core: Any,
    operator_projection: Any | None = None,
    static_assets: Any | None = None,
) -> dashboard_server.OperatorWebSocketTransport:
    """Build one unstarted, isolated transport for RPC boundary tests."""

    projection = operator_projection or Mock(name="operator_projection")
    access_policy = browser_test_policy()
    transport = dashboard_server.OperatorWebSocketTransport(
        execution_core=execution_core,
        operator_projection=projection,
        static_assets=static_assets or _StaticAssetsStub(),
        access_policy=access_policy,
        host="127.0.0.1",
        port=0,
        state_publish_interval_seconds=0.01,
    )
    principal = OperatorPrincipal(
        kind=OperatorConnectionKind.TAILSCALE_BROWSER,
        identifier="application-handler@example.test",
        allowed_methods=frozenset(OperatorRpcMethod),
        requires_bootstrap=False,
    )
    authenticated_handler = transport.handle_client_message

    async def handle_test_message(
        websocket,
        message: str,
        supplied_principal: OperatorPrincipal | None = None,
    ) -> None:
        await authenticated_handler(
            websocket,
            message,
            supplied_principal or principal,
        )

    transport.handle_client_message = handle_test_message
    return transport


def browser_test_principal() -> OperatorPrincipal:
    policy = browser_test_policy()
    return policy.authorize_websocket({
        OPERATOR_ORIGIN_HEADER: "https://console.example.test",
        TAILSCALE_USER_LOGIN_HEADER: "operator@example.test",
    })
