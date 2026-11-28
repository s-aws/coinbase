"""Unit coverage for factual WebSocket-derived order progress accounting."""

from math import isclose
from unittest.mock import Mock

from tests.order_engine_support import (
    build_order_engine_test_double,
    link_child_to_parent,
)


def test_process_ws_order_delta_emits_one_fill_per_cumulative_advance():
    """Each cumulative advance produces its own derived fill-ledger delta."""
    engine = build_order_engine_test_double()
    client_order_id = "parent-incremental-1"
    link_child_to_parent(engine, client_order_id, "parent-incremental-1-root")

    fill_repo = Mock()
    fill_repo.append_derived_fill = Mock(return_value=True)
    engine.fill_repo = fill_repo
    engine.fill_event_hooks = None

    base_order = {
        "client_order_id": client_order_id,
        "product_id": "BIP-20DEC30-CDE",
        "order_side": "SELL",
        "avg_price": "78000",
        "limit_price": "78000",
    }
    engine._process_ws_order_delta(
        dict(
            base_order,
            cumulative_quantity="1.0",
            filled_value="78000",
            total_fees="0.228",
            number_of_fills=1,
            status="OPEN",
        )
    )
    engine._process_ws_order_delta(
        dict(
            base_order,
            cumulative_quantity="5.0",
            filled_value="390000",
            total_fees="1.14",
            number_of_fills=2,
            status="FILLED",
        )
    )

    assert fill_repo.append_derived_fill.call_count == 2
    delta1 = fill_repo.append_derived_fill.call_args_list[0].args[0]
    delta2 = fill_repo.append_derived_fill.call_args_list[1].args[0]
    assert isclose(delta1.size_delta, 1.0)
    assert isclose(delta1.derived_price, 78000.0)
    assert isclose(delta1.fee_delta, 0.228, abs_tol=1e-9)
    assert isclose(delta2.size_delta, 4.0)
    assert isclose(delta2.derived_price, 78000.0)
    assert isclose(delta2.fee_delta, 0.912, abs_tol=1e-9)
    assert isclose(delta1.size_delta + delta2.size_delta, 5.0)
    assert isclose(delta1.fee_delta + delta2.fee_delta, 1.14, abs_tol=1e-9)


def test_process_ws_order_delta_idempotent_on_repeated_event():
    """A reconnect replay does not duplicate a derived fill-ledger row."""
    engine = build_order_engine_test_double()
    client_order_id = "parent-incremental-2"
    link_child_to_parent(engine, client_order_id, "parent-incremental-2-root")

    fill_repo = Mock()
    fill_repo.append_derived_fill = Mock(return_value=True)
    engine.fill_repo = fill_repo
    engine.fill_event_hooks = None
    event = {
        "client_order_id": client_order_id,
        "product_id": "BTC-USDC",
        "order_side": "BUY",
        "cumulative_quantity": "0.5",
        "filled_value": "21000",
        "total_fees": "0.10",
        "number_of_fills": 1,
        "avg_price": "42000",
        "limit_price": "42000",
        "status": "OPEN",
    }

    engine._process_ws_order_delta(event)
    engine._process_ws_order_delta(event)

    assert fill_repo.append_derived_fill.call_count == 1


def test_process_ws_order_delta_no_op_when_no_cumulative():
    """A pre-fill snapshot does not create a fill-ledger row."""
    engine = build_order_engine_test_double()
    fill_repo = Mock()
    fill_repo.append_derived_fill = Mock(return_value=True)
    engine.fill_repo = fill_repo
    engine.fill_event_hooks = None

    engine._process_ws_order_delta({"client_order_id": "nope"})

    fill_repo.append_derived_fill.assert_not_called()


def test_process_user_order_update_routes_through_tracker():
    engine = build_order_engine_test_double()
    engine.orderbook.parent_order_ids["child-update-1"] = {"orders": []}
    engine._process_ws_order_delta = Mock(return_value=None)
    engine._update_dashboard_order_status = Mock()
    engine.websocket_hooks.call_post_order_status = Mock()
    order = {
        "client_order_id": "child-update-1",
        "product_id": "BTC-USDC",
        "order_side": "BUY",
        "status": "UPDATE",
        "cumulative_quantity": "0.01",
    }

    engine.process_user_order(order)

    engine._process_ws_order_delta.assert_called_once()
    engine._update_dashboard_order_status.assert_called_once()
    engine.websocket_hooks.call_post_order_status.assert_called_once()


def test_finalize_order_progress_drops_tracker_record():
    engine = build_order_engine_test_double()
    client_order_id = "child-finalize-1"
    engine.order_progress_tracker.hydrate(
        [
            {
                "client_order_id": client_order_id,
                "parent_client_order_id": "parent-finalize-1",
                "product_id": "BTC-USDC",
                "side": "BUY",
                "original_order_size": 1.0,
                "last_cumulative_qty_processed": 0.01,
                "last_number_of_fills_seen": 1,
                "last_completion_pct_seen": 10.0,
            }
        ]
    )
    assert engine.order_progress_tracker.get_record(client_order_id) is not None

    engine._finalize_order_progress(client_order_id, "FINALIZED")

    assert engine.order_progress_tracker.get_record(client_order_id) is None
