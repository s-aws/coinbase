"""Regression guards for terminal follow-up recovery boundaries."""

from dataclasses import replace
from unittest.mock import Mock

import pytest

from core.enums import (
    FollowUpKind,
    OrderStatus,
    TerminalFollowUpDecision,
)
from core.models import TerminalFollowUpCommitResult
from tests.order_engine_support import (
    authoritative_summary,
    build_order_engine_test_double,
)


@pytest.mark.regression
def test_publishable_durable_decision_discards_process_local_claim():
    """Durable replay safety must not leave an unbounded memory ledger."""

    engine = build_order_engine_test_double()
    engine.log_message = Mock()
    source_client_order_id = "terminal-source-final-1"
    assert engine.claim_follow_up_processing(
        FollowUpKind.FILLED,
        source_client_order_id,
    ) is True

    published = engine._finish_terminal_follow_up_result(
        TerminalFollowUpCommitResult(
            decision=TerminalFollowUpDecision.POLICY_DISABLED,
            source_client_order_id=source_client_order_id,
            follow_up_kind=FollowUpKind.FILLED,
            root_client_order_id="terminal-root-final-1",
        )
    )

    assert published is True
    assert engine.claim_follow_up_processing(
        FollowUpKind.FILLED,
        source_client_order_id,
    ) is True


@pytest.mark.regression
def test_unpublishable_committed_child_releases_process_local_claim(monkeypatch):
    """A durable child that cannot hydrate must remain retryable in memory."""

    engine = build_order_engine_test_double()
    runtime_controller = Mock()
    monkeypatch.setattr(
        "core.order_engine.get_runtime_controller",
        Mock(return_value=runtime_controller),
    )
    engine.log_message = Mock()
    engine.stealth_order_bridge = Mock()
    (
        engine.stealth_order_bridge.stealth_manager
        ._get_stealth_order
    ).return_value = None

    source_client_order_id = "terminal-source-1"
    assert engine.claim_follow_up_processing(
        FollowUpKind.FILLED,
        source_client_order_id,
    ) is True

    published = engine._finish_terminal_follow_up_result(
        TerminalFollowUpCommitResult(
            decision=TerminalFollowUpDecision.CHILD_CREATED,
            source_client_order_id=source_client_order_id,
            follow_up_kind=FollowUpKind.FILLED,
            root_client_order_id="terminal-root-1",
            follow_up_client_order_id="terminal-child-1",
        )
    )

    assert published is False
    runtime_controller.request_pause.assert_called_once_with()
    assert engine.claim_follow_up_processing(
        FollowUpKind.FILLED,
        source_client_order_id,
    ) is True


@pytest.mark.regression
@pytest.mark.parametrize(
    ("handler_name", "kind", "status", "event_type"),
    [
        (
            "handle_filled_order",
            FollowUpKind.FILLED,
            OrderStatus.FILLED.value,
            "filled",
        ),
        (
            "handle_cancelled_order",
            FollowUpKind.CANCELLED,
            OrderStatus.CANCELLED.value,
            "cancelled",
        ),
    ],
)
def test_external_terminal_source_is_tracked_before_durable_decision(
    handler_name,
    kind,
    status,
    event_type,
):
    """The external parent row must exist before its final decision is saved."""

    engine = build_order_engine_test_double()
    engine._is_external_order = Mock(return_value=True)
    sequence = []

    def track_external(*args, **kwargs):
        sequence.append("track")
        return True

    def record_decision(*args, **kwargs):
        sequence.append("decide")
        return None

    engine._handle_external_order_tracking = Mock(side_effect=track_external)
    engine._record_final_terminal_follow_up = Mock(
        side_effect=record_decision
    )
    order = {
        "client_order_id": f"external-{event_type}-1",
        "order_id": f"exchange-{event_type}-1",
        "product_id": "BTC-USDC",
        "side": "BUY",
        "order_side": "BUY",
        "status": status,
        "price": "100.0",
        "size": "1.0",
        "filled_size": "1.0",
        "outstanding_hold_amount": "0",
    }

    summary = authoritative_summary(
        client_order_id=order["client_order_id"],
        exchange_order_id=order["order_id"],
        status=OrderStatus(status),
        filled_size=("1" if status == OrderStatus.FILLED.value else "0"),
    )
    if handler_name == "handle_filled_order":
        summary = replace(summary, accepted_limit_price=None)
        engine.handle_filled_order(summary)
    else:
        engine.handle_cancelled_order(
            order,
            execution_summary=summary,
        )

    assert sequence == ["track", "decide"]
    tracked_order = engine._handle_external_order_tracking.call_args.args[1]
    if handler_name == "handle_filled_order":
        assert tracked_order["price"] == "100"
        assert tracked_order["limit_price"] == "0"
    engine._handle_external_order_tracking.assert_called_once_with(
        order["client_order_id"],
        tracked_order,
        event_type,
        processed_flag_name=None,
    )
    origin, decision = engine._record_final_terminal_follow_up.call_args.args
    assert origin.source_client_order_id == order["client_order_id"]
    assert origin.follow_up_kind is kind
    assert decision is TerminalFollowUpDecision.EXTERNAL_ORDER


@pytest.mark.regression
def test_known_stealth_cancel_is_not_finalized_as_external_on_cache_miss():
    """Durable stealth ownership outranks a missing disposable parent cache."""

    engine = build_order_engine_test_double()
    source_client_order_id = "known-stealth-placement-1"
    original_stealth_order = {
        "stealth_order_id": "known-stealth-owner-1",
        "parent_order_id": "known-stealth-root-1",
    }
    engine.stealth_order_bridge = Mock()
    (
        engine.stealth_order_bridge.stealth_manager
        .find_stealth_order_by_placed_order_id
    ).return_value = original_stealth_order
    engine._register_stealth_placement_under_root = Mock()
    engine._is_external_order = Mock(return_value=True)
    engine._handle_external_order_tracking = Mock()
    engine._replay_existing_terminal_follow_up = Mock(return_value=True)

    order = {
        "client_order_id": source_client_order_id,
        "order_id": "known-stealth-exchange-1",
        "product_id": "BTC-USDC",
        "side": "BUY",
        "status": OrderStatus.CANCELLED.value,
    }
    engine.handle_cancelled_order(
        order,
        execution_summary=authoritative_summary(
            client_order_id=source_client_order_id,
            exchange_order_id="known-stealth-exchange-1",
            status=OrderStatus.CANCELLED,
            filled_size="0",
        ),
    )

    engine._handle_external_order_tracking.assert_not_called()
    replay_origin = engine._replay_existing_terminal_follow_up.call_args.args[0]
    assert replay_origin.source_stealth_order_id == "known-stealth-owner-1"
    assert replay_origin.root_client_order_id == "known-stealth-root-1"
