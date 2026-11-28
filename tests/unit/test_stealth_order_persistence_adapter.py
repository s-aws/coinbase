"""Contracts for the stealth manager's typed persistence capabilities."""

from unittest.mock import MagicMock, patch

from core.enums import StealthOrderStatus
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
