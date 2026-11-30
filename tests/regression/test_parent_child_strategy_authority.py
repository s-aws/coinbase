"""Regression coverage for root strategy / child execution ownership."""

import inspect
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.enums import StealthOrderStatus, TargetMovementType
from core.order_engine import OrderEngine
from core.stealth_order_manager import StealthOrderManager
from tests.stealth_persistence_fakes import (
    inert_stealth_persistence,
    terminal_child_commit_from_create_kwargs,
    terminal_follow_up_origin,
)


ROOT = "root-strategy"
CHILD = "span-child"


def _product_metadata(product_id):
    return (
        {
            "price_increment": "0.01",
            "base_increment": "0.00000001",
            "base_min_size": "0.00000001",
            "quote_min_size": "0",
        }
        if product_id == "BTC-USDC"
        else {}
    )


def _manager() -> StealthOrderManager:
    persistence = inert_stealth_persistence()
    return StealthOrderManager(
        stealth_order_persistence=persistence,
        stealth_parent_persistence=persistence,
        stealth_placement_persistence=persistence,
        terminal_follow_up_persistence=persistence,
        product_metadata_reader=_product_metadata,
    )


def _price_order(
    stealth_order_id,
    *,
    limit_price,
    threshold,
    direction,
    parent_order_id=None,
    reason="normal_placement",
    follow_up_direction="opposite",
    policy=None,
):
    return {
        "stealth_order_id": stealth_order_id,
        "product_id": "BTC-USDC",
        "side": "BUY" if direction == "below" else "SELL",
        "total_size": 1.0,
        "remaining_size": 1.0,
        "limit_price": float(limit_price),
        "status": StealthOrderStatus.HIDDEN.value,
        "reveal_condition_type": "price",
        "reveal_condition_json": {
            "type": "price",
            "price_threshold": float(threshold),
            "direction": direction,
            "hold_duration_seconds": 3,
        },
        "sizing_strategy_json": {"type": "fixed"},
        "reveal_pricing_policy": "configured_limit",
        "follow_up_reveal_direction": follow_up_direction,
        "parent_order_id": parent_order_id,
        "reason": reason,
        "anchor_repricing_policy_json": policy or {"enabled": False},
        "anchor_repricing_state_json": {},
    }


@pytest.mark.regression
def test_child_target_movement_resolves_current_root_definition(monkeypatch):
    manager = _manager()
    root = _price_order(
        ROOT, limit_price=100, threshold=80, direction="below"
    )
    child = _price_order(
        CHILD,
        limit_price=95,
        threshold=80,
        direction="below",
        parent_order_id=ROOT,
    )
    manager.in_memory_orders.update({ROOT: root, CHILD: child})

    rows = {
        ROOT: {"target_movement": 0.02, "target_movement_type": "P"},
        CHILD: {"target_movement": 0.01, "target_movement_type": "P"},
    }
    monkeypatch.setattr(
        manager._stealth_parent_persistence,
        "get_parent_order",
        lambda client_order_id: rows.get(client_order_id),
    )

    assert manager._resolve_target_movement_for_plan(CHILD, child) == (
        0.02,
        "P",
        "order_parent",
    )

    # Clearing the root is also an immediate strategy edit. A stale child copy
    # must not silently resurrect the old value.
    rows[ROOT] = {"target_movement": None, "target_movement_type": None}
    assert manager._resolve_target_movement_for_plan(CHILD, child) == (
        None,
        None,
        "order_parent",
    )


@pytest.mark.regression
def test_order_template_target_resolution_reads_current_root_row():
    engine = OrderEngine.__new__(OrderEngine)
    engine.orderbook_lock = threading.RLock()
    engine.orderbook = SimpleNamespace(
        child_order_ids={CHILD: ROOT},
        parent_order_ids={
            ROOT: {"target_movement": {"movement": 0.01, "type": "P"}}
        },
        order={ROOT: {"product_id": "BTC-USDC"}},
    )
    engine.parent_persistence = Mock()
    engine.parent_persistence.get_parent_order.return_value = {
        "target_movement": 0.03,
        "target_movement_type": "P",
    }
    engine.fee_manager = None

    assert engine.resolve_parent_target_movement(CHILD) == {
        "movement": 0.03,
        "type": "P",
    }

    engine.parent_persistence.get_parent_order.return_value = {
        "target_movement": None,
        "target_movement_type": None,
    }
    assert engine.resolve_parent_target_movement(CHILD) is None


