"""Inspect current Coinbase fee schedules through the production fee model.

Run from the repository root with explicit configured product contexts::

    python -m genai_tools.check_live_fee_tier \
        --spot-product-id BTC-USD \
        --future-product-id BIP-20DEC30-CDE

The module is inert on import. Execution performs exactly the two authenticated,
read-only transaction-summary requests owned by :class:`FeeManager`; it does
not start the manager's periodic thread or expose raw account payloads.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
import json
import sys
from types import SimpleNamespace
from typing import Any, TextIO

from calculation.fee_manager import FeeManager, FeeScheduleSnapshot
from configuration import RuntimeSettings, load_runtime_settings
from core.constants import get_derivatives_per_side_fee
from core.enums import (
    ContractExpiryType,
    FeeScheduleSource,
    ProductType,
    ProductVenue,
)
from external.runtime import build_rest_client


_TOOL_NAME = "check_live_fee_tier"
_SPOT_FILTERS = {
    "product_type": ProductType.SPOT,
    "product_venue": ProductVenue.CBE,
}
_FUTURE_FILTERS = {
    "product_type": ProductType.FUTURE,
    "contract_expiry_type": ContractExpiryType.EXPIRING,
    "product_venue": ProductVenue.FCM,
}
_FEE_TIER_FIELDS = (
    "pricing_tier",
    "maker_fee_rate",
    "taker_fee_rate",
    "aop_from",
    "aop_to",
)
_VOLUME_RANGE_FIELDS = ("volume_types", "vol_from", "vol_to")
_FIXED_FEE_QUANTUM = Decimal("0.01")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Inspect current filtered Coinbase fee schedules and the exact "
            "FeeManager snapshots/quotes derived from them."
        )
    )
    parser.add_argument(
        "--spot-product-id",
        required=True,
        help="Configured SPOT product used as the quote context.",
    )
    parser.add_argument(
        "--future-product-id",
        required=True,
        help="Configured FUTURE product used as the quote/fixed-cost context.",
    )
    return parser


def _enum_value(value: Any) -> Any:
    return getattr(value, "value", value)


def _serialized_filters(filters: Mapping[str, Any]) -> dict[str, str]:
    return {name: str(_enum_value(value)) for name, value in filters.items()}


def _mapping(value: Any) -> Mapping[str, Any] | None:
    if hasattr(value, "to_dict"):
        value = value.to_dict()
    return value if isinstance(value, Mapping) else None


def _allowed_scalar(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return None


def _allowlisted_volume_ranges(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    ranges: list[dict[str, Any]] = []
    for raw_range in value:
        item = _mapping(raw_range)
        if item is None:
            continue
        allowed: dict[str, Any] = {}
        for field in _VOLUME_RANGE_FIELDS:
            raw_value = item.get(field)
            if field == "volume_types":
                if isinstance(raw_value, list):
                    allowed[field] = [
                        str(entry)
                        for entry in raw_value
                        if isinstance(entry, str)
                    ]
                continue
            scalar = _allowed_scalar(raw_value)
            if scalar is not None:
                allowed[field] = scalar
        ranges.append(allowed)
    return ranges


def _allowlisted_summary(value: Any) -> dict[str, Any] | None:
    summary = _mapping(value)
    if summary is None:
        return None

    allowed: dict[str, Any] = {}
    fee_tier = _mapping(summary.get("fee_tier"))
    if fee_tier is not None:
        allowed_tier: dict[str, Any] = {}
        for field in _FEE_TIER_FIELDS:
            scalar = _allowed_scalar(fee_tier.get(field))
            if scalar is not None:
                allowed_tier[field] = scalar
        volume_ranges = _allowlisted_volume_ranges(
            fee_tier.get("volume_types_and_range")
        )
        if volume_ranges:
            allowed_tier["volume_types_and_range"] = volume_ranges
        allowed["fee_tier"] = allowed_tier

    for field in ("has_cost_plus_commission", "has_promo_fee"):
        scalar = _allowed_scalar(summary.get(field))
        if scalar is not None:
            allowed[field] = scalar
    return allowed


class _RecordingFeeRestClient:
    """Record a strict allowlist while delegating public REST reads."""

    def __init__(self, delegate: Any) -> None:
        self._delegate = delegate
        self.requests: list[dict[str, Any]] = []

    def get_transaction_summary(self, **filters: Any) -> Any:
        request: dict[str, Any] = {
            "filters": _serialized_filters(filters),
        }
        self.requests.append(request)
        try:
            response = self._delegate.get_transaction_summary(**filters)
        except Exception as exc:
            request["outcome"] = "failed"
            request["error_type"] = type(exc).__name__
            raise

        allowlisted = _allowlisted_summary(response)
        if allowlisted is None:
            request["outcome"] = "malformed"
        else:
            request["outcome"] = "received"
            request["allowlisted_response"] = allowlisted
        return response


def _snapshot_payload(snapshot: FeeScheduleSnapshot) -> dict[str, Any]:
    return {
        "product_type": snapshot.product_type.value,
        "product_venue": snapshot.product_venue.value,
        "contract_expiry_type": (
            snapshot.contract_expiry_type.value
            if snapshot.contract_expiry_type is not None
            else None
        ),
        "maker_fee_rate": snapshot.maker_fee_rate,
        "taker_fee_rate": snapshot.taker_fee_rate,
        "pricing_tier": snapshot.pricing_tier,
        "has_cost_plus_commission": snapshot.has_cost_plus_commission,
        "has_promo_fee": snapshot.has_promo_fee,
        "source": snapshot.source.value,
        "last_attempt_at": (
            snapshot.last_attempt_at.isoformat()
            if snapshot.last_attempt_at is not None
            else None
        ),
        "last_success_at": (
            snapshot.last_success_at.isoformat()
            if snapshot.last_success_at is not None
            else None
        ),
        "consecutive_errors": snapshot.consecutive_errors,
    }


def _fixed_future_costs(product_id: str) -> dict[str, str]:
    per_side = Decimal(str(get_derivatives_per_side_fee(product_id))).quantize(
        _FIXED_FEE_QUANTUM
    )
    return {
        "product_id": product_id,
        "per_contract_per_side": str(per_side),
        "per_contract_round_trip": str(per_side * 2),
    }


def _expected_request_filters() -> list[dict[str, str]]:
    return [
        _serialized_filters(_SPOT_FILTERS),
        _serialized_filters(_FUTURE_FILTERS),
    ]


def _run_diagnostic(
    rest_client: Any,
    *,
    spot_product_id: str,
    future_product_id: str,
    product_metadata: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, Any], int]:
    recording_client = _RecordingFeeRestClient(rest_client)
    manager = FeeManager(
        recording_client,
        log_callback=lambda _level, _payload: None,
        orderbook=SimpleNamespace(product=product_metadata),
    )
    refresh_succeeded = manager.refresh_now()

    spot_snapshot = manager.get_fee_schedule_snapshot(spot_product_id)
    future_snapshot = manager.get_fee_schedule_snapshot(future_product_id)
    request_filters = [request["filters"] for request in recording_client.requests]
    findings: list[dict[str, str]] = []

    if request_filters != _expected_request_filters():
        findings.append(
            {
                "severity": "error",
                "code": "unexpected_fee_request_set",
            }
        )
    for request in recording_client.requests:
        if request.get("outcome") != "received":
            findings.append(
                {
                    "severity": "error",
                    "code": "fee_request_incomplete",
                    "product_type": request["filters"].get("product_type", ""),
                    "error_type": str(request.get("error_type") or "malformed"),
                }
            )
    for label, snapshot in (
        ("spot", spot_snapshot),
        ("future", future_snapshot),
    ):
        if snapshot.source is not FeeScheduleSource.COINBASE:
            findings.append(
                {
                    "severity": "error",
                    "code": "fee_schedule_fallback",
                    "schedule": label,
                }
            )

    complete = refresh_succeeded and not findings
    report = {
        "tool": _TOOL_NAME,
        "status": "complete" if complete else "incomplete",
        "scope": {
            "spot_product_id": spot_product_id,
            "future_product_id": future_product_id,
            "requests": _expected_request_filters(),
            "authority": "current_fee_schedule_observation_only",
        },
        "requests": recording_client.requests,
        "fee_manager": {
            "spot": {
                "snapshot": _snapshot_payload(spot_snapshot),
                "quotes": {
                    "maker": manager.get_profit_validation_fee_quote(
                        spot_product_id,
                        post_only=True,
                        product_type=ProductType.SPOT,
                    ).to_dict(),
                    "taker": manager.get_profit_validation_fee_quote(
                        spot_product_id,
                        post_only=False,
                        product_type=ProductType.SPOT,
                    ).to_dict(),
                },
            },
            "future": {
                "snapshot": _snapshot_payload(future_snapshot),
                "quotes": {
                    "maker": manager.get_profit_validation_fee_quote(
                        future_product_id,
                        post_only=True,
                        product_type=ProductType.FUTURE,
                    ).to_dict(),
                    "taker": manager.get_profit_validation_fee_quote(
                        future_product_id,
                        post_only=False,
                        product_type=ProductType.FUTURE,
                    ).to_dict(),
                },
                "fixed_costs": _fixed_future_costs(future_product_id),
            },
        },
        "findings": findings,
    }
    return report, 0 if complete else 1


def _validate_configured_products(
    parser: argparse.ArgumentParser,
    settings: RuntimeSettings,
    *,
    spot_product_id: str,
    future_product_id: str,
) -> None:
    if spot_product_id not in settings.products.spot_product_ids:
        parser.error(
            f"--spot-product-id must name a configured SPOT product: "
            f"{spot_product_id!r}"
        )
    if future_product_id not in settings.products.derivatives_product_ids:
        parser.error(
            f"--future-product-id must name a configured FUTURE product: "
            f"{future_product_id!r}"
        )

    products = settings.products.local_products()
    spot_metadata = products.get(spot_product_id)
    future_metadata = products.get(future_product_id)
    if spot_metadata is None:
        parser.error(
            f"--spot-product-id is disabled or lacks configured metadata: "
            f"{spot_product_id!r}"
        )
    if future_metadata is None:
        parser.error(
            f"--future-product-id is disabled or lacks configured metadata: "
            f"{future_product_id!r}"
        )
    if spot_metadata.get("product_type") != ProductType.SPOT.value:
        parser.error(
            f"--spot-product-id metadata is not SPOT: {spot_product_id!r}"
        )
    if future_metadata.get("product_type") != ProductType.FUTURE.value:
        parser.error(
            f"--future-product-id metadata is not FUTURE: {future_product_id!r}"
        )


def _scope_payload(*, spot_product_id: str, future_product_id: str) -> dict[str, Any]:
    return {
        "tool": _TOOL_NAME,
        "mode": "authenticated_rest_read_only",
        "spot_product_id": spot_product_id,
        "future_product_id": future_product_id,
        "requests": _expected_request_filters(),
        "output": "allowlisted_json",
        "database_action": "none",
        "exchange_mutation": "none",
    }


def main(
    argv: Sequence[str] | None = None,
    *,
    settings_loader: Callable[[], RuntimeSettings] | None = None,
    client_builder: Callable[[str | None, str | None], Any] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    settings_loader = settings_loader or load_runtime_settings
    client_builder = client_builder or build_rest_client

    settings = settings_loader()
    _validate_configured_products(
        parser,
        settings,
        spot_product_id=args.spot_product_id,
        future_product_id=args.future_product_id,
    )
    if not settings.api_key or not settings.api_secret:
        print(
            json.dumps(
                {
                    "tool": _TOOL_NAME,
                    "status": "invalid_configuration",
                    "error": "Coinbase API credentials are not configured",
                },
                sort_keys=True,
            ),
            file=stderr,
        )
        return 2

    scope = _scope_payload(
        spot_product_id=args.spot_product_id,
        future_product_id=args.future_product_id,
    )
    print("scope=" + json.dumps(scope, sort_keys=True), file=stderr)
    try:
        rest_client = client_builder(settings.api_key, settings.api_secret)
        report, exit_code = _run_diagnostic(
            rest_client,
            spot_product_id=args.spot_product_id,
            future_product_id=args.future_product_id,
            product_metadata=settings.products.local_products(),
        )
    except Exception as exc:
        report = {
            "tool": _TOOL_NAME,
            "status": "incomplete",
            "scope": scope,
            "findings": [
                {
                    "severity": "error",
                    "code": "fee_diagnostic_failed",
                    "error_type": type(exc).__name__,
                }
            ],
        }
        exit_code = 1
    print(json.dumps(report, indent=2, sort_keys=True), file=stdout)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
