"""Typed Hotpoint persistence adapter contracts."""

from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from core.enums import OrderSide
from core.exceptions import DatabaseTransactionError
from core.models import (
    HotpointAcceptedPlacement,
    HotpointDecayCandidate,
    HotpointPlacementHistory,
)
from database import order as order_db
from database.execution_persistence import DatabaseOrderPersistenceAdapter


def test_recent_placements_are_strictly_typed_on_explicit_database() -> None:
    database = MagicMock()
    adapter = DatabaseOrderPersistenceAdapter(database)
    rows = [
        {
            "client_order_id": "client-1",
            "product_id": "BTC-USDC",
            "side": "buy",
            "price": Decimal("101.25"),
            "epoch_seconds": 1_700_000_000.5,
        }
    ]

    with patch.object(
        order_db,
        "get_recent_auto_placed_hotpoint_rows",
        return_value=rows,
    ) as query:
        placements = adapter.list_recent_hotpoint_placements(60)

    assert placements == [
        HotpointPlacementHistory(
            client_order_id="client-1",
            product_id="BTC-USDC",
            side=OrderSide.BUY,
            price=Decimal("101.25"),
            epoch_seconds=1_700_000_000.5,
        )
    ]
    query.assert_called_once_with(60, db_client=database)


def test_decay_candidates_keep_internal_and_exchange_identity_distinct() -> None:
    database = MagicMock()
    adapter = DatabaseOrderPersistenceAdapter(database)
    rows = [
        {
            "client_order_id": "client-1",
            "exchange_order_id": "exchange-1",
            "product_id": "BTC-USDC",
            "side": "SELL",
            "price": "101.25",
        }
    ]

    with patch.object(
        order_db,
        "get_open_auto_placed_hotpoint_rows",
        return_value=rows,
    ) as query:
        candidates = adapter.list_open_hotpoint_decay_candidates()

    assert candidates == [
        HotpointDecayCandidate(
            client_order_id="client-1",
            exchange_order_id="exchange-1",
            product_id="BTC-USDC",
            side=OrderSide.SELL,
            price=Decimal("101.25"),
        )
    ]
    query.assert_called_once_with(db_client=database)


@pytest.mark.parametrize(
    "row",
    [
        {
            "client_order_id": "client-1",
            "product_id": "BTC-USDC",
            "side": "BUY",
            "price": "not-a-price",
            "epoch_seconds": 1_700_000_000.0,
        },
        {
            "client_order_id": "client-1",
            "product_id": "BTC-USDC",
            "side": "SIDEWAYS",
            "price": "100",
            "epoch_seconds": 1_700_000_000.0,
        },
    ],
)
def test_malformed_recent_row_fails_closed(row) -> None:
    database = MagicMock()
    adapter = DatabaseOrderPersistenceAdapter(database)
    with patch.object(
        order_db,
        "get_recent_auto_placed_hotpoint_rows",
        return_value=[row],
    ):
        with pytest.raises(DatabaseTransactionError):
            adapter.list_recent_hotpoint_placements(60)


def test_decay_candidate_without_exchange_identity_fails_closed() -> None:
    database = MagicMock()
    adapter = DatabaseOrderPersistenceAdapter(database)
    with patch.object(
        order_db,
        "get_open_auto_placed_hotpoint_rows",
        return_value=[
            {
                "client_order_id": "client-1",
                "exchange_order_id": None,
                "product_id": "BTC-USDC",
                "side": "BUY",
                "price": "100",
            }
        ],
    ):
        with pytest.raises(DatabaseTransactionError):
            adapter.list_open_hotpoint_decay_candidates()


def test_atomic_hotpoint_commit_delegates_to_canonical_helper() -> None:
    database = MagicMock()
    adapter = DatabaseOrderPersistenceAdapter(database)
    placement = HotpointAcceptedPlacement(
        client_order_id="client-1",
        exchange_order_id="exchange-1",
        product_id="BTC-USDC",
        side=OrderSide.BUY,
        size=Decimal("0.001"),
        price=Decimal("100"),
    )

    with patch.object(
        order_db,
        "commit_accepted_hotpoint_placement",
        return_value=True,
    ) as commit:
        assert adapter.commit_accepted_hotpoint_placement(placement) is True

    commit.assert_called_once_with(placement, db_client=database)


def test_hotpoint_query_errors_are_not_converted_to_empty_success() -> None:
    database = MagicMock()
    database.execute_query.side_effect = RuntimeError("database unavailable")
    adapter = DatabaseOrderPersistenceAdapter(database)

    with pytest.raises(RuntimeError, match="database unavailable"):
        adapter.list_recent_hotpoint_placements(60)