@pytest.mark.regression
def test_follow_up_threshold_mirrors_child_relative_percentage():
    manager = _manager()
    root = _price_order(
        ROOT, limit_price=100, threshold=80, direction="below"
    )
    child = _price_order(
        CHILD,
        limit_price=95,
        threshold=80,
        direction="below",
        parent_order_id=ROOT,
        # A stale child copy must not override the current root policy.
        follow_up_direction="same",
    )
    manager.in_memory_orders.update({ROOT: root, CHILD: child})
    create_order = Mock(
        side_effect=terminal_child_commit_from_create_kwargs
    )
    manager.create_stealth_order = create_order

    manager.create_follow_up_stealth_order(
        original_stealth_order_id=CHILD,
        side="SELL",
        total_size=1.0,
        limit_price=105.0,
        target_movement=0.02,
        target_movement_type="P",
        terminal_follow_up_origin=terminal_follow_up_origin(
            source_stealth_order_id=CHILD,
            root_client_order_id=ROOT,
        ),
    )

    created = create_order.call_args.kwargs
    condition = created["reveal_condition"]
    expected_distance = abs(80.0 / 95.0 - 1.0)
    assert created["limit_price"] == 105.0
    assert condition["direction"] == "above"
    assert condition["price_threshold"] == pytest.approx(
        105.0 * (1.0 + expected_distance)
    )
    assert condition["hold_duration_seconds"] == 3
    assert created["follow_up_reveal_direction"] == "opposite"


@pytest.mark.regression
def test_buy_follow_up_mirrors_above_threshold_below_new_target():
    manager = _manager()
    root = _price_order(
        ROOT, limit_price=110, threshold=120, direction="above"
    )
    child = _price_order(
        CHILD,
        limit_price=105,
        threshold=120,
        direction="above",
        parent_order_id=ROOT,
    )
    manager.in_memory_orders.update({ROOT: root, CHILD: child})
    create_order = Mock(
        side_effect=terminal_child_commit_from_create_kwargs
    )
    manager.create_stealth_order = create_order

    manager.create_follow_up_stealth_order(
        original_stealth_order_id=CHILD,
        side="BUY",
        total_size=1.0,
        limit_price=95.0,
        target_movement=0.02,
        target_movement_type="P",
        terminal_follow_up_origin=terminal_follow_up_origin(
            source_stealth_order_id=CHILD,
            root_client_order_id=ROOT,
        ),
    )

    condition = create_order.call_args.kwargs["reveal_condition"]
    expected_distance = abs(120.0 / 105.0 - 1.0)
    assert condition["direction"] == "below"
    assert condition["price_threshold"] == pytest.approx(
        95.0 * (1.0 - expected_distance)
    )


@pytest.mark.regression
def test_follow_up_threshold_uses_final_retreated_target():
    manager = _manager()
    root = _price_order(
        ROOT, limit_price=100, threshold=80, direction="below"
    )
    child = _price_order(
        CHILD,
        limit_price=95,
        threshold=80,
        direction="below",
        parent_order_id=ROOT,
        policy={
            "enabled": True,
            "target_distance": 0.001,
            "max_distance": 0.01,
            "follow_up_retreat_distance": 0.1,
            "follow_up_retreat_jitter": 0.0,
            "inherit_to_follow_ups": True,
        },
    )
    manager.in_memory_orders.update({ROOT: root, CHILD: child})
    create_order = Mock(
        side_effect=terminal_child_commit_from_create_kwargs
    )
    manager.create_stealth_order = create_order

    manager.create_follow_up_stealth_order(
        original_stealth_order_id=CHILD,
        side="SELL",
        total_size=1.0,
        limit_price=105.0,
        target_movement=0.02,
        target_movement_type="P",
        terminal_follow_up_origin=terminal_follow_up_origin(
            source_stealth_order_id=CHILD,
            root_client_order_id=ROOT,
        ),
    )

    created = create_order.call_args.kwargs
    final_target = 115.5
    expected_distance = abs(80.0 / 95.0 - 1.0)
    assert created["limit_price"] == final_target
    assert created["reveal_condition"]["price_threshold"] == pytest.approx(
        final_target * (1.0 + expected_distance)
    )


