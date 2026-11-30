"""Unit contracts for the two authenticated, read-only fee diagnostics."""

from __future__ import annotations

from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from typing import Any

import pytest

from configuration import ProductConfiguration, RuntimeSettings
from core.enums import (
    ContractExpiryType,
    OrderSide,
    ProductType,
    ProductVenue,
)
from genai_tools import check_live_fee_tier, lookup_order_fees


SPOT_PRODUCT_ID = "BTC-USD"
FUTURE_PRODUCT_ID = "BIP-20DEC30-CDE"
EXCHANGE_ORDER_ID = "exchange-order-1"
CLIENT_ORDER_ID = "client-order-1"


def _settings(
    *,
    api_key: str | None = "api-key",
    api_secret: str | None = "api-secret",
) -> RuntimeSettings:
    products = ProductConfiguration(
        spot_product_ids=(SPOT_PRODUCT_ID,),
        derivatives_product_ids=(FUTURE_PRODUCT_ID,),
        metadata={
            SPOT_PRODUCT_ID: {
                "type": ProductType.SPOT.value,
                "trading_disabled": False,
            },
            FUTURE_PRODUCT_ID: {
                "type": ProductType.FUTURE.value,
                "trading_disabled": False,
                "contract_size": "1",
            },
        },
        ticker_to_trading={},
        path=Path("products.test.json"),
    )
    return RuntimeSettings(
        api_key=api_key,
        api_secret=api_secret,
        products=products,
        dashboard_host="localhost",
        dashboard_port=8765,
        dashboard_state_publish_interval_seconds=0.25,
        order_post_only={},
    )


def _fee_summary(product_type: ProductType) -> dict[str, Any]:
    is_future = product_type is ProductType.FUTURE
    return {
        "fee_tier": {
            "pricing_tier": "FCM" if is_future else "Advanced 3",
            "maker_fee_rate": "0.00025" if is_future else "0.0004",
            "taker_fee_rate": "0.00030" if is_future else "0.0008",
            "aop_from": "0",
            "aop_to": "100000",
            "volume_types_and_range": [
                {
                    "volume_types": ["SPOT"],
                    "vol_from": "0",
                    "vol_to": "100000",
                    "account_id": "must-not-leak",
                }
            ],
        },
        "has_cost_plus_commission": is_future,
        "has_promo_fee": False,
        "total_volume": "sensitive-account-total",
        "total_fees": "sensitive-account-fees",
        "margin_rate": {"value": "sensitive-margin"},
    }


class _FeeRestClient:
    def __init__(self, *, fail_product_type: ProductType | None = None) -> None:
        self.fail_product_type = fail_product_type
        self.calls: list[dict[str, Any]] = []

    def get_transaction_summary(
        self,
        *,
        product_type: ProductType,
        product_venue: ProductVenue,
        contract_expiry_type: ContractExpiryType | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "product_type": product_type,
                "product_venue": product_venue,
                "contract_expiry_type": contract_expiry_type,
            }
        )
        if product_type is self.fail_product_type:
            raise RuntimeError("raw transport detail must not leak")
        return deepcopy(_fee_summary(product_type))


def test_fee_schedule_diagnostic_uses_two_filtered_requests_and_allowlists_output() -> None:
    rest_client = _FeeRestClient()

    report, exit_code = check_live_fee_tier._run_diagnostic(
        rest_client,
        spot_product_id=SPOT_PRODUCT_ID,
        future_product_id=FUTURE_PRODUCT_ID,
        product_metadata=_settings().products.local_products(),
    )

    assert exit_code == 0
    assert report["status"] == "complete"
    assert rest_client.calls == [
        {
            "product_type": ProductType.SPOT,
            "product_venue": ProductVenue.CBE,
            "contract_expiry_type": None,
        },
        {
            "product_type": ProductType.FUTURE,
            "product_venue": ProductVenue.FCM,
            "contract_expiry_type": ContractExpiryType.EXPIRING,
        },
    ]
    serialized = json.dumps(report, sort_keys=True)
    assert "sensitive-account-total" not in serialized
    assert "sensitive-account-fees" not in serialized
    assert "sensitive-margin" not in serialized
    assert "must-not-leak" not in serialized
    assert report["fee_manager"]["spot"]["snapshot"]["source"] == "coinbase"
    assert report["fee_manager"]["future"]["snapshot"]["source"] == "coinbase"
    assert report["fee_manager"]["future"]["fixed_costs"] == {
        "product_id": FUTURE_PRODUCT_ID,
        "per_contract_per_side": "0.12",
        "per_contract_round_trip": "0.24",
    }


