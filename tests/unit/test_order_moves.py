"""Tests for the order move mechanism.

This module tests the MoveManager class and database functions for moving
cancelled parent orders to new parent orders.

Test Coverage:
- Creating moves
- Validating move prerequisites
- Query move history
- Integration with OrderEngine
"""

import pytest
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Dict, Any
from unittest.mock import MagicMock

from business.move_manager import MoveManager
from database import order as order_db
from database.database import PostgresDB
from database.execution_persistence import DatabaseOrderPersistenceAdapter
from database.order import (
    create_manual_order_move,
    insert_order_parent,
    get_parent_order,
    get_order_move,
    get_order_moves_by_original_parent,
    get_order_moves_by_new_parent,
    has_order_moved,
    insert_order_move,
)
from core.orderbook import OrderBook
from core.enums import OrderStatus


def _orderbook() -> OrderBook:
    return OrderBook(
        products={
            "BTC-USDC": {"price_increment": "0.01"},
            "ETH-USDC": {"price_increment": "0.01"},
        }
    )


def _move_persistence() -> DatabaseOrderPersistenceAdapter:
    return DatabaseOrderPersistenceAdapter(order_db.DB_CLIENT)


class TestMoveManager:
    """Test suite for MoveManager class."""

    @pytest.fixture
    def move_manager(self):
        """Create a MoveManager instance for testing."""
        return MoveManager(
            orderbook=_orderbook(),
            persistence=_move_persistence(),
        )

    @pytest.fixture
    def original_parent_order(self):
        """Create an original parent order for moving."""
        client_order_id = str(uuid.uuid4())
        insert_order_parent(
            client_order_id=client_order_id,
            product_id="BTC-USDC",
            side="BUY",
            size=1.0,
            price=42000.0,
            target_movement=0.005,
            target_movement_type="P",
            max_order_replacement=11,
            current_order_replacement=0,
            status=OrderStatus.CANCELLED.value
        )
        return client_order_id

    def test_can_move_order_exists(self, move_manager, original_parent_order):
        """Test that can_move_order returns True for valid parent."""
        can_move, reason = move_manager.can_move_order(original_parent_order)
        assert can_move is True
        assert "eligible" in reason.lower()

    def test_can_move_order_not_found(self, move_manager):
        """Test that can_move_order returns False for non-existent order."""
        fake_id = str(uuid.uuid4())
        can_move, reason = move_manager.can_move_order(fake_id)
        assert can_move is False
        assert "not found" in reason.lower()

    def test_move_order_success(self, move_manager, original_parent_order):
        """Test successful order move."""
        result = move_manager.move_order(
            original_parent_client_order_id=original_parent_order,
            manual_move_command_id=str(uuid.uuid4()),
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "SELL",
                "size": 0.5,
                "price": 43000.0,
                "target_movement": 0.01,
                "target_movement_type": "P",
                "max_order_replacement": 5
            },
            reason="test_move",
            notes="Testing move functionality"
        )

        assert result["success"] is True
        assert result["new_parent_client_order_id"] is not None
        assert result["move_id"] is not None
        assert result["error"] is None

    def test_move_order_missing_fields(self, move_manager, original_parent_order):
        """Test move fails with missing required fields."""
        result = move_manager.move_order(
            original_parent_client_order_id=original_parent_order,
            manual_move_command_id=str(uuid.uuid4()),
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "BUY",
                # Missing required fields
            },
            reason="test_move"
        )

        assert result["success"] is False
        assert "missing required fields" in result["error"].lower()

    def test_move_order_already_moved(self, move_manager, original_parent_order):
        """Test that order cannot be moved twice."""
        # First move
        result1 = move_manager.move_order(
            original_parent_client_order_id=original_parent_order,
            manual_move_command_id=str(uuid.uuid4()),
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "BUY",
                "size": 1.0,
                "price": 42000.0,
                "target_movement": 0.005,
                "max_order_replacement": 11
            }
        )
        assert result1["success"] is True

        # Second move attempt should fail
        result2 = move_manager.move_order(
            original_parent_client_order_id=original_parent_order,
            manual_move_command_id=str(uuid.uuid4()),
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "SELL",
                "size": 0.5,
                "price": 43000.0,
                "target_movement": 0.01,
                "max_order_replacement": 5
            }
        )
        assert result2["success"] is False
        assert "already moved" in result2["error"].lower()

    def test_move_order_replays_same_command(
        self,
        move_manager,
        original_parent_order,
    ):
        command_id = str(uuid.uuid4())
        details = {
            "product_id": "BTC-USDC",
            "side": "BUY",
            "size": 1.0,
            "price": 42000.0,
            "target_movement": 0.005,
            "max_order_replacement": 11,
        }

        first = move_manager.move_order(
            original_parent_client_order_id=original_parent_order,
            manual_move_command_id=command_id,
            new_order_details=details,
            reason="durable_replay",
            notes="same request",
        )
        with move_manager.orderbook.lock:
            cached = move_manager.orderbook.get_parent(
                first["new_parent_client_order_id"]
            )
            cached["orders"].append("preserve-live-state")

        replay = move_manager.move_order(
            original_parent_client_order_id=original_parent_order,
            manual_move_command_id=command_id,
            new_order_details=details,
            reason="durable_replay",
            notes="same request",
        )

        assert first["success"] is True
        assert first["replayed"] is False
        assert replay["success"] is True
        assert replay["replayed"] is True
        assert replay["move_id"] == first["move_id"]
        assert (
            replay["new_parent_client_order_id"]
            == first["new_parent_client_order_id"]
        )
        assert len(get_order_moves_by_original_parent(original_parent_order)) == 1
        assert move_manager.orderbook.get_parent(
            first["new_parent_client_order_id"]
        )["orders"] == ["preserve-live-state"]

    def test_move_order_rejects_changed_payload_for_same_command(
        self,
        move_manager,
        original_parent_order,
    ):
        command_id = str(uuid.uuid4())
        details = {
            "product_id": "BTC-USDC",
            "side": "BUY",
            "size": 1.0,
            "price": 42000.0,
            "target_movement": 0.005,
        }
        first = move_manager.move_order(
            original_parent_client_order_id=original_parent_order,
            manual_move_command_id=command_id,
            new_order_details=details,
        )

        changed = move_manager.move_order(
            original_parent_client_order_id=original_parent_order,
            manual_move_command_id=command_id,
            new_order_details={**details, "price": 42100.0},
        )

        assert first["success"] is True
        assert changed["success"] is False
        assert "command conflict" in changed["error"].lower()
        assert len(get_order_moves_by_original_parent(original_parent_order)) == 1

    def test_move_order_requires_canonical_command_uuid(
        self,
        move_manager,
        original_parent_order,
    ):
        result = move_manager.move_order(
            original_parent_client_order_id=original_parent_order,
            manual_move_command_id="not-a-uuid",
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "BUY",
                "size": 1.0,
                "price": 42000.0,
                "target_movement": 0.005,
            },
        )

        assert result["success"] is False
        assert "canonical uuid" in result["error"].lower()
        assert get_order_moves_by_original_parent(original_parent_order) == []

    def test_concurrent_same_manual_command_replays_one_result(
        self,
        original_parent_order,
    ):
        command_id = str(uuid.uuid4())
        barrier = Barrier(2)

        def invoke() -> Dict[str, Any]:
            db_client = PostgresDB()
            try:
                manager = MoveManager(
                    orderbook=_orderbook(),
                    persistence=DatabaseOrderPersistenceAdapter(db_client),
                )
                barrier.wait(timeout=5)
                return manager.move_order(
                    original_parent_client_order_id=original_parent_order,
                    manual_move_command_id=command_id,
                    new_order_details={
                        "product_id": "BTC-USDC",
                        "side": "BUY",
                        "size": 1.0,
                        "price": 42000.0,
                        "target_movement": 0.005,
                    },
                    reason="concurrent_replay",
                )
            finally:
                db_client.disconnect()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _index: invoke(), range(2)))

        assert all(result["success"] for result in results)
        assert {result["replayed"] for result in results} == {False, True}
        assert len({result["move_id"] for result in results}) == 1
        assert len(
            {
                result["new_parent_client_order_id"]
                for result in results
            }
        ) == 1
        assert len(get_order_moves_by_original_parent(original_parent_order)) == 1

    def test_concurrent_same_command_across_roots_conflicts_without_orphan(
        self,
        original_parent_order,
    ):
        second_original = str(uuid.uuid4())
        insert_order_parent(
            client_order_id=second_original,
            product_id="BTC-USDC",
            side="BUY",
            size=1.0,
            price=42000.0,
            target_movement=0.005,
            status=OrderStatus.CANCELLED.value,
        )
        parents_before = order_db.DB_CLIENT.execute_query(
            "SELECT COUNT(*) AS count FROM order_parent"
        )[0]["count"]
        command_id = str(uuid.uuid4())
        barrier = Barrier(2)

        def invoke(original_id: str) -> Dict[str, Any]:
            db_client = PostgresDB()
            try:
                manager = MoveManager(
                    orderbook=_orderbook(),
                    persistence=DatabaseOrderPersistenceAdapter(db_client),
                )
                barrier.wait(timeout=5)
                return manager.move_order(
                    original_parent_client_order_id=original_id,
                    manual_move_command_id=command_id,
                    new_order_details={
                        "product_id": "BTC-USDC",
                        "side": "BUY",
                        "size": 1.0,
                        "price": 42000.0,
                        "target_movement": 0.005,
                    },
                    reason="cross_root_command_race",
                )
            finally:
                db_client.disconnect()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(invoke, [original_parent_order, second_original])
            )

        successful = [result for result in results if result["success"]]
        rejected = [result for result in results if not result["success"]]
        assert len(successful) == 1
        assert len(rejected) == 1
        assert "command conflict" in rejected[0]["error"].lower()
        moves = (
            get_order_moves_by_original_parent(original_parent_order)
            + get_order_moves_by_original_parent(second_original)
        )
        assert len(moves) == 1
        parents_after = order_db.DB_CLIENT.execute_query(
            "SELECT COUNT(*) AS count FROM order_parent"
        )[0]["count"]
        assert parents_after == parents_before + 1

    def test_concurrent_distinct_manual_commands_have_one_winner(
        self,
        original_parent_order,
    ):
        barrier = Barrier(2)
        command_ids = [str(uuid.uuid4()), str(uuid.uuid4())]

        def invoke(command_id: str) -> Dict[str, Any]:
            db_client = PostgresDB()
            try:
                manager = MoveManager(
                    orderbook=_orderbook(),
                    persistence=DatabaseOrderPersistenceAdapter(db_client),
                )
                barrier.wait(timeout=5)
                return manager.move_order(
                    original_parent_client_order_id=original_parent_order,
                    manual_move_command_id=command_id,
                    new_order_details={
                        "product_id": "BTC-USDC",
                        "side": "BUY",
                        "size": 1.0,
                        "price": 42000.0,
                        "target_movement": 0.005,
                    },
                    reason="concurrent_distinct",
                )
            finally:
                db_client.disconnect()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(invoke, command_ids))

        successful = [result for result in results if result["success"]]
        rejected = [result for result in results if not result["success"]]
        assert len(successful) == 1
        assert len(rejected) == 1
        assert "already moved" in rejected[0]["error"].lower()
        assert len(get_order_moves_by_original_parent(original_parent_order)) == 1

    def test_move_order_with_defaults(self, move_manager, original_parent_order):
        """Test move with default values."""
        result = move_manager.move_order(
            original_parent_client_order_id=original_parent_order,
            manual_move_command_id=str(uuid.uuid4()),
            new_order_details={
                "product_id": "ETH-USDC",
                "side": "BUY",
                "size": 10.0,
                "price": 2500.0,
                "target_movement": 0.01
                # target_movement_type defaults to "P"
                # max_order_replacement defaults to 0
            }
        )

        assert result["success"] is True

    def test_atomic_move_failure_does_not_publish_replacement(self):
        """A failed atomic write must not expose an uncommitted root."""
        orderbook = _orderbook()
        persistence = MagicMock()
        persistence.get_parent_order.return_value = {"id": 1}
        persistence.get_order_move.return_value = None
        persistence.create_manual_order_move.return_value = None
        manager = MoveManager(orderbook=orderbook, persistence=persistence)

        result = manager.move_order(
            original_parent_client_order_id="original-parent",
            manual_move_command_id=str(uuid.uuid4()),
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "BUY",
                "size": 1.0,
                "price": 42000.0,
                "target_movement": 0.005,
            },
        )

        assert result["success"] is False
        assert result["new_parent_client_order_id"] is None
        assert result["error"] == "Atomic move persistence failed"
        assert orderbook.parent_order_ids == {}

    def test_get_move_history_original(self, move_manager, original_parent_order):
        """Test getting move history for original parent."""
        # Perform a move
        move_result = move_manager.move_order(
            original_parent_client_order_id=original_parent_order,
            manual_move_command_id=str(uuid.uuid4()),
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "SELL",
                "size": 0.75,
                "price": 42500.0,
                "target_movement": 0.007,
                "max_order_replacement": 8
            },
            reason="test_history"
        )

        # Check move history
        history = move_manager.get_move_history(original_parent_order)
        assert history["has_moved"] is True
        assert history["is_original"] is True
        assert history["is_replacement"] is False
        assert history["original_parent_client_order_id"] == original_parent_order
        assert history["new_parent_client_order_id"] == move_result["new_parent_client_order_id"]
        assert history["reason"] == "test_history"

    def test_get_move_history_replacement(self, move_manager, original_parent_order):
        """Test getting move history for replacement parent."""
        # Perform a move
        move_result = move_manager.move_order(
            original_parent_client_order_id=original_parent_order,
            manual_move_command_id=str(uuid.uuid4()),
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "SELL",
                "size": 0.75,
                "price": 42500.0,
                "target_movement": 0.007,
                "max_order_replacement": 8
            },
            reason="test_replacement_history"
        )

        # Check move history for replacement
        new_parent_id = move_result["new_parent_client_order_id"]
        history = move_manager.get_move_history(new_parent_id)
        assert history["has_moved"] is True
        assert history["is_original"] is False
        assert history["is_replacement"] is True
        assert history["original_parent_client_order_id"] == original_parent_order
        assert history["new_parent_client_order_id"] == new_parent_id

    def test_get_move_history_no_move(self, move_manager):
        """Test getting move history for order with no move."""
        # Create a parent that was never moved
        unmoved_id = str(uuid.uuid4())
        insert_order_parent(
            client_order_id=unmoved_id,
            product_id="BTC-USDC",
            side="BUY",
            size=1.0,
            price=42000.0,
            target_movement=0.005,
            status=OrderStatus.OPEN.value
        )

        history = move_manager.get_move_history(unmoved_id)
        assert history["has_moved"] is False
        assert history["is_original"] is False
        assert history["is_replacement"] is False