@pytest.mark.regression
def test_root_threshold_edit_updates_initial_and_derived_hidden_children():
    manager = _manager()
    root = _price_order(
        ROOT, limit_price=100, threshold=80, direction="below"
    )
    initial_child = _price_order(
        CHILD,
        limit_price=90,
        threshold=80,
        direction="below",
        parent_order_id=ROOT,
    )
    manager.in_memory_orders.update({ROOT: root, CHILD: initial_child})

    derived_condition = manager._derive_follow_up_reveal_condition(
        source_order=initial_child,
        strategy_order=root,
        final_target_price=105.0,
        direction_choice=manager._coerce_follow_up_direction("opposite"),
    )
    derived_child = _price_order(
        "derived-child",
        limit_price=105,
        threshold=derived_condition["price_threshold"],
        direction=derived_condition["direction"],
        parent_order_id=ROOT,
        reason="follow_up_replacement",
    )
    derived_child["reveal_condition_json"] = derived_condition
    manager.in_memory_orders["derived-child"] = derived_child

    manager._update_stealth_order = Mock(return_value=True)
    manager.reset_continuous_condition = Mock(return_value=False)

    assert manager.update_price_condition(
        ROOT,
        price_threshold=75.0,
        hold_duration_seconds=5,
    )

    assert initial_child["reveal_condition_json"]["price_threshold"] == 75.0
    assert initial_child["reveal_condition_json"]["direction"] == "below"
    expected_distance = abs(75.0 / 90.0 - 1.0)
    assert derived_child["reveal_condition_json"]["direction"] == "above"
    assert derived_child["reveal_condition_json"][
        "price_threshold"
    ] == pytest.approx(105.0 * (1.0 + expected_distance))
    assert derived_child["reveal_condition_json"]["hold_duration_seconds"] == 5


@pytest.mark.regression
def test_root_strategy_edits_persist_before_publishing_cache_values():
    manager = _manager()
    root = _price_order(
        ROOT,
        limit_price=100,
        threshold=80,
        direction="below",
    )
    root.update(
        target_movement=0.01,
        target_movement_type=TargetMovementType.PERCENTAGE.value,
        max_order_replacements=3,
        current_order_replacement=2,
    )
    manager.in_memory_orders[ROOT] = root
    update_target = Mock(return_value=True)
    update_limit = Mock(return_value=True)
    manager._stealth_parent_persistence.update_root_target_movement = (
        update_target
    )
    manager._stealth_parent_persistence.update_root_replacement_limit = (
        update_limit
    )

    target = manager.update_root_target_movement(
        ROOT,
        target_movement=25.0,
        target_movement_type=TargetMovementType.ABSOLUTE,
    )
    replacement = manager.update_root_replacement_limit(
        ROOT,
        max_order_replacements=1,
    )

    update_target.assert_called_once_with(
        ROOT,
        25.0,
        TargetMovementType.ABSOLUTE.value,
    )
    update_limit.assert_called_once_with(ROOT, 1)
    assert target["target_movement_type"] == TargetMovementType.ABSOLUTE.value
    assert replacement["max_order_replacements"] == 1
    assert root["target_movement"] == 25.0
    assert root["target_movement_type"] == TargetMovementType.ABSOLUTE.value
    assert root["max_order_replacements"] == 1
    assert root["current_order_replacement"] == 2


@pytest.mark.regression
@pytest.mark.parametrize("operation", ("target", "replacement"))
def test_child_cannot_edit_root_strategy_definition(operation):
    manager = _manager()
    child = _price_order(
        CHILD,
        limit_price=90,
        threshold=80,
        direction="below",
        parent_order_id=ROOT,
    )
    manager.in_memory_orders[CHILD] = child
    manager._stealth_parent_persistence.update_root_target_movement = Mock()
    manager._stealth_parent_persistence.update_root_replacement_limit = Mock()

    with pytest.raises(ValueError, match="original root"):
        if operation == "target":
            manager.update_root_target_movement(
                CHILD,
                target_movement=0.02,
                target_movement_type=TargetMovementType.PERCENTAGE,
            )
        else:
            manager.update_root_replacement_limit(
                CHILD,
                max_order_replacements=5,
            )

    manager._stealth_parent_persistence.update_root_target_movement.assert_not_called()
    manager._stealth_parent_persistence.update_root_replacement_limit.assert_not_called()


@pytest.mark.regression
def test_full_fill_path_delegates_condition_derivation():
    source = inspect.getsource(OrderEngine.handle_filled_order)

    assert "follow_up_reveal_condition" not in source
    assert '"price_threshold"] = float(follow_up_price)' not in source
