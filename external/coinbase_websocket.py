"""Coinbase WebSocket client wrapper.

Provides a clean abstraction layer for WebSocket connections to Coinbase.
Encapsulates the SDK WebSocket client and provides type-safe event handling.

This allows:
- Testing with mock implementations
- Swapping implementations without affecting business logic
- Consistent event handling across subscriptions
- Clear documentation of event flows

Usage:
    >>> from external.coinbase_websocket import CoinbaseWebSocketClient
    >>> from coinbase.websocket import WSClient
    >>> 
    >>> def on_message(message):
    ...     print(f"Received: {message}")
    >>> 
    >>> ws_client = WSClient(api_key=..., api_secret=...)
    >>> client = CoinbaseWebSocketClient(ws_client)
    >>> client.connect()
    >>> client.subscribe(
    ...     products=['BTC-USDC', 'ETH-USDC'],
    ...     channels=['ticker', 'level2'],
    ...     on_message=on_message
    ... )
"""

import logging
from typing import Any, Callable, Dict, List, Optional, Sequence

from coinbase.websocket import (
    WSClient,
    WSClientConnectionClosedException,
    WSUserClient,
)

from core.exceptions import WebSocketConnectionError


def _route_sdk_logs_through_application() -> None:
    """Remove the SDK's duplicate console sink and retain root propagation."""

    sdk_logger = logging.getLogger("coinbase.WSClient")
    for handler in tuple(sdk_logger.handlers):
        sdk_logger.removeHandler(handler)
    sdk_logger.propagate = True


