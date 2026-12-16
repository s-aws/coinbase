"""Lifecycle and isolation coverage for the operator WebSocket transport."""

from __future__ import annotations

import asyncio
import json
import socket
from threading import Event
from unittest.mock import Mock, patch

import pytest
import websockets

import dashboard_server
from core.enums import EngineState, OperatorRpcMethod
from operator_api.access import OPERATOR_INTERNAL_HEALTH_HEADER
from operator_projection import OperatorProjectionStore
from tests.regression.operator_rpc_test_support import (
    operator_transport,
    rpc_request,
)


pytestmark = pytest.mark.regression


def _projection() -> OperatorProjectionStore:
    stealth_reader = Mock(name="stealth_reader")
    stealth_reader.snapshot_stealth_order_projection.return_value = {}
    metrics_reader = Mock(name="metrics_reader")
    metrics_reader.snapshot.return_value = {}
    return OperatorProjectionStore(
        stealth_reader=stealth_reader,
        product_catalog={},
        market_metrics_reader=metrics_reader,
    )


def test_transport_instances_do_not_share_projection_or_fanout_state() -> None:
    first_projection = _projection()
    second_projection = _projection()
    first = operator_transport(Mock(name="first_core"), first_projection)
    second = operator_transport(Mock(name="second_core"), second_projection)
    first_client = Mock(name="first_client")

    first.connected_clients.add(first_client)
    first.has_clients.set()
    first.publish_order_update("first-order", {"status": "OPEN"})
    first.record_spread("BTC-USDC", 100.0, 102.0)

    assert "first-order" in first_projection.snapshot_state(
        stealth_orders={}
    )["orders"]
    assert "first-order" not in second_projection.snapshot_state(
        stealth_orders={}
    )["orders"]
    assert first_client in first.connected_clients
    assert not second.connected_clients
    assert "BTC-USDC" in first.spread_data
    assert not second.spread_data
    assert first.has_clients.is_set()
    assert not second.has_clients.is_set()


def test_transport_omits_crossed_quote_but_accepts_locked_quote() -> None:
    transport = operator_transport(Mock(name="execution_core"), _projection())

    transport.record_spread("BTC-USDC", 101.0, 100.0)

    assert transport.spread_data == {}

    transport.record_spread("BTC-USDC", 100.0, 100.0)

    assert dashboard_server._take_spread_snapshot(transport) == [{
        "product_id": "BTC-USDC",
        "source_product_id": "BTC-USDC",
        "bid": 100.0,
        "ask": 100.0,
        "mid": 100.0,
    }]


def test_transport_start_binds_and_stop_joins_and_clears_resources() -> None:
    transport = operator_transport(Mock(name="execution_core"), _projection())
    thread = None

    try:
        transport.start()
        thread = transport.thread

        assert thread is not None
        assert thread.is_alive()
        assert transport.server is not None
        assert transport.server.sockets
        assert transport.server_event_loop is not None
        assert len(transport.background_tasks) == 2
    finally:
        transport.stop()

    assert thread is not None
    assert not thread.is_alive()
    assert transport.server is None
    assert transport.server_event_loop is None
    assert transport.async_stop_event is None
    assert transport.active_requests_zero is None
    assert not transport.background_tasks
    assert not transport.connected_clients
    assert not transport.bootstrap_pending_clients


def test_transport_start_fails_when_listener_cannot_bind() -> None:
    transport = operator_transport(Mock(name="execution_core"), _projection())

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        transport.port = occupied.getsockname()[1]

        with pytest.raises(RuntimeError, match="Could not bind"):
            transport.start()

    assert transport.thread is not None
    assert not transport.thread.is_alive()
    assert transport.server is None
    assert transport.server_event_loop is None
    assert not transport.background_tasks


def test_stop_waits_for_active_rpc_response_before_closing_socket() -> None:
    request_started = Event()
    release_response = Event()
    transport = operator_transport(Mock(name="execution_core"), _projection())
    handlers = dict(dashboard_server._RPC_HANDLERS)

    async def delayed_runtime_status(_transport, _params):
        request_started.set()
        while not release_response.is_set():
            await asyncio.sleep(0.001)
        return dashboard_server._rpc_result({
            "engine_state": EngineState.DRAINING.value,
            "is_admitting": False,
            "is_stopping": True,
            "startup_pause_pending": False,
            "admission_interlocks": [],
            "inflight": {},
            "total_inflight": 0,
            "lifecycle_delivery": {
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
                "captured_at": "2026-11-29T12:00:00+00:00",
            },
            "execution_reconciliation": {
                "storage_available": True,
                "blocking_count": 0,
                "quarantines": [],
                "last_error": None,
                "captured_at": "2026-11-29T12:00:00+00:00",
            },
            "timestamp": "2026-11-29T12:00:00+00:00",
        })

    handlers[OperatorRpcMethod.RUNTIME_STATUS] = delayed_runtime_status

    async def exercise() -> None:
        port = transport.server.sockets[0].getsockname()[1]
        uri = f"ws://127.0.0.1:{port}"
        async with websockets.connect(
            uri,
            extra_headers={
                OPERATOR_INTERNAL_HEALTH_HEADER: "h" * 32,
            },
        ) as websocket:
            request_id = "77ff7214-269f-46f0-a30b-b5d294641b80"
            await websocket.send(rpc_request(
                OperatorRpcMethod.RUNTIME_STATUS,
                request_id=request_id,
            ))
            assert await asyncio.to_thread(request_started.wait, 2.0)

            stop_task = asyncio.create_task(asyncio.to_thread(transport.stop))
            assert await asyncio.to_thread(transport.stopping.wait, 2.0)
            await asyncio.sleep(0)
            assert not stop_task.done()

            release_response.set()
            response = json.loads(
                await asyncio.wait_for(websocket.recv(), timeout=2.0)
            )
            await asyncio.wait_for(stop_task, timeout=2.0)

        assert response["id"] == request_id
        assert response["result"]["engine_state"] == (
            EngineState.DRAINING.value
        )

    with patch.object(dashboard_server, "_RPC_HANDLERS", handlers):
        try:
            transport.start()
            asyncio.run(exercise())
        finally:
            release_response.set()
            transport.stop()

    assert transport.thread is not None
    assert not transport.thread.is_alive()
    assert transport.active_request_count == 0
