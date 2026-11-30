"""Regression coverage for Stage 9.2A startup placement recovery."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import Mock, call

import pytest

from business.stealth_placement_recovery import StealthPlacementRecovery
from core.enums import (
    OrderSide,
    StealthPlacementAttemptKind,
    StealthPlacementAttemptStatus,
    TargetMovementType,
)
from core.models import StealthPlacementAttempt


pytestmark = pytest.mark.regression


def _attempt(
    client_order_id: str = "22222222-2222-4222-8222-222222222222",
) -> StealthPlacementAttempt:
    return StealthPlacementAttempt(
        attempt_id="11111111-1111-4111-8111-111111111111",
        placement_client_order_id=client_order_id,
        stealth_order_id="33333333-3333-4333-8333-333333333333",
        root_client_order_id="33333333-3333-4333-8333-333333333333",
        kind=StealthPlacementAttemptKind.REVEAL,
        status=StealthPlacementAttemptStatus.PREPARED,
        product_id="BTC-USDC",
        side=OrderSide.BUY,
        size=Decimal("0.25"),
        limit_price=Decimal("90000.00"),
        post_only=True,
        target_movement=Decimal("0.004"),
        target_movement_type=TargetMovementType.PERCENTAGE,
        max_order_replacement=2,
        context={},
    )


def _history_order(attempt: StealthPlacementAttempt) -> dict:
    return {
        "order_id": "exchange-order-1",
        "client_order_id": attempt.placement_client_order_id,
        "product_id": attempt.product_id,
        "side": attempt.side.value,
        "status": "OPEN",
        "order_configuration": {
            "limit_limit_gtc": {
                "base_size": str(attempt.size),
                "limit_price": str(attempt.limit_price),
                "post_only": attempt.post_only,
            }
        },
    }


def test_recovery_skips_coinbase_when_no_attempt_is_unresolved() -> None:
    persistence = Mock()
    persistence.list_unresolved_stealth_placement_attempts.return_value = []
    rest_client = Mock()

    recovered = StealthPlacementRecovery(
        persistence=persistence,
        rest_client=rest_client,
    ).recover_startup()

    assert recovered == 0
    rest_client.list_orders.assert_not_called()


def test_recovery_exhausts_pages_before_finalizing_exact_acceptance() -> None:
    attempt = _attempt()
    persistence = Mock()
    persistence.list_unresolved_stealth_placement_attempts.return_value = [
        attempt
    ]
    rest_client = Mock()
    rest_client.list_orders.side_effect = [
        {
            "orders": [{
                "order_id": "unrelated-exchange-order",
                "client_order_id": "unrelated-client-order",
            }],
            "has_next": True,
            "cursor": "second-page",
        },
        {
            "orders": [_history_order(attempt)],
            "has_next": False,
            "cursor": None,
        },
    ]

    recovered = StealthPlacementRecovery(
        persistence=persistence,
        rest_client=rest_client,
    ).recover_startup()

    assert recovered == 1
    assert rest_client.list_orders.call_args_list == [
        call(order_status=None),
        call(order_status=None, cursor="second-page"),
    ]
    persistence.recover_accepted_stealth_placement_attempt.assert_called_once_with(
        placement_client_order_id=attempt.placement_client_order_id,
        exchange_order_id="exchange-order-1",
    )
    persistence.quarantine_stealth_placement_attempt.assert_not_called()


def test_recovery_quarantines_absent_history_and_fails_closed() -> None:
    attempt = _attempt()
    persistence = Mock()
    persistence.list_unresolved_stealth_placement_attempts.return_value = [
        attempt
    ]
    rest_client = Mock()
    rest_client.list_orders.return_value = {
        "orders": [],
        "has_next": False,
        "cursor": None,
    }

    with pytest.raises(RuntimeError, match="no evidence"):
        StealthPlacementRecovery(
            persistence=persistence,
            rest_client=rest_client,
        ).recover_startup()

    persistence.quarantine_stealth_placement_attempt.assert_called_once()
    persistence.recover_accepted_stealth_placement_attempt.assert_not_called()


@pytest.mark.parametrize(
    "response",
    [
        {"orders": [], "has_next": True, "cursor": None},
        {"orders": [], "has_next": "true", "cursor": "next"},
        {"orders": "not-a-list", "has_next": False},
    ],
)
def test_recovery_quarantines_incomplete_pagination(
    response: dict,
) -> None:
    attempt = _attempt()
    persistence = Mock()
    persistence.list_unresolved_stealth_placement_attempts.return_value = [
        attempt
    ]
    rest_client = Mock()
    rest_client.list_orders.return_value = response

    with pytest.raises(RuntimeError, match="complete Coinbase order history"):
        StealthPlacementRecovery(
            persistence=persistence,
            rest_client=rest_client,
        ).recover_startup()

    persistence.quarantine_stealth_placement_attempt.assert_called_once()


def test_recovery_quarantines_economic_identity_conflict() -> None:
    attempt = _attempt()
    conflicting_order = _history_order(attempt)
    conflicting_order["order_configuration"]["limit_limit_gtc"][
        "limit_price"
    ] = "90000.01"
    persistence = Mock()
    persistence.list_unresolved_stealth_placement_attempts.return_value = [
        attempt
    ]
    rest_client = Mock()
    rest_client.list_orders.return_value = {
        "orders": [conflicting_order],
        "has_next": False,
        "cursor": None,
    }

    with pytest.raises(RuntimeError, match="economic intent conflicts"):
        StealthPlacementRecovery(
            persistence=persistence,
            rest_client=rest_client,
        ).recover_startup()

    persistence.quarantine_stealth_placement_attempt.assert_called_once()
    persistence.recover_accepted_stealth_placement_attempt.assert_not_called()


def test_recovery_quarantines_duplicate_client_order_history() -> None:
    attempt = _attempt()
    history_order = _history_order(attempt)
    persistence = Mock()
    persistence.list_unresolved_stealth_placement_attempts.return_value = [
        attempt
    ]
    rest_client = Mock()
    rest_client.list_orders.return_value = {
        "orders": [history_order, dict(history_order)],
        "has_next": False,
        "cursor": None,
    }

    with pytest.raises(RuntimeError, match="duplicate evidence"):
        StealthPlacementRecovery(
            persistence=persistence,
            rest_client=rest_client,
        ).recover_startup()

    persistence.quarantine_stealth_placement_attempt.assert_called_once()
    persistence.recover_accepted_stealth_placement_attempt.assert_not_called()


@pytest.mark.parametrize(
    "mutate, expected_error",
    [
        (
            lambda order: order.update(order_id=""),
            "omitted exchange order_id",
        ),
        (
            lambda order: order.update(product_id="ETH-USDC"),
            "product identity conflicts",
        ),
        (
            lambda order: order.update(side="SELL"),
            "side identity conflicts",
        ),
        (
            lambda order: order.update(order_configuration={}),
            "not a limit_limit_gtc order",
        ),
        (
            lambda order: order["order_configuration"][
                "limit_limit_gtc"
            ].update(base_size="not-a-number"),
            "invalid base_size",
        ),
        (
            lambda order: order["order_configuration"][
                "limit_limit_gtc"
            ].update(post_only="true"),
            "invalid post_only",
        ),
    ],
)
def test_recovery_quarantines_malformed_matching_order(
    mutate,
    expected_error: str,
) -> None:
    attempt = _attempt()
    history_order = _history_order(attempt)
    mutate(history_order)
    persistence = Mock()
    persistence.list_unresolved_stealth_placement_attempts.return_value = [
        attempt
    ]
    rest_client = Mock()
    rest_client.list_orders.return_value = {
        "orders": [history_order],
        "has_next": False,
        "cursor": None,
    }

    with pytest.raises(RuntimeError, match=expected_error):
        StealthPlacementRecovery(
            persistence=persistence,
            rest_client=rest_client,
        ).recover_startup()

    persistence.quarantine_stealth_placement_attempt.assert_called_once()
    persistence.recover_accepted_stealth_placement_attempt.assert_not_called()


def test_recovery_quarantines_exchange_id_reused_across_attempts() -> None:
    first = _attempt()
    second = _attempt("44444444-4444-4444-8444-444444444444")
    first_history = _history_order(first)
    second_history = _history_order(second)
    second_history["order_id"] = first_history["order_id"]
    persistence = Mock()
    persistence.list_unresolved_stealth_placement_attempts.return_value = [
        first,
        second,
    ]
    rest_client = Mock()
    rest_client.list_orders.return_value = {
        "orders": [first_history, second_history],
        "has_next": False,
        "cursor": None,
    }

    with pytest.raises(RuntimeError, match="reuses exchange order_id"):
        StealthPlacementRecovery(
            persistence=persistence,
            rest_client=rest_client,
        ).recover_startup()

    assert (
        persistence.quarantine_stealth_placement_attempt.call_count == 2
    )
    persistence.recover_accepted_stealth_placement_attempt.assert_not_called()
