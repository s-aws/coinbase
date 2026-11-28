"""Unit test proving duplicate FILLED events do not create duplicate follow-up orders."""

from unittest.mock import Mock

from core.orderbook import OrderBook
from core.enums import OrderStatus, TerminalFollowUpDecision
from core.models import TerminalFollowUpCommitResult
from core.order_engine import OrderEngine
from tests.stealth_persistence_fakes import inert_stealth_persistence


def _build_engine() -> OrderEngine:
    orderbook = Mock(spec=OrderBook)
    orderbook.parent_order_ids = {}
    orderbook.child_order_ids = {}
    orderbook.order = {}
    orderbook.positions = {"FUTURE": {}}
    orderbook.should_replace = {"FILLED": True, "CANCELLED": True}
    orderbook.default_max_order_replacement = 11
    orderbook.product = {"BTC-USDC": {"future_product_details": {"contract_size": "1"}}}
    orderbook.profit = {"SPOT": {"BUY": 0.001, "SELL": 0.001}}
    orderbook.mandatory_fee_per_contract = {}
    orderbook.get_position_side = Mock(return_value=None)

    db_module = Mock()
    db_module.get_parent_order.return_value = {
        "id": 1,
        "target_movement": 0.001,
        "target_movement_type": "P",
        "max_order_replacement": 11,
        "current_order_replacement": 0,
    }

    subscription = Mock()
    subscription.channels = []

    engine = OrderEngine(
        orderbook=orderbook,
        parent_persistence=db_module,
        fill_ledger_persistence=Mock(),
        event_stream_persistence=Mock(),
        cancelled_move_persistence=Mock(),
        terminal_follow_up_persistence=inert_stealth_persistence(),
        subscription=subscription,
        api_key="test_key",
        api_secret="test_secret",
        order_post_only={"BUY": False, "SELL": False},
    )
    return engine


def test_duplicate_filled_event_creates_follow_up_once():
    engine = _build_engine()

    # Duplicate FILLED event sequence: first should process, second should be blocked.
    engine.claim_follow_up_processing = Mock(side_effect=[True, False])
    engine.complete_follow_up_processing = Mock()
    engine.release_follow_up_processing = Mock()
    engine.fill_repo = None
    engine.profit_validator = None

    engine._seed_parent_order_cache_from_db = Mock(return_value=True)
    engine.resolve_parent_client_order_id = Mock(return_value=(True, "parent-1"))
    engine.can_create_follow_up_order = Mock(
        return_value=(True, {"max_order_replacement": 11, "current_order_replacement": 0})
    )
    engine.resolve_parent_target_movement = Mock(return_value={"movement": 0.001, "type": "P"})
    engine.compute_order_template = Mock(
        return_value={
            "start_price": "100.0",
            "side": "BUY",
            "order_base_size": "0.01",
            "product_id": "BTC-USDC",
        }
    )
    engine.normalize_product_type = Mock(return_value="SPOT")
    engine.register_child_order = Mock()

    stealth_manager = Mock()
    stealth_manager._market_cache = {}
    stealth_manager.find_stealth_order_by_placed_order_id.return_value = {
        "stealth_order_id": "stealth-parent-1",
        "parent_order_id": "parent-1",
        "reveal_condition_json": {"type": "price", "direction": "below"},
        "follow_up_reveal_direction": "opposite",
    }
    stealth_bridge = Mock(stealth_manager=stealth_manager)
    def create_follow_up(**kwargs):
        origin = kwargs["terminal_follow_up_origin"]
        return TerminalFollowUpCommitResult(
            decision=TerminalFollowUpDecision.CHILD_CREATED,
            source_client_order_id=origin.source_client_order_id,
            follow_up_kind=origin.follow_up_kind,
            root_client_order_id=origin.root_client_order_id,
            follow_up_client_order_id="stealth-child-1",
        )

    stealth_bridge.create_follow_up_stealth_order.side_effect = create_follow_up
    engine.stealth_order_bridge = stealth_bridge

    filled_order = {
        "client_order_id": "placed-1",
        "order_id": "exchange-1",
        "product_id": "BTC-USDC",
        "order_side": "BUY",
        "side": "BUY",
        "price": "100.0",
        "avg_price": "100.0",
        "size": "0.01",
        "filled_size": "0.01",
        "status": OrderStatus.FILLED.value,
        "outstanding_hold_amount": "0",
    }

    engine.handle_filled_order(filled_order)
    engine.handle_filled_order(filled_order)

    # First FILLED creates the follow-up, second is dedup-blocked by claim flag.
    stealth_bridge.create_follow_up_stealth_order.assert_called_once()
    assert engine.claim_follow_up_processing.call_count == 2
