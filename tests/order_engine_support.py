"""Shared OrderEngine test doubles for focused unit and regression coverage."""

from datetime import datetime, timezone
from decimal import Decimal

from unittest.mock import Mock

from core.enums import (
    FollowUpKind,
    OrderSide,
    OrderStatus,
    TerminalFollowUpDecision,
)
from core.models import (
    AuthoritativeExecutionSummary,
    AuthoritativeFill,
    TerminalFollowUpCommitResult,
)
from core.order_engine import OrderEngine
from core.orderbook import ClaimLedger, OrderBook
from tests.stealth_persistence_fakes import inert_stealth_persistence


def build_order_engine_test_double() -> OrderEngine:
    orderbook = Mock(spec=OrderBook)
    orderbook.parent_order_ids = {}
    orderbook.child_order_ids = {}
    orderbook.order = {}
    orderbook.positions = {"FUTURE": {}}
    orderbook.should_replace = {"FILLED": True, "CANCELLED": True}
    orderbook.default_max_order_replacement = 11
    orderbook.product = {
        "BTC-USDC": {
            "base_increment": "0.01",
            "quote_increment": "0.01",
            "price_increment": "0.01",
            "future_product_details": {"contract_size": "1"},
        }
    }
    orderbook.profit = {"SPOT": {"BUY": 0.001, "SELL": 0.001}}
    orderbook.mandatory_fee_per_contract = {}
    follow_up_ledger = ClaimLedger(FollowUpKind)
    orderbook.try_claim_follow_up.side_effect = follow_up_ledger.try_claim
    orderbook.release_follow_up.side_effect = follow_up_ledger.release
    orderbook.complete_follow_up.side_effect = follow_up_ledger.complete
    orderbook.discard_completed_follow_up.side_effect = (
        follow_up_ledger.discard_completed
    )

    orderbook.diagnostic_snapshot.side_effect = lambda: {
        "order": orderbook.order,
        "positions": orderbook.positions,
        "product": orderbook.product,
        "profit": orderbook.profit,
        "mandatory_fee_per_contract": orderbook.mandatory_fee_per_contract,
        "parent_order_ids": orderbook.parent_order_ids,
        "child_order_ids": orderbook.child_order_ids,
    }

    parent_persistence = Mock()
    parent_persistence.get_parent_order.return_value = {
        "target_movement": 0.001,
        "target_movement_type": "P",
    }
    parent_persistence.update_order_parent_execution_statuses.return_value = {
        "placement_updated": True,
        "execution_owner_required": False,
        "execution_owner_valid": False,
        "execution_owner_updated": False,
    }

    subscription = Mock()
    subscription.channels = []
    cancelled_move_persistence = Mock()
    cancelled_move_persistence.has_pending_move.return_value = False
    cancelled_move_persistence.get_order_move.return_value = None

    terminal_persistence = inert_stealth_persistence()
    engine = OrderEngine(
        orderbook=orderbook,
        parent_persistence=parent_persistence,
        execution_reconciliation_persistence=Mock(),
        hotpoint_persistence=Mock(),
        event_stream_persistence=Mock(),
        cancelled_move_persistence=cancelled_move_persistence,
        terminal_follow_up_persistence=terminal_persistence,
        private_websocket_client_builder=Mock(),
        websocket_connection_runner=Mock(),
        product_ids=(),
        private_channels=tuple(subscription.channels),
        order_post_only={"BUY": False, "SELL": False},
    )
    return engine


def link_child_to_parent(
    engine: OrderEngine,
    client_order_id: str,
    parent_client_order_id: str,
) -> None:
    engine.orderbook.child_order_ids[client_order_id] = parent_client_order_id
    engine.orderbook.parent_order_ids[parent_client_order_id] = {
        "orders": [client_order_id],
        "target_movement": {"movement": 0.001, "type": "P"},
        "max_order_replacement": 11,
        "current_order_replacement": 0,
    }


def filled_order() -> dict:
    return {
        "client_order_id": "placed-1",
        "order_id": "exchange-1",
        "product_id": "BTC-USDC",
        "order_side": "BUY",
        "side": "BUY",
        "price": "100.0",
        "avg_price": "100.0",
        "size": "40.0",
        "filled_size": "40.0",
        "status": OrderStatus.FILLED.value,
        "outstanding_hold_amount": "0",
    }


def authoritative_summary(
    *,
    client_order_id: str = "placed-1",
    exchange_order_id: str = "exchange-1",
    root_client_order_id: str | None = None,
    product_id: str = "BTC-USDC",
    side: str = "BUY",
    status: OrderStatus = OrderStatus.FILLED,
    intended_size: str = "1",
    filled_size: str = "1",
    price: str = "100",
    commission: str = "0",
) -> AuthoritativeExecutionSummary:
    """Build exact REST evidence for lifecycle tests."""

    intended = Decimal(intended_size)
    filled = Decimal(filled_size)
    root = root_client_order_id or client_order_id
    fills = ()
    if filled > 0:
        fills = (
            AuthoritativeFill(
                exchange_entry_id=f"entry-{client_order_id}",
                exchange_trade_id=f"trade-{client_order_id}",
                exchange_order_id=exchange_order_id,
                client_order_id=client_order_id,
                root_client_order_id=root,
                product_id=product_id,
                side=OrderSide(side),
                price=Decimal(price),
                size=filled,
                commission=Decimal(commission),
                trade_time=datetime.now(timezone.utc),
                sequence_timestamp=None,
                liquidity_indicator="MAKER",
                size_in_quote=False,
                raw_payload={"entry_id": f"entry-{client_order_id}"},
            ),
        )
    return AuthoritativeExecutionSummary(
        client_order_id=client_order_id,
        root_client_order_id=root,
        exchange_order_id=exchange_order_id,
        product_id=product_id,
        side=OrderSide(side),
        status=status,
        intended_size=intended,
        filled_size=filled,
        remaining_size=max(Decimal(0), intended - filled),
        fill_count=len(fills),
        weighted_average_price=(Decimal(price) if fills else Decimal(0)),
        total_commission=Decimal(commission),
        outstanding_hold_amount=Decimal(0),
        settled=(status is not OrderStatus.OPEN),
        fill_set_digest=f"digest-{client_order_id}-{status.value}-{filled}",
        fills=fills,
        accepted_limit_price=Decimal(price),
    )


def attach_stealth_bridge(engine: OrderEngine) -> Mock:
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
    return stealth_bridge


def configure_common_followup_mocks(engine: OrderEngine) -> None:
    engine.claim_follow_up_processing = Mock(return_value=True)
    engine.complete_follow_up_processing = Mock()
    engine.release_follow_up_processing = Mock()
    engine.fill_repo = None
    engine.profit_validator = None
    engine._seed_parent_order_cache_from_db = Mock(return_value=True)
    engine.resolve_parent_client_order_id = Mock(return_value=(True, "parent-1"))
    engine.can_create_follow_up_order = Mock(
        return_value=(
            True,
            {"max_order_replacement": 11, "current_order_replacement": 0},
        )
    )
    engine.resolve_parent_target_movement = Mock(
        return_value={"movement": 0.001, "type": "P"}
    )
    engine.compute_order_template = Mock(
        return_value={
            "start_price": "100.0",
            "side": "BUY",
            "order_base_size": "40.0",
            "product_id": "BTC-USDC",
        }
    )
    engine.normalize_product_type = Mock(return_value="SPOT")
    engine.register_child_order = Mock()
