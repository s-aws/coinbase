#!/usr/bin/env python3
"""Test stealth order parent-child follow-up creation with target movement.

Verifies that when a Parent stealth order fills, a Child stealth order is created
with the inherited target_movement.
"""

import sys
from pathlib import Path
import uuid

sys.path.insert(0, str(Path(__file__).parent.parent))

from database.database import PostgresDB
from database.execution_persistence import DatabaseOrderPersistenceAdapter
from core.enums import FollowUpKind, OrderStatus
from core.models import TerminalFollowUpOrigin
from core.stealth_order_manager import StealthOrderManager
from database.order import get_stealth_order_by_id, update_order_parent_status

def test_stealth_follow_up_with_target_movement():
    """Test that Child stealth orders inherit parent's target_movement."""
    print("\n" + "="*70)
    print("TEST: Stealth Follow-Up with Target Movement Inheritance")
    print("="*70)

    db = PostgresDB()
    db.connect()

    try:
        # Create stealth manager
        persistence = DatabaseOrderPersistenceAdapter(db)
        manager = StealthOrderManager(
            stealth_order_persistence=persistence,
            stealth_parent_persistence=persistence,
            terminal_follow_up_persistence=persistence,
        )

        # 1. Create Parent stealth order with target_movement
        print("\n1. Creating Parent stealth order with target_movement=0.005...")
        parent_stealth_id = manager.create_stealth_order(
            product_id="BTC-USDC",
            side="BUY",
            total_size=1.0,
            limit_price=40000.0,
            reveal_condition={"type": "price", "price_threshold": 40000, "direction": "below", "hold_duration_seconds": 2},
            follow_up_reveal_direction="opposite",
            reason="test_parent"
        )
        print(f"   ✓ Parent created: {parent_stealth_id[:8]}...")

        # Set target_movement on parent
        parent_order = manager._get_stealth_order(parent_stealth_id)
        parent_order["target_movement"] = 0.005
        parent_order["target_movement_type"] = "P"
        manager._update_stealth_order(parent_order)
        print(f"   ✓ Set target_movement=0.005% (P) on parent")

        # Verify parent saved correctly
        parent_db = get_stealth_order_by_id(parent_stealth_id)
        if parent_db and float(parent_db.get('target_movement', 0)) == 0.005:
            print(f"   ✓ Parent target_movement verified in DB")
        else:
            print(f"   ✗ Parent target_movement not saved correctly!")
            return False

        # 2. Model a terminal source and create its durable Child follow-up.
        print("\n2. Creating Child stealth order via follow-up...")
        update_order_parent_status(
            parent_stealth_id,
            OrderStatus.FILLED.value,
            db_client=db,
        )
        child_stealth_id = manager.create_follow_up_stealth_order(
            original_stealth_order_id=parent_stealth_id,
            side="SELL",
            total_size=1.0,
            limit_price=40050.0,
            terminal_follow_up_origin=TerminalFollowUpOrigin(
                source_client_order_id=parent_stealth_id,
                follow_up_kind=FollowUpKind.FILLED,
                source_exchange_order_id=None,
                source_stealth_order_id=parent_stealth_id,
                root_client_order_id=parent_stealth_id,
            ),
            target_movement=0.005,
            target_movement_type="P"
        ).follow_up_client_order_id
        assert child_stealth_id is not None
        print(f"   ✓ Child created: {child_stealth_id[:8]}...")

        # Verify child has correct parent reference
        child_order = manager._get_stealth_order(child_stealth_id)
        if child_order and child_order.get("parent_order_id") == parent_stealth_id:
            print(f"   ✓ Child's parent_order_id correctly set to parent")
        else:
            print(f"   ✗ Child parent_order_id not set correctly!")
            return False

        # Verify child inherited target_movement
        if child_order and float(child_order.get('target_movement', 0)) == 0.005:
            print(f"   ✓ Child inherited target_movement=0.005%")
        else:
            print(f"   ✗ Child target_movement not inherited!")
            return False

        # Verify in database
        child_db = get_stealth_order_by_id(child_stealth_id)
        if child_db and float(child_db.get('target_movement', 0)) == 0.005:
            print(f"   ✓ Child target_movement verified in DB")
        else:
            print(f"   ✗ Child target_movement not in DB!")
            return False

        # 3. A terminal Child can originate another execution, but lineage is
        # deliberately flat: every execution remains linked to the root.
        print("\n3. Creating another flat Child from the first Child...")
        update_order_parent_status(
            child_stealth_id,
            OrderStatus.FILLED.value,
            db_client=db,
        )
        grandchild_stealth_id = manager.create_follow_up_stealth_order(
            original_stealth_order_id=child_stealth_id,
            side="BUY",
            total_size=1.0,
            limit_price=40100.0,
            terminal_follow_up_origin=TerminalFollowUpOrigin(
                source_client_order_id=child_stealth_id,
                follow_up_kind=FollowUpKind.FILLED,
                source_exchange_order_id=None,
                source_stealth_order_id=child_stealth_id,
                root_client_order_id=parent_stealth_id,
            ),
            # Note: NOT explicitly passing target_movement - should inherit from child
        ).follow_up_client_order_id
        assert grandchild_stealth_id is not None
        print(f"   ✓ Grandchild created: {grandchild_stealth_id[:8]}...")

        # Verify the later execution still has the original flat root.
        grandchild_order = manager._get_stealth_order(grandchild_stealth_id)
        if grandchild_order and grandchild_order.get("parent_order_id") == parent_stealth_id:
            print(f"   ✓ Later Child's parent_order_id correctly points to root")
        else:
            print(f"   ✗ Later Child parent_order_id is not flat!")
            return False

        # Verify grandchild inherited target_movement (transitively)
        if grandchild_order and float(grandchild_order.get('target_movement', 0)) == 0.005:
            print(f"   ✓ Grandchild inherited target_movement=0.005% from parent Chain")
        else:
            print(f"   ✗ Grandchild target_movement not inherited!")
            return False

        # 4. Clean up
        print("\n4. Cleaning up test data...")
        with db.get_cursor() as cursor:
            cursor.execute(
                "DELETE FROM terminal_follow_up_decisions "
                "WHERE source_client_order_id IN (%s, %s)",
                (parent_stealth_id, child_stealth_id),
            )
            cursor.execute(
                "DELETE FROM order_parent WHERE client_order_id = %s",
                (parent_stealth_id,),
            )
            cursor.execute("DELETE FROM stealth_orders WHERE stealth_order_id IN (%s, %s, %s)",
                          (parent_stealth_id, child_stealth_id, grandchild_stealth_id))
        print("   ✓ Test data deleted")

        return True

    finally:
        db.disconnect()


def main():
    """Run test."""
    print("\n" + "="*70)
    print("STEALTH ORDER FOLLOW-UP WITH TARGET MOVEMENT TEST")
    print("="*70)

    success = test_stealth_follow_up_with_target_movement()

    print("\n" + "="*70)
    if success:
        print("✅ TEST PASSED")
        print("="*70)
        print("\nStealth order parent-child inheritance works correctly!")
        print("- Parent stealth orders can have target_movement")
        print("- Child stealth orders inherit parent's target_movement")
        print("- Inheritance works across a flat execution chain")
        return 0
    else:
        print("❌ TEST FAILED")
        print("="*70)
        return 1


if __name__ == "__main__":
    sys.exit(main())
