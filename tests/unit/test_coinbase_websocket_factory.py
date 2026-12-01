"""Unit contracts for the Coinbase WebSocket factory boundary."""

import logging
from unittest.mock import Mock

import pytest
from coinbase.websocket import WSClientConnectionClosedException

import external.coinbase_websocket as websocket_module
from core.exceptions import WebSocketConnectionError
from external.coinbase_websocket import (
    CoinbaseWebSocketClient,
    CoinbaseWebSocketClientFactory,
)
from external.runtime import build_websocket_client_factory


def test_factory_builds_fresh_public_clients_with_explicit_retry(
    monkeypatch,
) -> None:
    first_sdk = object()
    second_sdk = object()
    sdk_factory = Mock(side_effect=(first_sdk, second_sdk))
    monkeypatch.setattr(websocket_module, "WSClient", sdk_factory)
    factory = CoinbaseWebSocketClientFactory("api-key", "api-secret")
    on_open = Mock(name="on_open")
    on_message = Mock(name="on_message")

    first = factory.create_public(
        on_open=on_open,
        on_message=on_message,
    )
    second = factory.create_public(
        on_open=on_open,
        on_message=on_message,
    )

    assert first is not second
    assert first.get_sdk_client() is first_sdk
    assert second.get_sdk_client() is second_sdk
    assert sdk_factory.call_count == 2
    sdk_factory.assert_called_with(
        verbose=True,
        api_key="api-key",
        api_secret="api-secret",
        on_open=on_open,
        on_message=on_message,
        retry=True,
    )


def test_factory_builds_private_client_without_sdk_retry(monkeypatch) -> None:
    sdk_client = object()
    sdk_factory = Mock(return_value=sdk_client)
    monkeypatch.setattr(websocket_module, "WSUserClient", sdk_factory)
    factory = CoinbaseWebSocketClientFactory("api-key", "api-secret")
    on_open = Mock(name="on_open")
    on_message = Mock(name="on_message")

    client = factory.create_private(
        on_open=on_open,
        on_message=on_message,
    )

    assert client.get_sdk_client() is sdk_client
    sdk_factory.assert_called_once_with(
        verbose=True,
        api_key="api-key",
        api_secret="api-secret",
        on_open=on_open,
        on_message=on_message,
        retry=False,
    )


def test_factory_routes_sdk_logs_only_through_application_root(
    monkeypatch,
) -> None:
    sdk_logger = logging.getLogger("coinbase.WSClient")
    original_handlers = list(sdk_logger.handlers)
    original_propagate = sdk_logger.propagate
    duplicate_handler = logging.StreamHandler()
    sdk_logger.addHandler(duplicate_handler)
    sdk_logger.propagate = False
    monkeypatch.setattr(websocket_module, "WSUserClient", Mock(return_value=object()))

    try:
        CoinbaseWebSocketClientFactory("api-key", "api-secret").create_private(
            on_open=Mock(),
            on_message=Mock(),
        )

        assert sdk_logger.handlers == []
        assert sdk_logger.propagate is True
    finally:
        sdk_logger.handlers[:] = original_handlers
        sdk_logger.propagate = original_propagate


def test_wrapper_translates_only_coinbase_connection_close() -> None:
    sdk_client = Mock(name="sdk_client")
    sdk_error = WSClientConnectionClosedException("socket closed")
    sdk_client.sleep_with_exception_check.side_effect = sdk_error
    client = CoinbaseWebSocketClient(sdk_client)

    with pytest.raises(
        WebSocketConnectionError,
        match="socket closed",
    ) as raised:
        client.sleep_with_exception_check(1)

    assert raised.value.__cause__ is sdk_error

    unrelated = RuntimeError("different failure")
    sdk_client.sleep_with_exception_check.side_effect = unrelated
    with pytest.raises(RuntimeError, match="different failure"):
        client.sleep_with_exception_check(1)


def test_wrapper_translates_connection_close_during_open_and_subscribe() -> None:
    for operation in ("open", "subscribe"):
        sdk_client = Mock(name=f"{operation}_sdk_client")
        sdk_error = WSClientConnectionClosedException(
            f"socket closed during {operation}"
        )
        getattr(sdk_client, operation).side_effect = sdk_error
        client = CoinbaseWebSocketClient(sdk_client)

        with pytest.raises(WebSocketConnectionError) as raised:
            if operation == "open":
                client.connect()
            else:
                client.subscribe(products=("BTC-USDC",), channels=("ticker",))

        assert raised.value.__cause__ is sdk_error


def test_runtime_builder_does_not_open_a_connection() -> None:
    factory = build_websocket_client_factory("api-key", "api-secret")

    assert isinstance(factory, CoinbaseWebSocketClientFactory)
