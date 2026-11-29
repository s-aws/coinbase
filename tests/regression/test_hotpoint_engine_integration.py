"""Integration: ``OrderEngine._maybe_dispatch_hotpoint`` end-to-end with mocks.

Covers the wiring path that pure-unit tests on the building blocks
(detector / rate limiter / placer / sweeper) cannot reach:

  * The detector + rate limiter + policy are constructed at engine init.
  * A newly committed authoritative REST fill flowing through the dispatcher
    correctly funnels into the placer ONLY when the parent has
    ``enable_hotpoint_replication=TRUE``.
  * The opt-in gate prevents non-hotpoint-flagged parents from ever
    feeding the detector.
  * Auto-placed rows do NOT cascade (their parents have the flag FALSE).
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from core.orderbook import OrderBook
import core.order_engine as order_engine_module
from core.order_engine import OrderEngine
from core.enums import EngineState, OrderSide
from core.models import AuthoritativeFill
from core.runtime_controller import RuntimeController


pytestmark = pytest.mark.regression


@pytest.fixture(autouse=True)
def runtime_controller(monkeypatch):
    """Give every dispatcher test an explicit completed runtime."""
    controller = RuntimeController()
    assert controller.complete_startup() is True
    monkeypatch.setattr(
        order_engine_module,
        "get_runtime_controller",
        lambda: controller,
    )
    return controller


def _build_engine():
    orderbook = Mock(spec=OrderBook)
    orderbook.parent_order_ids = {}
    orderbook.child_order_ids = {}
    orderbook.order = {}
    orderbook.positions = {"FUTURE": {}}
    orderbook.should_replace = {"FILLED": False, "CANCELLED": False}
    orderbook.default_max_order_replacement = 11
    orderbook.profit = {
        "FUTURE": {"BUY": 0.0012, "SELL": 0.0012},
        "SPOT": {"BUY": 0.004, "SELL": 0.004},
    }
    orderbook.profit_target = orderbook.profit
    orderbook.get_position_side = Mock(return_value=None)
    orderbook.product = {
        "BTC-USDC": {
            "base_min_size": "0.001",
            "base_increment": "0.001",
            "price_increment": "0.5",
        },
    }

    db_module = Mock()
    db_module.insert_order_parent = Mock(return_value=1)
    db_module.get_parent_order = Mock(return_value=None)

    subscription = Mock()
    subscription.channels = ["user"]

    execution_persistence = Mock()
    hotpoint_persistence = Mock()
    hotpoint_persistence.commit_accepted_hotpoint_placement.return_value = True
    hotpoint_persistence.list_recent_hotpoint_placements.return_value = []
    hotpoint_persistence.list_open_hotpoint_decay_candidates.return_value = []
    engine = OrderEngine(
        orderbook=orderbook,
        parent_persistence=db_module,
        execution_reconciliation_persistence=execution_persistence,
        hotpoint_persistence=hotpoint_persistence,
        event_stream_persistence=Mock(),
        cancelled_move_persistence=Mock(),
        terminal_follow_up_persistence=Mock(),
        private_websocket_client_builder=Mock(),
        websocket_connection_runner=Mock(),
        product_ids=(),
        private_channels=tuple(subscription.channels),
        order_post_only={"BUY": False, "SELL": False},
    )
    engine.stealth_order_bridge = None
    engine.fill_repo = None
    engine.event_stream_publisher = None
    engine.fill_event_hooks = None
    engine.websocket_hooks = Mock()
    return engine


def _fill(coid="child-coid", side="BUY", price=100.0):
    return AuthoritativeFill(
        exchange_entry_id=f"entry-{coid}",
        exchange_trade_id=f"trade-{coid}",
        exchange_order_id=f"exchange-{coid}",
        client_order_id=coid,
        root_client_order_id=(
            "auto-placed-coid"
            if coid == "auto-placed-coid"
            else "parent-root"
        ),
        product_id="BTC-USDC",
        side=OrderSide(side),
        price=Decimal(str(price)),
        size=Decimal("0.001"),
        commission=Decimal("0"),
        trade_time=datetime.now(timezone.utc),
        sequence_timestamp=None,
        liquidity_indicator="MAKER",
        size_in_quote=False,
        raw_payload={"entry_id": f"entry-{coid}"},
    )


# ----------------------------------------------------------------------------
# Subsystem constructed at init
# ----------------------------------------------------------------------------

def test_subsystem_initialised_at_engine_construction():
    engine = _build_engine()
    assert engine._hotpoint_detector is not None
    assert engine._hotpoint_rate_limiter is not None
    assert engine._hotpoint_policy is not None
    assert not hasattr(engine, "set_hotpoint_auto_place_enabled")
    assert not hasattr(engine, "is_hotpoint_auto_place_enabled")


def test_empty_persistence_hydration_is_safe_and_starts_decay_worker():
    engine = _build_engine()
    engine._commit_startup_activation = Mock()

    engine._start_hotpoint_background()

    engine.hotpoint_persistence.list_recent_hotpoint_placements.assert_called_once()
    assert engine._hotpoint_detector is not None
    assert engine._hotpoint_rate_limiter is not None
    assert engine._hotpoint_decay_sweeper is not None
    engine._commit_startup_activation.assert_called_once()


@pytest.mark.parametrize(
    "unsafe_result",
    [RuntimeError("database unavailable"), [{"malformed": True}]],
)
def test_unsafe_persistence_hydration_disables_only_hotpoint_origination(
    unsafe_result,
):
    engine = _build_engine()
    engine._commit_startup_activation = Mock()
    engine.log_message = Mock()
    if isinstance(unsafe_result, Exception):
        (
            engine.hotpoint_persistence
            .list_recent_hotpoint_placements.side_effect
        ) = unsafe_result
    else:
        (
            engine.hotpoint_persistence
            .list_recent_hotpoint_placements.return_value
        ) = unsafe_result

    engine._start_hotpoint_background()

    assert engine._hotpoint_detector is None
    assert engine._hotpoint_rate_limiter is None
    assert engine._hotpoint_policy is None
    assert engine._hotpoint_decay_sweeper is None
    engine._commit_startup_activation.assert_not_called()
    assert not engine._shutdown_event.is_set()


# ----------------------------------------------------------------------------
# Opt-in gate â€” only flagged parents feed the detector
# ----------------------------------------------------------------------------

def test_non_optin_parent_never_feeds_detector():
    engine = _build_engine()
    # Cache miss -> DB lookup returns None -> treated as not opted in.
    engine.get_parent_of_child = Mock(return_value="parent-root")
    spy_record = Mock(wraps=engine._hotpoint_detector.record_fill)
    engine._hotpoint_detector.record_fill = spy_record

    engine._maybe_dispatch_hotpoint(_fill())

    spy_record.assert_not_called()


def test_optin_parent_via_orderbook_cache_feeds_detector():
    engine = _build_engine()
    engine.orderbook.parent_order_ids["parent-root"] = {
        "enable_hotpoint_replication": True,
    }
    engine.get_parent_of_child = Mock(return_value="parent-root")

    spy_record = Mock(wraps=engine._hotpoint_detector.record_fill)
    engine._hotpoint_detector.record_fill = spy_record

    engine._maybe_dispatch_hotpoint(_fill())

    spy_record.assert_called_once()


# ----------------------------------------------------------------------------
# Trigger -> placement happy path
# ----------------------------------------------------------------------------

def test_three_fills_from_optin_parent_trigger_placement():
    engine = _build_engine()
    engine.orderbook.parent_order_ids["parent-root"] = {
        "enable_hotpoint_replication": True,
    }
    engine.get_parent_of_child = Mock(return_value="parent-root")

    fake_rest = Mock()
    fake_rest.limit_order_gtc.side_effect = lambda **kwargs: {
        "success": True,
        "success_response": {
            "order_id": "exchange-order-id",
            "client_order_id": kwargs["client_order_id"],
        },
    }
    engine.rest_client = fake_rest
    for _ in range(3):
        engine._maybe_dispatch_hotpoint(_fill(price=100.0))

    fake_rest.limit_order_gtc.assert_called_once()
    engine.hotpoint_persistence.commit_accepted_hotpoint_placement.assert_called_once()


def test_starting_trigger_is_skipped_and_later_fill_can_place_when_ready(
    runtime_controller,
):
    engine = _build_engine()
    engine.orderbook.parent_order_ids["parent-root"] = {
        "enable_hotpoint_replication": True,
    }
    engine.get_parent_of_child = Mock(return_value="parent-root")
    runtime_controller._reset_for_tests()
    assert runtime_controller.state is EngineState.STARTING

    fake_rest = Mock()
    fake_rest.limit_order_gtc.side_effect = lambda **kwargs: {
        "success": True,
        "success_response": {
            "order_id": "exchange-order-id",
            "client_order_id": kwargs["client_order_id"],
        },
    }
    engine.rest_client = fake_rest
    for _ in range(3):
        engine._maybe_dispatch_hotpoint(_fill(price=100.0))

    fake_rest.limit_order_gtc.assert_not_called()
    (
        engine.hotpoint_persistence
        .commit_accepted_hotpoint_placement.assert_not_called()
    )
    assert runtime_controller.total_inflight() == 0

    assert runtime_controller.complete_startup() is True
    # Readiness does not replay a consumed startup trigger. A later fill
    # is required to produce the next detector event.
    fake_rest.limit_order_gtc.assert_not_called()
    (
        engine.hotpoint_persistence
        .commit_accepted_hotpoint_placement.assert_not_called()
    )
    engine._maybe_dispatch_hotpoint(_fill(price=100.0))

    fake_rest.limit_order_gtc.assert_called_once()
    engine.hotpoint_persistence.commit_accepted_hotpoint_placement.assert_called_once()


# ----------------------------------------------------------------------------
# No cascade â€” auto-placed rows must not be opted in
# ----------------------------------------------------------------------------

def test_auto_placed_rows_inserted_without_cascade_flag():
    """Verifies the no-cascade contract from the design.

    A successful placement persists with:
      auto_placed_by_hotpoint=TRUE   (sweeper / rate-limit rebuild target)
      enable_hotpoint_replication=FALSE  (no cascade)

    If a fill ever arrives for the auto-placed row, the dispatcher's
    opt-in gate immediately rejects it.
    """
    engine = _build_engine()
    engine.orderbook.parent_order_ids["parent-root"] = {
        "enable_hotpoint_replication": True,
    }
    # The auto-placed row gets cached with the FALSE flag.
    engine.orderbook.parent_order_ids["auto-placed-coid"] = {
        "enable_hotpoint_replication": False,
    }
    engine.get_parent_of_child = lambda coid: (
        "parent-root" if coid == "child-coid" else "auto-placed-coid"
    )

    spy_record = Mock(wraps=engine._hotpoint_detector.record_fill)
    engine._hotpoint_detector.record_fill = spy_record

    # A fill on the auto-placed COID must NOT enter the detector.
    auto_fill = _fill(coid="auto-placed-coid", price=100.0)
    engine._maybe_dispatch_hotpoint(auto_fill)
    spy_record.assert_not_called()


# ----------------------------------------------------------------------------
# Robustness â€” failures inside dispatch never propagate
# ----------------------------------------------------------------------------

def test_dispatch_swallows_unexpected_exceptions():
    engine = _build_engine()
    engine.get_parent_of_child = Mock(side_effect=RuntimeError("boom"))
    # Must not raise.
    engine._maybe_dispatch_hotpoint(_fill())


def test_non_positive_price_short_circuits():
    engine = _build_engine()
    engine.orderbook.parent_order_ids["parent-root"] = {
        "enable_hotpoint_replication": True,
    }
    engine.get_parent_of_child = Mock(return_value="parent-root")
    spy_record = Mock(wraps=engine._hotpoint_detector.record_fill)
    engine._hotpoint_detector.record_fill = spy_record

    engine._maybe_dispatch_hotpoint(_fill(price=0.0))
    engine._maybe_dispatch_hotpoint(_fill(price=-1.0))
    spy_record.assert_not_called()


# ----------------------------------------------------------------------------
