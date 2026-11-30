"""Collect exact, allowlisted Coinbase fee evidence for one exchange order.

Run from the repository root with an exchange-assigned order identifier::

    python -m genai_tools.lookup_order_fees \
        --exchange-order-id <order_id> \
        --expected-product-id BTC-USD

The module is inert on import. Execution performs authenticated REST reads only,
uses the public project adapter, and never treats ``client_order_id`` as an
exchange lookup key.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
import sys
from typing import Any, TextIO

from configuration import RuntimeSettings, load_runtime_settings
from core.enums import OrderSide, OrderStatus
from external.runtime import build_rest_client


_TOOL_NAME = "lookup_order_fees"
_FILL_PAGE_SIZE = 100
_FILL_PAGE_CEILING = 1_000
_TERMINAL_ORDER_STATUSES = frozenset(
    {
        OrderStatus.FILLED,
        OrderStatus.CANCELLED,
        OrderStatus.EXPIRED,
        OrderStatus.FAILED,
    }
)
_COMMISSION_DETAIL_FIELDS = (
    "total_commission",
    "gst_commission",
    "withholding_commission",
    "client_commission",
    "venue_commission",
    "regulatory_commission",
    "clearing_commission",
)
_ORDER_OPTIONAL_FIELDS = (
    "completion_percentage",
    "total_value_after_fees",
    "filled_value",
    "trigger_status",
    "order_type",
    "time_in_force",
    "product_type",
    "created_time",
    "completed_time",
    "last_fill_time",
)


class FeeEvidenceError(RuntimeError):
    """The requested REST evidence is incomplete, malformed, or conflicting."""

    def __init__(self, code: str, **details: Any) -> None:
        super().__init__(code)
        self.code = code
        self.details = details


@dataclass(frozen=True)
class _FillEvidence:
    entry_id: str
    trade_id: str
    order_id: str
    product_id: str
    side: OrderSide
    trade_type: str
    trade_time: str
    sequence_timestamp: str | None
    price: Decimal
    size: Decimal
    commission: Decimal
    liquidity_indicator: str | None
    size_in_quote: bool
    settlement_currency: str | None
    user_fee_rate: Decimal | None
    commission_details: tuple[tuple[str, Decimal], ...]

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "entry_id": self.entry_id,
            "trade_id": self.trade_id,
            "order_id": self.order_id,
            "product_id": self.product_id,
            "side": self.side.value,
            "trade_type": self.trade_type,
            "trade_time": self.trade_time,
            "sequence_timestamp": self.sequence_timestamp,
            "price": str(self.price),
            "size": str(self.size),
            "commission": str(self.commission),
            "liquidity_indicator": self.liquidity_indicator,
            "size_in_quote": self.size_in_quote,
        }
        if self.settlement_currency is not None:
            payload["settlement_currency"] = self.settlement_currency
        if self.user_fee_rate is not None:
            payload["user_fee_rate"] = str(self.user_fee_rate)
        if self.commission_details:
            payload["commission_detail_total"] = {
                field: str(value) for field, value in self.commission_details
            }
        return payload


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Collect a consistent Get Order/List Fills fee snapshot for one "
            "exchange order."
        )
    )
    parser.add_argument(
        "--exchange-order-id",
        required=True,
        help="Coinbase-assigned order_id used by both REST endpoints.",
    )
    parser.add_argument(
        "--expected-product-id",
        required=True,
        help="Expected Coinbase product_id; a mismatch fails closed.",
    )
    parser.add_argument(
        "--expected-client-order-id",
        help=(
            "Optional internal identity assertion. It is never used as the "
            "exchange lookup key."
        ),
    )
    return parser


def _mapping(value: Any, *, code: str) -> dict[str, Any]:
    if hasattr(value, "to_dict"):
        value = value.to_dict()
    if not isinstance(value, Mapping):
        raise FeeEvidenceError(code)
    return dict(value)


def _decimal(
    value: Any,
    *,
    code: str,
    positive: bool = False,
    nonnegative: bool = False,
) -> Decimal:
    if value in (None, "") or isinstance(value, bool):
        raise FeeEvidenceError(code)
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise FeeEvidenceError(code) from exc
    if not parsed.is_finite():
        raise FeeEvidenceError(code)
    if positive and parsed <= 0:
        raise FeeEvidenceError(code)
    if nonnegative and parsed < 0:
        raise FeeEvidenceError(code)
    return parsed


def _optional_decimal(value: Any, *, code: str) -> Decimal | None:
    if value in (None, ""):
        return None
    return _decimal(value, code=code)


def _nonnegative_int(value: Any, *, code: str) -> int:
    parsed = _decimal(value, code=code, nonnegative=True)
    integral = parsed.to_integral_value()
    if parsed != integral:
        raise FeeEvidenceError(code)
    return int(integral)


def _boolean(value: Any, *, code: str, default: bool | None = None) -> bool:
    if value in (None, "") and default is not None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().casefold()
        if normalized == "true":
            return True
        if normalized == "false":
            return False
    raise FeeEvidenceError(code)


def _required_text(value: Any, *, code: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise FeeEvidenceError(code)
    return value.strip()


def _optional_text(value: Any, *, code: str) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise FeeEvidenceError(code)
    return value


def _extract_order(response: Any) -> dict[str, Any]:
    payload = _mapping(response, code="get_order_response_not_object")
    return _mapping(
        payload.get("order", payload),
        code="get_order_order_not_object",
    )


def _order_signature(
    order: Mapping[str, Any],
    *,
    exchange_order_id: str,
    expected_product_id: str,
    expected_client_order_id: str | None,
) -> dict[str, Any]:
    observed_order_id = _required_text(
        order.get("order_id"),
        code="order_missing_exchange_order_id",
    )
    if observed_order_id != exchange_order_id:
        raise FeeEvidenceError("order_exchange_identity_mismatch")

    product_id = _required_text(
        order.get("product_id"),
        code="order_missing_product_id",
    )
    if product_id != expected_product_id:
        raise FeeEvidenceError("order_product_identity_mismatch")

    client_order_id = _optional_text(
        order.get("client_order_id"),
        code="order_invalid_client_order_id",
    )
    if (
        expected_client_order_id is not None
        and client_order_id != expected_client_order_id
    ):
        raise FeeEvidenceError("order_client_identity_mismatch")

    try:
        side = OrderSide(_required_text(order.get("side"), code="order_invalid_side").upper())
    except ValueError as exc:
        raise FeeEvidenceError("order_invalid_side") from exc
    try:
        status = OrderStatus(
            _required_text(order.get("status"), code="order_invalid_status").upper()
        )
    except ValueError as exc:
        raise FeeEvidenceError("order_invalid_status") from exc

    size_in_quote = _boolean(
        order.get("size_in_quote"),
        code="order_invalid_size_in_quote",
        default=False,
    )
    if size_in_quote:
        raise FeeEvidenceError("quote_sized_order_not_supported")

    raw_total_fees = order.get("total_fees")
    if raw_total_fees in (None, ""):
        raw_total_fees = order.get("fee", 0)
    return {
        "order_id": observed_order_id,
        "client_order_id": client_order_id,
        "product_id": product_id,
        "side": side.value,
        "status": status.value,
        "filled_size": str(
            _decimal(
                order.get("filled_size", order.get("cumulative_quantity", 0)),
                code="order_invalid_filled_size",
                nonnegative=True,
            )
        ),
        "number_of_fills": _nonnegative_int(
            order.get("number_of_fills"),
            code="order_invalid_fill_count",
        ),
        "average_filled_price": str(
            _decimal(
                order.get("average_filled_price", order.get("avg_price", 0)),
                code="order_invalid_average_price",
                nonnegative=True,
            )
        ),
        "total_fees": str(
            _decimal(raw_total_fees, code="order_invalid_total_fees")
        ),
        "outstanding_hold_amount": str(
            _decimal(
                order.get("outstanding_hold_amount", 0),
                code="order_invalid_outstanding_hold",
                nonnegative=True,
            )
        ),
        "settled": _boolean(
            order.get("settled"),
            code="order_invalid_settled",
            default=False,
        ),
        "pending_cancel": _boolean(
            order.get("pending_cancel"),
            code="order_invalid_pending_cancel",
            default=False,
        ),
        "size_in_quote": False,
        "is_liquidation": _boolean(
            order.get("is_liquidation"),
            code="order_invalid_liquidation",
            default=False,
        ),
    }


def _allowlisted_order(
    order: Mapping[str, Any],
    signature: Mapping[str, Any],
) -> dict[str, Any]:
    allowed = dict(signature)
    for field in _ORDER_OPTIONAL_FIELDS:
        value = order.get(field)
        if value is None or isinstance(value, (bool, int, float, str)):
            allowed[field] = value
    return allowed


def _commission_details(value: Any) -> tuple[tuple[str, Decimal], ...]:
    if value in (None, ""):
        return ()
    details = _mapping(value, code="fill_invalid_commission_details")
    parsed: list[tuple[str, Decimal]] = []
    for field in _COMMISSION_DETAIL_FIELDS:
        if details.get(field) in (None, ""):
            continue
        parsed.append(
            (
                field,
                _decimal(
                    details[field],
                    code="fill_invalid_commission_detail",
                ),
            )
        )
    return tuple(parsed)


def _parse_fill(
    value: Any,
    *,
    exchange_order_id: str,
    expected_product_id: str,
    expected_side: OrderSide,
) -> _FillEvidence:
    fill = _mapping(value, code="fill_not_object")
    entry_id = _required_text(fill.get("entry_id"), code="fill_missing_entry_id")
    trade_id = _required_text(fill.get("trade_id"), code="fill_missing_trade_id")
    observed_order_id = _required_text(
        fill.get("order_id"),
        code="fill_missing_exchange_order_id",
    )
    if observed_order_id != exchange_order_id:
        raise FeeEvidenceError("fill_exchange_identity_mismatch", entry_id=entry_id)
    product_id = _required_text(
        fill.get("product_id"),
        code="fill_missing_product_id",
    )
    if product_id != expected_product_id:
        raise FeeEvidenceError("fill_product_identity_mismatch", entry_id=entry_id)
    try:
        side = OrderSide(
            _required_text(fill.get("side"), code="fill_invalid_side").upper()
        )
    except ValueError as exc:
        raise FeeEvidenceError("fill_invalid_side", entry_id=entry_id) from exc
    if side is not expected_side:
        raise FeeEvidenceError("fill_side_mismatch", entry_id=entry_id)

    trade_type = str(fill.get("trade_type") or "FILL").upper()
    if trade_type != "FILL":
        raise FeeEvidenceError("unsupported_fill_trade_type", entry_id=entry_id)
    size_in_quote = _boolean(
        fill.get("size_in_quote"),
        code="fill_invalid_size_in_quote",
        default=False,
    )
    if size_in_quote:
        raise FeeEvidenceError("quote_sized_fill_not_supported", entry_id=entry_id)

    raw_commission = fill.get("commission")
    if raw_commission in (None, ""):
        raw_commission = fill.get("fee")
    return _FillEvidence(
        entry_id=entry_id,
        trade_id=trade_id,
        order_id=observed_order_id,
        product_id=product_id,
        side=side,
        trade_type=trade_type,
        trade_time=_required_text(
            fill.get("trade_time"),
            code="fill_missing_trade_time",
        ),
        sequence_timestamp=_optional_text(
            fill.get("sequence_timestamp"),
            code="fill_invalid_sequence_timestamp",
        ),
        price=_decimal(fill.get("price"), code="fill_invalid_price", positive=True),
        size=_decimal(fill.get("size"), code="fill_invalid_size", positive=True),
        commission=_decimal(
            raw_commission,
            code="fill_invalid_commission",
        ),
        liquidity_indicator=_optional_text(
            fill.get("liquidity_indicator", fill.get("liquidity")),
            code="fill_invalid_liquidity_indicator",
        ),
        size_in_quote=False,
        settlement_currency=_optional_text(
            fill.get("settlement_currency"),
            code="fill_invalid_settlement_currency",
        ),
        user_fee_rate=_optional_decimal(
            fill.get("user_fee_rate"),
            code="fill_invalid_user_fee_rate",
        ),
        commission_details=_commission_details(
            fill.get("commission_detail_total")
        ),
    )


def _fetch_complete_fills(
    rest_client: Any,
    *,
    exchange_order_id: str,
    expected_product_id: str,
    expected_side: OrderSide,
) -> tuple[tuple[_FillEvidence, ...], int, int]:
    by_entry_id: dict[str, _FillEvidence] = {}
    cursor: str | None = None
    seen_cursors: set[str] = set()
    duplicate_count = 0

    for page_number in range(1, _FILL_PAGE_CEILING + 1):
        page = _mapping(
            rest_client.list_fills(
                order_id=exchange_order_id,
                cursor=cursor,
                limit=_FILL_PAGE_SIZE,
            ),
            code="fills_page_not_object",
        )
        raw_fills = page.get("fills")
        if not isinstance(raw_fills, list):
            raise FeeEvidenceError("fills_page_missing_list", page=page_number)
        for raw_fill in raw_fills:
            parsed = _parse_fill(
                raw_fill,
                exchange_order_id=exchange_order_id,
                expected_product_id=expected_product_id,
                expected_side=expected_side,
            )
            existing = by_entry_id.get(parsed.entry_id)
            if existing is not None:
                if existing != parsed:
                    raise FeeEvidenceError(
                        "conflicting_duplicate_fill",
                        entry_id=parsed.entry_id,
                    )
                duplicate_count += 1
                continue
            by_entry_id[parsed.entry_id] = parsed

        has_next = page.get(
            "has_next",
            bool(raw_fills and page.get("cursor")),
        )
        if not isinstance(has_next, bool):
            raise FeeEvidenceError("fills_page_invalid_has_next", page=page_number)
        if not has_next:
            return (
                tuple(by_entry_id[key] for key in sorted(by_entry_id)),
                page_number,
                duplicate_count,
            )

        next_cursor = page.get("cursor")
        if not isinstance(next_cursor, str) or not next_cursor:
            raise FeeEvidenceError("fills_page_missing_cursor", page=page_number)
        if next_cursor in seen_cursors:
            raise FeeEvidenceError("fills_page_repeated_cursor", page=page_number)
        if not raw_fills:
            raise FeeEvidenceError(
                "fills_page_empty_intermediate_page",
                page=page_number,
            )
        seen_cursors.add(next_cursor)
        cursor = next_cursor

    raise FeeEvidenceError("fills_page_ceiling_reached", pages=_FILL_PAGE_CEILING)


def _aggregate_fills(fills: tuple[_FillEvidence, ...]) -> dict[str, Any]:
    total_size = sum((fill.size for fill in fills), Decimal(0))
    total_commission = sum((fill.commission for fill in fills), Decimal(0))
    weighted_average = Decimal(0)
    if total_size > 0:
        weighted_average = sum(
            (fill.price * fill.size for fill in fills),
            Decimal(0),
        ) / total_size

    detail_totals: dict[str, Decimal] = {}
    for fill in fills:
        for field, value in fill.commission_details:
            detail_totals[field] = detail_totals.get(field, Decimal(0)) + value
    liquidity_counts = Counter(
        fill.liquidity_indicator or "UNSPECIFIED" for fill in fills
    )
    settlement_currencies = sorted(
        {
            fill.settlement_currency
            for fill in fills
            if fill.settlement_currency is not None
        }
    )
    return {
        "fill_count": len(fills),
        "total_size": str(total_size),
        "weighted_average_price": str(weighted_average),
        "total_commission": str(total_commission),
        "commission_detail_totals": {
            field: str(detail_totals[field]) for field in sorted(detail_totals)
        },
        "liquidity_counts": dict(sorted(liquidity_counts.items())),
        "settlement_currencies": settlement_currencies,
    }


def _comparison(
    *,
    order_value: str | int,
    fill_value: str | int,
) -> dict[str, Any]:
    return {
        "order": order_value,
        "fills": fill_value,
        "matches": order_value == fill_value,
    }


def _decimal_comparison(
    *,
    order_value: str,
    fill_value: str,
) -> dict[str, Any]:
    return {
        "order": order_value,
        "fills": fill_value,
        "matches": Decimal(order_value) == Decimal(fill_value),
    }


def _audit_order_fees(
    rest_client: Any,
    *,
    exchange_order_id: str,
    expected_product_id: str,
    expected_client_order_id: str | None,
) -> tuple[dict[str, Any], int]:
    before_order = _extract_order(rest_client.get_order(exchange_order_id))
    before_signature = _order_signature(
        before_order,
        exchange_order_id=exchange_order_id,
        expected_product_id=expected_product_id,
        expected_client_order_id=expected_client_order_id,
    )
    side = OrderSide(before_signature["side"])
    fills, page_count, duplicate_count = _fetch_complete_fills(
        rest_client,
        exchange_order_id=exchange_order_id,
        expected_product_id=expected_product_id,
        expected_side=side,
    )
    after_order = _extract_order(rest_client.get_order(exchange_order_id))
    after_signature = _order_signature(
        after_order,
        exchange_order_id=exchange_order_id,
        expected_product_id=expected_product_id,
        expected_client_order_id=expected_client_order_id,
    )
    if before_signature != after_signature:
        raise FeeEvidenceError("order_changed_during_fill_pagination")

    aggregate = _aggregate_fills(fills)
    comparisons = {
        "fill_count": _comparison(
            order_value=after_signature["number_of_fills"],
            fill_value=aggregate["fill_count"],
        ),
        "filled_size": _decimal_comparison(
            order_value=after_signature["filled_size"],
            fill_value=aggregate["total_size"],
        ),
        "average_filled_price": _decimal_comparison(
            order_value=after_signature["average_filled_price"],
            fill_value=aggregate["weighted_average_price"],
        ),
        "total_fees": _decimal_comparison(
            order_value=after_signature["total_fees"],
            fill_value=aggregate["total_commission"],
        ),
    }
    findings: list[dict[str, Any]] = []
    for field in ("fill_count", "filled_size", "total_fees"):
        if not comparisons[field]["matches"]:
            findings.append(
                {
                    "severity": "error",
                    "code": f"{field}_mismatch",
                }
            )
    if not comparisons["average_filled_price"]["matches"]:
        findings.append(
            {
                "severity": "warning",
                "code": "average_filled_price_rounding_difference",
            }
        )
    if duplicate_count:
        findings.append(
            {
                "severity": "warning",
                "code": "identical_duplicate_fill_rows",
                "count": duplicate_count,
            }
        )
    if Decimal(aggregate["total_commission"]) < 0:
        findings.append(
            {
                "severity": "warning",
                "code": "negative_commission_observed",
            }
        )

    status = OrderStatus(after_signature["status"])
    terminal = status in _TERMINAL_ORDER_STATUSES
    if not terminal:
        findings.append(
            {
                "severity": "warning",
                "code": "order_not_terminal",
            }
        )
    if terminal and Decimal(after_signature["outstanding_hold_amount"]) != 0:
        findings.append(
            {
                "severity": "error",
                "code": "terminal_order_has_outstanding_hold",
            }
        )
    if terminal and not after_signature["settled"]:
        findings.append(
            {
                "severity": "error",
                "code": "terminal_order_not_settled",
            }
        )

    has_errors = any(finding["severity"] == "error" for finding in findings)
    report = {
        "tool": _TOOL_NAME,
        "status": "incomplete" if has_errors else "complete",
        "scope": {
            "exchange_order_id": exchange_order_id,
            "expected_product_id": expected_product_id,
            "expected_client_order_id": expected_client_order_id,
            "authority": "consistent_rest_snapshot",
        },
        "order": _allowlisted_order(after_order, after_signature),
        "pagination": {
            "page_size": _FILL_PAGE_SIZE,
            "page_ceiling": _FILL_PAGE_CEILING,
            "pages_read": page_count,
            "identical_duplicates_ignored": duplicate_count,
        },
        "fills": [fill.to_payload() for fill in fills],
        "aggregate": aggregate,
        "comparisons": comparisons,
        "findings": findings,
    }
    return report, 1 if has_errors else 0


def _scope_payload(
    *,
    exchange_order_id: str,
    expected_product_id: str,
    expected_client_order_id: str | None,
) -> dict[str, Any]:
    return {
        "tool": _TOOL_NAME,
        "mode": "authenticated_rest_read_only",
        "exchange_order_id": exchange_order_id,
        "expected_product_id": expected_product_id,
        "expected_client_order_id": expected_client_order_id,
        "requests": [
            "get_order_before",
            "list_fills_all_pages",
            "get_order_after",
        ],
        "page_size": _FILL_PAGE_SIZE,
        "page_ceiling": _FILL_PAGE_CEILING,
        "output": "allowlisted_json",
        "database_action": "none",
        "exchange_mutation": "none",
    }


def _validate_identifier(
    parser: argparse.ArgumentParser,
    *,
    flag: str,
    value: str | None,
    required: bool = True,
) -> str | None:
    if value is None and not required:
        return None
    if value is None or not value.strip():
        parser.error(f"{flag} must be a non-empty identifier")
    return value.strip()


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

    exchange_order_id = _validate_identifier(
        parser,
        flag="--exchange-order-id",
        value=args.exchange_order_id,
    )
    expected_product_id = _validate_identifier(
        parser,
        flag="--expected-product-id",
        value=args.expected_product_id,
    )
    expected_client_order_id = _validate_identifier(
        parser,
        flag="--expected-client-order-id",
        value=args.expected_client_order_id,
        required=False,
    )
    assert exchange_order_id is not None
    assert expected_product_id is not None

    settings = settings_loader()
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
        exchange_order_id=exchange_order_id,
        expected_product_id=expected_product_id,
        expected_client_order_id=expected_client_order_id,
    )
    print("scope=" + json.dumps(scope, sort_keys=True), file=stderr)
    try:
        rest_client = client_builder(settings.api_key, settings.api_secret)
        report, exit_code = _audit_order_fees(
            rest_client,
            exchange_order_id=exchange_order_id,
            expected_product_id=expected_product_id,
            expected_client_order_id=expected_client_order_id,
        )
    except FeeEvidenceError as exc:
        report = {
            "tool": _TOOL_NAME,
            "status": "incomplete",
            "scope": scope,
            "findings": [
                {
                    "severity": "error",
                    "code": exc.code,
                    **exc.details,
                }
            ],
        }
        exit_code = 1
    except Exception as exc:
        report = {
            "tool": _TOOL_NAME,
            "status": "incomplete",
            "scope": scope,
            "findings": [
                {
                    "severity": "error",
                    "code": "coinbase_request_failed",
                    "error_type": type(exc).__name__,
                }
            ],
        }
        exit_code = 1

    print(json.dumps(report, indent=2, sort_keys=True), file=stdout)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
