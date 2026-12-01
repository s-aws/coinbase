"""Coinbase REST API client wrapper.

Provides a clean abstraction layer for all Coinbase REST API interactions.
Encapsulates the SDK client and provides type-safe methods for API operations.

This allows:
- Testing with mock implementations
- Swapping implementations without affecting business logic
- Consistent error handling across API calls
- Clear documentation of what data flows between layers

Usage:
    >>> from external.coinbase_client import CoinbaseRestClient
    >>> from coinbase.rest import RESTClient
    >>> 
    >>> sdk_client = RESTClient(api_key=..., api_secret=...)
    >>> client = CoinbaseRestClient(sdk_client)
    >>> 
    >>> products = client.get_products(['BTC-USDC', 'ETH-USDC'])
    >>> wallets = client.get_account_wallets()
"""

import math
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Optional, TypeVar

from coinbase.rest import RESTClient
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import HTTPError
from requests.exceptions import Timeout as RequestsTimeout

from core.models import Product, Wallet, Position, Order
from core.enums import (
    ContractExpiryType,
    OrderSide,
    ProductType,
    ProductVenue,
    TimeInForce,
)
from core.exceptions import CoinbaseAPIError
from logging_service import get_logger


logger = get_logger("CoinbaseRestClient")

_LIMIT_ORDER_TRANSPORT_RETRY_DELAYS_SECONDS = (0.25, 1.0)
_LIMIT_ORDER_TRANSPORT_EXCEPTIONS = (
    RequestsConnectionError,
    RequestsTimeout,
)
_READ_ONLY_RATE_LIMIT_RETRY_DELAYS_SECONDS = (1.0, 2.0)
_READ_ONLY_RATE_LIMIT_MAX_DELAY_SECONDS = 60.0
_READ_ONLY_MISSING_BUDGET_SPACING_SECONDS = 0.2
_READ_ONLY_EPOCH_RESET_THRESHOLD_SECONDS = 1_000_000_000
_READ_GATE_INIT_LOCK = threading.Lock()
_ReadResult = TypeVar("_ReadResult")


@dataclass(frozen=True)
class _ReadAdmission:
    """One exclusive read lease from the shared adapter gate."""

    generation: int
    recovery_probe: bool


@dataclass(frozen=True)
class _ReadRateLimitBudget:
    """Normalized successful-response rate-limit evidence."""

    remaining: Optional[float]
    reset_delay_seconds: Optional[float]


class _ReadOnlyRateLimitGate:
    """Serialize reads and share proactive quota/cooldown state."""

    def __init__(
        self,
        *,
        missing_budget_spacing_seconds: float = (
            _READ_ONLY_MISSING_BUDGET_SPACING_SECONDS
        ),
    ) -> None:
        if missing_budget_spacing_seconds < 0:
            raise ValueError("missing_budget_spacing_seconds cannot be negative")
        self._condition = threading.Condition()
        self._blocked_until = 0.0
        self._next_admission_at = 0.0
        self._missing_budget_spacing_seconds = missing_budget_spacing_seconds
        self._limited = False
        self._in_flight = False
        self._generation = 0

    def enter(self) -> _ReadAdmission:
        """Wait for one exclusive normal or post-cooldown read lease."""

        with self._condition:
            while True:
                if self._in_flight:
                    self._condition.wait()
                    continue
                now = time.monotonic()
                admission_at = self._next_admission_at
                if self._limited:
                    admission_at = max(admission_at, self._blocked_until)
                remaining = admission_at - now
                if remaining > 0:
                    self._condition.wait(timeout=remaining)
                    continue
                self._generation += 1
                self._in_flight = True
                return _ReadAdmission(
                    generation=self._generation,
                    recovery_probe=self._limited,
                )

    def rate_limited(
        self,
        admission: _ReadAdmission,
        delay_seconds: float,
    ) -> None:
        """Release the active lease, close admission, and extend cooldown."""

        with self._condition:
            if not self._owns_active_lease(admission):
                return
            self._in_flight = False
            self._limited = True
            self._blocked_until = max(
                self._blocked_until,
                time.monotonic() + max(0.0, delay_seconds),
            )
            self._condition.notify_all()

    def succeeded(
        self,
        admission: _ReadAdmission,
        budget: _ReadRateLimitBudget,
    ) -> None:
        """Release one read and update proactive quota admission state."""

        with self._condition:
            if not self._owns_active_lease(admission):
                return
            self._in_flight = False
            now = time.monotonic()
            if admission.recovery_probe:
                self._limited = False
                self._blocked_until = 0.0

            if budget.remaining is None:
                self._next_admission_at = max(
                    self._next_admission_at,
                    now + self._missing_budget_spacing_seconds,
                )
            elif budget.remaining <= 0:
                reset_delay = max(
                    budget.reset_delay_seconds or 0.0,
                    self._missing_budget_spacing_seconds,
                )
                self._limited = True
                self._blocked_until = max(
                    self._blocked_until,
                    now + reset_delay,
                )
                self._next_admission_at = max(
                    self._next_admission_at,
                    self._blocked_until,
                )
            else:
                self._next_admission_at = now
            self._condition.notify_all()

    def abandoned(self, admission: _ReadAdmission) -> None:
        """Release a failed read without discarding active cooldown state."""

        with self._condition:
            if not self._owns_active_lease(admission):
                return
            self._in_flight = False
            self._condition.notify_all()

    def _owns_active_lease(self, admission: _ReadAdmission) -> bool:
        return self._in_flight and admission.generation == self._generation


