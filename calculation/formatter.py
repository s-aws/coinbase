"""Calculation utilities - Formatting and quantization functions."""

import math
from typing import Any, Optional, Union, overload
from core.enums import RoundingDirection


@overload
def safe_float(value: Any) -> float: ...


@overload
def safe_float(value: Any, default: float) -> float: ...


@overload
def safe_float(value: Any, default: None) -> Optional[float]: ...


def safe_float(
    value: Any,
    default: Union[float, None] = 0.0,
) -> Optional[float]:
    """Safely convert a value to float, returning default on error.
    
    Handles None, empty strings, and invalid types gracefully.
    
    Args:
        value: The value to convert (str, int, float, None, etc.)
        default: The default value to return if conversion fails (default: 0.0).
            Passing ``None`` preserves missing optional market values instead
            of silently turning them into zero.
    
    Returns:
        The converted float value, or default if conversion fails
    
    Examples:
        >>> safe_float('123.45')
        123.45
        >>> safe_float(None)
        0.0
        >>> safe_float('invalid', 10.0)
        10.0
    """
    try:
        if value in (None, ""):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


@overload
def safe_finite_float(value: Any) -> float: ...


@overload
def safe_finite_float(value: Any, default: float) -> float: ...


@overload
def safe_finite_float(value: Any, default: None) -> Optional[float]: ...


def safe_finite_float(
    value: Any,
    default: Union[float, None] = 0.0,
) -> Optional[float]:
    """Convert one numeric value without admitting booleans or infinities.

    This deliberately does not change :func:`safe_float`, whose tolerant
    behavior is used by legacy policy hydration. Market-data boundaries use
    this stricter helper when ``NaN`` or infinity would poison mutable state.
    """

    if isinstance(value, bool) or value in (None, ""):
        return default
    try:
        candidate = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return candidate if math.isfinite(candidate) else default


def safe_bid_ask_spread(bid: Any, ask: Any) -> Optional[float]:
    """Return ``ask - bid`` only for one usable top-of-book pair.

    Bid and ask must both be positive finite non-Boolean values, and the bid
    may not exceed the ask. Equality is a valid locked quote with a zero
    spread. ``None`` represents missing, malformed, non-positive, or crossed
    evidence; this helper never repairs or swaps venue values.
    """

    bid_value = safe_finite_float(bid, default=None)
    ask_value = safe_finite_float(ask, default=None)
    if (
        bid_value is None
        or ask_value is None
        or bid_value <= 0
        or ask_value <= 0
        or bid_value > ask_value
    ):
        return None
    return ask_value - bid_value


def format_based_on_reference(value_to_format: float, reference_float: str) -> str:
    """Format a float to match the number of decimal places of a reference float.
    
    Extracts the number of decimal places from a reference string and formats
    the input value to match. Useful for matching price/size precision to
    exchange-specific increments.
    
    Args:
        value_to_format: The numeric value to format (float or convertible)
        reference_float: A reference string (e.g., '0.01', '1') representing target precision
    
    Returns:
        A formatted string representation with matching decimal places
    
    Examples:
        >>> format_based_on_reference(123.456, '0.01')
        '123.46'
        >>> format_based_on_reference(123.456, '0.001')
        '123.456'
        >>> format_based_on_reference(123.456, '1')
        '123'
    """
    decimal_places = len(str(reference_float).rsplit('.', maxsplit=1)[-1]) if '.' in str(reference_float) else 0
    return f"{value_to_format:.{decimal_places}f}"


def quantize_to_increment(
    value: float,
    increment: str,
    direction: str = "nearest"
) -> float:
    """Quantize a value to the nearest valid increment.
    
    Rounds, floors, or ceils a numeric value to match a specified price/size increment.
    Essential for ensuring orders comply with exchange minimum price/size requirements.
    
    Args:
        value: The value to quantize (e.g., a price or size)
        increment: The increment step as a string (e.g., "0.01" for cent precision)
        direction: Rounding direction:
                   - "down": floor to lower increment (conservative for price)
                   - "up": ceil to higher increment (conservative for sell price)
                   - "nearest": round to nearest increment (default)
    
    Returns:
        The quantized value as a float
    
    Raises:
        ValueError: If increment <= 0 or direction not in {"up", "down", "nearest"}
    
    Examples:
        >>> quantize_to_increment(100.126, "0.01")
        100.13
        >>> quantize_to_increment(100.124, "0.01", direction="down")
        100.12
        >>> quantize_to_increment(100.126, "0.01", direction="up")
        100.13
    """
    # Use Decimal throughout: float modulo drifts on values like
    # 0.123 % 0.001 (returns ~0.000999... instead of 0), which would
    # silently shave a full tick off down-rounded sizes/prices. BTC
    # base_increment can be 1e-8; float math is not safe at that scale.
    from decimal import Decimal, ROUND_DOWN, ROUND_UP, ROUND_HALF_UP, InvalidOperation

    try:
        inc = Decimal(str(increment))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"increment must be numeric: {increment!r}") from exc
    if inc <= 0:
        raise ValueError("increment must be greater than 0")

    if direction not in {RoundingDirection.UP.value, RoundingDirection.DOWN.value, RoundingDirection.NEAREST.value}:
        raise ValueError(f"Unsupported direction: {direction}")

    val = Decimal(str(value))
    quotient = val / inc
    if direction == RoundingDirection.DOWN.value:
        ticks = quotient.to_integral_value(rounding=ROUND_DOWN)
    elif direction == RoundingDirection.UP.value:
        ticks = quotient.to_integral_value(rounding=ROUND_UP)
    else:
        ticks = quotient.to_integral_value(rounding=ROUND_HALF_UP)
    return float(ticks * inc)
