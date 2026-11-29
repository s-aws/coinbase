"""E2E-style tests for user message order flow and ID semantics."""

import json
from pathlib import Path
from unittest.mock import Mock

from core.orderbook import OrderBook
from core.order_engine import OrderEngine
from tests.order_engine_support import authoritative_summary
from tests.stealth_persistence_fakes import inert_stealth_persistence


def _build_engine():
    orderbook = Mock(spec=OrderBook)
    orderbook.parent_order_ids = {}
    orderbook.child_order_ids = {}
    orderbook.order = {}
    orderbook.positions = {"FUTURE": {}}
    orderbook.should_replace = {"FILLED": True, "CANCELLED": True}
    orderbook.default_max_order_replacement = 11
    orderbook.profit_target = {
        "FUTURE": {"BUY": 0.0012, "SELL": 0.0012},
        "SPOT": {"BUY": 0.004, "SELL": 0.004},
    }
    orderbook.profit = orderbook.profit_target
    orderbook.get_position_side = Mock(return_value=None)

    db_module = Mock()
    db_module.insert_order_parent = Mock(return_value=1)
    db_module.get_parent_order = Mock(return_value=None)
    db_module.update_order_parent_execution_statuses = Mock(return_value={
        "placement_updated": True,
        "execution_owner_required": False,
        "execution_owner_valid": False,
        "execution_owner_updated": False,
    })

    subscription = Mock()
    subscription.channels = ["user"]

    engine = OrderEngine(
        orderbook=orderbook,
        parent_persistence=db_module,
        execution_reconciliation_persistence=Mock(),
        hotpoint_persistence=Mock(),
        event_stream_persistence=Mock(),
        cancelled_move_persistence=Mock(),
        terminal_follow_up_persistence=inert_stealth_persistence(),
        private_websocket_client_builder=Mock(),
        websocket_connection_runner=Mock(),
        product_ids=(),
        private_channels=tuple(subscription.channels),
        order_post_only={"BUY": False, "SELL": False},
    )
    return engine


def test_user_event_flow_uses_client_order_id_for_stealth_correlation(project_root):
    """Process real-like user payload through engine entrypoint and enforce ID semantics."""
    engine = _build_engine()

    reference_path = Path(project_root) / "websocket_reference" / "authenticated" / "user_message.json"
    payload = json.loads(reference_path.read_text(encoding="utf-8"))
    sample_order = payload["example"]["events"][0]["orders"][0].copy()
    sample_order["status"] = "FILLED"
    sample_order["outstanding_hold_amount"] = "0"

    stealth_manager = Mock()
    stealth_manager.find_stealth_order_by_placed_order_id = Mock(return_value=None)
    stealth_manager.sync_exchange_order_id_for_placed_order = Mock()
    stealth_bridge = Mock(stealth_manager=stealth_manager)
    engine.stealth_order_bridge = stealth_bridge

    # Claim must succeed for handle_filled_order to reach the stealth lookup.
    # Disabling should_replace stops execution after the lookup so we don't need
    # to mock the entire follow-up chain.
    engine.claim_follow_up_processing = Mock(return_value=True)
    engine.orderbook.should_replace = {"FILLED": False, "CANCELLED": False}
    engine.fill_repo = None

    engine.process_user_order(sample_order)

    stealth_bridge.sync_exchange_order_id_for_placed_order.assert_called_once_with(
        sample_order["client_order_id"],
        sample_order["order_id"],
    )
    stealth_manager.find_stealth_order_by_placed_order_id.assert_not_called()

    engine._is_external_order = Mock(return_value=True)
    assert engine.handle_filled_order(
        authoritative_summary(
            client_order_id=sample_order["client_order_id"],
            exchange_order_id=sample_order["order_id"],
            product_id=sample_order["product_id"],
            side=sample_order["order_side"],
            filled_size=sample_order.get("filled_size", "1"),
            intended_size=sample_order.get("filled_size", "1"),
            price=sample_order.get("average_filled_price", "1"),
        )
    ) is True
    stealth_manager.find_stealth_order_by_placed_order_id.assert_called_once_with(
        sample_order["client_order_id"]
    )
