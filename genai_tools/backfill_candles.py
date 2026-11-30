"""Backfill validated 1-minute Coinbase candles into archival telemetry.

Run from the repository root::

    python -m genai_tools.backfill_candles
    python -m genai_tools.backfill_candles --hours 48
    python -m genai_tools.backfill_candles --products BTC-USD
    python -m genai_tools.backfill_candles --dry-run

The default scope is the last 24 completed UTC hours for every configured
product. Execution discloses its sanitized Coinbase/database scope before any
connection or request. Each validated chunk is committed independently; an
incomplete run continues where safe but exits nonzero. The operator-only
destructive reset deliberately reports and ignores that optional-history
status after canonical schema recreation succeeds.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import json
import math
import sys
import time
from typing import Any, TextIO

from configuration import RuntimeSettings, load_runtime_settings
from database.database import PostgresDB
from database.market_candle_store import MarketCandle, MarketCandleStore
from external.runtime import build_rest_client


_TOOL_NAME = "backfill_candles"
_GRANULARITY = "ONE_MINUTE"
_CANDLE_SECONDS = 60
_CHUNK_MINUTES = 300
_REQUEST_CEILING = 1_000
_MAX_PRODUCT_ID_LENGTH = 32
_REQUIRED_CANDLE_FIELDS = ("start", "open", "high", "low", "close", "volume")


@dataclass(frozen=True)
class CandleRequest:
    """One non-overlapping half-open Coinbase candle request."""

    product_id: str
    start: int
    end_exclusive: int

    @property
    def endpoint_end(self) -> int:
        """Inclusive final second passed to the interval-style REST endpoint."""

        return self.end_exclusive - 1


class CandleBatchValidationError(ValueError):
    """A Coinbase candle batch violated the allowlisted storage contract."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _positive_hours(raw_value: str) -> Decimal:
    try:
        value = Decimal(str(raw_value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("hours must be a finite number") from exc
    if not value.is_finite() or value <= 0:
        raise argparse.ArgumentTypeError("hours must be finite and greater than zero")
    return value


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--hours",
        type=_positive_hours,
        default=Decimal("24"),
        help="Completed UTC lookback hours (default: 24).",
    )
    parser.add_argument(
        "--products",
        nargs="+",
        default=None,
        help="Exact product ids; default is every configured product.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Disclose the exact plan without contacting Coinbase or PostgreSQL.",
    )
    return parser


def _normalize_products(raw_products: Sequence[Any]) -> tuple[str, ...]:
    products: list[str] = []
    seen: set[str] = set()
    for raw_product in raw_products:
        product_id = str(raw_product).strip()
        if not product_id:
            raise ValueError("product ids cannot be empty")
        if len(product_id) > _MAX_PRODUCT_ID_LENGTH:
            raise ValueError(
                f"product ids cannot exceed {_MAX_PRODUCT_ID_LENGTH} characters"
            )
        if not product_id.isprintable() or any(
            character.isspace() for character in product_id
        ):
            raise ValueError("product ids cannot contain whitespace or controls")
        if product_id not in seen:
            seen.add(product_id)
            products.append(product_id)
    if not products:
        raise ValueError("at least one product id is required")
    return tuple(products)


def _lookback_minutes_decimal(hours: Decimal) -> Decimal:
    rounded_minutes = (hours * Decimal(60)).to_integral_value(
        rounding=ROUND_CEILING
    )
    return max(Decimal(1), rounded_minutes)


def _build_request_plan(
    products: Sequence[str],
    *,
    start: int,
    end_exclusive: int,
) -> tuple[CandleRequest, ...]:
    chunk_seconds = _CHUNK_MINUTES * _CANDLE_SECONDS
    requests: list[CandleRequest] = []
    for product_id in products:
        cursor = start
        while cursor < end_exclusive:
            window_end = min(cursor + chunk_seconds, end_exclusive)
            requests.append(
                CandleRequest(
                    product_id=product_id,
                    start=cursor,
                    end_exclusive=window_end,
                )
            )
            cursor = window_end
    return tuple(requests)


def _utc_iso(epoch_seconds: int) -> str:
    return (
        datetime.fromtimestamp(epoch_seconds, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _scope_payload(
    db: PostgresDB,
    *,
    products: Sequence[str],
    requested_hours: Decimal,
    start: int,
    end_exclusive: int,
    request_count: int,
    dry_run: bool,
) -> dict[str, Any]:
    return {
        "tool": _TOOL_NAME,
        "mode": "dry_run" if dry_run else "authenticated_rest_to_postgres",
        "database": {
            "host": db.host,
            "port": db.port,
            "name": db.database,
            "user": db.user,
        },
        "products": list(products),
        "window": {
            "requested_hours": str(requested_hours),
            "start": start,
            "start_utc": _utc_iso(start),
            "end_exclusive": end_exclusive,
            "end_exclusive_utc": _utc_iso(end_exclusive),
            "completed_minutes": (end_exclusive - start) // _CANDLE_SECONDS,
        },
        "requests": {
            "endpoint": "get_product_candles",
            "authentication": "required",
            "granularity": _GRANULARITY,
            "chunk_minutes": _CHUNK_MINUTES,
            "planned": request_count,
            "ceiling": _REQUEST_CEILING,
        },
        "database_action": (
            "none"
            if dry_run
            else "create_or_widen_market_candle_1m_then_upsert"
        ),
        "exchange_mutation": "none",
        "authority": "optional_archival_market_telemetry_only",
    }


def _emit_json(payload: Mapping[str, Any], stream: TextIO) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True), file=stream, flush=True)


def _decimal_field(raw_value: Any, field_name: str) -> Decimal:
    if isinstance(raw_value, bool):
        raise CandleBatchValidationError(f"invalid_{field_name}")
    try:
        value = Decimal(str(raw_value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise CandleBatchValidationError(f"invalid_{field_name}") from exc
    if not value.is_finite():
        raise CandleBatchValidationError(f"nonfinite_{field_name}")
    return value


def _timestamp_field(raw_value: Any) -> int:
    timestamp = _decimal_field(raw_value, "start")
    if timestamp != timestamp.to_integral_value():
        raise CandleBatchValidationError("nonintegral_start")
    try:
        return int(timestamp)
    except (OverflowError, ValueError) as exc:
        raise CandleBatchValidationError("invalid_start") from exc


def _validate_candle_batch(
    raw_candles: Any,
    request: CandleRequest,
) -> tuple[MarketCandle, ...]:
    if not isinstance(raw_candles, list):
        raise CandleBatchValidationError("response_not_list")

    candles: list[MarketCandle] = []
    seen_starts: set[int] = set()
    for raw_candle in raw_candles:
        if not isinstance(raw_candle, Mapping):
            raise CandleBatchValidationError("candle_not_mapping")
        if any(field not in raw_candle for field in _REQUIRED_CANDLE_FIELDS):
            raise CandleBatchValidationError("candle_missing_field")

        start = _timestamp_field(raw_candle["start"])
        if start % _CANDLE_SECONDS:
            raise CandleBatchValidationError("start_not_minute_aligned")
        if not request.start <= start < request.end_exclusive:
            raise CandleBatchValidationError("start_outside_request")
        if start in seen_starts:
            raise CandleBatchValidationError("duplicate_start")
        seen_starts.add(start)

        open_price = _decimal_field(raw_candle["open"], "open")
        high_price = _decimal_field(raw_candle["high"], "high")
        low_price = _decimal_field(raw_candle["low"], "low")
        close_price = _decimal_field(raw_candle["close"], "close")
        volume = _decimal_field(raw_candle["volume"], "volume")

        if any(
            value <= 0
            for value in (open_price, high_price, low_price, close_price)
        ):
            raise CandleBatchValidationError("nonpositive_price")
        if volume < 0:
            raise CandleBatchValidationError("negative_volume")
        if not (
            low_price <= open_price <= high_price
            and low_price <= close_price <= high_price
        ):
            raise CandleBatchValidationError("invalid_ohlc_order")

        try:
            bucket_ts = datetime.fromtimestamp(
                start,
                tz=timezone.utc,
            ).replace(tzinfo=None)
        except (OSError, OverflowError, ValueError) as exc:
            raise CandleBatchValidationError("invalid_start") from exc
        candles.append(
            MarketCandle(
                bucket_ts=bucket_ts,
                open=open_price,
                high=high_price,
                low=low_price,
                close=close_price,
                volume=volume,
            )
        )

    return tuple(sorted(candles, key=lambda candle: candle.bucket_ts))


def _request_failure(
    code: str,
    request: CandleRequest,
    *,
    error_type: str,
    validation_code: str | None = None,
) -> dict[str, Any]:
    failure = {
        "code": code,
        "error_type": error_type,
        "product_id": request.product_id,
        "start": request.start,
        "end_exclusive": request.end_exclusive,
    }
    if validation_code is not None:
        failure["validation_code"] = validation_code
    return failure


def _invalid_configuration_report(code: str, error_type: str | None = None) -> dict:
    report: dict[str, Any] = {
        "tool": _TOOL_NAME,
        "status": "invalid_configuration",
        "findings": [{"severity": "error", "code": code}],
    }
    if error_type is not None:
        report["findings"][0]["error_type"] = error_type
    return report


def main(
    argv: Sequence[str] | None = None,
    *,
    settings_loader: Callable[[], RuntimeSettings] | None = None,
    client_builder: Callable[[str | None, str | None], Any] | None = None,
    db_factory: Callable[[], PostgresDB] = PostgresDB,
    candle_store_factory: Callable[[PostgresDB], MarketCandleStore] = (
        MarketCandleStore
    ),
    clock: Callable[[], float] = time.time,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    output = stdout if stdout is not None else sys.stdout
    errors = stderr if stderr is not None else sys.stderr
    settings_loader = settings_loader or load_runtime_settings
    client_builder = client_builder or build_rest_client

    try:
        settings = settings_loader()
    except Exception as exc:
        _emit_json(
            _invalid_configuration_report(
                "runtime_settings_unavailable",
                type(exc).__name__,
            ),
            output,
        )
        return 2

    try:
        products = _normalize_products(
            args.products
            if args.products is not None
            else settings.products.public_product_ids
        )
    except ValueError as exc:
        parser.error(str(exc))

    max_requests_per_product = _REQUEST_CEILING // len(products)
    max_lookback_hours = (
        Decimal(max_requests_per_product * _CHUNK_MINUTES) / Decimal(60)
    )
    if max_requests_per_product == 0 or args.hours > max_lookback_hours:
        parser.error(
            f"planned request count exceeds fixed ceiling {_REQUEST_CEILING}"
        )

    lookback_minutes_decimal = _lookback_minutes_decimal(args.hours)
    requests_per_product_decimal = (
        lookback_minutes_decimal / Decimal(_CHUNK_MINUTES)
    ).to_integral_value(rounding=ROUND_CEILING)
    request_count_decimal = requests_per_product_decimal * len(products)
    if request_count_decimal > _REQUEST_CEILING:
        parser.error(
            f"planned request count exceeds fixed ceiling {_REQUEST_CEILING}"
        )
    lookback_minutes = int(lookback_minutes_decimal)
    request_count = int(request_count_decimal)

    try:
        now = float(clock())
    except (TypeError, ValueError, OverflowError):
        parser.error("clock must return finite Unix seconds")
    if not math.isfinite(now) or now < _CANDLE_SECONDS:
        parser.error("clock must return finite positive Unix seconds")

    end_exclusive = math.floor(now / _CANDLE_SECONDS) * _CANDLE_SECONDS
    start = end_exclusive - lookback_minutes * _CANDLE_SECONDS
    try:
        _utc_iso(start)
        _utc_iso(end_exclusive)
    except (OSError, OverflowError, ValueError):
        parser.error("clock is outside the supported UTC datetime range")
    request_plan = _build_request_plan(
        products,
        start=start,
        end_exclusive=end_exclusive,
    )
    if len(request_plan) != request_count:
        raise RuntimeError("candle request preflight count mismatch")

    if not args.dry_run and (not settings.api_key or not settings.api_secret):
        _emit_json(
            _invalid_configuration_report("coinbase_credentials_not_configured"),
            output,
        )
        return 2

    try:
        db = db_factory()
    except Exception as exc:
        _emit_json(
            {
                "tool": _TOOL_NAME,
                "status": "incomplete",
                "findings": [
                    {
                        "severity": "error",
                        "code": "database_target_initialization_failed",
                        "error_type": type(exc).__name__,
                    }
                ],
            },
            output,
        )
        return 1

    scope = _scope_payload(
        db,
        products=products,
        requested_hours=args.hours,
        start=start,
        end_exclusive=end_exclusive,
        request_count=request_count,
        dry_run=args.dry_run,
    )
    print(
        "scope=" + json.dumps(scope, sort_keys=True),
        file=errors,
        flush=True,
    )

    if args.dry_run:
        try:
            db.disconnect()
        except Exception as exc:
            _emit_json(
                {
                    "tool": _TOOL_NAME,
                    "status": "incomplete",
                    "scope": scope,
                    "findings": [
                        {
                            "severity": "error",
                            "code": "database_disconnect_failed",
                            "error_type": type(exc).__name__,
                        }
                    ],
                },
                output,
            )
            return 1
        _emit_json(
            {
                "tool": _TOOL_NAME,
                "status": "dry_run",
                "scope": scope,
                "summary": {
                    "requests_planned": request_count,
                    "requests_completed": 0,
                    "candles_received": 0,
                    "candles_written": 0,
                },
                "findings": [],
            },
            output,
        )
        return 0

    failures: list[dict[str, Any]] = []
    requests_completed = 0
    candles_received = 0
    candles_written = 0
    rest_client: Any | None = None
    candle_store: MarketCandleStore | None = None

    try:
        try:
            rest_client = client_builder(settings.api_key, settings.api_secret)
        except Exception as exc:
            failures.append(
                {
                    "code": "coinbase_client_initialization_failed",
                    "error_type": type(exc).__name__,
                }
            )
        if rest_client is None and not failures:
            failures.append(
                {
                    "code": "coinbase_client_initialization_failed",
                    "error_type": "MissingClient",
                }
            )

        if rest_client is not None:
            try:
                candle_store = candle_store_factory(db)
                candle_store.ensure_storage()
            except Exception as exc:
                failures.append(
                    {
                        "code": "candle_storage_preparation_failed",
                        "error_type": type(exc).__name__,
                    }
                )

        if rest_client is not None and candle_store is not None and not failures:
            for request in request_plan:
                try:
                    raw_candles = rest_client.get_candles(
                        product_id=request.product_id,
                        start=request.start,
                        end=request.endpoint_end,
                        granularity=_GRANULARITY,
                    )
                except Exception as exc:
                    failures.append(
                        _request_failure(
                            "candle_fetch_failed",
                            request,
                            error_type=type(exc).__name__,
                        )
                    )
                    continue

                if isinstance(raw_candles, list):
                    candles_received += len(raw_candles)
                try:
                    candles = _validate_candle_batch(raw_candles, request)
                except CandleBatchValidationError as exc:
                    failures.append(
                        _request_failure(
                            "candle_batch_rejected",
                            request,
                            error_type=type(exc).__name__,
                            validation_code=exc.code,
                        )
                    )
                    continue

                try:
                    written = candle_store.upsert_candles(
                        request.product_id,
                        candles,
                    )
                except Exception as exc:
                    failures.append(
                        _request_failure(
                            "candle_write_failed",
                            request,
                            error_type=type(exc).__name__,
                        )
                    )
                    continue
                if written != len(candles):
                    failures.append(
                        _request_failure(
                            "candle_write_count_mismatch",
                            request,
                            error_type="WriteCountMismatch",
                        )
                    )
                    continue
                candles_written += written
                requests_completed += 1
    finally:
        try:
            db.disconnect()
        except Exception as exc:
            failures.append(
                {
                    "code": "database_disconnect_failed",
                    "error_type": type(exc).__name__,
                }
            )

    complete = not failures and requests_completed == request_count
    report = {
        "tool": _TOOL_NAME,
        "status": "complete" if complete else "incomplete",
        "scope": scope,
        "summary": {
            "requests_planned": request_count,
            "requests_completed": requests_completed,
            "requests_failed": request_count - requests_completed,
            "candles_received": candles_received,
            "candles_written": candles_written,
        },
        "findings": [
            {"severity": "error", **failure} for failure in failures
        ],
    }
    _emit_json(report, output)
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
