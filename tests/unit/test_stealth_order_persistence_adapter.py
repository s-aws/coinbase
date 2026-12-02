"""Contracts for the stealth manager's typed persistence capabilities."""

from unittest.mock import MagicMock, patch

from core.enums import (
    FollowUpKind,
    OrderPlacementOutcome,
    OrderStatus,
    StealthOrderStatus,
    TerminalFollowUpDecision,
)
from core.models import (
    StealthLifecycleTransition,
    TerminalFollowUpChildIntent,
    TerminalFollowUpOrigin,
)
from database import order as order_db
from database.execution_persistence import DatabaseOrderPersistenceAdapter


def test_adapter_routes_stealth_reads_to_one_explicit_client() -> None:
    db_client = MagicMock()
    adapter = DatabaseOrderPersistenceAdapter(db_client)

    with (
        patch.object(order_db, "create_stealth_orders_table") as ensure,
        patch.object(order_db, "get_stealth_order_by_id", return_value={"id": 1}) as get_one,
        patch.object(order_db, "get_all_stealth_orders", return_value=[{"id": 1}]) as get_all,
        patch.object(order_db, "get_active_stealth_order_ids", return_value=["sid-1"]) as get_active,
    ):
        adapter.ensure_stealth_order_storage()
        assert adapter.get_stealth_order("sid-1") == {"id": 1}
        assert adapter.list_stealth_orders() == [{"id": 1}]
        assert adapter.list_active_stealth_order_ids() == ["sid-1"]

    ensure.assert_called_once_with(db_client=db_client)
    get_one.assert_called_once_with("sid-1", db_client=db_client)
    get_all.assert_called_once_with(db_client=db_client)
    get_active.assert_called_once_with(db_client=db_client)


def test_adapter_routes_stealth_writes_without_adding_a_transaction() -> None:
    db_client = MagicMock()
    adapter = DatabaseOrderPersistenceAdapter(db_client)
    insert_payload = {
        "stealth_order_id": "sid-1",
        "product_id": "BTC-USDC",
        "side": "BUY",
        "total_size": 1.0,
        "remaining_size": 1.0,
        "limit_price": 50000.0,
        "status": StealthOrderStatus.HIDDEN.value,
        "reveal_condition_type": "time_delay",
        "reveal_condition_json": "{}",
        "reveal_pricing_policy": "configured_limit",
        "follow_up_reveal_direction": "opposite",
        "sizing_strategy_json": "{}",
        "reason": "test",
        "notes": "",
        "parent_order_id": None,
        "anchor_repricing_policy_json": "{}",
        "anchor_repricing_state_json": "{}",
        "failure_reason": None,
    }
    update_payload = {
        "stealth_order_id": "sid-1",
        "status": StealthOrderStatus.HIDDEN.value,
        "revealed_size": 0.0,
        "remaining_size": 1.0,
        "executed_size": 0.0,
        "visibility_score": 0.0,
        "revealed_orders_json": "[]",
        "last_placement_at": None,
        "write_limit_price": False,
        "limit_price": 50000.0,
        "reveal_condition_json": "{}",
        "write_reveal_pricing_policy": False,
        "reveal_pricing_policy": None,
        "anchor_repricing_policy_json": "{}",
        "anchor_repricing_state_json": "{}",
        "condition_first_met_at": None,
        "condition_confirmed_at": None,
        "write_failure_reason": False,
        "failure_reason": None,
    }

    with (
        patch.object(order_db, "insert_stealth_order", return_value=True) as insert,
        patch.object(order_db, "update_stealth_order", return_value=True) as update,
    ):
        assert adapter.insert_stealth_order(**insert_payload) is True
        assert adapter.update_stealth_order(**update_payload) is True

    insert.assert_called_once_with(**insert_payload, db_client=db_client)
    update.assert_called_once_with(**update_payload, db_client=db_client)


def test_active_id_helper_uses_typed_status_values_and_explicit_client() -> None:
    db_client = MagicMock()
    db_client.execute_query.return_value = [
        {"stealth_order_id": "sid-1"},
        {"stealth_order_id": "sid-2"},
    ]

    assert order_db.get_active_stealth_order_ids(db_client=db_client) == [
        "sid-1",
        "sid-2",
    ]

    query, params = db_client.execute_query.call_args.args
    assert "WHERE status IN (%s, %s, %s, %s)" in query
    assert params == (
        StealthOrderStatus.HIDDEN.value,
        StealthOrderStatus.PENDING.value,
        StealthOrderStatus.TRIGGERED.value,
        StealthOrderStatus.REVEALED.value,
    )