def _bounded_rate_limit_delay(delay_seconds: float) -> float:
    return min(
        _READ_ONLY_RATE_LIMIT_MAX_DELAY_SECONDS,
        max(0.0, delay_seconds),
    )


def _rate_limit_reset_delay(value: Any) -> Optional[float]:
    """Normalize a relative, epoch, or HTTP-date reset value."""

    if value in (None, ""):
        return None
    try:
        parsed_reset = float(value)
    except (TypeError, ValueError):
        try:
            reset_at = parsedate_to_datetime(str(value))
        except (TypeError, ValueError, OverflowError):
            return None
        if reset_at.tzinfo is None:
            reset_at = reset_at.replace(tzinfo=timezone.utc)
        delay = (
            reset_at.astimezone(timezone.utc) - datetime.now(timezone.utc)
        ).total_seconds()
        return _bounded_rate_limit_delay(delay)
    if not math.isfinite(parsed_reset) or parsed_reset < 0:
        return None
    now = time.time()
    # Relative reset delays are small. Epoch values remain epoch values even
    # when clock skew or scheduling means the advertised instant just passed.
    delay = (
        parsed_reset - now
        if parsed_reset >= _READ_ONLY_EPOCH_RESET_THRESHOLD_SECONDS
        else parsed_reset
    )
    return _bounded_rate_limit_delay(delay)


def _successful_rate_limit_budget(result: Any) -> _ReadRateLimitBudget:
    """Read SDK-injected rate-limit fields without changing the payload."""

    if isinstance(result, Mapping):
        raw_remaining = result.get(
            "rate_limit_remaining",
            result.get("x-ratelimit-remaining"),
        )
        raw_reset = result.get(
            "rate_limit_reset",
            result.get("x-ratelimit-reset"),
        )
    else:
        raw_remaining = getattr(result, "rate_limit_remaining", None)
        raw_reset = getattr(result, "rate_limit_reset", None)

    remaining: Optional[float] = None
    if raw_remaining not in (None, ""):
        try:
            parsed_remaining = float(raw_remaining)
        except (TypeError, ValueError):
            parsed_remaining = math.nan
        if math.isfinite(parsed_remaining):
            remaining = max(0.0, parsed_remaining)

    return _ReadRateLimitBudget(
        remaining=remaining,
        reset_delay_seconds=_rate_limit_reset_delay(raw_reset),
    )


def _rate_limit_retry_delay(error: HTTPError, fallback_seconds: float) -> float:
    """Resolve a bounded delay from standard or Coinbase rate-limit headers."""

    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None)
    retry_after = headers.get("Retry-After") if headers is not None else None
    delay: Optional[float] = None
    if retry_after not in (None, ""):
        try:
            delay = float(retry_after)
        except (TypeError, ValueError):
            try:
                retry_at = parsedate_to_datetime(str(retry_after))
            except (TypeError, ValueError, OverflowError):
                retry_at = None
            if retry_at is not None:
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                delay = (
                    retry_at.astimezone(timezone.utc)
                    - datetime.now(timezone.utc)
                ).total_seconds()

    if delay is None and headers is not None:
        delay = _rate_limit_reset_delay(headers.get("x-ratelimit-reset"))

    if delay is None:
        delay = fallback_seconds
    return _bounded_rate_limit_delay(delay)


