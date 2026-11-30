"""Regression contract for the injected reconciliation read boundary."""

from __future__ import annotations

import inspect
import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import core.periodic_reconciler as periodic_reconciler
import core.startup_reconciler as startup_reconciler
from core.exceptions import OrderPersistenceError
from database import order as order_db
from database.execution_persistence import DatabaseOrderPersistenceAdapter


pytestmark = pytest.mark.regression

PROJECT_ROOT = Path(__file__).resolve().parents[2]
OBSOLETE_HISTORICAL_AUDIT_SURFACES = (
    PROJECT_ROOT / "audit_against_logs.py",
    PROJECT_ROOT / "audit_schema.py",
    PROJECT_ROOT / "genai_tools" / "inspect_drifted_orders.py",
)


def test_reconciliation_capability_surfaces_are_exact_and_read_only() -> None:
    run_signature = inspect.signature(
        startup_reconciler.run_startup_reconciliation
    )
    periodic_signature = inspect.signature(
        periodic_reconciler.PeriodicReconciler
    )
    reader_signature = inspect.signature(
        startup_reconciler.ReconciliationOrderStatusReader
        .list_reconciliation_order_statuses
    )

    assert tuple(run_signature.parameters) == (
        "rest_client",
        "order_status_reader",
        "fail_on_drift",
    )
    assert tuple(periodic_signature.parameters) == (
        "rest_client",
        "order_status_reader",
        "interval_seconds",
        "on_report",
    )
    assert tuple(reader_signature.parameters) == ("self",)

    sources = (
        inspect.getsource(startup_reconciler),
        inspect.getsource(periodic_reconciler),
    )
    forbidden_reach_through = (
        "database.database",
        "database.order",
        "PostgresDB",
        "execute_query",
        "execute_update",
        "get_cursor",
        "cancel_orders",
        "create_order",
        "SELECT client_order_id",
        "UPDATE order_parent",
    )
    for source in sources:
        for forbidden_name in forbidden_reach_through:
            assert forbidden_name not in source


def test_canonical_status_reader_uses_only_the_explicit_client() -> None:
    explicit_client = MagicMock()
    compatibility_client = MagicMock()
    explicit_client.execute_query.return_value = [
        {"client_order_id": " coid-a ", "status": "open"},
        {"client_order_id": "coid-b", "status": "FILLED"},
    ]

    with patch.object(order_db, "DB_CLIENT", compatibility_client):
        statuses = order_db.list_reconciliation_order_statuses(
            db_client=explicit_client
        )

    assert statuses == {"coid-a": "OPEN", "coid-b": "FILLED"}
    explicit_client.execute_query.assert_called_once_with(
        "SELECT client_order_id, status FROM order_parent"
    )
    compatibility_client.execute_query.assert_not_called()


@pytest.mark.parametrize(
    "rows",
    (
        [None],
        [{"status": "OPEN"}],
        [{"client_order_id": " ", "status": "OPEN"}],
        [{"client_order_id": "coid-a", "status": None}],
        [
            {"client_order_id": "coid-a", "status": "OPEN"},
            {"client_order_id": " coid-a ", "status": "OPEN"},
        ],
    ),
)
def test_canonical_status_reader_rejects_malformed_evidence(rows) -> None:
    database = MagicMock()
    database.execute_query.return_value = rows

    with pytest.raises(OrderPersistenceError):
        order_db.list_reconciliation_order_statuses(db_client=database)


def test_persistence_adapter_delegates_status_read_to_explicit_client() -> None:
    database = MagicMock()
    adapter = DatabaseOrderPersistenceAdapter(database)
    statuses = {"coid-a": "OPEN"}

    with patch.object(
        order_db,
        "list_reconciliation_order_statuses",
        return_value=statuses,
    ) as list_statuses:
        assert adapter.list_reconciliation_order_statuses() == statuses

    list_statuses.assert_called_once_with(db_client=database)


@pytest.mark.parametrize(
    "payload",
    (
        [],
        {1: "OPEN"},
        {" ": "OPEN"},
        {"coid-a": None},
        {"coid-a": "OPEN", " coid-a ": "OPEN"},
    ),
)
def test_reconciler_rejects_malformed_injected_status_evidence(payload) -> None:
    reader = SimpleNamespace(
        list_reconciliation_order_statuses=lambda: payload
    )

    with pytest.raises(RuntimeError):
        startup_reconciler._fetch_local_order_statuses(reader)

    report = startup_reconciler.run_startup_reconciliation(
        rest_client=SimpleNamespace(
            list_orders=lambda **_kwargs: {
                "orders": [],
                "has_next": False,
            }
        ),
        order_status_reader=reader,
    )
    assert report is None


def test_item_8_import_debt_is_an_empty_permanent_sentinel() -> None:
    with (PROJECT_ROOT / "module_boundaries.toml").open("rb") as contract:
        boundaries = tomllib.load(contract)

    assert boundaries["import_debt"]["item_8_reconciliation"] == []


def test_obsolete_historical_audit_surfaces_remain_retired() -> None:
    assert all(
        not audit_surface.exists()
        for audit_surface in OBSOLETE_HISTORICAL_AUDIT_SURFACES
    )
