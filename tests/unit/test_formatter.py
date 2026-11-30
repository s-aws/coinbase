"""Focused contracts for shared numeric formatting helpers."""

import math

import pytest

from calculation.formatter import (
    safe_bid_ask_spread,
    safe_finite_float,
    safe_float,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    (
        ("123.45", 123.45),
        (0, 0.0),
        (-5, -5.0),
    ),
)
def test_safe_finite_float_accepts_finite_numeric_values(value, expected):
    assert safe_finite_float(value, default=None) == expected


@pytest.mark.parametrize(
    "value",
    (
        None,
        "",
        "not-a-number",
        "NaN",
        "Infinity",
        float("-inf"),
        True,
        10**400,
    ),
)
def test_safe_finite_float_rejects_unusable_market_values(value):
    assert safe_finite_float(value, default=None) is None
    assert safe_finite_float(value, default=7.0) == 7.0


def test_safe_finite_float_does_not_change_legacy_safe_float_semantics():
    assert math.isinf(safe_float("Infinity"))


@pytest.mark.parametrize(
    ("bid", "ask", "expected"),
    (
        ("100", "101.5", 1.5),
        (100, 100, 0.0),
    ),
)
def test_safe_bid_ask_spread_accepts_normal_and_locked_quotes(
    bid,
    ask,
    expected,
):
    assert safe_bid_ask_spread(bid, ask) == expected


@pytest.mark.parametrize(
    ("bid", "ask"),
    (
        (101, 100),
        (0, 100),
        (100, None),
        (True, 100),
        ("Infinity", 100),
    ),
)
def test_safe_bid_ask_spread_rejects_unusable_or_crossed_quotes(bid, ask):
    assert safe_bid_ask_spread(bid, ask) is None
