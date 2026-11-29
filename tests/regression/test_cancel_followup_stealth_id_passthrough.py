"""Regression: 2026-05-04 phantom-child / stranded-exposure incident.

Background
==========

Sequence in production:

1. SELL 10 BIP-20DEC30-CDE stealth root ``a853db8e`` configured with
   ``max_order_replacement = 1`` (re-anchor budget = 1).
2. Reveal placed exchange child ``78f22189`` (a fresh placement uuid;
   distinct from the stealth_order_id).
3. The exchange CANCELLED ``78f22189`` immediately after placement.
4. ``OrderEngine.handle_cancelled_order`` ran the stealth follow-up
   branch.

Bug
---

The cancel branch passed the *placement uuid* into
``create_follow_up_stealth_order(original_stealth_order_id=...)``
instead of the *stealth_order_id* of the resolved
``original_stealth_order``. Inside the manager
``_get_stealth_order(<placement_uuid>)`` returned ``None`` (placement
uuids are NOT keys in the stealth table), so the function silently
returned ``None``.

That ``None`` was then handed straight to
``register_child_order(None, root)`` which:

* appended ``None`` into the parent's ``orders`` list,
* burned the only replacement slot (``current_order_replacement``
  0 -> 1),
* persisted the bump to the DB.

Net result: the parent row was CANCELLED with replacement budget
exhausted by a phantom, no real follow-up was created, and the
intended SELL 10 exposure was stranded with zero recovery path.

Fix (three layers)
==================

1. Pass ``original_stealth_order["stealth_order_id"]`` (not the bare
   ``client_order_id``) at the call site.
2. If ``create_follow_up_stealth_order`` returns ``None``, log an
   error and do NOT register a phantom child; release the follow-up
   processing flag for retry.
3. ``register_child_order`` rejects ``child_client_order_id is None``
   at the contract boundary so any future drift cannot burn cap on a
   phantom.

These tests pin all three layers.
"""
from __future__ import annotations

from unittest.mock import Mock, patch

import pytest

from core.enums import (
    FollowUpKind,
    OrderStatus,
    StealthOrderStatus,
    TerminalFollowUpDecision,
)
from core.models import TerminalFollowUpCommitResult
from tests.order_engine_support import (
    authoritative_summary,
    build_order_engine_test_double,
)


def _handle_cancel(engine, order: dict, *, intended_size="1", filled_size="0"):
    payload = {
        "order_id": f"exchange-{order['client_order_id']}",
        "product_id": "BIP-20DEC30-CDE",
        "side": "SELL",
        "status": OrderStatus.CANCELLED.value,
        "price": 80355.0,
        **order,
    }
    return engine.handle_cancelled_order(
        payload,
        execution_summary=authoritative_summary(
            client_order_id=payload["client_order_id"],
            exchange_order_id=payload["order_id"],
            product_id=payload["product_id"],
            side=payload["side"],
            status=OrderStatus.CANCELLED,
            intended_size=intended_size,
            filled_size=filled_size,
            price=str(payload["price"]),
        ),
    )


# ---------------------------------------------------------------------------
# Layer 3: register_child_order contract guard
# ---------------------------------------------------------------------------


@pytest.mark.regression
def test_register_child_order_rejects_none_child_without_burning_slot():
    """Passing ``None`` must not consume a replacement slot, must not
    pollute ``orders``/``child_order_ids``, and must not call into the
    DB increment helper."""
    engine = build_order_engine_test_double()
    parent_id = "p-guard"
    engine.orderbook.parent_order_ids[parent_id] = {
        "orders": [],
        "target_movement": {"movement": 0.001, "type": "P"},
        "max_order_replacement": 1,
        "current_order_replacement": 0,
    }

    with patch(
        "database.order.increment_order_parent_replacement_count"
    ) as mock_inc:
        engine.register_child_order(None, parent_id)

    parent = engine.orderbook.parent_order_ids[parent_id]
    assert parent["current_order_replacement"] == 0, (
        "register_child_order(None, ...) burned a replacement slot â€” "
        "the 2026-05-04 phantom-child bug regressed."
    )
    assert parent["orders"] == [], (
        "register_child_order(None, ...) appended None into orders list."
    )
    assert None not in engine.orderbook.child_order_ids
    mock_inc.assert_not_called()


# ---------------------------------------------------------------------------
# Layer 1+2: handle_cancelled_order â€” stealth_id pass-through + None guard
# ---------------------------------------------------------------------------


