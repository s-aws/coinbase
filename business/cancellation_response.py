"""Truthful classification of Coinbase cancellation-request responses."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from core.enums import CancelRequestOutcome


def classify_cancel_response(
    response: Any,
    *,
    exchange_order_id: str,
) -> CancelRequestOutcome:
    """Classify one order's request result without claiming terminal truth."""

    payload = response
    if hasattr(payload, "to_dict"):
        try:
            payload = payload.to_dict()
        except Exception:
            return CancelRequestOutcome.INDETERMINATE

    if isinstance(payload, Mapping):
        results = payload.get("results")
        if results is None and "success" in payload:
            results = [payload]
    elif isinstance(payload, (list, tuple)):
        results = payload
    else:
        return CancelRequestOutcome.INDETERMINATE

    if not isinstance(results, (list, tuple)):
        return CancelRequestOutcome.INDETERMINATE

    matching_success = False
    for raw_result in results:
        result = raw_result
        if hasattr(result, "to_dict"):
            try:
                result = result.to_dict()
            except Exception:
                continue
        if not isinstance(result, Mapping):
            continue
        result_order_id = result.get("order_id")
        if (
            result_order_id is not None
            and str(result_order_id) != str(exchange_order_id)
        ):
            continue
        if result.get("success") is False:
            return CancelRequestOutcome.REJECTED
        if result.get("success") is True:
            matching_success = True

    if matching_success:
        return CancelRequestOutcome.REQUESTED
    return CancelRequestOutcome.INDETERMINATE