class TestMoveDatabase:
    """Test suite for move database functions."""

    @pytest.fixture
    def parent_orders(self):
        """Create parent orders for testing."""
        original_id = str(uuid.uuid4())
        new_id = str(uuid.uuid4())

        insert_order_parent(
            client_order_id=original_id,
            product_id="BTC-USDC",
            side="BUY",
            size=1.0,
            price=42000.0,
            target_movement=0.005,
            status=OrderStatus.CANCELLED.value
        )

        insert_order_parent(
            client_order_id=new_id,
            product_id="BTC-USDC",
            side="SELL",
            size=0.5,
            price=43000.0,
            target_movement=0.01,
            status=OrderStatus.PENDING.value
        )

        return original_id, new_id

    def test_insert_order_move(self, parent_orders):
        """Test inserting an order move record."""
        original_id, new_id = parent_orders

        move_id = insert_order_move(
            original_parent_client_order_id=original_id,
            new_parent_client_order_id=new_id,
            reason="test_insert",
            notes="Testing move insertion"
        )

        assert move_id is not None
        assert isinstance(move_id, int)

    def test_atomic_manual_move_rolls_back_parent_when_audit_fails(self):
        """A rejected audit insert must roll back its replacement root."""
        original_id = str(uuid.uuid4())
        replacement_id = str(uuid.uuid4())
        insert_order_parent(
            client_order_id=original_id,
            product_id="BTC-USDC",
            side="BUY",
            size=1.0,
            price=42000.0,
            target_movement=0.005,
            status=OrderStatus.CANCELLED.value,
        )

        result = create_manual_order_move(
            manual_move_command_id=str(uuid.uuid4()),
            manual_move_command_fingerprint="a" * 64,
            original_parent_client_order_id=original_id,
            new_parent_client_order_id=replacement_id,
            product_id="BTC-USDC",
            side="SELL",
            size=0.5,
            price=43000.0,
            target_movement=0.01,
            status=OrderStatus.PENDING.value,
            reason="x" * 51,
        )

        assert result is None
        assert get_parent_order(replacement_id) is None
        assert get_order_moves_by_original_parent(original_id) == []

    def test_get_order_move(self, parent_orders):
        """Test retrieving a move record."""
        original_id, new_id = parent_orders

        insert_order_move(
            original_parent_client_order_id=original_id,
            new_parent_client_order_id=new_id,
            reason="test_get",
            notes="Testing move retrieval"
        )

        move = get_order_move(original_id)
        assert move is not None
        assert move["original_parent_client_order_id"] == original_id
        assert move["new_parent_client_order_id"] == new_id
        assert move["reason"] == "test_get"

    def test_get_order_move_ignores_pending_intent(self, parent_orders):
        """Pending intent is not completed movement or move history."""
        original_id, _ = parent_orders

        pending_id = insert_order_move(
            original_parent_client_order_id=original_id,
            reason="pending_only",
            move_on_cancel=True,
        )

        assert pending_id is not None
        assert get_order_move(original_id) is None
        assert has_order_moved(original_id) is False

    def test_get_order_move_returns_completed_when_pending_also_exists(
        self,
        parent_orders,
    ):
        """A later pending row must not mask completed history."""
        original_id, new_id = parent_orders
        completed_id = insert_order_move(
            original_parent_client_order_id=original_id,
            new_parent_client_order_id=new_id,
            reason="completed_first",
        )
        pending_id = insert_order_move(
            original_parent_client_order_id=original_id,
            reason="pending_later",
            move_on_cancel=True,
        )

        move = get_order_move(original_id)

        assert completed_id is not None
        assert pending_id is not None
        assert move is not None
        assert move["id"] == completed_id
        assert move["new_parent_client_order_id"] == new_id

    def test_get_order_moves_by_original_parent(self, parent_orders):
        """Test retrieving all moves by original parent."""
        original_id, new_id = parent_orders

        # Create two moves from the same original
        new_id2 = str(uuid.uuid4())
        insert_order_parent(
            client_order_id=new_id2,
            product_id="BTC-USDC",
            side="BUY",
            size=2.0,
            price=41000.0,
            target_movement=0.003,
            status=OrderStatus.PENDING.value
        )

        insert_order_move(original_id, new_id, reason="first_move")
        insert_order_move(original_id, new_id2, reason="second_move")

        moves = get_order_moves_by_original_parent(original_id)
        assert len(moves) == 2
        assert moves[0]["reason"] == "second_move"  # Newest first

    def test_get_order_moves_by_new_parent(self, parent_orders):
        """Test retrieving moves by new parent."""
        original_id, new_id = parent_orders

        insert_order_move(original_id, new_id, reason="test_by_new")

        moves = get_order_moves_by_new_parent(new_id)
        assert len(moves) == 1
        assert moves[0]["original_parent_client_order_id"] == original_id

    def test_has_order_moved_original(self, parent_orders):
        """Test checking if original parent has moved."""
        original_id, new_id = parent_orders

        insert_order_move(original_id, new_id)

        assert has_order_moved(original_id) is True

    def test_has_order_moved_replacement(self, parent_orders):
        """Test checking if replacement parent exists."""
        original_id, new_id = parent_orders

        insert_order_move(original_id, new_id)

        assert has_order_moved(new_id) is True

    def test_has_order_moved_not_moved(self):
        """Test checking unmoved order."""
        unmoved_id = str(uuid.uuid4())

        insert_order_parent(
            client_order_id=unmoved_id,
            product_id="BTC-USDC",
            side="BUY",
            size=1.0,
            price=42000.0,
            target_movement=0.005,
            status=OrderStatus.OPEN.value
        )

        assert has_order_moved(unmoved_id) is False


