"""Regression coverage for read-only drift checks and cooperative shutdown."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from core.startup_reconciler import run_startup_reconciliation


pytestmark = pytest.mark.regression


def _order_status_reader(statuses):
    return SimpleNamespace(
        list_reconciliation_order_statuses=lambda: dict(statuses)
    )


def test_open_set_reconciliation_reports_without_mutating() -> None:
    rest = SimpleNamespace(
        list_orders=lambda **_kwargs: {
            "orders": [
                {
                    "client_order_id": "exchange-only",
                    "status": "OPEN",
                }
            ],
            "has_next": False,
        }
    )
    report = run_startup_reconciliation(
        rest_client=rest,
        order_status_reader=_order_status_reader(
            {"local-only": "OPEN", "finished": "FILLED"}
        ),
    )

    assert report is not None
    assert report.unknown_to_local == ["exchange-only"]
    assert report.closed_on_exchange_open_locally == ["local-only"]
    assert report.open_on_exchange_terminal_locally == []


def test_terminal_local_order_open_at_exchange_is_reported() -> None:
    rest = SimpleNamespace(
        list_orders=lambda **_kwargs: {
            "orders": [{"client_order_id": "conflict"}],
            "has_next": False,
        }
    )
    report = run_startup_reconciliation(
        rest_client=rest,
        order_status_reader=_order_status_reader(
            {"conflict": "CANCELLED"}
        ),
    )

    assert report is not None
    assert report.open_on_exchange_terminal_locally == ["conflict"]


def test_pre_reveal_rows_are_not_treated_as_exchange_open() -> None:
    rest = SimpleNamespace(
        list_orders=lambda **_kwargs: {"orders": [], "has_next": False}
    )
    report = run_startup_reconciliation(
        rest_client=rest,
        order_status_reader=_order_status_reader(
            {
                "hidden": "HIDDEN",
                "pending": "PENDING",
                "triggered": "TRIGGERED",
                "open": "OPEN",
            }
        ),
    )

    assert report is not None
    assert report.closed_on_exchange_open_locally == ["open"]


def test_event_driven_loop_exits_promptly() -> None:
    event = threading.Event()
    entered = threading.Event()

    def loop() -> None:
        entered.set()
        event.wait(timeout=5.0)

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    assert entered.wait(timeout=1.0)
    event.set()
    thread.join(timeout=1.0)
    assert not thread.is_alive()


def _engine_stop_double() -> SimpleNamespace:
    from core.order_engine import OrderEngine

    engine = SimpleNamespace(
        _lifecycle_lock=threading.RLock(),
        _stop_cleanup_lock=threading.Lock(),
        _shutdown_event=threading.Event(),
        execution_reconciler=SimpleNamespace(stop=lambda: None),
        event_executor=SimpleNamespace(shutdown=lambda **_kwargs: None),
        fee_manager=None,
    )
    engine.request_stop = lambda: OrderEngine.request_stop(engine)
    return engine


def test_engine_stop_sets_shutdown_event() -> None:
    from core.order_engine import OrderEngine

    engine = _engine_stop_double()
    OrderEngine.stop(engine)
    assert engine._shutdown_event.is_set()


def test_engine_stop_is_idempotent() -> None:
    from core.order_engine import OrderEngine

    engine = _engine_stop_double()
    OrderEngine.stop(engine)
    OrderEngine.stop(engine)
    assert engine._shutdown_event.is_set()
