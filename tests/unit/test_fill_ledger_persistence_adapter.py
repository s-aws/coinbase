"""Contracts for the read-only exact fill-ledger adapter."""

from unittest.mock import MagicMock, patch

from database import order as order_db
from database.execution_persistence import DatabaseOrderPersistenceAdapter


def test_adapter_initializes_only_authoritative_fill_storage() -> None:
    database = MagicMock()
    adapter = DatabaseOrderPersistenceAdapter(database)

    with patch.object(order_db, "create_fill_ledger_table") as create:
        adapter.ensure_fill_ledger()

    create.assert_called_once_with(db_client=database)


def test_adapter_queries_exact_entry_identity() -> None:
    database = MagicMock()
    adapter = DatabaseOrderPersistenceAdapter(database)

    with patch.object(
        order_db,
        "get_fill_by_exchange_entry_id",
        return_value={"exchange_entry_id": "entry-1"},
    ) as query:
        row = adapter.find_fill_by_exchange_entry_id("entry-1")

    assert row == {"exchange_entry_id": "entry-1"}
    query.assert_called_once_with("entry-1", db_client=database)


def test_canonical_instrument_query_applies_normalized_side_filter() -> None:
    database = MagicMock()
    database.execute_query.return_value = []

    rows = order_db.get_fills_by_instrument(
        "BTC-USDC",
        side="buy",
        db_client=database,
    )

    assert rows == []
    query, params = database.execute_query.call_args.args
    assert "side = %s" in query
    assert params == ("BTC-USDC", "BUY")


def test_exact_fill_queries_are_scoped_by_internal_client_identity() -> None:
    database = MagicMock()
    database.execute_query.return_value = []
    adapter = DatabaseOrderPersistenceAdapter(database)

    assert adapter.list_fills_by_order("client-order-1") == []

    query, params = database.execute_query.call_args.args
    assert "client_order_id = %s" in query
    assert params == ("client-order-1",)