def _wire_cancel_path(
    engine,
    *,
    placement_uuid: str,
    stealth_root_id: str,
    parent_db_row: dict,
    max_replacements: int = 2,
    current_replacements: int = 1,
):
    """Stub the collaborators of ``handle_cancelled_order`` enough to
    exercise the stealth follow-up branch end-to-end."""
    # Mark the placement uuid as a child of the root in the in-memory
    # orderbook so _is_external_order returns False.
    engine.orderbook.child_order_ids[placement_uuid] = stealth_root_id
    engine.orderbook.parent_order_ids[stealth_root_id] = {
        "orders": [placement_uuid],
        "target_movement": {"movement": 0.001, "type": "P"},
        "max_order_replacement": max_replacements,
        "current_order_replacement": current_replacements,
        "externally_created": False,
    }
    engine.orderbook.should_replace = {"FILLED": True, "CANCELLED": True}

    # Stealth bridge / manager: find_stealth_order_by_placed_order_id
    # must return a dict that carries the REAL stealth_order_id.
    stealth_record = {
        "stealth_order_id": stealth_root_id,
        "product_id": "BIP-20DEC30-CDE",
        "side": "SELL",
        "parent_order_id": None,
    }
    stealth_manager = Mock()
    stealth_manager.find_stealth_order_by_placed_order_id.return_value = stealth_record
    stealth_manager._get_stealth_order.side_effect = lambda stealth_id: {
        "stealth_order_id": stealth_id,
        "parent_order_id": stealth_root_id,
    }
    stealth_manager.update_execution = Mock()
    stealth_bridge = Mock()
    stealth_bridge.stealth_manager = stealth_manager
    engine.stealth_order_bridge = stealth_bridge

    # Follow-up template and lineage resolution.
    engine.compute_order_template = Mock(return_value={
        "product_id": "BIP-20DEC30-CDE",
        "side": "SELL",
        "order_base_size": 10.0,
        "start_price": 80355.0,
    })
    engine.resolve_parent_client_order_id = Mock(
        return_value=(False, stealth_root_id)
    )
    engine.register_child_order = Mock()
    engine._seed_parent_order_cache_from_db = Mock(return_value=True)

    # DB lookups used in the branch.
    engine.parent_persistence.get_parent_order = Mock(
        return_value=parent_db_row
    )

    return stealth_bridge, stealth_record


def _terminal_result(
    call_kwargs: dict,
    *,
    decision: TerminalFollowUpDecision = (
        TerminalFollowUpDecision.CHILD_CREATED
    ),
    child_client_order_id: str | None = "new-follow-up-id",
) -> TerminalFollowUpCommitResult:
    origin = call_kwargs["terminal_follow_up_origin"]
    return TerminalFollowUpCommitResult(
        decision=decision,
        source_client_order_id=origin.source_client_order_id,
        follow_up_kind=origin.follow_up_kind,
        root_client_order_id=origin.root_client_order_id,
        follow_up_client_order_id=(
            child_client_order_id
            if decision is TerminalFollowUpDecision.CHILD_CREATED
            else None
        ),
        root_replacement_count=(
            1 if origin.follow_up_kind is FollowUpKind.CANCELLED else None
        ),
    )


@pytest.mark.regression
def test_pending_move_executes_only_for_the_cancelled_root():
    engine = build_order_engine_test_double()
    root_id = "a9d4090c-d5e2-4383-a0b8-80805d0210d6"
    _wire_cancel_path(
        engine,
        placement_uuid=root_id,
        stealth_root_id=root_id,
        parent_db_row={
            "target_movement": 0.001,
            "target_movement_type": "P",
        },
    )
    engine.resolve_parent_client_order_id = Mock(
        return_value=(True, root_id)
    )
    engine.cancelled_move_persistence.has_pending_move.return_value = True
    move_manager = Mock()
    move_manager.execute_pending_move_for_order.return_value = {
        "success": True,
        "new_parent_client_order_id": (
            "c139975a-b9e0-4b3d-84cd-7d7796535bfa"
        ),
        "move_id": 7,
        "error": None,
    }
    engine._new_move_manager = Mock(return_value=move_manager)
    engine.compute_order_template = Mock()

    _handle_cancel(engine, {"client_order_id": root_id})

    engine.cancelled_move_persistence.has_pending_move.assert_called_once_with(
        root_id
    )
    move_manager.execute_pending_move_for_order.assert_called_once_with(root_id)
    engine.compute_order_template.assert_not_called()