class CoinbaseWebSocketClient:
    """Wrapper around Coinbase WebSocket SDK client.
    
    Provides a clean interface for WebSocket subscriptions and event handling.
    Manages connection lifecycle and message routing.
    """
    
    def __init__(self, sdk_client: Any):
        """Initialize with a Coinbase SDK WSClient.
        
        Args:
            sdk_client: Initialized WSClient or WSUserClient instance
        
        Raises:
            ValueError: If sdk_client is None
        """
        if sdk_client is None:
            raise ValueError("sdk_client cannot be None")
        self._client = sdk_client
        self._is_connected = False
        self._message_callbacks: List[Callable] = []
        self._error_callbacks: List[Callable] = []
    
    # ========================================================================
    # Connection Management
    # ========================================================================
    
    def connect(self) -> None:
        """Establish WebSocket connection.
        
        Opens the SDK WebSocket connection. Subscribe after this method
        returns.
        
        Raises:
            Exception: If connection fails
        
        Examples:
            >>> client = CoinbaseWebSocketClient(ws_client)
            >>> client.connect()
            >>> client.subscribe(products=['BTC-USDC'], channels=['ticker'])
        """
        self._is_connected = True
        try:
            self._client.open()
        except WSClientConnectionClosedException as exc:
            raise WebSocketConnectionError(str(exc)) from exc
    
    def disconnect(self) -> None:
        """Disconnect from WebSocket.
        
        Closes the connection gracefully. Safe to call multiple times.
        
        Examples:
            >>> client.disconnect()
        """
        self._is_connected = False
        self._client.close()
    
    def is_connected(self) -> bool:
        """Check if currently connected.
        
        Returns:
            True if connected to WebSocket, False otherwise
        
        Examples:
            >>> if client.is_connected():
            ...     print("Connected")
        """
        return self._is_connected
    
    # ========================================================================
    # Subscription Management
    # ========================================================================
    
    def subscribe(
        self,
        products: Sequence[str],
        channels: Sequence[str],
        on_message: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_error: Optional[Callable[[str], None]] = None
    ) -> None:
        """Subscribe to WebSocket channels.
        
        Sets up subscriptions for specified products and channels.
        Call after connect().
        
        Args:
            products: List of product IDs (e.g., ['BTC-USDC', 'ETH-USDC'])
            channels: Channels valid for the selected public or private SDK client role
            on_message: Callback function for messages (optional)
            on_error: Callback function for errors (optional)
        
        Raises:
            ValueError: If products or channels list is empty
        
        Examples:
            >>> def handle_message(msg):
            ...     print(f"Got message: {msg}")
            >>> 
            >>> client.subscribe(
            ...     products=['BTC-USDC', 'ETH-USDC'],
            ...     channels=['ticker', 'level2'],
            ...     on_message=handle_message
            ... )
        """
        if not products:
            raise ValueError("products list cannot be empty")
        if not channels:
            raise ValueError("channels list cannot be empty")
        
        try:
            # Register callbacks if provided
            if on_message:
                self.on_message(on_message)
            if on_error:
                self.on_error(on_error)

            # Configure subscription
            for channel in channels:
                if channel == "user":
                    # User channel requires authentication (default)
                    self._client.subscribe(
                        product_ids=products,
                        channels=[channel]
                    )
                else:
                    # The selected SDK client role also owns private balance/heartbeat channels
                    self._client.subscribe(
                        product_ids=products,
                        channels=[channel]
                    )
        except WSClientConnectionClosedException as exc:
            raise WebSocketConnectionError(str(exc)) from exc
    
    def unsubscribe(
        self,
        products: Optional[List[str]] = None,
        channels: Optional[List[str]] = None
    ) -> None:
        """Unsubscribe from channels.
        
        Args:
            products: Specific products to unsubscribe from (optional, all if None)
            channels: Only the first supplied channel is forwarded. With no
                products or channels this helper closes the SDK connection.
        
        Examples:
            >>> client.unsubscribe(products=['BTC-USDC'], channels=['ticker'])
            >>> client.unsubscribe(channels=['level2'])  # Unsubscribe from all products
        """
        if products or channels:
            self._client.unsubscribe(
                product_ids=products,
                channel=channels[0] if channels else None
            )
        else:
            # Unsubscribe from everything
            self._client.close()
    
    # ========================================================================
    # Event Handling
    # ========================================================================
    
    def on_message(self, callback: Callable[[Dict[str, Any]], None]) -> None:
        """Register a callback for WebSocket messages.
        
        The callback will be called with each message dict received.
        
        Args:
            callback: Function(message_dict) -> None
        
        Examples:
            >>> def handle_message(msg):
            ...     print(f"Message type: {msg.get('type')}")
            >>> 
            >>> client.on_message(handle_message)
        """
        self._message_callbacks.append(callback)
        # Register with SDK client
        self._client.on_message(callback)
    
    def on_error(self, callback: Callable[[str], None]) -> None:
        """Register a callback for WebSocket errors.
        
        The callback will be called with error messages.
        
        Args:
            callback: Function(error_message: str) -> None
        
        Examples:
            >>> def handle_error(error):
            ...     print(f"WebSocket error: {error}")
            >>> 
            >>> client.on_error(handle_error)
        """
        self._error_callbacks.append(callback)
        # Register with SDK client
        self._client.on_error(callback)
    
    def on_open(self, callback: Callable[[], None]) -> None:
        """Register a callback for when connection opens.
        
        Args:
            callback: Function() -> None
        
        Examples:
            >>> def on_connect():
            ...     print("Connected to WebSocket")
            >>> 
            >>> client.on_open(on_connect)
        """
        self._client.on_open(callback)
    
    def on_close(self, callback: Callable[[], None]) -> None:
        """Register a callback for when connection closes.
        
        Args:
            callback: Function() -> None
        
        Examples:
            >>> def on_disconnect():
            ...     print("Disconnected from WebSocket")
            >>> 
            >>> client.on_close(on_disconnect)
        """
        self._client.on_close(callback)
    
    # ========================================================================
    # Utility Methods
    # ========================================================================
    
    def sleep_with_exception_check(
        self,
        duration: float,
    ) -> Optional[bool]:
        """Sleep while checking for connection exceptions.
        
        Delegates to the underlying SDK client's sleep_with_exception_check method.
        Used in connection maintenance loops.
        
        Args:
            duration: Duration to sleep in seconds
        
        Returns:
            The SDK close signal, which may be ``None`` during normal polling.
        
        Raises:
            WebSocketConnectionError: If the Coinbase connection is lost.
        
        Examples:
            >>> while True:
            ...     if client.sleep_with_exception_check(1):
            ...         break
        """
        try:
            return self._client.sleep_with_exception_check(duration)
        except WSClientConnectionClosedException as exc:
            raise WebSocketConnectionError(str(exc)) from exc
    
    def get_sdk_client(self) -> Any:
        """Get the underlying SDK client (for advanced use only).
        
        Use with caution - direct SDK access bypasses abstraction.
        
        Returns:
            The underlying Coinbase WSClient or WSUserClient
        
        Examples:
            >>> sdk_client = client.get_sdk_client()
            >>> # Advanced operations...
        """
        return self._client


class CoinbaseWebSocketClientFactory:
    """Build fresh Coinbase wrappers for their owning runtime components.

    The factory is shared across worker threads but retains only immutable
    credential references. Every call constructs a distinct SDK client and
    wrapper; connection lifecycle remains with the caller.
    """

    __slots__ = ("_api_key", "_api_secret")

    def __init__(
        self,
        api_key: Optional[str],
        api_secret: Optional[str],
    ) -> None:
        self._api_key = api_key
        self._api_secret = api_secret

    def create_public(
        self,
        *,
        on_open: Callable[[], None],
        on_message: Callable[[str], None],
    ) -> CoinbaseWebSocketClient:
        """Create one public client with the retained SDK retry policy."""

        sdk_client = WSClient(
            verbose=True,
            api_key=self._api_key,
            api_secret=self._api_secret,
            on_open=on_open,
            on_message=on_message,
            retry=True,
        )
        _route_sdk_logs_through_application()
        return CoinbaseWebSocketClient(sdk_client)

    def create_private(
        self,
        *,
        on_open: Callable[[], None],
        on_message: Callable[[str], None],
    ) -> CoinbaseWebSocketClient:
        """Create one private client for the engine-owned reconnect loop."""

        sdk_client = WSUserClient(
            verbose=True,
            api_key=self._api_key,
            api_secret=self._api_secret,
            on_open=on_open,
            on_message=on_message,
            retry=False,
        )
        _route_sdk_logs_through_application()
        return CoinbaseWebSocketClient(sdk_client)