def test_fee_schedule_main_discloses_scope_before_client_construction() -> None:
    stdout = StringIO()
    stderr = StringIO()
    rest_client = _FeeRestClient()

    def build_client(api_key: str | None, api_secret: str | None) -> _FeeRestClient:
        assert stderr.getvalue().startswith("scope=")
        assert (api_key, api_secret) == ("api-key", "api-secret")
        return rest_client

    exit_code = check_live_fee_tier.main(
        [
            "--spot-product-id",
            SPOT_PRODUCT_ID,
            "--future-product-id",
            FUTURE_PRODUCT_ID,
        ],
        settings_loader=_settings,
        client_builder=build_client,
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    assert json.loads(stdout.getvalue())["status"] == "complete"
    scope = json.loads(stderr.getvalue().removeprefix("scope="))
    assert scope["mode"] == "authenticated_rest_read_only"
    assert scope["exchange_mutation"] == "none"
    assert "api-key" not in stdout.getvalue() + stderr.getvalue()
    assert "api-secret" not in stdout.getvalue() + stderr.getvalue()


def test_fee_schedule_diagnostic_fails_when_one_schedule_uses_fallback() -> None:
    rest_client = _FeeRestClient(fail_product_type=ProductType.FUTURE)

    report, exit_code = check_live_fee_tier._run_diagnostic(
        rest_client,
        spot_product_id=SPOT_PRODUCT_ID,
        future_product_id=FUTURE_PRODUCT_ID,
        product_metadata=_settings().products.local_products(),
    )

    assert exit_code == 1
    assert len(rest_client.calls) == 2
    assert report["status"] == "incomplete"
    assert {finding["code"] for finding in report["findings"]} == {
        "fee_request_incomplete",
        "fee_schedule_fallback",
    }
    assert "raw transport detail" not in json.dumps(report)


def _order_payload(**changes: Any) -> dict[str, Any]:
    order = {
        "order_id": EXCHANGE_ORDER_ID,
        "client_order_id": CLIENT_ORDER_ID,
        "product_id": SPOT_PRODUCT_ID,
        "side": "BUY",
        "status": "FILLED",
        "filled_size": "1.00",
        "number_of_fills": 2,
        "average_filled_price": "100.6000",
        "total_fees": "0.2500",
        "outstanding_hold_amount": "0.00",
        "settled": True,
        "pending_cancel": False,
        "size_in_quote": False,
        "is_liquidation": False,
        "created_time": "2026-11-30T12:00:00Z",
        "user_id": "must-not-leak",
        "order_configuration": {"must": "not leak"},
    }
    order.update(changes)
    return {"order": order}


def _fill(
    entry_id: str,
    *,
    trade_id: str,
    size: str,
    price: str,
    commission: str,
) -> dict[str, Any]:
    return {
        "entry_id": entry_id,
        "trade_id": trade_id,
        "order_id": EXCHANGE_ORDER_ID,
        "product_id": SPOT_PRODUCT_ID,
        "side": "BUY",
        "trade_type": "FILL",
        "trade_time": "2026-11-30T12:00:00Z",
        "sequence_timestamp": "2026-11-30T12:00:00.001Z",
        "price": price,
        "size": size,
        "commission": commission,
        "liquidity_indicator": "MAKER",
        "size_in_quote": False,
        "settlement_currency": "USD",
        "user_fee_rate": "0.0004",
        "user_id": "must-not-leak",
        "commission_detail_total": {
            "total_commission": commission,
            "venue_commission": commission,
            "unknown_sensitive_component": "must-not-leak",
        },
    }


def _fill_pages() -> list[dict[str, Any]]:
    return [
        {
            "fills": [
                _fill(
                    "entry-1",
                    trade_id="trade-1",
                    size="0.4",
                    price="100",
                    commission="0.100",
                )
            ],
            "cursor": "next-page",
            "has_next": True,
            "account_id": "must-not-leak",
        },
        {
            "fills": [
                _fill(
                    "entry-2",
                    trade_id="trade-2",
                    size="0.6",
                    price="101",
                    commission="0.150",
                )
            ],
            "has_next": False,
            "account_id": "must-not-leak",
        },
    ]


class _OrderFeeRestClient:
    def __init__(
        self,
        *,
        pages: list[dict[str, Any]] | None = None,
        orders: list[dict[str, Any]] | None = None,
    ) -> None:
        self.pages = deepcopy(pages if pages is not None else _fill_pages())
        self.orders = deepcopy(orders if orders is not None else [_order_payload()])
        self.order_calls: list[str] = []
        self.fill_calls: list[dict[str, Any]] = []

    def get_order(self, order_id: str) -> dict[str, Any]:
        self.order_calls.append(order_id)
        index = min(len(self.order_calls) - 1, len(self.orders) - 1)
        return deepcopy(self.orders[index])

    def list_fills(self, **kwargs: Any) -> dict[str, Any]:
        self.fill_calls.append(kwargs)
        index = len(self.fill_calls) - 1
        return deepcopy(self.pages[index])


def test_order_fee_audit_pages_exact_fills_and_uses_decimal_comparisons() -> None:
    rest_client = _OrderFeeRestClient()

    report, exit_code = lookup_order_fees._audit_order_fees(
        rest_client,
        exchange_order_id=EXCHANGE_ORDER_ID,
        expected_product_id=SPOT_PRODUCT_ID,
        expected_client_order_id=CLIENT_ORDER_ID,
    )

    assert exit_code == 0
    assert report["status"] == "complete"
    assert rest_client.order_calls == [EXCHANGE_ORDER_ID, EXCHANGE_ORDER_ID]
    assert rest_client.fill_calls == [
        {
            "order_id": EXCHANGE_ORDER_ID,
            "cursor": None,
            "limit": 100,
        },
        {
            "order_id": EXCHANGE_ORDER_ID,
            "cursor": "next-page",
            "limit": 100,
        },
    ]
    assert report["aggregate"]["fill_count"] == 2
    assert report["aggregate"]["total_size"] == "1.0"
    assert report["aggregate"]["weighted_average_price"] == "100.6"
    assert report["aggregate"]["total_commission"] == "0.250"
    assert all(item["matches"] for item in report["comparisons"].values())
    serialized = json.dumps(report, sort_keys=True)
    assert "must-not-leak" not in serialized
    assert "user_id" not in serialized
    assert "account_id" not in serialized
    assert "order_configuration" not in serialized


def test_order_fee_main_discloses_scope_before_client_construction() -> None:
    stdout = StringIO()
    stderr = StringIO()
    rest_client = _OrderFeeRestClient()

    def build_client(api_key: str | None, api_secret: str | None) -> _OrderFeeRestClient:
        assert stderr.getvalue().startswith("scope=")
        assert (api_key, api_secret) == ("api-key", "api-secret")
        return rest_client

    exit_code = lookup_order_fees.main(
        [
            "--exchange-order-id",
            EXCHANGE_ORDER_ID,
            "--expected-product-id",
            SPOT_PRODUCT_ID,
            "--expected-client-order-id",
            CLIENT_ORDER_ID,
        ],
        settings_loader=_settings,
        client_builder=build_client,
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    assert json.loads(stdout.getvalue())["status"] == "complete"
    scope = json.loads(stderr.getvalue().removeprefix("scope="))
    assert scope["exchange_order_id"] == EXCHANGE_ORDER_ID
    assert scope["mode"] == "authenticated_rest_read_only"
    assert scope["exchange_mutation"] == "none"
    assert "api-key" not in stdout.getvalue() + stderr.getvalue()
    assert "api-secret" not in stdout.getvalue() + stderr.getvalue()


@pytest.mark.parametrize(
    ("pages", "expected_code"),
    [
        (
            [{"fills": [_fill("entry-1", trade_id="trade-1", size="1", price="100", commission="0.1")], "has_next": True}],
            "fills_page_missing_cursor",
        ),
        (
            [
                {"fills": [_fill("entry-1", trade_id="trade-1", size="1", price="100", commission="0.1")], "cursor": "same", "has_next": True},
                {"fills": [_fill("entry-2", trade_id="trade-2", size="1", price="100", commission="0.1")], "cursor": "same", "has_next": True},
            ],
            "fills_page_repeated_cursor",
        ),
        (
            [
                {"fills": [_fill("entry-1", trade_id="trade-1", size="1", price="100", commission="0.1")], "cursor": "next", "has_next": True},
                {"fills": [_fill("entry-1", trade_id="trade-1", size="1", price="100", commission="0.2")], "has_next": False},
            ],
            "conflicting_duplicate_fill",
        ),
    ],
)
def test_order_fee_pagination_fails_closed(
    pages: list[dict[str, Any]],
    expected_code: str,
) -> None:
    rest_client = _OrderFeeRestClient(pages=pages)

    with pytest.raises(lookup_order_fees.FeeEvidenceError) as exc_info:
        lookup_order_fees._fetch_complete_fills(
            rest_client,
            exchange_order_id=EXCHANGE_ORDER_ID,
            expected_product_id=SPOT_PRODUCT_ID,
            expected_side=OrderSide.BUY,
        )

    assert exc_info.value.code == expected_code


def test_order_fee_audit_rejects_order_change_during_pagination() -> None:
    rest_client = _OrderFeeRestClient(
        orders=[
            _order_payload(),
            _order_payload(total_fees="0.26"),
        ]
    )

    with pytest.raises(lookup_order_fees.FeeEvidenceError) as exc_info:
        lookup_order_fees._audit_order_fees(
            rest_client,
            exchange_order_id=EXCHANGE_ORDER_ID,
            expected_product_id=SPOT_PRODUCT_ID,
            expected_client_order_id=CLIENT_ORDER_ID,
        )

    assert exc_info.value.code == "order_changed_during_fill_pagination"


def test_order_fee_audit_uses_client_order_id_only_as_assertion() -> None:
    rest_client = _OrderFeeRestClient()

    with pytest.raises(lookup_order_fees.FeeEvidenceError) as exc_info:
        lookup_order_fees._audit_order_fees(
            rest_client,
            exchange_order_id=EXCHANGE_ORDER_ID,
            expected_product_id=SPOT_PRODUCT_ID,
            expected_client_order_id="different-client-order",
        )

    assert exc_info.value.code == "order_client_identity_mismatch"
    assert rest_client.order_calls == [EXCHANGE_ORDER_ID]
    assert rest_client.fill_calls == []


def test_order_fee_audit_reports_negative_commission_without_reinterpreting_it() -> None:
    fill = _fill(
        "entry-rebate",
        trade_id="trade-rebate",
        size="1",
        price="100",
        commission="-0.10",
    )
    rest_client = _OrderFeeRestClient(
        pages=[{"fills": [fill], "has_next": False}],
        orders=[
            _order_payload(
                filled_size="1",
                number_of_fills=1,
                average_filled_price="100",
                total_fees="-0.10",
            )
        ],
    )

    report, exit_code = lookup_order_fees._audit_order_fees(
        rest_client,
        exchange_order_id=EXCHANGE_ORDER_ID,
        expected_product_id=SPOT_PRODUCT_ID,
        expected_client_order_id=CLIENT_ORDER_ID,
    )

    assert exit_code == 0
    assert report["aggregate"]["total_commission"] == "-0.10"
    assert report["findings"] == [
        {"severity": "warning", "code": "negative_commission_observed"}
    ]


def test_order_fee_main_sanitizes_unexpected_request_failure() -> None:
    class _FailingRestClient:
        def get_order(self, _order_id: str) -> dict[str, Any]:
            raise RuntimeError("account-secret-detail")

    stdout = StringIO()
    stderr = StringIO()

    exit_code = lookup_order_fees.main(
        [
            "--exchange-order-id",
            EXCHANGE_ORDER_ID,
            "--expected-product-id",
            SPOT_PRODUCT_ID,
        ],
        settings_loader=_settings,
        client_builder=lambda _key, _secret: _FailingRestClient(),
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 1
    report = json.loads(stdout.getvalue())
    assert report["findings"] == [
        {
            "severity": "error",
            "code": "coinbase_request_failed",
            "error_type": "RuntimeError",
        }
    ]
    assert "account-secret-detail" not in stdout.getvalue() + stderr.getvalue()
