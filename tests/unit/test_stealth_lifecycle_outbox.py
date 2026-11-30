"""Versioned stealth lifecycle transition and delivery-record contracts."""

from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import uuid

import pytest

from core.enums import (
    StealthLifecycleDeliveryStatus,
    StealthLifecycleEvent,
    StealthOrderStatus,
)
from core.exceptions import DatabaseTransactionError
from core.models import (
    STEALTH_LIFECYCLE_TRANSITION_CONTRACT_VERSION,
    StealthLifecycleOutboxRecord,
    StealthLifecycleTransition,
)
from database import order as order_db


def _transition(**overrides) -> StealthLifecycleTransition:
    context = {
        "product_id": "BTC-USDC",
        "side": "BUY",
        "status": StealthOrderStatus.TRIGGERED.value,
        "size": Decimal("0.25"),
        "total_size": Decimal("1"),
        "revealed_size": Decimal("0"),
        "remaining_size": Decimal("1"),
        "executed_size": Decimal("0"),
        "limit_price": Decimal("90000"),
        "reveal_condition": {"type": "price_threshold"},
        "condition_first_met_at": None,
        "condition_confirmed_at": None,
        "market_price": Decimal("90000.25"),
        "market_bid": Decimal("90000.00"),
        "market_ask": Decimal("90000.50"),
        "market_spread": Decimal("0.50"),
        "market_volume_1m": None,
        "market_source": "ticker",
        "observed_at": datetime(
            2026,
            11,
            30,
            17,
            0,
            tzinfo=timezone.utc,
        ),
    }
    supplied_context = overrides.pop("context", None)
    if isinstance(supplied_context, dict):
        context.update(supplied_context)
    elif supplied_context is not None:
        context = supplied_context
    values = {
        "event_id": str(uuid.uuid4()),
        "client_order_id": "logical-client-order",
        "root_client_order_id": "root-client-order",
        "event": StealthLifecycleEvent.CONDITION_MET,
        "status_from": StealthOrderStatus.PENDING,
        "status_to": StealthOrderStatus.TRIGGERED,
        "occurred_at": datetime(
            2026,
            11,
            30,
            12,
            0,
            tzinfo=timezone(timedelta(hours=-5)),
        ),
        "context": context,
        "placement_client_order_id": "placement-client-order",
        "exchange_order_id": "exchange-order-evidence",
        "failure_reason": None,
    }
    values.update(overrides)
    return StealthLifecycleTransition(**values)


def test_transition_is_enum_backed_utc_and_detached_from_input() -> None:
    context = {"reason": "initial", "nested": {"value": 1}}
    transition = _transition(context=context)

    context["reason"] = "mutated"
    context["nested"]["value"] = 2

    assert transition.event is StealthLifecycleEvent.CONDITION_MET
    assert transition.status_from is StealthOrderStatus.PENDING
    assert transition.status_to is StealthOrderStatus.TRIGGERED
    assert transition.occurred_at == datetime(
        2026,
        11,
        30,
        17,
        0,
        tzinfo=timezone.utc,
    )
    assert transition.context["reason"] == "initial"
    assert transition.context["nested"] == {"value": 1}
    assert (
        transition.contract_version
        == STEALTH_LIFECYCLE_TRANSITION_CONTRACT_VERSION
    )

    with pytest.raises(FrozenInstanceError):
        transition.event_id = str(uuid.uuid4())
    with pytest.raises(TypeError):
        transition.context["new"] = "value"


@pytest.mark.parametrize(
    ("override", "error_type", "message"),
    [
        ({"event_id": "not-a-uuid"}, ValueError, "canonical UUID"),
        ({"client_order_id": ""}, ValueError, "non-empty string"),
        ({"root_client_order_id": "x" * 65}, ValueError, "64 characters"),
        ({"event": "CONDITION_MET"}, TypeError, "StealthLifecycleEvent"),
        ({"status_from": "PENDING"}, TypeError, "StealthOrderStatus"),
        ({"status_to": "TRIGGERED"}, TypeError, "StealthOrderStatus"),
        (
            {"occurred_at": datetime(2026, 11, 30, 17, 0)},
            ValueError,
            "UTC offset",
        ),
        ({"context": []}, TypeError, "mapping"),
        ({"failure_reason": "x" * 513}, ValueError, "512 characters"),
        ({"contract_version": 4}, ValueError, "Unsupported"),
    ],
)
def test_transition_rejects_ambiguous_contract_values(
    override,
    error_type,
    message,
) -> None:
    with pytest.raises(error_type, match=message):
        _transition(**override)


def test_v1_remains_readable_but_error_requires_v2() -> None:
    assert _transition(contract_version=1).contract_version == 1
    with pytest.raises(ValueError, match="requires contract version 2"):
        _transition(
            event=StealthLifecycleEvent.ERROR,
            status_to=StealthOrderStatus.ERROR,
            contract_version=1,
        )


def test_v3_requires_complete_event_time_state() -> None:
    values = {
        "event_id": str(uuid.uuid4()),
        "client_order_id": "logical-client-order",
        "root_client_order_id": "root-client-order",
        "event": StealthLifecycleEvent.CONDITION_MET,
        "status_from": StealthOrderStatus.PENDING,
        "status_to": StealthOrderStatus.TRIGGERED,
        "occurred_at": datetime.now(timezone.utc),
        "context": {"status": StealthOrderStatus.TRIGGERED.value},
    }

    with pytest.raises(ValueError, match="complete event-time context"):
        StealthLifecycleTransition(**values)


def test_claimed_outbox_record_is_typed_and_frozen() -> None:
    now = datetime.now(timezone.utc)
    record = StealthLifecycleOutboxRecord(
        outbox_id=1,
        transition=_transition(),
        delivery_status=StealthLifecycleDeliveryStatus.LEASED,
        attempt_count=1,
        next_attempt_at=now,
        enqueued_at=now,
    )

    assert record.transition.client_order_id == "logical-client-order"
    with pytest.raises(FrozenInstanceError):
        record.attempt_count = 2


def test_cursor_owned_insert_preserves_transition_contract() -> None:
    captured = {}

    class Cursor:
        def execute(self, query, params):
            captured["query"] = query
            captured["params"] = params

        def fetchone(self):
            return (41,)

    inserted = order_db._insert_stealth_lifecycle_outbox_with_cursor(
        Cursor(),
        _transition(),
    )

    assert inserted == 41
    assert captured["query"].count("%s") == len(captured["params"])
    assert (
        captured["params"][1]
        == STEALTH_LIFECYCLE_TRANSITION_CONTRACT_VERSION
    )
    assert captured["params"][2] == "logical-client-order"
    assert captured["params"][3] == "root-client-order"
    assert captured["params"][6] == "CONDITION_MET"
    assert captured["params"][7] == "PENDING"
    assert captured["params"][8] == "TRIGGERED"
    payload = json.loads(captured["params"][11])
    assert payload["market_price"] == "90000.25"
    assert payload["observed_at"] == "2026-11-30T17:00:00+00:00"


def test_cursor_owned_insert_requires_returned_identity() -> None:
    class Cursor:
        def execute(self, _query, _params):
            pass

        def fetchone(self):
            return None

    with pytest.raises(
        DatabaseTransactionError,
        match="returned no identity",
    ):
        order_db._insert_stealth_lifecycle_outbox_with_cursor(
            Cursor(),
            _transition(),
        )


def test_outbox_has_no_public_auto_commit_append_path() -> None:
    assert not hasattr(order_db, "append_stealth_lifecycle_outbox")
    assert not hasattr(order_db, "insert_stealth_lifecycle_outbox")
