"""Destructive cleanup keeps durable cancellation and parent recovery evidence."""

from contextlib import nullcontext
from unittest.mock import Mock

import pytest

import database.order as order_db
from database.execution_persistence import DatabaseOrderPersistenceAdapter


pytestmark = pytest.mark.regression
SID = "203e541b-4801-4e21-b947-4d1ba6e3a465"


@pytest.mark.parametrize("unresolved", [0, 1])
def test_clear_checks_durable_exposure_under_same_transaction_lock(monkeypatch, unresolved):
    cursor = Mock(rowcount=3)
    cursor.fetchone.side_effect = [(0,), (unresolved,)]
    db = Mock()
    db.get_cursor.return_value = nullcontext(cursor)
    monkeypatch.setattr(order_db, "DB_CLIENT", db)

    result = order_db.clear_all_stealth_orders()

    statements = [call.args[0] for call in cursor.execute.call_args_list]
    assert statements[0] == "LOCK TABLE order_execution_state IN SHARE MODE"
    assert statements[1] == "LOCK TABLE stealth_orders IN SHARE ROW EXCLUSIVE MODE"
    assert statements[2] == (
        "LOCK TABLE stealth_lifecycle_outbox IN SHARE ROW EXCLUSIVE MODE"
    )
    assert "delivery_status <> %s" in statements[3]
    assert order_db.STEALTH_UNRESOLVED_SQL in statements[4]
    assert (
        cursor.execute.call_args_list[4].args[1]
        == order_db.STEALTH_CLEAR_GUARD_PARAMS
    )
    assert result["success"] is (not unresolved)
    if unresolved:
        assert result["exchange_cancel_pending"] is True
    assert ("DELETE FROM stealth_orders" in statements) is (not unresolved)
    db.get_cursor.assert_called_once_with()


def test_shared_guard_protects_terminal_pending_and_identity_incomplete_exposure():
    sql = order_db.STEALTH_UNRESOLVED_SQL
    for term in ("s.status NOT IN", "pending_rearm", "active_placement_client_order_id",
                 "active_exchange_order_id", "s.revealed_size", "s.executed_size",
                 "stealth_placement_attempts", "order_execution_state",
                 "rest_filled_size", "stable_pass_count"):
        assert term in sql


def test_strategy_writers_are_root_only_and_use_composed_database_client():
    db = Mock()
    db.execute_update.return_value = 1
    persistence = DatabaseOrderPersistenceAdapter(db)

    assert persistence.update_root_target_movement(
        SID,
        0.02,
        "P",
    ) is True
    target_query, target_params = db.execute_update.call_args.args
    assert "parent_order_id IS NULL" in target_query
    assert target_params == (0.02, "P", SID)

    db.execute_update.reset_mock()
    assert persistence.update_root_target_movement(SID, 0.0, "A") is True
    zero_target_query, zero_target_params = db.execute_update.call_args.args
    assert "parent_order_id IS NULL" in zero_target_query
    assert zero_target_params == (0.0, "A", SID)

    db.execute_update.reset_mock()
    assert order_db.update_parent_order_target_movement(
        SID,
        None,
        "P",
        db_client=db,
    ) is True
    clear_target_query, clear_target_params = db.execute_update.call_args.args
    assert "parent_order_id IS NULL" in clear_target_query
    assert clear_target_params == (None, None, SID)

    db.execute_update.reset_mock()
    assert persistence.update_root_replacement_limit(SID, 4) is True
    replacement_query, replacement_params = db.execute_update.call_args.args
    assert "parent_order_id IS NULL" in replacement_query
    assert "current_order_replacement" not in replacement_query
    assert replacement_params == (4, SID)


def test_clear_adapter_uses_composed_database_client():
    cursor = Mock(rowcount=2)
    cursor.fetchone.side_effect = [(0,), (0,)]
    db = Mock()
    db.get_cursor.return_value = nullcontext(cursor)
    persistence = DatabaseOrderPersistenceAdapter(db)

    result = persistence.clear_settled_stealth_orders()

    assert result["success"] is True
    assert result["rows_deleted"] == 2
    db.get_cursor.assert_called_once_with()