class TestMoveIntegration:
    """Integration tests for move mechanism with other systems."""

    def test_move_preserves_original_parent(self, ):
        """Test that moving an order preserves the original parent record."""
        original_id = str(uuid.uuid4())
        original_price = 42000.0
        original_size = 1.0

        insert_order_parent(
            client_order_id=original_id,
            product_id="BTC-USDC",
            side="BUY",
            size=original_size,
            price=original_price,
            target_movement=0.005,
            status=OrderStatus.CANCELLED.value
        )

        # Move the order
        move_manager = MoveManager(
            orderbook=_orderbook(),
            persistence=_move_persistence(),
        )
        result = move_manager.move_order(
            original_parent_client_order_id=original_id,
            manual_move_command_id=str(uuid.uuid4()),
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "SELL",
                "size": 0.5,
                "price": 43000.0,
                "target_movement": 0.01,
                "max_order_replacement": 5
            }
        )

        # Verify original is unchanged
        original_parent = get_parent_order(original_id)
        assert original_parent is not None
        assert float(original_parent["price"]) == original_price
        assert float(original_parent["size"]) == original_size
        assert original_parent["status"] == "CANCELLED"

        # Verify new parent is created
        new_parent = get_parent_order(result["new_parent_client_order_id"])
        assert new_parent is not None
        assert float(new_parent["price"]) == 43000.0
        assert float(new_parent["size"]) == 0.5
        assert new_parent["side"] == "SELL"

    def test_move_with_orderbook(self):
        """Test move updates orderbook state correctly."""
        orderbook = _orderbook()
        move_manager = MoveManager(
            orderbook=orderbook,
            persistence=_move_persistence(),
        )

        original_id = str(uuid.uuid4())
        insert_order_parent(
            client_order_id=original_id,
            product_id="BTC-USDC",
            side="BUY",
            size=1.0,
            price=42000.0,
            target_movement=0.005,
            status=OrderStatus.CANCELLED.value
        )

        result = move_manager.move_order(
            original_parent_client_order_id=original_id,
            manual_move_command_id=str(uuid.uuid4()),
            new_order_details={
                "product_id": "ETH-USDC",
                "side": "BUY",
                "size": 10.0,
                "price": 2500.0,
                "target_movement": 0.01,
                "max_order_replacement": 11
            }
        )

        # Verify orderbook has the new parent
        new_parent_id = result["new_parent_client_order_id"]
        assert new_parent_id in orderbook.parent_order_ids
        assert orderbook.parent_order_ids[new_parent_id]["product_id"] == "ETH-USDC"
        assert orderbook.parent_order_ids[new_parent_id]["side"] == "BUY"


