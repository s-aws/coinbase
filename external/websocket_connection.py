"""Shared mechanical lifecycle for public and authenticated WebSockets.

Connection policy remains with each caller.  This module performs only the
common create/connect/subscribe/poll/disconnect sequence and translates no
owner-specific state.
"""

from __future__ import annotations

from threading import Event
from typing import Callable, Optional, Protocol, Sequence

from core.exceptions import WebSocketConnectionError


class _WebSocketClient(Protocol):
    def connect(self) -> None: ...

    def disconnect(self) -> None: ...

    def subscribe(
        self,
        *,
        products: Sequence[str],
        channels: Sequence[str],
    ) -> None: ...

    def sleep_with_exception_check(
        self,
        duration: float,
    ) -> Optional[bool]: ...


class _WebSocketClientBuilder(Protocol):
    def __call__(
        self,
        *,
        on_open: Callable[[], None],
        on_message: Callable[[str], None],
    ) -> _WebSocketClient: ...


def run_websocket_connection(
    *,
    client_builder: _WebSocketClientBuilder,
    products: Sequence[str],
    channels: Sequence[str],
    on_open: Callable[[], None],
    on_message: Callable[[str], None],
    shutdown_event: Event,
    reconnect_event: Optional[Event] = None,
    reconnect_on_close: bool = False,
    on_connection_closed: Optional[Callable[[Exception], None]] = None,
    on_disconnect_failed: Optional[Callable[[Exception], None]] = None,
) -> bool:
    """Run one connection attempt and return whether its owner should retry."""

    if shutdown_event.is_set() or not channels:
        return False

    ws_client = client_builder(
        on_open=on_open,
        on_message=on_message,
    )

    connection_attempted = False
    should_reconnect = False
    try:
        if shutdown_event.is_set():
            return False
        # The Coinbase wrapper records connection intent before SDK open.
        # Close even a partially opened client during cleanup.
        connection_attempted = True
        ws_client.connect()
        if shutdown_event.is_set():
            return False
        ws_client.subscribe(
            products=products,
            channels=channels,
        )

        while not shutdown_event.is_set():
            if reconnect_event is not None and reconnect_event.is_set():
                should_reconnect = True
                break
            if ws_client.sleep_with_exception_check(1):
                break
    except WebSocketConnectionError as error:
        should_reconnect = reconnect_on_close
        if on_connection_closed is not None:
            on_connection_closed(error)
    finally:
        if connection_attempted:
            try:
                ws_client.disconnect()
            except Exception as error:
                # Cleanup failures never mask the connection failure that
                # caused the worker to unwind.
                if on_disconnect_failed is not None:
                    try:
                        on_disconnect_failed(error)
                    except Exception:
                        pass

    return should_reconnect