def test_adapter_routes_parent_mutations_to_the_same_explicit_client() -> None:
    db_client = MagicMock()
    adapter = DatabaseOrderPersistenceAdapter(db_client)

    with (
        patch.object(order_db, "update_order_parent_price", return_value=True) as price,
        patch.object(order_db, "update_order_parent_status", return_value=1) as status,
        patch.object(
            order_db,
            "update_order_parent_execution_statuses",
            return_value={
                "placement_updated": True,
                "execution_owner_updated": True,
            },
        ) as statuses,
    ):
        assert adapter.update_order_parent_price("placement-1", 50000.0) is True
        assert adapter.update_order_parent_status("placement-1", "FAILED") == 1
        assert adapter.update_order_parent_execution_statuses(
            "placement-1",
            "CANCELLED",
            logical_status="PENDING",
            expected_execution_owner_client_order_id="sid-1",
        ) == {
            "placement_updated": True,
            "execution_owner_updated": True,
        }

    price.assert_called_once_with(
        "placement-1",
        50000.0,
        db_client=db_client,
    )
    status.assert_called_once_with(
        "placement-1",
        "FAILED",
        db_client=db_client,
    )
    statuses.assert_called_once_with(
        "placement-1",
        "CANCELLED",
        logical_status="PENDING",
        expected_execution_owner_client_order_id="sid-1",
        db_client=db_client,
    )


def test_adapter_routes_terminal_follow_up_operations_to_explicit_client() -> None:
    db_client = MagicMock()
    adapter = DatabaseOrderPersistenceAdapter(db_client)
    origin = TerminalFollowUpOrigin(
        source_client_order_id="placement-1",
        follow_up_kind=FollowUpKind.CANCELLED,
        source_exchange_order_id="exchange-1",
        source_stealth_order_id="11111111-2222-4333-8444-555555555555",
        root_client_order_id="11111111-2222-4333-8444-555555555555",
    )
    child = MagicMock(spec=TerminalFollowUpChildIntent)
    transition = MagicMock(spec=StealthLifecycleTransition)
    existing_result = object()
    final_result = object()
    creation_result = MagicMock(
        decision=TerminalFollowUpDecision.POLICY_DISABLED,
        replayed=False,
    )

    with (
        patch.object(
            order_db,
            "get_terminal_follow_up_decision",
            return_value=existing_result,
        ) as get_decision,
        patch.object(
            order_db,
            "record_terminal_follow_up_decision",
            return_value=final_result,
        ) as record_decision,
        patch.object(
            order_db,
            "commit_terminal_follow_up_creation",
            return_value=creation_result,
        ) as commit_creation,
    ):
        assert adapter.get_terminal_follow_up_decision(origin) is existing_result
        assert adapter.record_terminal_follow_up_decision(
            origin,
            TerminalFollowUpDecision.POLICY_DISABLED,
            context={"reason": "test"},
        ) is final_result
        assert adapter.commit_terminal_follow_up_creation(
            origin,
            child,
            transition,
        ) is creation_result

    get_decision.assert_called_once_with(origin, db_client=db_client)
    record_decision.assert_called_once_with(
        origin,
        TerminalFollowUpDecision.POLICY_DISABLED,
        context={"reason": "test"},
        db_client=db_client,
    )
    commit_creation.assert_called_once_with(
        origin,
        child,
        transition,
        db_client=db_client,
    )


def test_new_lifecycle_outbox_commits_emit_one_coalescing_wake_hint() -> None:
    db_client = MagicMock()
    notifier = MagicMock()
    adapter = DatabaseOrderPersistenceAdapter(
        db_client,
        lifecycle_wake_notifier=notifier,
    )
    state = MagicMock()
    transition = MagicMock(spec=StealthLifecycleTransition)
    origin = MagicMock(spec=TerminalFollowUpOrigin)
    child = MagicMock(spec=TerminalFollowUpChildIntent)
    terminal_result = MagicMock(
        decision=TerminalFollowUpDecision.CHILD_CREATED,
        replayed=False,
    )
    admission = MagicMock(replayed=False)
    finalization = MagicMock(replayed=False)

    with (
        patch.object(
            order_db,
            "commit_terminal_follow_up_creation",
            return_value=terminal_result,
        ),
        patch.object(
            order_db,
            "commit_stealth_order_state",
            return_value=True,
        ),
        patch.object(
            order_db,
            "commit_stealth_order_execution_state",
            return_value={"placement_updated": True},
        ),
        patch.object(
            order_db,
            "record_stealth_placement_block",
            return_value=True,
        ),
        patch.object(
            order_db,
            "prepare_stealth_placement_attempt",
            return_value=admission,
        ),
        patch.object(
            order_db,
            "finalize_stealth_placement_attempt",
            return_value=finalization,
        ),
        patch.object(
            order_db,
            "recover_accepted_stealth_placement_attempt",
            return_value=finalization,
        ),
    ):
        adapter.commit_terminal_follow_up_creation(origin, child, transition)
        adapter.commit_stealth_order_state(
            state,
            expected_status=StealthOrderStatus.HIDDEN,
            transitions=(transition,),
        )
        adapter.commit_stealth_order_execution_state(
            state,
            expected_status=StealthOrderStatus.HIDDEN,
            transitions=(transition,),
            placement_client_order_id="placement-1",
            placement_status=OrderStatus.PENDING,
            logical_status=OrderStatus.PENDING,
        )
        adapter.record_stealth_placement_block(transition)
        adapter.prepare_stealth_placement_attempt(MagicMock(), transition)
        adapter.finalize_stealth_placement_attempt(
            placement_client_order_id="placement-1",
            outcome=OrderPlacementOutcome.ACCEPTED,
            exchange_order_id="exchange-1",
            failure_reason=None,
            transition=transition,
        )
        adapter.recover_accepted_stealth_placement_attempt(
            placement_client_order_id="placement-1",
            exchange_order_id="exchange-1",
        )

    assert notifier.notify_lifecycle_delivery.call_count == 7


