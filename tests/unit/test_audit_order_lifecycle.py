"""Unit contracts for the explicit-target lifecycle audit tool."""

from __future__ import annotations

import io
import json
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

import pytest

from core.enums import EventSourceChannel, EventStreamType
from genai_tools import audit_order_lifecycle as audit


ROOT_ID = "11111111-1111-4111-8111-111111111111"
CHILD_ID = "22222222-2222-4222-8222-222222222222"
NESTED_ID = "33333333-3333-4333-8333-333333333333"

ROOT_PARENT = {
    "id": 1,
    "client_order_id": ROOT_ID,
    "parent_order_id": None,
    "execution_owner_client_order_id": ROOT_ID,
    "product_id": "BTC-USDC",
    "side": "BUY",
    "size": Decimal("1"),
    "price": Decimal("100"),
    "status": "PENDING",
    "target_movement": Decimal("1"),
    "target_movement_type": "P",
    "max_order_replacement": 2,
    "current_order_replacement": 0,
    "externally_created": False,
    "enable_hotpoint_replication": False,
    "auto_placed_by_hotpoint": False,
    "created_at": None,
}

ROOT_STEALTH = {
    "stealth_order_id": ROOT_ID,
    "parent_order_id": None,
    "product_id": "BTC-USDC",
    "side": "BUY",
    "total_size": Decimal("1"),
    "revealed_size": Decimal("0"),
    "remaining_size": Decimal("1"),
    "executed_size": Decimal("0"),
    "limit_price": Decimal("100"),
    "status": "HIDDEN",
    "reveal_condition_type": "price",
    "reveal_condition_json": {
        "type": "price",
        "direction": "below",
        "price_threshold": 99,
    },
    "follow_up_reveal_direction": "opposite",
}


class FakeCursor:
    def __init__(
        self,
        handler: Callable[[str, tuple[Any, ...]], list[dict[str, Any]]],
        events: list[str] | None = None,
    ) -> None:
        self._handler = handler
        self._rows: list[tuple[Any, ...]] = []
        self.description: list[tuple[str]] | None = None
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self._events = events

    def execute(self, query: str, params: tuple[Any, ...] = ()) -> None:
        normalized = " ".join(query.split())
        bound = tuple(params)
        self.calls.append((normalized, bound))
        if self._events is not None:
            self._events.append(f"query:{normalized}")
        if normalized == audit.READ_ONLY_TRANSACTION_SQL:
            self.description = None
            self._rows = []
            return

        rows = self._handler(normalized, bound)
        columns = list(rows[0]) if rows else []
        self.description = [(column,) for column in columns]
        self._rows = [tuple(row[column] for column in columns) for row in rows]

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class FakeDB:
    host = "db.internal.test"
    port = 5544
    database = "execution_test"
    user = "audit_reader"
    password = "must-never-be-disclosed"

    def __init__(self, cursor: FakeCursor, events: list[str] | None = None) -> None:
        self.cursor = cursor
        self.events = events
        self.disconnected = False

    @contextmanager
    def get_cursor(self):
        if self.events is not None:
            self.events.append("cursor_opened")
        yield self.cursor

    def disconnect(self) -> None:
        self.disconnected = True


class RecordingStream(io.StringIO):
    def __init__(self, events: list[str], event_name: str) -> None:
        super().__init__()
        self._events = events
        self._event_name = event_name

    def write(self, value: str) -> int:
        self._events.append(self._event_name)
        return super().write(value)