class TestPendingMoves:
    """Test suite for pre-marked (pending) move automation."""

    @pytest.fixture
    def move_manager(self):
        """Create a MoveManager instance for testing."""
        return MoveManager(
            orderbook=_orderbook(),
            persistence=_move_persistence(),
        )

    @pytest.fixture
    def parent_order(self):
        """Create a parent order for pre-marking."""
        client_order_id = str(uuid.uuid4())
        insert_order_parent(
            client_order_id=client_order_id,
            product_id="BTC-USDC",
            side="BUY",
            size=1.0,
            price=42000.0,
            target_movement=0.005,
            status=OrderStatus.OPEN.value
        )
        return client_order_id

    def test_pre_mark_for_move(self, move_manager, parent_order):
        """Test pre-marking an order for automatic move."""
        result = move_manager.pre_mark_for_move(
            original_parent_client_order_id=parent_order,
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "SELL",
                "size": 0.5,
                "price": 43000.0,
                "target_movement": 0.01,
                "max_order_replacement": 5
            },
            reason="scheduled_reversal",
            notes="Switch to sell if cancelled"
        )

        assert result["success"] is True
        assert result["move_id"] is not None
        assert result["error"] is None

    def test_pre_mark_missing_fields(self, move_manager, parent_order):
        """Test pre-mark fails with missing required fields."""
        result = move_manager.pre_mark_for_move(
            original_parent_client_order_id=parent_order,
            new_order_details={
                "product_id": "BTC-USDC",
                # Missing required fields
            }
        )

        assert result["success"] is False
        assert "missing required fields" in result["error"].lower()

    def test_pre_mark_order_not_found(self, move_manager):
        """Test pre-mark fails for non-existent order."""
        fake_id = str(uuid.uuid4())
        result = move_manager.pre_mark_for_move(
            original_parent_client_order_id=fake_id,
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "BUY",
                "size": 1.0,
                "price": 42000.0,
                "target_movement": 0.005
            }
        )

        assert result["success"] is False
        assert "not found" in result["error"].lower()

    def test_pre_mark_duplicate_pending_move(self, move_manager, parent_order):
        """Test that order cannot be pre-marked twice."""
        # First pre-mark
        result1 = move_manager.pre_mark_for_move(
            original_parent_client_order_id=parent_order,
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "SELL",
                "size": 0.5,
                "price": 43000.0,
                "target_movement": 0.01
            }
        )
        assert result1["success"] is True

        # Second pre-mark should fail
        result2 = move_manager.pre_mark_for_move(
            original_parent_client_order_id=parent_order,
            new_order_details={
                "product_id": "ETH-USDC",
                "side": "BUY",
                "size": 10.0,
                "price": 2500.0,
                "target_movement": 0.01
            }
        )
        assert result2["success"] is False
        assert "already has a pending move" in result2["error"].lower()

    def test_pre_mark_rejects_parent_with_completed_move(
        self,
        move_manager,
        parent_order,
    ):
        replacement_id = str(uuid.uuid4())
        insert_order_parent(
            client_order_id=replacement_id,
            product_id="BTC-USDC",
            side="SELL",
            size=0.5,
            price=43000.0,
            target_movement=0.01,
            status=OrderStatus.PENDING.value,
        )
        insert_order_move(parent_order, replacement_id)

        result = move_manager.pre_mark_for_move(
            original_parent_client_order_id=parent_order,
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "SELL",
                "size": 0.5,
                "price": 43000.0,
                "target_movement": 0.01,
            },
        )

        assert result["success"] is False
        assert "already moved" in result["error"].lower()
        assert order_db.get_pending_move(parent_order) is None

    def test_pending_intent_is_not_reported_as_completed_history(
        self,
        move_manager,
        parent_order,
    ):
        result = move_manager.pre_mark_for_move(
            original_parent_client_order_id=parent_order,
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "SELL",
                "size": 0.5,
                "price": 43000.0,
                "target_movement": 0.01,
            },
        )

        assert result["success"] is True
        history = move_manager.get_move_history(parent_order)
        assert history["has_moved"] is False

    def test_execute_pending_move_for_order(self, move_manager, parent_order):
        """Test executing a pending move when order cancels."""
        # Pre-mark the order
        pre_result = move_manager.pre_mark_for_move(
            original_parent_client_order_id=parent_order,
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "SELL",
                "size": 0.5,
                "price": 43000.0,
                "target_movement": 0.01,
                "max_order_replacement": 3
            },
            reason="auto_reversal",
            notes="Automatic reversal when cancelled"
        )
        assert pre_result["success"] is True

        # Execute the pending move (simulating order cancellation)
        exec_result = move_manager.execute_pending_move_for_order(parent_order)

        assert exec_result["success"] is True
        assert exec_result["new_parent_client_order_id"] is not None
        assert exec_result["move_id"] is not None

        # Verify new parent was created with correct config
        new_parent = get_parent_order(exec_result["new_parent_client_order_id"])
        assert new_parent is not None
        assert new_parent["side"] == "SELL"
        assert float(new_parent["size"]) == 0.5

        # The pending audit row itself is finalized; no second completed row
        # is inserted for the same automatic move.
        moves = get_order_moves_by_original_parent(parent_order)
        assert len(moves) == 1
        assert moves[0]["id"] == pre_result["move_id"] == exec_result["move_id"]
        assert (
            moves[0]["new_parent_client_order_id"]
            == exec_result["new_parent_client_order_id"]
        )
        assert moves[0]["move_on_cancel"] is False

    def test_pending_move_exact_row_guard_prevents_orphan_parent(
        self,
        move_manager,
        parent_order,
    ):
        pre_result = move_manager.pre_mark_for_move(
            original_parent_client_order_id=parent_order,
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "SELL",
                "size": 0.5,
                "price": 43000.0,
                "target_movement": 0.01,
            },
        )
        assert pre_result["success"] is True

        rejected_parent_id = str(uuid.uuid4())
        move_id = order_db.finalize_pending_move(
            pending_move_id=pre_result["move_id"] + 1,
            original_parent_client_order_id=parent_order,
            new_parent_client_order_id=rejected_parent_id,
            product_id="BTC-USDC",
            side="SELL",
            size=0.5,
            price=43000.0,
            target_movement=0.01,
            max_order_replacement=3,
        )

        assert move_id is None
        assert get_parent_order(rejected_parent_id) is None
        pending = order_db.get_pending_move(parent_order)
        assert pending is not None
        assert pending["id"] == pre_result["move_id"]

    def test_legacy_completed_plus_pending_state_cannot_move_again(
        self,
        move_manager,
        parent_order,
    ):
        replacement_id = str(uuid.uuid4())
        insert_order_parent(
            client_order_id=replacement_id,
            product_id="BTC-USDC",
            side="SELL",
            size=0.5,
            price=43000.0,
            target_movement=0.01,
            status=OrderStatus.PENDING.value,
        )
        completed_id = insert_order_move(parent_order, replacement_id)
        pending_id = order_db.create_pending_move(
            parent_order,
            {
                "product_id": "BTC-USDC",
                "side": "SELL",
                "size": 0.5,
                "price": 43000.0,
                "target_movement": 0.01,
            },
        )

        result = move_manager.execute_pending_move_for_order(parent_order)

        assert completed_id is not None
        assert pending_id is not None
        assert result["success"] is False
        assert result["new_parent_client_order_id"] is None
        assert "already moved" in result["error"].lower()
        moves = get_order_moves_by_original_parent(parent_order)
        assert {move["id"] for move in moves} == {completed_id, pending_id}
        pending = order_db.get_pending_move(parent_order)
        assert pending is not None
        assert pending["id"] == pending_id

    def test_pending_move_unique_guard_allows_one_row_per_root(
        self,
        parent_order,
    ):
        config = {
            "product_id": "BTC-USDC",
            "side": "SELL",
            "size": 0.5,
            "price": 43000.0,
            "target_movement": 0.01,
        }
        first_move_id = order_db.create_pending_move(parent_order, config)
        second_move_id = order_db.create_pending_move(parent_order, config)

        assert first_move_id is not None
        assert second_move_id is None
        moves = get_order_moves_by_original_parent(parent_order)
        assert [move["id"] for move in moves] == [first_move_id]

    def test_zero_row_atomic_finalize_is_reported_as_failure(self, parent_order):
        pending_move = {
            "id": 42,
            "reason": "scheduled",
            "notes": (
                "Pending move config: "
                '{"product_id":"BTC-USDC","side":"SELL",'
                '"size":0.5,"price":43000.0,"target_movement":0.01}'
            ),
            "new_parent_client_order_id": None,
        }
        persistence = MagicMock()
        persistence.get_pending_move.return_value = pending_move
        persistence.get_parent_order.return_value = {"id": 1}
        persistence.get_order_move.return_value = None
        persistence.finalize_pending_move.return_value = None
        orderbook = _orderbook()
        manager = MoveManager(orderbook=orderbook, persistence=persistence)

        result = manager.execute_pending_move_for_order(parent_order)

        assert result["success"] is False
        assert result["move_id"] == 42
        assert "not committed" in result["error"].lower()
        attempted_parent_id = (
            persistence.finalize_pending_move.call_args.kwargs[
                "new_parent_client_order_id"
            ]
        )
        assert attempted_parent_id not in orderbook.parent_order_ids

    def test_concurrent_pending_execution_commits_one_replacement(
        self,
        move_manager,
        parent_order,
    ):
        pre_result = move_manager.pre_mark_for_move(
            original_parent_client_order_id=parent_order,
            new_order_details={
                "product_id": "BTC-USDC",
                "side": "SELL",
                "size": 0.5,
                "price": 43000.0,
                "target_movement": 0.01,
            },
        )
        assert pre_result["success"] is True

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    move_manager.execute_pending_move_for_order,
                    [parent_order, parent_order],
                )
            )

        successful = [result for result in results if result["success"]]
        assert len(successful) == 1
        moves = get_order_moves_by_original_parent(parent_order)
        assert len(moves) == 1
        assert moves[0]["id"] == pre_result["move_id"]
        assert (
            moves[0]["new_parent_client_order_id"]
            == successful[0]["new_parent_client_order_id"]
        )

    def test_manual_and_pending_completion_share_one_winner(
        self,
        move_manager,
        parent_order,
    ):
        details = {
            "product_id": "BTC-USDC",
            "side": "SELL",
            "size": 0.5,
            "price": 43000.0,
            "target_movement": 0.01,
        }
        pre_result = move_manager.pre_mark_for_move(
            original_parent_client_order_id=parent_order,
            new_order_details=details,
        )
        assert pre_result["success"] is True
        barrier = Barrier(2)

        def automatic() -> Dict[str, Any]:
            db_client = PostgresDB()
            try:
                manager = MoveManager(
                    orderbook=_orderbook(),
                    persistence=DatabaseOrderPersistenceAdapter(db_client),
                )
                barrier.wait(timeout=5)
                return manager.execute_pending_move_for_order(parent_order)
            finally:
                db_client.disconnect()

        def manual() -> Dict[str, Any]:
            db_client = PostgresDB()
            try:
                manager = MoveManager(
                    orderbook=_orderbook(),
                    persistence=DatabaseOrderPersistenceAdapter(db_client),
                )
                barrier.wait(timeout=5)
                return manager.move_order(
                    original_parent_client_order_id=parent_order,
                    manual_move_command_id=str(uuid.uuid4()),
                    new_order_details=details,
                    reason="manual_race",
                )
            finally:
                db_client.disconnect()

        with ThreadPoolExecutor(max_workers=2) as executor:
            automatic_future = executor.submit(automatic)
            manual_future = executor.submit(manual)
            results = [automatic_future.result(), manual_future.result()]

        assert sum(result["success"] for result in results) == 1
        moves = get_order_moves_by_original_parent(parent_order)
        completed_moves = [
            move
            for move in moves
            if move["new_parent_client_order_id"] is not None
        ]
        assert len(completed_moves) == 1
        assert get_parent_order(
            completed_moves[0]["new_parent_client_order_id"]
        ) is not None

    def test_execute_pending_move_no_pending(self, move_manager, parent_order):
        """Test executing when no pending move exists."""
        result = move_manager.execute_pending_move_for_order(parent_order)

        assert result["success"] is False
        assert "no pending move" in result["error"].lower()

    def test_pending_move_stores_config(self, parent_order):
        """Test that pending move stores configuration for later execution."""
        from database.order import get_pending_move

        move_manager = MoveManager(
            orderbook=_orderbook(),
            persistence=_move_persistence(),
        )
        
        config = {
            "product_id": "ETH-USDC",
            "side": "BUY",
            "size": 5.0,
            "price": 2500.0,
            "target_movement": 0.015,
            "max_order_replacement": 7
        }

        result = move_manager.pre_mark_for_move(
            original_parent_client_order_id=parent_order,
            new_order_details=config,
            reason="test_config",
            notes="Test config storage"
        )

        assert result["success"] is True

        # Retrieve the pending move
        pending = get_pending_move(parent_order)
        assert pending is not None
        assert pending["move_on_cancel"] is True
        assert pending["new_parent_client_order_id"] is None
        assert "Pending move config:" in pending["notes"]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
