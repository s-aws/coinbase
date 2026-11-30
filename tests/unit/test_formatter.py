"""Focused contracts for shared numeric formatting helpers."""

import math

import pytest

from calculation.formatter import safe_finite_float, safe_float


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