@pytest.mark.regression
def test_child_cancellation_cannot_consume_the_roots_pending_move():
    engine = build_order_engine_test_double()
    root_id = "f20ea96c-77dc-41e8-99c9-083cecefe818"
    child_id = "d2519387-1365-4ff8-9a93-c0379e827bf4"
    engine.orderbook.parent_order_ids[root_id] = {
        "orders": [child_id],
        "externally_created": False,
    }
    engine.orderbook.child_order_ids[child_id] = root_id
    engine.cancelled_move_persistence.has_pending_move.return_value = True
    engine._new_move_manager = Mock()
    engine.compute_order_template = Mock(return_value=None)

    _handle_cancel(engine, {"client_order_id": child_id})

    engine.cancelled_move_persistence.has_pending_move.assert_not_called()
    engine._new_move_manager.assert_not_called()


@pytest.mark.regression
def test_cancel_followup_passes_stealth_order_id_not_placement_uuid():
    """The cancel branch must look up the stealth chain by its
    ``stealth_order_id``, never by the placement uuid that was just
    cancelled. Pre-fix, the placement uuid leaked through and caused
    silent ``None`` returns."""
    engine = build_order_engine_test_double()
    placement_uuid = "78f22189-eb33-4768-91c7-6da14cd3116b"
    stealth_root_id = "a853db8e-b3bc-43c4-8901-d0a80e0f7179"

    stealth_bridge, stealth_record = _wire_cancel_path(
        engine,
        placement_uuid=placement_uuid,
        stealth_root_id=stealth_root_id,
        parent_db_row={
            "target_movement": 0.001,
            "target_movement_type": "P",
        },
    )
    # Make the manager return a real follow-up id so the success branch runs.
    stealth_bridge.create_follow_up_stealth_order = Mock(
        side_effect=lambda **kwargs: _terminal_result(kwargs)
    )

    with patch(
        "database.order.get_parent_order",
        return_value={
            "target_movement": 0.001,
            "target_movement_type": "P",
        },
    ):
        _handle_cancel(engine, {
            "client_order_id": placement_uuid,
            "product_id": "BIP-20DEC30-CDE",
            "side": "SELL",
            "status": "CANCELLED",
            "price": 80355.0,
        })

    stealth_bridge.create_follow_up_stealth_order.assert_called_once()
    kwargs = stealth_bridge.create_follow_up_stealth_order.call_args.kwargs
    assert kwargs["original_stealth_order_id"] == stealth_root_id, (
        f"Cancel-path leaked the placement uuid into "
        f"create_follow_up_stealth_order(original_stealth_order_id=...). "
        f"Expected stealth_order_id={stealth_root_id!r}, got "
        f"{kwargs['original_stealth_order_id']!r}. This is the 2026-05-04 "
        f"phantom-child bug regressing."
    )

    # The atomic persistence operation owns lineage and cap mutation. The
    # generic discovery registrar must not double-register the child.
    engine.register_child_order.assert_not_called()


@pytest.mark.regression
def test_cancel_followup_none_return_records_operator_stop_without_phantom():
    """``None`` means the operator stop won the source action lock."""
    engine = build_order_engine_test_double()
    placement_uuid = "placement-xyz"
    stealth_root_id = "root-xyz"

    stealth_bridge, _ = _wire_cancel_path(
        engine,
        placement_uuid=placement_uuid,
        stealth_root_id=stealth_root_id,
        parent_db_row={
            "target_movement": 0.001,
            "target_movement_type": "P",
        },
    )
    stealth_bridge.create_follow_up_stealth_order = Mock(return_value=None)

    # Spy on the processing-flag lifecycle.
    engine.release_follow_up_processing = Mock(
        wraps=engine.release_follow_up_processing
    )
    engine.complete_follow_up_processing = Mock(
        wraps=engine.complete_follow_up_processing
    )

    with patch(
        "database.order.get_parent_order",
        return_value={
            "target_movement": 0.001,
            "target_movement_type": "P",
        },
    ):
        _handle_cancel(engine, {
            "client_order_id": placement_uuid,
            "product_id": "BIP-20DEC30-CDE",
            "side": "SELL",
            "status": "CANCELLED",
            "price": 80355.0,
        })

    engine.register_child_order.assert_not_called()
    engine.release_follow_up_processing.assert_not_called()
    engine.complete_follow_up_processing.assert_called_once_with(
        FollowUpKind.CANCELLED,
        placement_uuid,
    )
    assert (
        engine.orderbook.parent_order_ids[stealth_root_id][
            "current_order_replacement"
        ]
        == 1
    )