def test_replays_and_non_outbox_commits_do_not_emit_wake_hints() -> None:
    db_client = MagicMock()
    notifier = MagicMock()
    adapter = DatabaseOrderPersistenceAdapter(
        db_client,
        lifecycle_wake_notifier=notifier,
    )
    state = MagicMock()
    transition = MagicMock(spec=StealthLifecycleTransition)
    replayed_terminal = MagicMock(
        decision=TerminalFollowUpDecision.CHILD_CREATED,
        replayed=True,
    )
    replayed = MagicMock(replayed=True)

    with (
        patch.object(
            order_db,
            "commit_terminal_follow_up_creation",
            return_value=replayed_terminal,
        ),
        patch.object(
            order_db,
            "commit_stealth_order_state",
            return_value=True,
        ),
        patch.object(
            order_db,
            "commit_stealth_order_execution_state",
            return_value={"placement_updated": True},
        ),
        patch.object(
            order_db,
            "record_stealth_placement_block",
            return_value=False,
        ),
        patch.object(
            order_db,
            "prepare_stealth_placement_attempt",
            return_value=replayed,
        ),
        patch.object(
            order_db,
            "finalize_stealth_placement_attempt",
            return_value=replayed,
        ),
        patch.object(
            order_db,
            "recover_accepted_stealth_placement_attempt",
            return_value=replayed,
        ),
    ):
        adapter.commit_terminal_follow_up_creation(
            MagicMock(spec=TerminalFollowUpOrigin),
            MagicMock(spec=TerminalFollowUpChildIntent),
            transition,
        )
        adapter.commit_stealth_order_state(
            state,
            expected_status=StealthOrderStatus.HIDDEN,
            transitions=(),
        )
        adapter.commit_stealth_order_execution_state(
            state,
            expected_status=StealthOrderStatus.HIDDEN,
            transitions=(),
            placement_client_order_id="placement-1",
            placement_status=OrderStatus.PENDING,
            logical_status=OrderStatus.PENDING,
        )
        adapter.record_stealth_placement_block(transition)
        adapter.prepare_stealth_placement_attempt(MagicMock(), transition)
        adapter.finalize_stealth_placement_attempt(
            placement_client_order_id="placement-1",
            outcome=OrderPlacementOutcome.ACCEPTED,
            exchange_order_id="exchange-1",
            failure_reason=None,
            transition=transition,
        )
        adapter.recover_accepted_stealth_placement_attempt(
            placement_client_order_id="placement-1",
            exchange_order_id="exchange-1",
        )

    notifier.notify_lifecycle_delivery.assert_not_called()


def test_wake_hint_failure_does_not_change_committed_producer_result(
    caplog,
) -> None:
    notifier = MagicMock()
    notifier.notify_lifecycle_delivery.side_effect = RuntimeError("wake failed")
    adapter = DatabaseOrderPersistenceAdapter(
        MagicMock(),
        lifecycle_wake_notifier=notifier,
    )

    with patch.object(
        order_db,
        "commit_stealth_order_state",
        return_value=True,
    ):
        assert adapter.commit_stealth_order_state(
            MagicMock(),
            expected_status=StealthOrderStatus.HIDDEN,
            transitions=(MagicMock(spec=StealthLifecycleTransition),),
        ) is True

    assert "wake notification failed after commit" in caplog.text
