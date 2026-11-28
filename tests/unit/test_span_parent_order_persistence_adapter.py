"""Contracts for deterministic span parent-row persistence access."""

from unittest.mock import MagicMock, patch

import pytest

from core.exceptions import DatabaseConnectionError
from database import order as order_db
from database.execution_persistence import DatabaseOrderPersistenceAdapter


CLIENT_ORDER_ID = "11111111-1111-4111-8111-111111111111"


def test_adapter_delegates_parent_lookup_to_explicit_database_client() -> None:
    db_client = MagicMock()
    parent_row = {"client_order_id": CLIENT_ORDER_ID}
    adapter = DatabaseOrderPersistenceAdapter(db_client)

    with patch.object(
        order_db,
        "get_parent_order",
        return_value=parent_row,
    ) as get_parent_order:
        result = adapter.get_parent_order(CLIENT_ORDER_ID)

    assert result == parent_row
    get_parent_order.assert_called_once_with(
        CLIENT_ORDER_ID,
        db_client=db_client,
    )


def test_adapter_routes_engine_lineage_operations_to_explicit_client() -> None:
    db_client = MagicMock()
    adapter = DatabaseOrderPersistenceAdapter(db_client)

    with (
        patch.object(
            order_db,
            "get_parent_orders",
            return_value=[{"client_order_id": CLIENT_ORDER_ID}],
        ) as get_parent_orders,
        patch.object(
            order_db,
            "increment_order_parent_replacement_count",
            return_value=2,
        ) as increment_replacement_count,
    ):
        assert adapter.get_parent_orders() == [
            {"client_order_id": CLIENT_ORDER_ID}
        ]
        assert (
            adapter.increment_order_parent_replacement_count(CLIENT_ORDER_ID)
            == 2
        )

    get_parent_orders.assert_called_once_with(db_client=db_client)
    increment_replacement_count.assert_called_once_with(
        CLIENT_ORDER_ID,
        db_client=db_client,
    )


def test_canonical_engine_lineage_helpers_use_explicit_database_client() -> None:
    explicit_client = MagicMock()
    compatibility_client = MagicMock()
    explicit_client.execute_query.side_effect = [
        [{"client_order_id": CLIENT_ORDER_ID}],
        [{"current_order_replacement": 3}],
    ]

    with patch.object(order_db, "DB_CLIENT", compatibility_client):
        assert order_db.get_parent_orders(db_client=explicit_client) == [
            {"client_order_id": CLIENT_ORDER_ID}
        ]
        assert order_db.increment_order_parent_replacement_count(
            CLIENT_ORDER_ID,
            db_client=explicit_client,
        ) == 3

    assert explicit_client.execute_query.call_count == 2
    compatibility_client.execute_query.assert_not_called()


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        (
            [{"client_order_id": CLIENT_ORDER_ID}],
            {"client_order_id": CLIENT_ORDER_ID},
        ),
        ([], None),
    ],
)
def test_canonical_parent_lookup_uses_explicit_database_client(
    rows,
    expected,
) -> None:
    db_client = MagicMock()
    db_client.execute_query.return_value = rows

    result = order_db.get_parent_order(
        CLIENT_ORDER_ID,
        db_client=db_client,
    )

    assert result == expected
    db_client.execute_query.assert_called_once_with(
        "SELECT * FROM order_parent WHERE client_order_id = %s",
        (CLIENT_ORDER_ID,),
    )


def test_canonical_parent_lookup_preserves_connection_error_mapping() -> None:
    db_client = MagicMock()
    db_client.execute_query.side_effect = TimeoutError("connection timeout")

    with pytest.raises(DatabaseConnectionError):
        order_db.get_parent_order(
            CLIENT_ORDER_ID,
            db_client=db_client,
        )