@pytest.mark.regression
def test_cancel_followup_waits_for_terminal_execution_persistence():
    engine = build_order_engine_test_double()
    placement_uuid = "placement-persistence-failure"
    stealth_root_id = "root-persistence-failure"

    stealth_bridge, _ = _wire_cancel_path(
        engine,
        placement_uuid=placement_uuid,
        stealth_root_id=stealth_root_id,
        parent_db_row={
            "target_movement": 0.001,
            "target_movement_type": "P",
        },
    )
    stealth_bridge.update_execution.return_value = False
    engine.release_follow_up_processing = Mock(
        wraps=engine.release_follow_up_processing
    )
    engine.complete_follow_up_processing = Mock(
        wraps=engine.complete_follow_up_processing
    )

    _handle_cancel(
        engine,
        {
            "client_order_id": placement_uuid,
            "product_id": "BIP-20DEC30-CDE",
            "side": "SELL",
            "status": StealthOrderStatus.CANCELLED.value,
            "price": 80355.0,
        }
    )

    engine.release_follow_up_processing.assert_called_once_with(
        FollowUpKind.CANCELLED,
        placement_uuid,
    )
    engine.complete_follow_up_processing.assert_not_called()
    stealth_bridge.create_follow_up_stealth_order.assert_not_called()
    engine.register_child_order.assert_not_called()


@pytest.mark.regression
def test_cancel_followup_exception_releases_process_claim_for_retry():
    engine = build_order_engine_test_double()
    placement_uuid = "88f22189-eb33-4768-91c7-6da14cd3116b"
    stealth_root_id = "c853db8e-b3bc-43c4-8901-d0a80e0f7179"

    stealth_bridge, _ = _wire_cancel_path(
        engine,
        placement_uuid=placement_uuid,
        stealth_root_id=stealth_root_id,
        parent_db_row={
            "target_movement": 0.001,
            "target_movement_type": "P",
        },
    )
    stealth_bridge.create_follow_up_stealth_order.side_effect = RuntimeError(
        "creation failed"
    )
    engine.complete_follow_up_processing = Mock(
        wraps=engine.complete_follow_up_processing
    )
    engine.release_follow_up_processing = Mock(
        wraps=engine.release_follow_up_processing
    )

    with patch(
        "database.order.get_parent_order",
        return_value={
            "target_movement": 0.001,
            "target_movement_type": "P",
        },
    ):
        _handle_cancel(engine, {
            "client_order_id": placement_uuid,
            "product_id": "BIP-20DEC30-CDE",
            "side": "SELL",
            "status": StealthOrderStatus.CANCELLED.value,
            "price": 80355.0,
        })

    engine.register_child_order.assert_not_called()
    engine.complete_follow_up_processing.assert_not_called()
    engine.release_follow_up_processing.assert_called_once_with(
        FollowUpKind.CANCELLED,
        placement_uuid,
    )
    assert (
        engine.orderbook.parent_order_ids[stealth_root_id][
            "current_order_replacement"
        ]
        == 1
    )


@pytest.mark.regression
def test_cancel_followup_respects_exhausted_replacement_cap():
    """A confirmed cancellation records terminal stealth truth but cannot
    create another child after the root replacement budget is exhausted."""
    engine = build_order_engine_test_double()
    placement_uuid = "98f22189-eb33-4768-91c7-6da14cd3116b"
    stealth_root_id = "b853db8e-b3bc-43c4-8901-d0a80e0f7179"

    stealth_bridge, _ = _wire_cancel_path(
        engine,
        placement_uuid=placement_uuid,
        stealth_root_id=stealth_root_id,
        parent_db_row={
            "target_movement": 0.001,
            "target_movement_type": "P",
        },
        max_replacements=1,
        current_replacements=1,
    )
    stealth_bridge.create_follow_up_stealth_order = Mock(
        side_effect=lambda **kwargs: _terminal_result(
            kwargs,
            decision=(
                TerminalFollowUpDecision.REPLACEMENT_CAP_EXHAUSTED
            ),
            child_client_order_id=None,
        )
    )
    engine.complete_follow_up_processing = Mock(
        wraps=engine.complete_follow_up_processing
    )

    with patch(
        "database.order.get_parent_order",
        return_value={
            "target_movement": 0.001,
            "target_movement_type": "P",
        },
    ):
        _handle_cancel(engine, {
            "client_order_id": placement_uuid,
            "product_id": "BIP-20DEC30-CDE",
            "side": "SELL",
            "status": StealthOrderStatus.CANCELLED.value,
            "price": 80355.0,
        })

    stealth_bridge.update_execution.assert_called_once_with(
        stealth_order_id=stealth_root_id,
        executed_size=0.0,
        order_status=StealthOrderStatus.CANCELLED.value,
        placement_client_order_id=placement_uuid,
    )
    stealth_bridge.create_follow_up_stealth_order.assert_called_once()
    engine.register_child_order.assert_not_called()
    engine.complete_follow_up_processing.assert_called_once_with(
        "cancelled", placement_uuid
    )
    assert (
        engine.orderbook.parent_order_ids[stealth_root_id][
            "current_order_replacement"
        ]
        == 1
    )