class CoinbaseRestClient:
    """Wrapper around Coinbase REST SDK client.
    
    Provides type-safe methods for interacting with Coinbase Advanced API.
    Handles response parsing and error handling consistently.
    """
    
    def __init__(self, sdk_client: RESTClient):
        """Initialize with a Coinbase SDK RESTClient.
        
        Args:
            sdk_client: Initialized coinbase.rest.RESTClient instance
        
        Raises:
            ValueError: If sdk_client is None
        """
        if sdk_client is None:
            raise ValueError("sdk_client cannot be None")
        self._client = sdk_client
        self._read_rate_limit_gate = _ReadOnlyRateLimitGate()

    def _get_read_rate_limit_gate(self) -> _ReadOnlyRateLimitGate:
        """Return the instance gate, including for legacy ``__new__`` tests."""

        gate = getattr(self, "_read_rate_limit_gate", None)
        if gate is not None:
            return gate
        with _READ_GATE_INIT_LOCK:
            gate = getattr(self, "_read_rate_limit_gate", None)
            if gate is None:
                gate = _ReadOnlyRateLimitGate()
                self._read_rate_limit_gate = gate
        return gate

    def _call_read_only(
        self,
        operation: str,
        call: Callable[..., _ReadResult],
        /,
        *args: Any,
        **kwargs: Any,
    ) -> _ReadResult:
        """Run one read through serialized quota admission and bounded retry."""

        gate = self._get_read_rate_limit_gate()
        max_attempts = len(_READ_ONLY_RATE_LIMIT_RETRY_DELAYS_SECONDS) + 1
        for attempt_number in range(1, max_attempts + 1):
            admission = gate.enter()
            try:
                result = call(*args, **kwargs)
            except HTTPError as error:
                response = getattr(error, "response", None)
                if getattr(response, "status_code", None) != 429:
                    gate.abandoned(admission)
                    raise
                fallback_delay = _READ_ONLY_RATE_LIMIT_RETRY_DELAYS_SECONDS[
                    min(
                        attempt_number - 1,
                        len(_READ_ONLY_RATE_LIMIT_RETRY_DELAYS_SECONDS) - 1,
                    )
                ]
                retry_delay = _rate_limit_retry_delay(error, fallback_delay)
                gate.rate_limited(admission, retry_delay)
                if attempt_number >= max_attempts:
                    raise
                logger.warning(
                    "Retrying Coinbase read-only REST call after rate limit "
                    "(operation=%s failed_attempt=%d next_attempt=%d "
                    "max_attempts=%d retry_delay_seconds=%.3f)",
                    operation,
                    attempt_number,
                    attempt_number + 1,
                    max_attempts,
                    retry_delay,
                )
                continue
            except Exception:
                gate.abandoned(admission)
                raise
            gate.succeeded(admission, _successful_rate_limit_budget(result))
            return result
        raise AssertionError("read-only REST retry loop exhausted unexpectedly")
    
    # ========================================================================
    # Account & Wallet Methods
    # ========================================================================
    
    def get_account_wallets(self) -> Dict[str, Wallet]:
        """Retrieve active wallets from the SDK's first accounts page.
        
        Fetches one accounts page; this helper does not exhaust pagination.
        Filters out deleted accounts.
        
        Returns:
            Dictionary mapping currency codes (e.g., 'BTC', 'USDC') to Wallet instances.
            Structure: {'BTC': Wallet(...), 'USDC': Wallet(...), ...}
        
        Raises:
            Exception: If API call fails (authentication, network, etc.)
        
        Examples:
            >>> wallets = client.get_account_wallets()
            >>> btc_wallet = wallets.get('BTC')
            >>> if btc_wallet:
            ...     print(f"BTC available: {btc_wallet.available_balance}")
        """
        accounts_list = self._call_read_only(
            "get_accounts",
            self._client.get_accounts,
        )["accounts"]
        
        wallets = {}
        for account in accounts_list:
            if account.get("deleted_at") is None:
                currency = account.get("currency")
                wallet = Wallet.from_dict(account)
                wallets[currency] = wallet
        
        return wallets
    
    def get_transaction_summary(
        self,
        product_type: Optional[ProductType] = None,
        contract_expiry_type: Optional[ContractExpiryType] = None,
        product_venue: Optional[ProductVenue] = None,
    ) -> Dict[str, Any]:
        """Retrieve account transaction summary.
        
        Gets aggregate data on transaction fees and volumes. Optional filters
        are forwarded using the Coinbase SDK's exact parameter names. When no
        filters are supplied, the SDK is called without keyword arguments to
        preserve the existing unfiltered behavior.

        Args:
            product_type: Optional Coinbase product-type filter.
            contract_expiry_type: Optional futures contract-expiry filter.
            product_venue: Optional Coinbase product-venue filter.
        
        Returns:
            Dictionary with transaction summary data
        
        Raises:
            Exception: If API call fails
        
        Examples:
            >>> summary = client.get_transaction_summary()
            >>> fees = summary.get('total_fees')
        """
        filters = {}
        if product_type is not None:
            filters["product_type"] = product_type.value
        if contract_expiry_type is not None:
            filters["contract_expiry_type"] = contract_expiry_type.value
        if product_venue is not None:
            filters["product_venue"] = product_venue.value

        response = self._call_read_only(
            "get_transaction_summary",
            self._client.get_transaction_summary,
            **filters,
        )
        return response.to_dict() if hasattr(response, 'to_dict') else response
    
    # ========================================================================
    # Product Methods
    # ========================================================================
    
    def get_product(self, product_id: str) -> Optional[Product]:
        """Retrieve a single product by ID.
        
        Args:
            product_id: The product identifier (e.g., 'BTC-USDC', 'BIP-20DEC30-CDE')
        
        Returns:
            Product instance if found, None if product doesn't exist
        
        Raises:
            Exception: If API call fails
        
        Examples:
            >>> product = client.get_product('BTC-USDC')
            >>> if product:
            ...     print(f"Price increment: {product.price_increment}")
        """
        try:
            response = self._call_read_only(
                "get_product",
                self._client.get_product,
                product_id,
            )
            data = response.to_dict() if hasattr(response, 'to_dict') else response
            return Product.from_dict(data)
        except Exception as e:
            # Check if it's a 404 - product not found
            if "404" in str(e) or "not found" in str(e).lower():
                return None
            raise
    
    def get_products(self, product_ids: List[str]) -> Dict[str, Product]:
        """Retrieve multiple products by ID.
        
        Filters out trading-disabled products.
        
        Args:
            product_ids: List of product identifiers
        
        Returns:
            Dictionary mapping product_id to Product instances.
            Trading-disabled products are excluded.
        
        Raises:
            Exception: If any API call fails
        
        Examples:
            >>> products = client.get_products(['BTC-USDC', 'ETH-USDC'])
            >>> btc = products['BTC-USDC']
            >>> print(f"BTC price increment: {btc.price_increment}")
        """
        products = {}
        
        for product_id in product_ids:
            try:
                product = self.get_product(product_id)
                if product and not product.trading_disabled:
                    products[product_id] = product
            except Exception:
                # Skip products that fail to load
                continue
        
        return products
    
    # ========================================================================
    # Order Methods
    # ========================================================================
    
    def get_open_orders(self) -> Dict[str, Order]:
        """Retrieve all open orders.
        
        Returns:
            Dictionary mapping client_order_id to Order instances
        
        Raises:
            Exception: If API call fails
        
        Examples:
            >>> open_orders = client.get_open_orders()
            >>> for client_id, order in open_orders.items():
            ...     print(f"Order {client_id}: {order.product_id} {order.order_side}")
        """
        orders_list = self._call_read_only(
            "list_orders",
            self._client.list_orders,
            order_status=["OPEN"],
        ).to_dict()["orders"]
        
        orders = {}
        for order_data in orders_list:
            client_order_id = order_data.get("client_order_id")
            order = Order.from_dict(order_data)
            orders[client_order_id] = order
        
        return orders
    
    def place_limit_order(
        self,
        product_id: str,
        side: str,
        limit_price: str,
        base_size: str = None,
        quote_size: str = None,
        client_order_id: str = None,
        post_only: bool = False,
        time_in_force: str = TimeInForce.GOOD_UNTIL_CANCELLED.value
    ) -> Dict[str, Any]:
        """Place a limit order.

        Returns the SDK response shape (Coinbase Advanced Trade
        ``CreateOrderResponse``):

        .. code-block:: python

            {
                "success": True,
                "success_response": {
                    "order_id": "...",        # exchange-assigned id
                    "client_order_id": "...", # the id we sent
                    "product_id": "...",
                    "side": "BUY" | "SELL",
                },
                "order_configuration": {...},
                "failure_reason": "...",        # only on success=False
                "error_response": {...},        # only on success=False
            }

        NOTE: Earlier versions of this method tried to coerce the
        response into an :class:`Order` via ``Order.from_dict``, but
        ``Order.from_dict`` expects ``side``/``order_side`` at the top
        level whereas the SDK nests them under ``success_response``.
        That coercion raised on every successful place call (silently
        swallowed by the broad ``except`` in
        ``StealthOrderManager.reveal_order_slice``), causing the
        stealth manager to lose the link between the placement and the
        stealth order it belongs to. The fix is to return the raw dict
        \u2014 every existing caller already treats it as such.
        """
        # Use limit_order_gtc() which works with the current SDK
        # (time_in_force param is ignored as SDK uses GTC for this method)
        response = self.limit_order_gtc(
            product_id=product_id,
            side=side,
            limit_price=limit_price,
            base_size=base_size,
            quote_size=quote_size,
            client_order_id=client_order_id,
            post_only=post_only
        )

        return response.to_dict() if hasattr(response, 'to_dict') else response

    def cancel_order(self, client_order_id: str) -> bool:
        """Cancel a single order by client order ID.
        
        Coinbase accepts either order_id (exchange-assigned) or client_order_id (ours).
        We use client_order_id because:
        - We always have it (we generate it for every order)
        Hidden local orders have no exchange placement to cancel. Managed
        stealth cancellation uses the bridge's persisted withdrawal intent;
        this legacy wrapper does not establish logical stealth state.
        
        Args:
            client_order_id: The client order ID we generated for this order
        
        Returns:
            Truthiness of a nonempty SDK result collection. Per-order success
            is not inspected, so this return value does not prove cancellation.
        
        Raises:
            Exception: If API call fails
        
        Examples:
            >>> success = client.cancel_order('550e8400-e29b-41d4-a716-446655440000')
            >>> if success:
            ...     print("Order cancelled")
        """
        result = self._client.cancel_orders([client_order_id])
        return result and len(result) > 0
    
    # ========================================================================
    # Futures Methods
    # ========================================================================
    
    def get_futures_positions(self) -> Dict[str, Position]:
        """Retrieve all open futures positions.
        
        Returns empty dict if no open positions.
        
        Returns:
            Dictionary mapping product_id to Position instances
        
        Raises:
            Exception: If API call fails
        
        Examples:
            >>> positions = client.get_futures_positions()
            >>> if 'BIP-20DEC30-CDE' in positions:
            ...     pos = positions['BIP-20DEC30-CDE']
            ...     print(f"Contracts: {pos.number_of_contracts}")
        """
        futures_response = self._call_read_only(
            "list_futures_positions",
            self._client.list_futures_positions,
        ).to_dict()
        futures_list = futures_response.get("positions", [])
        
        positions = {}
        for position_data in futures_list:
            product_id = position_data.get("product_id")
            position = Position.from_dict(position_data)
            positions[product_id] = position
        
        return positions
    
    # ========================================================================
    # Portfolio Methods
    # ========================================================================
    
    def get_portfolio(self, portfolio_id: str) -> Dict[str, Any]:
        """Retrieve a specific portfolio.
        
        Args:
            portfolio_id: The portfolio ID
        
        Returns:
            Portfolio data dictionary
        
        Raises:
            Exception: If API call fails
        
        Examples:
            >>> portfolio = client.get_portfolio('default')
            >>> balance = portfolio.get('breakdown', {}).get('total_balance')
        """
        return self._call_read_only(
            "get_portfolio",
            self._client.get_portfolio,
            portfolio_id,
        ).to_dict()
    
    def list_portfolios(self) -> List[Dict[str, Any]]:
        """List all portfolios.
        
        Returns:
            List of portfolio data dictionaries
        
        Raises:
            Exception: If API call fails
        
        Examples:
            >>> portfolios = client.list_portfolios()
            >>> for portfolio in portfolios:
            ...     print(f"Portfolio: {portfolio['name']}")
        """
        response = self._call_read_only(
            "list_portfolios",
            self._client.list_portfolios,
        )
        return response.to_dict().get("portfolios", [])
    
    # ========================================================================
    # Pass-through Methods (Raw SDK Access)
    # ========================================================================
    
    def get_product_dict(self, product_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve a single product by ID as a raw dict.
        
        Raw pass-through to SDK for use cases that need dict instead of Product object.
        
        Args:
            product_id: The product identifier (e.g., 'BTC-USDC')
        
        Returns:
            Product data dict if found
        
        Raises:
            Exception: If API call fails
        """
        try:
            response = self._call_read_only(
                "get_product",
                self._client.get_product,
                product_id,
            )
            return response.to_dict() if hasattr(response, 'to_dict') else response
        except Exception as e:
            if "404" in str(e) or "not found" in str(e).lower():
                raise CoinbaseAPIError(
                    "Coinbase product was not found",
                    status_code=404,
                    api_error_code="product_not_found",
                ) from e
            raise
    
    def get_accounts(self) -> Dict[str, Any]:
        """Get raw accounts data from SDK.
        
        Returns:
            Raw response dict with 'accounts' key
        
        Raises:
            Exception: If API call fails
        """
        response = self._call_read_only(
            "get_accounts",
            self._client.get_accounts,
        )
        return response.to_dict() if hasattr(response, 'to_dict') else response
    
    def list_orders(
        self,
        order_status: Optional[List[str]] = None,
        cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List orders with optional status and pagination cursor.
        
        Args:
            order_status: List of order statuses to filter (e.g., ['OPEN', 'FILLED'])
            cursor: Opaque cursor returned by the previous page.
        
        Returns:
            Raw SDK response object (call .to_dict() to get dict)
        
        Raises:
            Exception: If API call fails
        """
        kwargs: Dict[str, Any] = {"order_status": order_status}
        if cursor is not None:
            kwargs["cursor"] = cursor
        return self._call_read_only(
            "list_orders",
            self._client.list_orders,
            **kwargs,
        )

    def get_order(self, order_id: str) -> Dict[str, Any]:
        """Get one order by its exchange-assigned ID."""

        return self._call_read_only(
            "get_order",
            self._client.get_order,
            order_id=order_id,
        )

    def list_fills(
        self,
        *,
        order_id: Optional[str] = None,
        product_id: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        cursor: Optional[str] = None,
        limit: int = 100,
    ) -> Dict[str, Any]:
        """List historical fills (per-match trade records).

        Wraps Coinbase's ``GET /api/v3/brokerage/orders/historical/fills``.
        Used by authoritative execution reconciliation to page exact fills
        that cumulative WebSocket order observations cannot reconstruct.
        ``entry_id`` is the fill-ledger idempotency key; ``trade_id`` and the
        exchange order ID remain immutable exchange evidence.

        Args:
            order_id: Filter to a single exchange order id.
            product_id: Filter to one product (e.g. ``"BTC-USDC"``).
            start_date: ISO-8601 lower bound for ``trade_time``.
            end_date: ISO-8601 upper bound for ``trade_time``.
            cursor: Opaque pagination cursor returned by a prior call.
            limit: Requested page size (defaults to 100).

        Returns:
            Dict with shape ``{"fills": [...], "cursor": "...", "has_next": bool}``.
            Coinbase supplies a cursor without ``has_next``. When absent,
            the wrapper derives ``has_next`` from a nonempty fills page and
            cursor; an empty page terminates pagination. An explicit SDK
            ``has_next`` value is preserved.
            Fields per fill match ``api_reference/orders/list_fills_response.json``.

        Raises:
            Exception: Propagated from the SDK on transport / auth failure.
        """
        # Filter out None values so we don't override SDK defaults.
        # NOTE: parameter names below MUST match the SDK signature
        # ``RESTClient.get_fills(order_ids, product_ids,
        # start_sequence_timestamp, end_sequence_timestamp, ...)``.
        # The SDK accepts ``**kwargs`` and silently DROPS unknown
        # parameter names — passing the user-facing names ``product_id``,
        # ``start_date``, ``end_date`` here makes the filter a no-op and
        # the call returns unfiltered fills.
        kwargs: Dict[str, Any] = {"limit": limit}
        if order_id is not None:
            kwargs["order_ids"] = [order_id]
        if product_id is not None:
            kwargs["product_ids"] = [product_id]
        if start_date is not None:
            kwargs["start_sequence_timestamp"] = start_date
        if end_date is not None:
            kwargs["end_sequence_timestamp"] = end_date
        if cursor is not None:
            kwargs["cursor"] = cursor

        response = self._call_read_only(
            "get_fills",
            self._client.get_fills,
            **kwargs,
        )
        result = dict(response.to_dict() if hasattr(response, "to_dict") else response)
        result.setdefault("has_next", bool(result.get("fills") and result.get("cursor")))
        return result

    def get_candles(
        self,
        product_id: str,
        start: int,
        end: int,
        granularity: str = "ONE_MINUTE",
    ) -> List[Dict[str, Any]]:
        """Fetch historical OHLC candles for a product.

        Wraps Coinbase's ``GET /api/v3/brokerage/products/{product_id}/candles``.
        Used by the operator-owned archival backfill tool to populate the
        optional ``market_candle_1m`` telemetry table retained for future
        analysis. There is currently no runtime reader for that table.

        Coinbase caps each call at **350 candles**, so callers wanting a
        full day of 1-minute data (1440 candles) must page in <=350-candle
        windows. The backfill tool in ``genai_tools/backfill_candles.py``
        does this paging.

        Args:
            product_id: e.g. ``"BTC-USDC"`` or ``"BIT-29MAY26-CDE"``.
            start: Window start as a Unix epoch (seconds).
            end: Window end as a Unix epoch (seconds).
            granularity: One of Coinbase's documented granularity strings;
                ``"ONE_MINUTE"`` (default), ``"FIVE_MINUTE"``, ``"FIFTEEN_MINUTE"``,
                ``"THIRTY_MINUTE"``, ``"ONE_HOUR"``, ``"TWO_HOUR"``,
                ``"SIX_HOUR"``, ``"ONE_DAY"``.

        Returns:
            List of candle dicts with keys ``start, low, high, open, close,
            volume`` (all as strings per Coinbase's response shape). Callers
            must not depend on response ordering.

        Raises:
            Exception: Propagated from the SDK on transport / auth failure.
        """
        response = self._call_read_only(
            "get_candles",
            self._client.get_candles,
            product_id=product_id,
            start=str(int(start)),
            end=str(int(end)),
            granularity=granularity,
        )
        data = response.to_dict() if hasattr(response, "to_dict") else response
        return list(data.get("candles", []) or [])

    def list_futures_positions(self):
        """List all futures positions (raw SDK response).
        
        Returns:
            Raw SDK response object (call .to_dict() to get dict)
        
        Raises:
            Exception: If API call fails
        """
        return self._call_read_only(
            "list_futures_positions",
            self._client.list_futures_positions,
        )
    
    def cancel_orders(self, order_ids: List[str]) -> List[Dict[str, Any]]:
        """Cancel multiple orders by order IDs.
        
        Args:
            order_ids: List of order IDs to cancel
        
        Returns:
            List of cancel results
        
        Raises:
            Exception: If API call fails
        """
        return self._client.cancel_orders(order_ids)
    
    def limit_order_gtc(
        self,
        product_id: str,
        side: str,
        base_size: Optional[str] = None,
        quote_size: Optional[str] = None,
        limit_price: Optional[str] = None,
        client_order_id: Optional[str] = None,
        post_only: bool = False,
        **kwargs
    ):
        """Place a Good-Till-Cancelled (GTC) limit order.
        
        Convenience method that wraps the SDK limit_order_gtc for the most common order type.
        Accepts the parameter names used by the Coinbase SDK.
        
        Args:
            product_id: Trading pair (e.g., 'BTC-USDC')
            side: 'BUY' or 'SELL'
            base_size: Order size in base currency (required)
            quote_size: Order size in quote currency (optional, alternative to base_size)
            limit_price: Limit price as string (required)
            client_order_id: Custom order ID for idempotency
            post_only: If True, order rejected if it would immediately fill
            **kwargs: Additional parameters passed to SDK
        
        Returns:
            Raw SDK response object (call .to_dict() to get dict)
        
        Transport failures are retried with the exact same request and
        ``client_order_id``. Coinbase treats ``client_order_id`` as the
        idempotency boundary for create-order calls, so a lost response can be
        recovered without creating a second order. Explicit exchange
        rejections and non-transport exceptions are never retried here.

        Raises:
            Exception: If API call fails after bounded transport retries or
                required parameters are missing.
        """
        if not client_order_id:
            client_order_id = str(uuid.uuid4())
        
        if not base_size and not quote_size:
            raise ValueError("Either base_size or quote_size must be provided")
        
        if not limit_price:
            raise ValueError("limit_price is required")
        
        # Resolve the request once so every transport retry reuses the exact
        # same idempotency key and payload. Never generate a replacement ID at
        # this boundary; explicit POST_ONLY rejection retries remain owned by
        # StealthOrderManager's separate price ladder.
        request_kwargs = {
            **kwargs,
            "client_order_id": client_order_id,
            "product_id": product_id,
            "side": side,
            "base_size": base_size or quote_size,
            "limit_price": limit_price,
            "post_only": post_only,
        }
        max_attempts = len(_LIMIT_ORDER_TRANSPORT_RETRY_DELAYS_SECONDS) + 1

        for attempt_number in range(1, max_attempts + 1):
            try:
                return self._client.limit_order_gtc(**request_kwargs)
            except _LIMIT_ORDER_TRANSPORT_EXCEPTIONS as transport_error:
                if attempt_number >= max_attempts:
                    raise

                retry_delay = _LIMIT_ORDER_TRANSPORT_RETRY_DELAYS_SECONDS[
                    attempt_number - 1
                ]
                logger.warning(
                    "Retrying GTC limit order after transport failure "
                    "(client_order_id=%s product_id=%s failed_attempt=%d "
                    "next_attempt=%d max_attempts=%d "
                    "retry_delay_seconds=%s exception_type=%s)",
                    client_order_id,
                    product_id,
                    attempt_number,
                    attempt_number + 1,
                    max_attempts,
                    retry_delay,
                    type(transport_error).__name__,
                )
                time.sleep(retry_delay)
    
    def create_order(
        self,
        product_id: str,
        side: str,
        order_type: Optional[str] = None,
        client_order_id: Optional[str] = None,
        order_configuration: Optional[Dict[str, Any]] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """Create an order via SDK.
        
        Flexible pass-through to SDK for all order types.
        Accepts either old-style (order_type) or new-style (order_configuration) parameters.
        
        Args:
            product_id: Trading pair
            side: 'BUY' or 'SELL'
            order_type: Order type (e.g., 'LIMIT', 'MARKET') for old-style orders
            client_order_id: Custom order ID for idempotency
            order_configuration: Order configuration dict (new-style API)
            **kwargs: Additional order parameters
        
        Returns:
            Raw SDK response (may need .to_dict() call)
        
        Raises:
            Exception: If API call fails
        """
        params = {
            'product_id': product_id,
            'side': side,
        }
        
        if order_type:
            params['order_type'] = order_type
        if client_order_id:
            params['client_order_id'] = client_order_id
        if order_configuration:
            params['order_configuration'] = order_configuration
        
        params.update(kwargs)
        
        return self._client.create_order(**params)
    
    def get_sdk_client(self) -> RESTClient:
        """Get the underlying SDK client (for advanced use only).
        
        Use with caution - direct SDK access bypasses abstraction.
        
        Returns:
            The underlying coinbase.rest.RESTClient
        
        Examples:
            >>> sdk_client = client.get_sdk_client()
            >>> # Advanced operations...
        """
        return self._client