def _base_handler(
    query: str,
    _params: tuple[Any, ...],
    *,
    nested_parent_rows: list[dict[str, Any]] | None = None,
    submissions: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    if "FROM order_parent AS nested" in query:
        return list(nested_parent_rows or [])
    if "FROM order_parent" in query and "CASE WHEN client_order_id" in query:
        return [dict(ROOT_PARENT)]
    if "FROM order_parent" in query and "WHERE client_order_id = %s" in query:
        return [dict(ROOT_PARENT)]
    if "FROM stealth_orders AS nested" in query:
        return []
    if "FROM stealth_orders" in query and "WHERE stealth_order_id::text" in query:
        return [dict(ROOT_STEALTH)]
    if (
        "FROM order_event_stream" in query
        and "event_type = %s" in query
        and "client_order_id = ANY(%s)" in query
    ):
        return list(submissions or [])
    return []


def _scope(db: FakeDB, kind: str = "client_order_id", value: str = ROOT_ID):
    return audit._scope_disclosure(
        db,
        {"kind": kind, "value": value},
        include_market_context=False,
    )


def test_parser_requires_exactly_one_explicit_identifier() -> None:
    parser = audit._build_parser()

    with pytest.raises(SystemExit):
        parser.parse_args([])
    with pytest.raises(SystemExit):
        parser.parse_args(
            [
                "--client-order-id",
                ROOT_ID,
                "--exchange-order-id",
                "exchange-1",
            ]
        )

    parsed = parser.parse_args(["--client-order-id", ROOT_ID])
    assert audit._target_from_args(parsed) == {
        "kind": "client_order_id",
        "value": ROOT_ID,
    }


def test_scope_disclosure_is_sanitized() -> None:
    db = FakeDB(FakeCursor(lambda _query, _params: []))

    scope = _scope(db)
    serialized = json.dumps(scope)

    assert scope["database"] == {
        "host": "db.internal.test",
        "port": 5544,
        "name": "execution_test",
        "user": "audit_reader",
    }
    assert "must-never-be-disclosed" not in serialized
    assert "password" not in serialized


def test_exchange_identifier_uses_only_canonical_submission_evidence() -> None:
    expected_row = {
        "event_id": "event-1",
        "client_order_id": ROOT_ID,
        "exchange_order_id": "exchange-1",
    }
    cursor = FakeCursor(lambda _query, _params: [expected_row])
    findings: list[dict[str, Any]] = []

    resolved, evidence = audit._resolve_requested_client_id(
        cursor,
        {"kind": "exchange_order_id", "value": "exchange-1"},
        findings,
    )

    assert resolved == ROOT_ID
    assert evidence["resolution_method"] == "canonical_rest_submission_evidence"
    assert findings == []
    query, params = cursor.calls[0]
    assert "event_type = %s" in query
    assert "source_channel = %s" in query
    assert params == (
        "exchange-1",
        EventStreamType.ORDER_SUBMITTED.value,
        EventSourceChannel.REST_SUBMIT.value,
    )


def test_exchange_identifier_ambiguity_fails_closed() -> None:
    rows = [
        {
            "event_id": "event-1",
            "client_order_id": ROOT_ID,
            "exchange_order_id": "exchange-1",
        },
        {
            "event_id": "event-2",
            "client_order_id": CHILD_ID,
            "exchange_order_id": "exchange-1",
        },
    ]
    cursor = FakeCursor(lambda _query, _params: rows)

    with pytest.raises(
        audit.AuditResolutionError,
        match="multiple internal client_order_id",
    ):
        audit._resolve_requested_client_id(
            cursor,
            {"kind": "exchange_order_id", "value": "exchange-1"},
            [],
        )


def test_missing_exchange_submission_returns_structured_failure() -> None:
    cursor = FakeCursor(lambda _query, _params: [])
    db = FakeDB(cursor)
    target = {"kind": "exchange_order_id", "value": "exchange-missing"}
    scope = audit._scope_disclosure(
        db,
        target,
        include_market_context=False,
    )

    payload = audit.run_audit(
        db,
        target,
        scope,
        include_market_context=False,
    )

    assert cursor.calls[0] == (audit.READ_ONLY_TRANSACTION_SQL, ())
    assert payload["summary"]["completed"] is False
    assert payload["summary"]["has_errors"] is True
    assert payload["findings"][0]["code"] == "exchange_order_not_owned"


def test_child_to_child_target_is_not_recursively_normalized() -> None:
    target = {
        **ROOT_PARENT,
        "id": 3,
        "client_order_id": NESTED_ID,
        "parent_order_id": CHILD_ID,
        "execution_owner_client_order_id": NESTED_ID,
    }
    linked_parent = {
        **ROOT_PARENT,
        "id": 2,
        "client_order_id": CHILD_ID,
        "parent_order_id": ROOT_ID,
        "execution_owner_client_order_id": CHILD_ID,
    }

    def handler(_query: str, params: tuple[Any, ...]):
        return [target if params == (NESTED_ID,) else linked_parent]

    cursor = FakeCursor(handler)
    with pytest.raises(
        audit.AuditResolutionError,
        match="recursive normalization is forbidden",
    ):
        audit._resolve_flat_lineage(cursor, NESTED_ID, [])

    assert len(cursor.calls) == 2


def test_run_audit_uses_one_read_only_snapshot_and_labels_evidence() -> None:
    cursor = FakeCursor(_base_handler)
    db = FakeDB(cursor)
    target = {"kind": "client_order_id", "value": ROOT_ID}

    payload = audit.run_audit(
        db,
        target,
        _scope(db),
        include_market_context=False,
    )

    assert cursor.calls[0] == (audit.READ_ONLY_TRANSACTION_SQL, ())
    assert payload["summary"] == {
        "completed": True,
        "finding_counts": {"error": 0, "warning": 0, "info": 0},
        "has_errors": False,
    }
    assert payload["strategy_lineage"]["root_client_order_id"] == ROOT_ID
    assert payload["exact_fills"]["evidence_class"] == (
        "authoritative_exact_execution"
    )
    assert payload["provisional_observations"]["evidence_class"] == (
        "provisional_cumulative_observation"
    )
    projections = payload["lifecycle_audit_projections"]
    assert projections["evidence_class"] == (
        "mixed_durability_non_authoritative_projection"
    )
    assert projections["durability"] == {
        "lifecycle_history": "durable_outbox_projection",
        "snapshots": "durable_outbox_projection",
        "reveal_history": "secondary_best_effort_projection",
        "event_stream": "mixed_source_projection",
    }


def test_terminal_archived_owner_remains_auditable_after_cleanup() -> None:
    lifecycle_row = {
        "id": 7,
        "outbox_id": 7,
        "stealth_order_id": ROOT_ID,
        "lifecycle_event": "CANCELLED",
        "status_from": "TRIGGERED",
        "status_to": "CANCELLED",
    }
    snapshot_row = {
        "id": 8,
        "stealth_order_id": ROOT_ID,
        "status": "TRIGGERED",
    }
    move_row = {
        "id": 9,
        "stealth_order_id": ROOT_ID,
        "status": "completed",
    }

    def handler(query: str, params: tuple[Any, ...]):
        if "FROM stealth_orders" in query:
            return []
        if "FROM stealth_order_lifecycle_history" in query:
            assert params == ([ROOT_ID],)
            return [lifecycle_row]
        if "FROM stealth_order_snapshots" in query:
            assert params == ([ROOT_ID],)
            return [snapshot_row]
        if "FROM stealth_order_moves" in query:
            assert params == ([ROOT_ID],)
            return [move_row]
        return _base_handler(query, params)

    cursor = FakeCursor(handler)
    db = FakeDB(cursor)
    payload = audit.run_audit(
        db,
        {"kind": "client_order_id", "value": ROOT_ID},
        _scope(db),
        include_market_context=False,
    )

    assert payload["summary"]["has_errors"] is False
    assert payload["stealth_strategy_state"][
        "archived_terminal_order_ids"
    ] == [ROOT_ID]
    assert payload["lifecycle_audit_projections"][
        "lifecycle_history"
    ] == [lifecycle_row]
    assert payload["lifecycle_audit_projections"]["snapshots"] == [
        snapshot_row
    ]
    assert payload["moves"]["stealth_order_moves"] == [move_row]


def test_missing_nonterminal_owner_still_fails_closed() -> None:
    def handler(query: str, params: tuple[Any, ...]):
        if "FROM stealth_orders" in query:
            return []
        if "FROM stealth_order_lifecycle_history" in query:
            return [{
                "id": 7,
                "outbox_id": 7,
                "stealth_order_id": ROOT_ID,
                "lifecycle_event": "REVEAL_SUCCEEDED",
                "status_from": "TRIGGERED",
                "status_to": "REVEALED",
            }]
        return _base_handler(query, params)

    cursor = FakeCursor(handler)
    db = FakeDB(cursor)
    payload = audit.run_audit(
        db,
        {"kind": "client_order_id", "value": ROOT_ID},
        _scope(db),
        include_market_context=False,
    )

    assert payload["summary"]["has_errors"] is True
    assert payload["stealth_strategy_state"][
        "archived_terminal_order_ids"
    ] == []
    assert "execution_owner_missing" in {
        finding["code"] for finding in payload["findings"]
    }


def test_nested_parent_rows_are_reported_but_not_adopted() -> None:
    nested = {
        "client_order_id": NESTED_ID,
        "parent_order_id": CHILD_ID,
        "expected_root_client_order_id": ROOT_ID,
    }

    def handler(query: str, params: tuple[Any, ...]):
        return _base_handler(
            query,
            params,
            nested_parent_rows=[nested],
        )

    cursor = FakeCursor(handler)
    db = FakeDB(cursor)
    payload = audit.run_audit(
        db,
        {"kind": "client_order_id", "value": ROOT_ID},
        _scope(db),
        include_market_context=False,
    )

    assert payload["strategy_lineage"]["rows"] == [ROOT_PARENT]
    assert payload["strategy_lineage"][
        "nested_rows_excluded_from_lineage"
    ] == [nested]
    assert payload["summary"]["has_errors"] is True
    assert {finding["code"] for finding in payload["findings"]} == {
        "nested_order_parent_link"
    }


def test_optional_market_context_never_creates_storage() -> None:
    cursor = FakeCursor(_base_handler)
    db = FakeDB(cursor)
    payload = audit.run_audit(
        db,
        {"kind": "client_order_id", "value": ROOT_ID},
        {
            **_scope(db),
            "include_market_context": True,
        },
        include_market_context=True,
    )

    statements = [query for query, _params in cursor.calls]
    assert any("to_regclass('public.market_tick')" in query for query in statements)
    assert all("CREATE TABLE" not in query for query in statements)
    assert payload["market_context"]["requested"] is True
    assert payload["market_context"]["available"] is False
    assert payload["market_context"]["rows"] == []
    assert "market_tick_unavailable" in {
        finding["code"] for finding in payload["findings"]
    }


def test_market_context_joins_execution_identity_and_reports_source() -> None:
    reveal_time = datetime(2026, 11, 30, 12, 0, 0)

    def handler(query: str, _params: tuple[Any, ...]):
        if "to_regclass('public.market_tick')" in query:
            return [{"relation_name": "market_tick"}]
        if "LEFT JOIN LATERAL" in query:
            return [{
                "reveal_history_id": 1,
                "reveal_recorded_at": reveal_time,
                "product_id": "BTC-USDC",
                "before_tick_time": reveal_time - timedelta(seconds=1),
                "before_tick_price": Decimal("100"),
                "before_tick_best_bid": Decimal("99"),
                "before_tick_best_ask": Decimal("101"),
                "before_tick_source_product_id": "BTC-USD",
                "before_tick_trading_product_id": "BTC-USDC",
                "after_tick_time": None,
                "after_tick_price": None,
                "after_tick_best_bid": None,
                "after_tick_best_ask": None,
                "after_tick_source_product_id": None,
                "after_tick_trading_product_id": None,
            }]
        return []

    cursor = FakeCursor(handler)
    context = audit._load_market_context(cursor, [{"id": 1}], [])

    market_query = next(
        query for query, _params in cursor.calls if "LEFT JOIN LATERAL" in query
    )
    assert "to_jsonb(tick)->>'trading_product_id'" in market_query
    nearest = context["rows"][0]["nearest_tick"]
    assert nearest["source_product_id"] == "BTC-USD"
    assert nearest["trading_product_id"] == "BTC-USDC"


def test_main_discloses_scope_before_opening_cursor() -> None:
    events: list[str] = []
    cursor = FakeCursor(_base_handler, events)
    db = FakeDB(cursor, events)
    stdout = io.StringIO()
    stderr = RecordingStream(events, "scope_disclosed")

    exit_code = audit.main(
        ["--client-order-id", ROOT_ID],
        db_factory=lambda: db,
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    assert events.index("scope_disclosed") < events.index("cursor_opened")
    assert json.loads(stdout.getvalue())["summary"]["completed"] is True
    assert "must-never-be-disclosed" not in stderr.getvalue()
    assert db.disconnected is True


def test_source_has_no_broad_or_raw_payload_queries() -> None:
    source = Path(audit.__file__).read_text(encoding="utf-8")

    assert "SELECT *" not in source
    assert "raw_payload_json" not in source
    assert "context_json" not in source
    assert "decision_context" not in source
    assert "WITH RECURSIVE" not in source
    assert "sys.path" not in source.replace("``sys.path``", "")
    assert "ticker_ticks" not in source


def test_json_serialization_preserves_exact_decimal_text() -> None:
    assert audit._jsonable({"price": Decimal("100.0100")}) == {
        "price": "100.0100"
    }
