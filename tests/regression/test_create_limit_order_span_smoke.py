"""Regression coverage for the retained ``order.py`` compatibility API.

The compatibility functions preserve their legacy request/response shaping,
but originating work must cross the shared ``ExecutionCore`` admission
boundary. Product metadata used by optional price camouflage is supplied as a
narrow reader rather than by reaching through the execution bridge.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import order as order_module
from business.stealth_order_span import plan_stealth_order_span
from core.enums import EngineState, TargetMovementType
from core.execution_core import (
    AdmissionRejection,
    CreateStealthOrderSpanRequest,
    OriginatingCommandResult,
)
from core.runtime_controller import INFLIGHT_APPLICATION_COMMAND
from order import create_limit_order_span, create_stealth_order_span


@pytest.fixture
def fake_runtime(monkeypatch):
    product_metadata = {
        "price_increment": "1",
        "base_increment": "0.1",
        "base_min_size": "0",
        "quote_min_size": "0",
    }

    def read_product_metadata(_product_id):
        return dict(product_metadata)

    execution_core = MagicMock()

    def create_span(request):
        assert isinstance(request, CreateStealthOrderSpanRequest)
        plan = plan_stealth_order_span(
            request.span,
            metadata_reader=read_product_metadata,
        )
        return OriginatingCommandResult(
            value={
                **plan.to_dict(),
                "status": "success",
                "created_count": len(plan.orders),
                "existing_count": 0,
                "failed_count": 0,
                "orders": [
                    {**order.to_dict(), "status": "created"}
                    for order in plan.orders
                ],
            }
        )

    execution_core.create_stealth_order_span.side_effect = create_span
    monkeypatch.setattr(order_module, "_EXECUTION_CORE", None)
    monkeypatch.setattr(order_module, "_PRODUCT_METADATA_READER", None)
    order_module.configure_runtime_dependencies(
        execution_core=execution_core,
        product_metadata_reader=read_product_metadata,
    )
    return SimpleNamespace(
        execution_core=execution_core,
        product_metadata=product_metadata,
    )


def _sent_span(fake_runtime):
    request = (
        fake_runtime.execution_core.create_stealth_order_span.call_args.args[0]
    )
    assert isinstance(request, CreateStealthOrderSpanRequest)
    return request.span


def test_direct_span_api_routes_typed_request_through_execution_core(
    fake_runtime,
):
    span_request = {
        "span_id": "721fbc5e-b6a1-49de-a3c5-b0e224f1512c",
        "product_id": "BTC-USDC",
        "side": "SELL",
        "order_count": 1,
        "start_price": 42_000.0,
        "price_step": 1.0,
        "total_size": 0.5,
        "size_distribution": "equal",
        "creation_mode": "independent_parents",
        "reveal_condition": {
            "type": "time_delay",
            "delay_seconds": 60,
            "jitter_seconds": 0,
        },
        "sizing_strategy": {"type": "fixed"},
        "follow_up_reveal_direction": "opposite",
        "max_order_replacements": 3,
        "target_movement": 0.0,
        "target_movement_type": TargetMovementType.PERCENTAGE.value,
        "anchor_repricing_policy": {"enabled": False},
        "enable_hotpoint_replication": False,
        "notes": "compatibility contract",
    }

    result = create_stealth_order_span(span_request)

    assert result["status"] == "success"
    request = (
        fake_runtime.execution_core.create_stealth_order_span.call_args.args[0]
    )
    assert isinstance(request, CreateStealthOrderSpanRequest)
    assert request.span is span_request


def test_legacy_bridge_registration_surface_is_retired():
    assert not hasattr(order_module, "set_stealth_order_bridge")
    assert not hasattr(order_module, "get_stealth_order_bridge")


def test_default_path_returns_legacy_success_shape(fake_runtime):
    result = create_limit_order_span(
        product_id="BTC-USDC",
        side="BUY",
        order_base_size=0.5,
        start_price=42_000.0,
        max_order_count=1,
    )

    assert isinstance(result, list) and len(result) == 1
    assert result[0]["success"] is True
    fake_runtime.execution_core.create_stealth_order_span.assert_called_once()
    assert _sent_span(fake_runtime)["reveal_condition"] == {
        "type": "time_delay",
        "delay_seconds": 60,
        "jitter_seconds": 0,
    }


def test_no_camouflage_passes_raw_price(fake_runtime):
    create_limit_order_span(
        product_id="BTC-USDC",
        side="SELL",
        order_base_size=0.5,
        start_price=42_000.0,
        max_order_count=1,
        camouflage_round_numbers=False,
    )

    assert _sent_span(fake_runtime)["start_price"] == 42_000.0


@pytest.mark.parametrize(
    ("side", "expected_price"),
    (("BUY", 42_015.0), ("SELL", 42_020.0)),
)
def test_off_grid_price_is_normalized_by_canonical_span_path(
    fake_runtime,
    side,
    expected_price,
):
    fake_runtime.product_metadata["price_increment"] = "5"

    result = create_limit_order_span(
        product_id="BTC-USDC",
        side=side,
        order_base_size=0.5,
        start_price=42_019.0,
        max_order_count=1,
    )

    assert result[0]["success_response"]["price"] == str(expected_price)


def test_camouflage_uses_narrow_metadata_reader(fake_runtime):
    create_limit_order_span(
        product_id="BTC-USDC",
        side="SELL",
        order_base_size=0.5,
        start_price=42_000.0,
        max_order_count=1,
        camouflage_round_numbers=True,
    )

    assert _sent_span(fake_runtime)["start_price"] != 42_000.0


def test_camouflaged_price_is_echoed_in_response(fake_runtime):
    result = create_limit_order_span(
        product_id="BTC-USDC",
        side="SELL",
        order_base_size=0.5,
        start_price=42_000.0,
        max_order_count=1,
        camouflage_round_numbers=True,
    )

    assert result[0]["success_response"]["price"] == str(
        _sent_span(fake_runtime)["start_price"]
    )


def test_execution_failure_returns_legacy_error_shape(fake_runtime):
    fake_runtime.execution_core.create_stealth_order_span.side_effect = (
        RuntimeError("boom")
    )

    result = create_limit_order_span(
        product_id="BTC-USDC",
        side="BUY",
        order_base_size=0.5,
        start_price=42_000.0,
        max_order_count=1,
    )

    assert result[0]["success"] is False
    assert result[0]["error_response"]["error"] == "ORDER_CREATION_FAILED"
    assert "boom" in result[0]["error_response"]["message"]


def test_requested_count_returns_that_many_programmatic_results(fake_runtime):
    result = create_limit_order_span(
        product_id="BTC-USDC",
        side="SELL",
        order_base_size=0.5,
        start_price=42_000.0,
        order_price_difference=10.0,
        max_order_count=3,
    )

    assert len(result) == 3
    assert all(item["success"] is True for item in result)
    assert [
        item["success_response"]["price"] for item in result
    ] == ["42000.0", "42010.0", "42020.0"]


@pytest.mark.parametrize(
    "state",
    (EngineState.STARTING, EngineState.PAUSED, EngineState.DRAINING),
)
def test_direct_span_api_rejects_non_admitting_runtime(fake_runtime, state):
    fake_runtime.execution_core.create_stealth_order_span.side_effect = None
    fake_runtime.execution_core.create_stealth_order_span.return_value = (
        OriginatingCommandResult(
            rejection=AdmissionRejection(
                state=state,
                category=INFLIGHT_APPLICATION_COMMAND,
            )
        )
    )

    with pytest.raises(RuntimeError, match=state.value):
        create_stealth_order_span({"span_id": "rejected"})


def test_legacy_adapter_shapes_admission_rejection_as_error(fake_runtime):
    fake_runtime.execution_core.create_stealth_order_span.side_effect = None
    fake_runtime.execution_core.create_stealth_order_span.return_value = (
        OriginatingCommandResult(
            rejection=AdmissionRejection(
                state=EngineState.PAUSED,
                category=INFLIGHT_APPLICATION_COMMAND,
            )
        )
    )

    result = create_limit_order_span(
        product_id="BTC-USDC",
        side="BUY",
        order_base_size=0.5,
        start_price=42_000.0,
        max_order_count=1,
    )

    assert result == [
        {
            "success": False,
            "error_response": {
                "error": "ORDER_CREATION_FAILED",
                "message": (
                    "Order system is not accepting new orders: engine is "
                    "PAUSED (application_command)"
                ),
            },
        }
    ]


def test_deprecated_arguments_remain_accepted(fake_runtime):
    with pytest.warns(DeprecationWarning) as warnings:
        result = create_limit_order_span(
            product_id="BTC-USDC",
            side="SELL",
            order_base_size=0.5,
            start_price=42_000.0,
            max_order_count=1,
            delay_in_secs=1,
            post_only=True,
        )

    assert result[0]["success"] is True
    warning_messages = [str(warning.message) for warning in warnings]
    assert any(
        "delay_in_secs is deprecated" in message
        for message in warning_messages
    )
    assert any("post_only is deprecated" in message for message in warning_messages)


def test_unconfigured_runtime_fails_closed(monkeypatch):
    monkeypatch.setattr(order_module, "_EXECUTION_CORE", None)
    monkeypatch.setattr(order_module, "_PRODUCT_METADATA_READER", None)

    with pytest.raises(RuntimeError, match="Order system not initialized"):
        create_limit_order_span(
            product_id="BTC-USDC",
            side="BUY",
            order_base_size=0.5,
            start_price=42_000.0,
            max_order_count=1,
        )
