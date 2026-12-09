"""Regression coverage for fresh test-database schema provisioning."""

import os
import subprocess
import sys
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from psycopg2 import sql
from psycopg2.extensions import TRANSACTION_STATUS_IDLE

from core.enums import (
    ExecutionEffectStatus,
    ExecutionSyncStatus,
    OrderPlacementOutcome,
    OrderSide,
    OrderStatus,
    StealthLifecycleEvent,
    StealthOrderStatus,
    StealthPlacementAttemptKind,
    StealthPlacementAttemptStatus,
    TargetMovementType,
)
from core.exceptions import DatabaseTransactionError
from core.models import (
    StealthAcceptedPlacementState,
    StealthLifecycleTransition,
    StealthOrderStateSnapshot,
    StealthPlacementAttemptIntent,
    stealth_placement_lifecycle_event_id,
)
from database.database import PostgresDB
from database.execution_persistence import DatabaseOrderPersistenceAdapter
from database.order import (
    _insert_stealth_lifecycle_outbox_with_cursor,
    clear_all_stealth_orders,
    create_fill_ledger_table,
    update_order_parent_execution_statuses,
)
from database.schema import (
    ALLOWED_DEPLOYMENT_TABLES,
    REQUIRED_TABLES,
    initialize_database_schema,
    verify_database_schema,
    verify_existing_runtime_database,
    verify_fresh_runtime_database,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_BOOTSTRAP_SCRIPT = (
    PROJECT_ROOT / "scripts" / "bootstrap_runtime_database.sh"
)
RUNTIME_DATABASE_VARIABLES = (
    "COINBASE_DB_HOST",
    "COINBASE_DB_PORT",
    "COINBASE_DB_NAME",
    "COINBASE_DB_USER",
    "COINBASE_DB_PASSWORD",
)


@pytest.fixture
def fresh_runtime_schema(monkeypatch):
    """Route new connections into an empty schema without clearing shared state."""

    schema_name = f"deployment_fresh_{uuid.uuid4().hex}"
    admin_db = PostgresDB()
    try:
        with admin_db.get_cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema_name))
            )
        monkeypatch.setenv("PGOPTIONS", f"-c search_path={schema_name}")
        monkeypatch.setenv("DEPLOYMENT_DATABASE_MODE", "fresh")
        yield schema_name
    finally:
        with admin_db.get_cursor() as cursor:
            cursor.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    sql.Identifier(schema_name)
                )
            )
        admin_db.disconnect()


def test_database_schema_bootstrap_is_complete_and_idempotent():
    assert len(REQUIRED_TABLES) == 15
    assert "conditional_orders" not in REQUIRED_TABLES
    assert "order_venue_revision_audit" in REQUIRED_TABLES

    initialize_database_schema()
    initialize_database_schema()
    verify_database_schema()

    db = PostgresDB()
    rows = db.execute_query(
        """
        SELECT tablename
          FROM pg_catalog.pg_tables
         WHERE schemaname = current_schema()
           AND tablename = ANY(%s)
        """,
        (list(REQUIRED_TABLES),),
    )

    assert {row["tablename"] for row in rows} == set(REQUIRED_TABLES)

    external_marker = db.execute_query(
        """
        SELECT is_nullable, column_default
          FROM information_schema.columns
         WHERE table_schema = current_schema()
           AND table_name = 'order_parent'
           AND column_name = 'externally_created'
        """
    )
    assert external_marker == [{
        "is_nullable": "NO",
        "column_default": "false",
    }]

    execution_owner = db.execute_query(
        """
        SELECT is_nullable, column_default
          FROM information_schema.columns
         WHERE table_schema = current_schema()
           AND table_name = 'order_parent'
           AND column_name = 'execution_owner_client_order_id'
        """
    )
    assert execution_owner == [{
        "is_nullable": "YES",
        "column_default": None,
    }]

    manual_move_command_columns = db.execute_query(
        """
        SELECT column_name, data_type, character_maximum_length, is_nullable
          FROM information_schema.columns
         WHERE table_schema = current_schema()
           AND table_name = 'order_moves'
           AND column_name = ANY(%s)
         ORDER BY column_name
        """,
        ([
            "manual_move_command_fingerprint",
            "manual_move_command_id",
        ],),
    )
    assert manual_move_command_columns == [
        {
            "column_name": "manual_move_command_fingerprint",
            "data_type": "character varying",
            "character_maximum_length": 64,
            "is_nullable": "YES",
        },
        {
            "column_name": "manual_move_command_id",
            "data_type": "uuid",
            "character_maximum_length": None,
            "is_nullable": "YES",
        },
    ]
    command_index = db.execute_query(
        """
        SELECT indexdef
          FROM pg_catalog.pg_indexes
         WHERE schemaname = current_schema()
           AND tablename = 'order_moves'
           AND indexname = 'uq_order_moves_manual_command_id'
        """
    )
    assert len(command_index) == 1
    assert "UNIQUE INDEX" in command_index[0]["indexdef"]
    assert "manual_move_command_id IS NOT NULL" in command_index[0]["indexdef"]

    terminal_identity_columns = db.execute_query(
        """
        SELECT column_name, data_type, is_nullable
          FROM information_schema.columns
         WHERE table_schema = current_schema()
           AND table_name = 'terminal_follow_up_decisions'
           AND column_name = ANY(%s)
         ORDER BY ordinal_position
        """,
        ([
            "source_client_order_id",
            "follow_up_kind",
            "source_exchange_order_id",
            "source_stealth_order_id",
            "root_client_order_id",
            "decision",
            "follow_up_client_order_id",
        ],),
    )
    assert terminal_identity_columns == [
        {
            "column_name": "source_client_order_id",
            "data_type": "character varying",
            "is_nullable": "NO",
        },
        {
            "column_name": "follow_up_kind",
            "data_type": "character varying",
            "is_nullable": "NO",
        },
        {
            "column_name": "source_exchange_order_id",
            "data_type": "character varying",
            "is_nullable": "YES",
        },
        {
            "column_name": "source_stealth_order_id",
            "data_type": "uuid",
            "is_nullable": "YES",
        },
        {
            "column_name": "root_client_order_id",
            "data_type": "character varying",
            "is_nullable": "NO",
        },
        {
            "column_name": "decision",
            "data_type": "character varying",
            "is_nullable": "NO",
        },
        {
            "column_name": "follow_up_client_order_id",
            "data_type": "uuid",
            "is_nullable": "YES",
        },
    ]
    terminal_primary_key = db.execute_query(
        """
        SELECT string_agg(
                   key_column.column_name,
                   ',' ORDER BY key_column.ordinal_position
               ) AS columns
          FROM information_schema.table_constraints AS constraint_row
          JOIN information_schema.key_column_usage AS key_column
            ON key_column.constraint_schema = constraint_row.constraint_schema
           AND key_column.constraint_name = constraint_row.constraint_name
         WHERE constraint_row.table_schema = current_schema()
           AND constraint_row.table_name = 'terminal_follow_up_decisions'
           AND constraint_row.constraint_type = 'PRIMARY KEY'
        """
    )
    assert terminal_primary_key == [{
        "columns": "source_client_order_id,follow_up_kind",
    }]
    terminal_child_guard = db.execute_query(
        """
        SELECT indexdef
          FROM pg_catalog.pg_indexes
         WHERE schemaname = current_schema()
           AND tablename = 'terminal_follow_up_decisions'
           AND indexdef LIKE 'CREATE UNIQUE INDEX%%follow_up_client_order_id%%'
        """
    )
    assert len(terminal_child_guard) == 1

    placement_attempt_columns = db.execute_query(
        """
        SELECT column_name, data_type, is_nullable
          FROM information_schema.columns
         WHERE table_schema = current_schema()
           AND table_name = 'stealth_placement_attempts'
           AND column_name = ANY(%s)
         ORDER BY ordinal_position
        """,
        ([
            "attempt_id",
            "placement_client_order_id",
            "stealth_order_id",
            "root_client_order_id",
            "attempt_kind",
            "status",
            "exchange_order_id",
            "context_json",
        ],),
    )
    assert [row["column_name"] for row in placement_attempt_columns] == [
        "attempt_id",
        "placement_client_order_id",
        "stealth_order_id",
        "root_client_order_id",
        "attempt_kind",
        "status",
        "context_json",
        "exchange_order_id",
    ]
    placement_attempt_foreign_keys = db.execute_query(
        """
        SELECT constraint_name
          FROM information_schema.table_constraints
         WHERE table_schema = current_schema()
           AND table_name = 'stealth_placement_attempts'
           AND constraint_type = 'FOREIGN KEY'
        """
    )
    assert placement_attempt_foreign_keys == []

    lifecycle_outbox_columns = db.execute_query(
        """
        SELECT column_name, data_type, character_maximum_length, is_nullable
          FROM information_schema.columns
         WHERE table_schema = current_schema()
           AND table_name = 'stealth_lifecycle_outbox'
         ORDER BY ordinal_position
        """
    )
    delivery_column_names = {
        "delivery_status",
        "attempt_count",
        "next_attempt_at",
        "lease_owner",
        "lease_expires_at",
        "last_error",
        "delivered_at",
        "quarantined_at",
        "delivery_updated_at",
    }
    assert [
        row for row in lifecycle_outbox_columns
        if row["column_name"] not in delivery_column_names
    ] == [
        {
            "column_name": "outbox_id",
            "data_type": "bigint",
            "character_maximum_length": None,
            "is_nullable": "NO",
        },
        {
            "column_name": "event_id",
            "data_type": "uuid",
            "character_maximum_length": None,
            "is_nullable": "NO",
        },
        {
            "column_name": "contract_version",
            "data_type": "smallint",
            "character_maximum_length": None,
            "is_nullable": "NO",
        },
        {
            "column_name": "client_order_id",
            "data_type": "character varying",
            "character_maximum_length": 64,
            "is_nullable": "NO",
        },
        {
            "column_name": "root_client_order_id",
            "data_type": "character varying",
            "character_maximum_length": 64,
            "is_nullable": "NO",
        },
        {
            "column_name": "placement_client_order_id",
            "data_type": "character varying",
            "character_maximum_length": 64,
            "is_nullable": "YES",
        },
        {
            "column_name": "exchange_order_id",
            "data_type": "character varying",
            "character_maximum_length": 64,
            "is_nullable": "YES",
        },
        {
            "column_name": "lifecycle_event",
            "data_type": "character varying",
            "character_maximum_length": 64,
            "is_nullable": "NO",
        },
        {
            "column_name": "status_from",
            "data_type": "character varying",
            "character_maximum_length": 32,
            "is_nullable": "YES",
        },
        {
            "column_name": "status_to",
            "data_type": "character varying",
            "character_maximum_length": 32,
            "is_nullable": "NO",
        },
        {
            "column_name": "occurred_at",
            "data_type": "timestamp with time zone",
            "character_maximum_length": None,
            "is_nullable": "NO",
        },
        {
            "column_name": "failure_reason",
            "data_type": "character varying",
            "character_maximum_length": 512,
            "is_nullable": "YES",
        },
        {
            "column_name": "context_json",
            "data_type": "jsonb",
            "character_maximum_length": None,
            "is_nullable": "NO",
        },
        {
            "column_name": "enqueued_at",
            "data_type": "timestamp with time zone",
            "character_maximum_length": None,
            "is_nullable": "NO",
        },
    ]
    lifecycle_delivery_columns = {
        row["column_name"]: row for row in lifecycle_outbox_columns
        if row["column_name"] in delivery_column_names
    }
    assert set(lifecycle_delivery_columns) == delivery_column_names
    assert lifecycle_delivery_columns["delivery_status"]["is_nullable"] == "NO"
    assert lifecycle_delivery_columns["attempt_count"]["is_nullable"] == "NO"
    assert lifecycle_delivery_columns["next_attempt_at"]["is_nullable"] == "NO"
    assert lifecycle_delivery_columns["delivery_updated_at"]["is_nullable"] == "NO"
    lifecycle_outbox_foreign_keys = db.execute_query(
        """
        SELECT constraint_name
          FROM information_schema.table_constraints
         WHERE table_schema = current_schema()
           AND table_name = 'stealth_lifecycle_outbox'
           AND constraint_type = 'FOREIGN KEY'
        """
    )
    assert lifecycle_outbox_foreign_keys == []
    lifecycle_outbox_indexes = db.execute_query(
        """
        SELECT indexdef
          FROM pg_catalog.pg_indexes
         WHERE schemaname = current_schema()
           AND tablename = 'stealth_lifecycle_outbox'
        """
    )
    index_definitions = [row["indexdef"] for row in lifecycle_outbox_indexes]
    assert any(
        "UNIQUE INDEX" in definition and "(event_id)" in definition
        for definition in index_definitions
    )
    assert any(
        "(client_order_id, outbox_id)" in definition
        for definition in index_definitions
    )
    assert any(
        "(delivery_status, next_attempt_at, lease_expires_at, outbox_id)"
        in definition
        for definition in index_definitions
    )

    audit_projection_foreign_keys = db.execute_query(
        """
        SELECT constraint_row.table_name, reference_row.delete_rule
          FROM information_schema.table_constraints AS constraint_row
          JOIN information_schema.referential_constraints AS reference_row
            ON reference_row.constraint_schema =
               constraint_row.constraint_schema
           AND reference_row.constraint_name = constraint_row.constraint_name
         WHERE constraint_row.table_schema = current_schema()
           AND constraint_row.table_name = ANY(%s)
           AND constraint_row.constraint_type = 'FOREIGN KEY'
         ORDER BY constraint_row.table_name
        """,
        ([
            "stealth_order_lifecycle_history",
            "stealth_order_reveal_history",
            "stealth_order_snapshots",
        ],),
    )
    assert audit_projection_foreign_keys == [{
        "table_name": "stealth_order_reveal_history",
        "delete_rule": "CASCADE",
    }]


def test_projection_schema_drops_legacy_lifecycle_cascade_constraints(
    fresh_runtime_schema,
    monkeypatch,
) -> None:
    db = PostgresDB()
    from database import order as order_db
    monkeypatch.setattr(order_db, "DB_CLIENT", db)
    try:
        initialize_database_schema()
        with db.get_cursor() as cursor:
            cursor.execute(
                "ALTER TABLE stealth_order_lifecycle_history "
                "ADD CONSTRAINT "
                "stealth_order_lifecycle_history_stealth_order_id_fkey "
                "FOREIGN KEY (stealth_order_id) "
                "REFERENCES stealth_orders(stealth_order_id) "
                "ON DELETE CASCADE"
            )
            cursor.execute(
                "ALTER TABLE stealth_order_snapshots ADD CONSTRAINT "
                "stealth_order_snapshots_stealth_order_id_fkey "
                "FOREIGN KEY (stealth_order_id) "
                "REFERENCES stealth_orders(stealth_order_id) "
                "ON DELETE CASCADE"
            )

        order_db.create_stealth_order_lifecycle_history_table(db_client=db)
        order_db.create_stealth_order_snapshots_table(db_client=db)

        remaining_constraints = db.execute_query(
            """
            SELECT table_name, constraint_name
              FROM information_schema.table_constraints
             WHERE table_schema = current_schema()
               AND table_name = ANY(%s)
               AND constraint_type = 'FOREIGN KEY'
             ORDER BY table_name, constraint_name
            """,
            ([
                "stealth_order_lifecycle_history",
                "stealth_order_snapshots",
            ],),
        )
        assert remaining_constraints == []
    finally:
        db.disconnect()


def test_fill_ledger_schema_migrates_signed_commission_without_row_rewrite(
    fresh_runtime_schema,
    monkeypatch,
) -> None:
    db = PostgresDB()
    from database import order as order_db

    monkeypatch.setattr(order_db, "DB_CLIENT", db)
    client_order_id = str(uuid.uuid4())
    try:
        initialize_database_schema()
        with db.get_cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO order_parent (
                    client_order_id, product_id, side, size, price, status
                ) VALUES (%s, 'BTC-USDC', 'BUY', 1, 100, 'FILLED')
                """,
                (client_order_id,),
            )
            cursor.execute(
                """
                INSERT INTO fill_ledger (
                    exchange_entry_id, exchange_trade_id,
                    exchange_order_id, client_order_id,
                    root_client_order_id, instrument, side,
                    quantity, price, fees, trade_time, raw_payload_json
                ) VALUES (
                    'legacy-entry', 'legacy-trade', 'legacy-order',
                    %s, %s, 'BTC-USDC', 'BUY', 1, 100, 0.25,
                    CURRENT_TIMESTAMP, '{}'::jsonb
                )
                """,
                (client_order_id, client_order_id),
            )
            cursor.execute(
                "ALTER TABLE fill_ledger ADD CONSTRAINT "
                "fill_ledger_fees_check CHECK (fees >= 0)"
            )

        create_fill_ledger_table(db_client=db)

        assert db.execute_query(
            """
            SELECT constraint_name
              FROM information_schema.table_constraints
             WHERE table_schema = current_schema()
               AND table_name = 'fill_ledger'
               AND constraint_name = 'fill_ledger_fees_check'
            """
        ) == []
        assert db.execute_query(
            "SELECT fees FROM fill_ledger WHERE exchange_entry_id = %s",
            ("legacy-entry",),
        ) == [{"fees": Decimal("0.25")}]

        with db.get_cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO fill_ledger (
                    exchange_entry_id, exchange_trade_id,
                    exchange_order_id, client_order_id,
                    root_client_order_id, instrument, side,
                    quantity, price, fees, trade_time, raw_payload_json
                ) VALUES (
                    'rebate-entry', 'rebate-trade', 'rebate-order',
                    %s, %s, 'BTC-USDC', 'BUY', 1, 100, -0.125,
                    CURRENT_TIMESTAMP, '{}'::jsonb
                )
                """,
                (client_order_id, client_order_id),
            )
        assert db.execute_query(
            "SELECT fees FROM fill_ledger WHERE exchange_entry_id = %s",
            ("rebate-entry",),
        ) == [{"fees": Decimal("-0.125")}]
    finally:
        db.disconnect()


def _seed_stealth_placement_root(
    db: PostgresDB,
    stealth_order_id: str,
) -> None:
    with db.get_cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO order_parent (
                client_order_id, product_id, side, size, price, status,
                target_movement, target_movement_type,
                execution_owner_client_order_id
            ) VALUES (%s, 'BTC-USDC', 'BUY', 1, 90000, 'PENDING',
                      0.004, 'P', %s)
            """,
            (stealth_order_id, stealth_order_id),
        )
        cursor.execute(
            """
            INSERT INTO stealth_orders (
                stealth_order_id, product_id, side, total_size,
                remaining_size, limit_price, status,
                reveal_condition_type, reveal_condition_json,
                anchor_repricing_state_json
            ) VALUES (%s, 'BTC-USDC', 'BUY', 1, 1, 90000,
                      'TRIGGERED', 'time_delay', '{}'::jsonb, '{}'::jsonb)
            """,
            (stealth_order_id,),
        )


def _placement_intent(
    *,
    stealth_order_id: str,
    placement_client_order_id: str,
    attempt_id: str,
) -> StealthPlacementAttemptIntent:
    return StealthPlacementAttemptIntent(
        attempt_id=attempt_id,
        placement_client_order_id=placement_client_order_id,
        stealth_order_id=stealth_order_id,
        root_client_order_id=stealth_order_id,
        kind=StealthPlacementAttemptKind.REVEAL,
        product_id="BTC-USDC",
        side=OrderSide.BUY,
        size=Decimal("1"),
        limit_price=Decimal("90000"),
        post_only=False,
        target_movement=Decimal("0.004"),
        target_movement_type=TargetMovementType.PERCENTAGE,
        max_order_replacement=2,
        context={"source": "regression"},
    )


def _placement_transition(
    intent: StealthPlacementAttemptIntent,
    *,
    event: StealthLifecycleEvent = StealthLifecycleEvent.REVEAL_ATTEMPTED,
    status_to: StealthOrderStatus = StealthOrderStatus.TRIGGERED,
    exchange_order_id: str | None = None,
) -> StealthLifecycleTransition:
    context = {
        "product_id": intent.product_id,
        "side": intent.side.value,
        "status": status_to.value,
        "size": intent.size,
        "total_size": Decimal("1"),
        "revealed_size": (
            Decimal("1")
            if status_to is StealthOrderStatus.REVEALED
            else Decimal("0")
        ),
        "remaining_size": (
            Decimal("0")
            if status_to is StealthOrderStatus.REVEALED
            else Decimal("1")
        ),
        "executed_size": Decimal("0"),
        "limit_price": intent.limit_price,
        "reveal_condition": {},
        "condition_first_met_at": None,
        "condition_confirmed_at": None,
        "market_price": None,
        "market_bid": None,
        "market_ask": None,
        "market_spread": None,
        "market_volume_1m": None,
        "market_source": "regression",
    }
    return StealthLifecycleTransition(
        event_id=stealth_placement_lifecycle_event_id(
            intent.attempt_id,
            event,
        ),
        client_order_id=intent.stealth_order_id,
        root_client_order_id=intent.root_client_order_id,
        placement_client_order_id=intent.placement_client_order_id,
        exchange_order_id=exchange_order_id,
        event=event,
        status_from=StealthOrderStatus.TRIGGERED,
        status_to=status_to,
        occurred_at=datetime.now(timezone.utc),
        context=context,
    )


def _canonical_state(
    stealth_order_id: str,
    status: StealthOrderStatus,
    *,
    revealed_size: Decimal = Decimal("0"),
    remaining_size: Decimal = Decimal("1"),
    executed_size: Decimal = Decimal("0"),
    revealed_orders: tuple[dict, ...] = (),
    anchor_repricing_state: dict | None = None,
    failure_reason: str | None = None,
) -> StealthOrderStateSnapshot:
    return StealthOrderStateSnapshot(
        client_order_id=stealth_order_id,
        status=status,
        revealed_size=revealed_size,
        remaining_size=remaining_size,
        executed_size=executed_size,
        visibility_score=Decimal("0"),
        revealed_orders=revealed_orders,
        last_placement_at=None,
        limit_price=Decimal("90000"),
        reveal_condition={},
        reveal_pricing_policy="configured_limit",
        anchor_repricing_policy={},
        anchor_repricing_state=anchor_repricing_state or {},
        condition_first_met_at=None,
        condition_confirmed_at=None,
        failure_reason=failure_reason,
    )


def _state_transition(
    stealth_order_id: str,
    *,
    event: StealthLifecycleEvent,
    status_from: StealthOrderStatus,
    status_to: StealthOrderStatus,
    event_id: str | None = None,
    failure_reason: str | None = None,
    context_overrides: dict | None = None,
) -> StealthLifecycleTransition:
    context = {
        "product_id": "BTC-USDC",
        "side": "BUY",
        "status": status_to.value,
        "size": Decimal("0"),
        "total_size": Decimal("1"),
        "revealed_size": Decimal("0"),
        "remaining_size": Decimal("1"),
        "executed_size": Decimal("0"),
        "limit_price": Decimal("90000"),
        "reveal_condition": {},
        "condition_first_met_at": None,
        "condition_confirmed_at": None,
        "market_price": None,
        "market_bid": None,
        "market_ask": None,
        "market_spread": None,
        "market_volume_1m": None,
        "market_source": "regression",
    }
    context.update(context_overrides or {})
    return StealthLifecycleTransition(
        event_id=event_id or str(uuid.uuid4()),
        client_order_id=stealth_order_id,
        root_client_order_id=stealth_order_id,
        event=event,
        status_from=status_from,
        status_to=status_to,
        occurred_at=datetime.now(timezone.utc),
        failure_reason=failure_reason,
        context=context,
    )


def _seed_identity_free_cancelled_quantity(
    db: PostgresDB,
) -> tuple[str, str]:
    stealth_order_id = str(uuid.uuid4())
    placement_client_order_id = str(uuid.uuid4())
    exchange_order_id = str(uuid.uuid4())
    _seed_stealth_placement_root(db, stealth_order_id)
    persistence = DatabaseOrderPersistenceAdapter(db)
    intent = _placement_intent(
        stealth_order_id=stealth_order_id,
        placement_client_order_id=placement_client_order_id,
        attempt_id=str(uuid.uuid4()),
    )
    persistence.prepare_stealth_placement_attempt(
        intent,
        _placement_transition(intent),
    )
    reveal_event = {
        "reveal_number": 1,
        "revealed_size": 1,
        "placement_client_order_id": placement_client_order_id,
        "exchange_order_id": exchange_order_id,
        "placement_success": True,
        "reveal_time": datetime(2026, 12, 6, tzinfo=timezone.utc),
    }
    persistence.finalize_stealth_placement_attempt(
        placement_client_order_id=placement_client_order_id,
        outcome=OrderPlacementOutcome.ACCEPTED,
        exchange_order_id=exchange_order_id,
        failure_reason=None,
        accepted_state=StealthAcceptedPlacementState(
            status=StealthOrderStatus.REVEALED,
            revealed_size=Decimal("1"),
            remaining_size=Decimal("0"),
            visibility_score=Decimal("1"),
            revealed_orders=(reveal_event,),
            limit_price=Decimal("90000"),
            anchor_repricing_state={
                "active_placement_client_order_id": (
                    placement_client_order_id
                ),
                "active_exchange_order_id": exchange_order_id,
            },
            last_placement_at=datetime.utcnow(),
        ),
        transition=_placement_transition(
            intent,
            event=StealthLifecycleEvent.REVEAL_SUCCEEDED,
            status_to=StealthOrderStatus.REVEALED,
            exchange_order_id=exchange_order_id,
        ),
    )
    cancelled_transition = _state_transition(
        stealth_order_id,
        event=StealthLifecycleEvent.CANCELLED,
        status_from=StealthOrderStatus.REVEALED,
        status_to=StealthOrderStatus.CANCELLED,
        context_overrides={
            "revealed_size": Decimal("1"),
            "remaining_size": Decimal("0"),
        },
    )
    assert persistence.commit_stealth_order_state(
        _canonical_state(
            stealth_order_id,
            StealthOrderStatus.CANCELLED,
            revealed_size=Decimal("1"),
            remaining_size=Decimal("0"),
            revealed_orders=(reveal_event,),
            anchor_repricing_state={
                "operator_cancel_requested_at": (
                    "2026-12-09T14:08:03+00:00"
                ),
            },
            failure_reason=(
                "Automation stopped; live cancellation identity requires "
                "reconciliation"
            ),
        ),
        expected_status=StealthOrderStatus.REVEALED,
        transitions=(cancelled_transition,),
    ) is True
    db.execute_update(
        """
        UPDATE order_parent
           SET status = %s
         WHERE client_order_id IN (%s, %s)
        """,
        (
            OrderStatus.CANCELLED.value,
            stealth_order_id,
            placement_client_order_id,
        ),
    )
    db.execute_update(
        """
        UPDATE order_execution_state
           SET provisional_status = %s,
               rest_status = %s,
               rest_filled_size = 0,
               rest_fill_count = 0,
               sync_status = %s,
               effect_status = %s,
               stable_pass_count = 2,
               last_error = NULL,
               quarantine_reason = NULL
         WHERE client_order_id = %s
        """,
        (
            OrderStatus.CANCELLED.value,
            OrderStatus.CANCELLED.value,
            ExecutionSyncStatus.CONVERGED.value,
            ExecutionEffectStatus.APPLIED.value,
            placement_client_order_id,
        ),
    )
    delivery_now = datetime.now(timezone.utc)
    while True:
        pending = persistence.claim_stealth_lifecycle_outbox(
            lease_owner="cleanup-proof-regression",
            now=delivery_now,
            limit=10,
            lease_seconds=30,
        )
        if not pending:
            break
        for record in pending:
            assert persistence.deliver_stealth_lifecycle_outbox(
                outbox_id=record.outbox_id,
                event_id=record.transition.event_id,
                lease_owner="cleanup-proof-regression",
                now=delivery_now,
            ) is True
    return stealth_order_id, placement_client_order_id


def test_placement_admission_and_acceptance_are_atomic(
    fresh_runtime_schema,
    monkeypatch,
) -> None:
    db = PostgresDB()
    from database import order as order_db
    monkeypatch.setattr(order_db, "DB_CLIENT", db)
    initialize_database_schema()
    stealth_order_id = str(uuid.uuid4())
    placement_client_order_id = str(uuid.uuid4())
    attempt_id = str(uuid.uuid4())
    try:
        _seed_stealth_placement_root(db, stealth_order_id)
        persistence = DatabaseOrderPersistenceAdapter(db)
        intent = _placement_intent(
            stealth_order_id=stealth_order_id,
            placement_client_order_id=placement_client_order_id,
            attempt_id=attempt_id,
        )

        attempted = _placement_transition(intent)
        admitted = persistence.prepare_stealth_placement_attempt(
            intent,
            attempted,
        )
        replayed = persistence.prepare_stealth_placement_attempt(
            intent,
            attempted,
        )

        assert admitted.replayed is False
        assert replayed.replayed is True
        parent_and_attempt = db.execute_query(
            """
            SELECT p.parent_order_id, p.execution_owner_client_order_id,
                   a.status, a.attempt_kind
              FROM order_parent AS p
              JOIN stealth_placement_attempts AS a
                ON a.placement_client_order_id = p.client_order_id
             WHERE p.client_order_id = %s
            """,
            (placement_client_order_id,),
        )
        assert parent_and_attempt == [{
            "parent_order_id": stealth_order_id,
            "execution_owner_client_order_id": stealth_order_id,
            "status": StealthPlacementAttemptStatus.PREPARED.value,
            "attempt_kind": StealthPlacementAttemptKind.REVEAL.value,
        }]

        reveal_event = {
            "reveal_number": 1,
            "placement_client_order_id": placement_client_order_id,
            "exchange_order_id": "exchange-order-atomic",
            "placement_success": True,
            "reveal_time": datetime(2026, 11, 30, tzinfo=timezone.utc),
        }
        finalized = persistence.finalize_stealth_placement_attempt(
            placement_client_order_id=placement_client_order_id,
            outcome=OrderPlacementOutcome.ACCEPTED,
            exchange_order_id="exchange-order-atomic",
            failure_reason=None,
            accepted_state=StealthAcceptedPlacementState(
                status=StealthOrderStatus.REVEALED,
                revealed_size=Decimal("1"),
                remaining_size=Decimal("0"),
                visibility_score=Decimal("1"),
                revealed_orders=(reveal_event,),
                limit_price=Decimal("90000"),
                anchor_repricing_state={
                    "active_placement_client_order_id": (
                        placement_client_order_id
                    ),
                    "active_exchange_order_id": "exchange-order-atomic",
                },
                last_placement_at=datetime.utcnow(),
            ),
            transition=_placement_transition(
                intent,
                event=StealthLifecycleEvent.REVEAL_SUCCEEDED,
                status_to=StealthOrderStatus.REVEALED,
                exchange_order_id="exchange-order-atomic",
            ),
        )

        assert finalized.attempt.status is (
            StealthPlacementAttemptStatus.ACCEPTED
        )
        accepted_rows = db.execute_query(
            """
            SELECT a.status, a.exchange_order_id,
                   e.exchange_order_id AS execution_exchange_order_id,
                   s.status AS stealth_status, s.remaining_size
              FROM stealth_placement_attempts AS a
              JOIN order_execution_state AS e
                ON e.client_order_id = a.placement_client_order_id
              JOIN stealth_orders AS s
                ON s.stealth_order_id = a.stealth_order_id
             WHERE a.placement_client_order_id = %s
            """,
            (placement_client_order_id,),
        )
        assert accepted_rows[0]["status"] == "ACCEPTED"
        assert accepted_rows[0]["exchange_order_id"] == "exchange-order-atomic"
        assert (
            accepted_rows[0]["execution_exchange_order_id"]
            == "exchange-order-atomic"
        )
        assert accepted_rows[0]["stealth_status"] == "REVEALED"
        assert Decimal(accepted_rows[0]["remaining_size"]) == 0

        executed_transition = _state_transition(
            stealth_order_id,
            event=StealthLifecycleEvent.EXECUTED,
            status_from=StealthOrderStatus.REVEALED,
            status_to=StealthOrderStatus.EXECUTED,
            context_overrides={
                "revealed_size": Decimal("0"),
                "remaining_size": Decimal("0"),
                "executed_size": Decimal("1"),
            },
        )
        execution_result = persistence.commit_stealth_order_execution_state(
            _canonical_state(
                stealth_order_id,
                StealthOrderStatus.EXECUTED,
                remaining_size=Decimal("0"),
                executed_size=Decimal("1"),
                revealed_orders=(reveal_event,),
            ),
            expected_status=StealthOrderStatus.REVEALED,
            transitions=(executed_transition,),
            placement_client_order_id=placement_client_order_id,
            placement_status=OrderStatus.FILLED,
            logical_status=OrderStatus.FILLED,
        )

        assert execution_result["placement_updated"] is True
        reveal_history = db.execute_query(
            """
            SELECT jsonb_typeof(revealed_orders -> 0) AS event_type,
                   revealed_orders
              FROM stealth_orders
             WHERE stealth_order_id = %s
            """,
            (stealth_order_id,),
        )[0]
        assert reveal_history["event_type"] == "object"
        assert reveal_history["revealed_orders"][0]["reveal_time"] == (
            "2026-11-30T00:00:00+00:00"
        )
    finally:
        db.disconnect()


def test_prepared_placement_can_recover_accepted_state_atomically(
    fresh_runtime_schema,
    monkeypatch,
) -> None:
    db = PostgresDB()
    from database import order as order_db
    monkeypatch.setattr(order_db, "DB_CLIENT", db)
    initialize_database_schema()
    stealth_order_id = str(uuid.uuid4())
    placement_client_order_id = str(uuid.uuid4())
    try:
        _seed_stealth_placement_root(db, stealth_order_id)
        persistence = DatabaseOrderPersistenceAdapter(db)
        intent = _placement_intent(
            stealth_order_id=stealth_order_id,
            placement_client_order_id=placement_client_order_id,
            attempt_id=str(uuid.uuid4()),
        )
        persistence.prepare_stealth_placement_attempt(
            intent,
            _placement_transition(intent),
        )

        recovered = (
            persistence.recover_accepted_stealth_placement_attempt(
                placement_client_order_id=placement_client_order_id,
                exchange_order_id="exchange-order-recovered",
            )
        )

        assert recovered.attempt.status is (
            StealthPlacementAttemptStatus.ACCEPTED
        )
        rows = db.execute_query(
            """
            SELECT a.status, a.exchange_order_id,
                   e.exchange_order_id AS execution_exchange_order_id,
                   s.status AS stealth_status, s.revealed_size,
                   s.remaining_size, s.revealed_orders
              FROM stealth_placement_attempts AS a
              JOIN order_execution_state AS e
                ON e.client_order_id = a.placement_client_order_id
              JOIN stealth_orders AS s
                ON s.stealth_order_id = a.stealth_order_id
             WHERE a.placement_client_order_id = %s
            """,
            (placement_client_order_id,),
        )
        assert rows[0]["status"] == "ACCEPTED"
        assert rows[0]["exchange_order_id"] == "exchange-order-recovered"
        assert (
            rows[0]["execution_exchange_order_id"]
            == "exchange-order-recovered"
        )
        assert rows[0]["stealth_status"] == "REVEALED"
        assert Decimal(rows[0]["revealed_size"]) == 1
        assert Decimal(rows[0]["remaining_size"]) == 0
        reveal_history = rows[0]["revealed_orders"]
        assert len(reveal_history) == 1
        assert (
            reveal_history[0]["placement_client_order_id"]
            == placement_client_order_id
        )
        assert reveal_history[0]["recovered_from_order_history"] is True
    finally:
        db.disconnect()


def test_conflicting_placement_replay_rolls_back_domain_transaction(
    fresh_runtime_schema,
    monkeypatch,
) -> None:
    db = PostgresDB()
    from database import order as order_db
    monkeypatch.setattr(order_db, "DB_CLIENT", db)
    initialize_database_schema()
    stealth_order_id = str(uuid.uuid4())
    placement_client_order_id = str(uuid.uuid4())
    try:
        _seed_stealth_placement_root(db, stealth_order_id)
        persistence = DatabaseOrderPersistenceAdapter(db)
        intent = _placement_intent(
            stealth_order_id=stealth_order_id,
            placement_client_order_id=placement_client_order_id,
            attempt_id=str(uuid.uuid4()),
        )
        persistence.prepare_stealth_placement_attempt(
            intent,
            _placement_transition(intent),
        )

        with pytest.raises(
            DatabaseTransactionError,
            match="replay conflicts with durable intent",
        ):
            conflicting_intent = replace(
                intent,
                limit_price=Decimal("90000.01"),
            )
            persistence.prepare_stealth_placement_attempt(
                conflicting_intent,
                _placement_transition(conflicting_intent),
            )

        assert db._conn is not None
        assert (
            db._conn.get_transaction_status() == TRANSACTION_STATUS_IDLE
        )
    finally:
        db.disconnect()


def test_failed_journal_insert_rolls_back_parent_and_guarded_cleanup_retains_journal(
    fresh_runtime_schema,
    monkeypatch,
) -> None:
    db = PostgresDB()
    from database import order as order_db
    monkeypatch.setattr(order_db, "DB_CLIENT", db)
    initialize_database_schema()
    stealth_order_id = str(uuid.uuid4())
    first_placement_id = str(uuid.uuid4())
    second_placement_id = str(uuid.uuid4())
    shared_attempt_id = str(uuid.uuid4())
    try:
        _seed_stealth_placement_root(db, stealth_order_id)
        persistence = DatabaseOrderPersistenceAdapter(db)
        first = _placement_intent(
            stealth_order_id=stealth_order_id,
            placement_client_order_id=first_placement_id,
            attempt_id=shared_attempt_id,
        )
        persistence.prepare_stealth_placement_attempt(
            first,
            _placement_transition(first),
        )

        with pytest.raises(Exception):
            second = _placement_intent(
                stealth_order_id=stealth_order_id,
                placement_client_order_id=second_placement_id,
                attempt_id=shared_attempt_id,
            )
            persistence.prepare_stealth_placement_attempt(
                second,
                _placement_transition(second),
            )
        assert db.execute_query(
            "SELECT client_order_id FROM order_parent WHERE client_order_id = %s",
            (second_placement_id,),
        ) == []

        persistence.abort_stealth_placement_attempt(
            placement_client_order_id=first_placement_id,
            failure_reason="operator test abort",
        )
        db.execute_update(
            "UPDATE stealth_orders SET status = 'CANCELLED' "
            "WHERE stealth_order_id = %s",
            (stealth_order_id,),
        )
        delivery_now = datetime.now(timezone.utc)
        pending = persistence.claim_stealth_lifecycle_outbox(
            lease_owner="cleanup-regression",
            now=delivery_now,
            limit=10,
            lease_seconds=30,
        )
        for record in pending:
            assert persistence.deliver_stealth_lifecycle_outbox(
                outbox_id=record.outbox_id,
                event_id=record.transition.event_id,
                lease_owner="cleanup-regression",
                now=delivery_now,
            )
        result = clear_all_stealth_orders(db_client=db)

        assert result["success"] is True
        retained = db.execute_query(
            """
            SELECT status FROM stealth_placement_attempts
             WHERE placement_client_order_id = %s
            """,
            (first_placement_id,),
        )
        assert retained == [{"status": "ABORTED"}]
    finally:
        db.disconnect()


@pytest.mark.parametrize(
    ("proof_variant", "expected_success"),
    [
        ("complete", True),
        ("missing_execution", False),
        ("exchange_mismatch", False),
        ("filled", False),
        ("unconverged", False),
        ("unapplied", False),
        ("unstable", False),
    ],
)
def test_guarded_cleanup_accounts_stale_quantity_only_from_exact_cancel_proof(
    fresh_runtime_schema,
    monkeypatch,
    proof_variant,
    expected_success,
) -> None:
    db = PostgresDB()
    from database import order as order_db
    monkeypatch.setattr(order_db, "DB_CLIENT", db)
    initialize_database_schema()
    try:
        stealth_order_id, placement_client_order_id = (
            _seed_identity_free_cancelled_quantity(db)
        )
        if proof_variant == "missing_execution":
            db.execute_update(
                "DELETE FROM order_execution_state "
                "WHERE client_order_id = %s",
                (placement_client_order_id,),
            )
        elif proof_variant == "exchange_mismatch":
            db.execute_update(
                "UPDATE order_execution_state SET exchange_order_id = %s "
                "WHERE client_order_id = %s",
                (str(uuid.uuid4()), placement_client_order_id),
            )
        elif proof_variant == "filled":
            db.execute_update(
                "UPDATE order_execution_state "
                "SET rest_filled_size = 0.25, rest_fill_count = 1 "
                "WHERE client_order_id = %s",
                (placement_client_order_id,),
            )
        elif proof_variant == "unconverged":
            db.execute_update(
                "UPDATE order_execution_state "
                "SET sync_status = %s, stable_pass_count = 1 "
                "WHERE client_order_id = %s",
                (
                    ExecutionSyncStatus.STABILIZING.value,
                    placement_client_order_id,
                ),
            )
        elif proof_variant == "unapplied":
            db.execute_update(
                "UPDATE order_execution_state SET effect_status = %s "
                "WHERE client_order_id = %s",
                (
                    ExecutionEffectStatus.PENDING.value,
                    placement_client_order_id,
                ),
            )
        elif proof_variant == "unstable":
            db.execute_update(
                "UPDATE order_execution_state SET stable_pass_count = 1 "
                "WHERE client_order_id = %s",
                (placement_client_order_id,),
            )

        result = clear_all_stealth_orders(db_client=db)

        assert result["success"] is expected_success
        remaining = db.execute_query(
            "SELECT COUNT(*) AS count FROM stealth_orders "
            "WHERE stealth_order_id = %s",
            (stealth_order_id,),
        )
        assert remaining == [{"count": 0 if expected_success else 1}]
        if expected_success:
            assert result["rows_deleted"] == 1
            assert db.execute_query(
                "SELECT status FROM stealth_placement_attempts "
                "WHERE placement_client_order_id = %s",
                (placement_client_order_id,),
            ) == [{"status": StealthPlacementAttemptStatus.ACCEPTED.value}]
            assert db.execute_query(
                "SELECT rest_status FROM order_execution_state "
                "WHERE client_order_id = %s",
                (placement_client_order_id,),
            ) == [{"rest_status": OrderStatus.CANCELLED.value}]
        else:
            assert result["blocked"] is True
            assert result["rows_deleted"] == 0
            assert result["exchange_cancel_pending"] is True
    finally:
        db.disconnect()


def test_canonical_state_and_lifecycle_batch_commit_in_order(
    fresh_runtime_schema,
    monkeypatch,
) -> None:
    db = PostgresDB()
    from database import order as order_db
    monkeypatch.setattr(order_db, "DB_CLIENT", db)
    initialize_database_schema()
    stealth_order_id = str(uuid.uuid4())
    try:
        _seed_stealth_placement_root(db, stealth_order_id)
        db.execute_update(
            """
            UPDATE stealth_orders
               SET status = 'REVEALED', revealed_size = 1,
                   remaining_size = 0
             WHERE stealth_order_id = %s
            """,
            (stealth_order_id,),
        )
        persistence = DatabaseOrderPersistenceAdapter(db)
        fill_transition = _state_transition(
            stealth_order_id,
            event=StealthLifecycleEvent.FILL_RECEIVED,
            status_from=StealthOrderStatus.REVEALED,
            status_to=StealthOrderStatus.REVEALED,
            context_overrides={
                "size": Decimal("1"),
                "revealed_size": Decimal("1"),
                "remaining_size": Decimal("0"),
                "executed_size": Decimal("1"),
            },
        )
        terminal_transition = _state_transition(
            stealth_order_id,
            event=StealthLifecycleEvent.EXECUTED,
            status_from=StealthOrderStatus.REVEALED,
            status_to=StealthOrderStatus.EXECUTED,
            context_overrides={
                "size": Decimal("0"),
                "revealed_size": Decimal("0"),
                "remaining_size": Decimal("0"),
                "executed_size": Decimal("1"),
            },
        )

        assert persistence.commit_stealth_order_state(
            _canonical_state(
                stealth_order_id,
                StealthOrderStatus.EXECUTED,
                revealed_size=Decimal("0"),
                remaining_size=Decimal("0"),
                executed_size=Decimal("1"),
            ),
            expected_status=StealthOrderStatus.REVEALED,
            transitions=(fill_transition, terminal_transition),
        ) is True

        assert db.execute_query(
            "SELECT status, executed_size FROM stealth_orders "
            "WHERE stealth_order_id = %s",
            (stealth_order_id,),
        ) == [{"status": "EXECUTED", "executed_size": Decimal("1")}]
        assert db.execute_query(
            """
            SELECT lifecycle_event
              FROM stealth_lifecycle_outbox
             WHERE client_order_id = %s
             ORDER BY outbox_id
            """,
            (stealth_order_id,),
        ) == [
            {"lifecycle_event": StealthLifecycleEvent.FILL_RECEIVED.value},
            {"lifecycle_event": StealthLifecycleEvent.EXECUTED.value},
        ]
    finally:
        db.disconnect()


def test_lifecycle_insert_failure_rolls_back_canonical_state(
    fresh_runtime_schema,
    monkeypatch,
) -> None:
    db = PostgresDB()
    from database import order as order_db
    monkeypatch.setattr(order_db, "DB_CLIENT", db)
    initialize_database_schema()
    stealth_order_id = str(uuid.uuid4())
    duplicate_event_id = str(uuid.uuid4())
    transition = _state_transition(
        stealth_order_id,
        event=StealthLifecycleEvent.CANCELLED,
        status_from=StealthOrderStatus.TRIGGERED,
        status_to=StealthOrderStatus.CANCELLED,
        event_id=duplicate_event_id,
    )
    try:
        _seed_stealth_placement_root(db, stealth_order_id)
        with db.get_cursor() as cursor:
            _insert_stealth_lifecycle_outbox_with_cursor(
                cursor,
                transition,
            )
        persistence = DatabaseOrderPersistenceAdapter(db)

        with pytest.raises(Exception):
            persistence.commit_stealth_order_state(
                _canonical_state(
                    stealth_order_id,
                    StealthOrderStatus.CANCELLED,
                ),
                expected_status=StealthOrderStatus.TRIGGERED,
                transitions=(transition,),
            )

        assert db.execute_query(
            "SELECT status FROM stealth_orders WHERE stealth_order_id = %s",
            (stealth_order_id,),
        ) == [{"status": StealthOrderStatus.TRIGGERED.value}]
        assert db.execute_query(
            "SELECT COUNT(*) AS count FROM stealth_lifecycle_outbox "
            "WHERE event_id = %s::uuid",
            (duplicate_event_id,),
        ) == [{"count": 1}]
    finally:
        db.disconnect()


def test_placement_block_deduplicates_by_canonical_failure_reason(
    fresh_runtime_schema,
    monkeypatch,
) -> None:
    db = PostgresDB()
    from database import order as order_db
    monkeypatch.setattr(order_db, "DB_CLIENT", db)
    initialize_database_schema()
    stealth_order_id = str(uuid.uuid4())
    try:
        _seed_stealth_placement_root(db, stealth_order_id)
        persistence = DatabaseOrderPersistenceAdapter(db)

        def blocked(reason: str) -> StealthLifecycleTransition:
            return _state_transition(
                stealth_order_id,
                event=StealthLifecycleEvent.PLACEMENT_BLOCKED,
                status_from=StealthOrderStatus.TRIGGERED,
                status_to=StealthOrderStatus.TRIGGERED,
                failure_reason=reason,
                context_overrides={"failure_reason": reason},
            )

        assert persistence.record_stealth_placement_block(
            blocked("fee floor")
        ) is True
        assert persistence.record_stealth_placement_block(
            blocked("fee floor")
        ) is False
        assert persistence.record_stealth_placement_block(
            blocked("price increment")
        ) is True

        assert db.execute_query(
            "SELECT failure_reason FROM stealth_orders "
            "WHERE stealth_order_id = %s",
            (stealth_order_id,),
        ) == [{"failure_reason": "price increment"}]
        assert db.execute_query(
            """
            SELECT failure_reason
              FROM stealth_lifecycle_outbox
             WHERE client_order_id = %s
             ORDER BY outbox_id
            """,
            (stealth_order_id,),
        ) == [
            {"failure_reason": "fee floor"},
            {"failure_reason": "price increment"},
        ]
    finally:
        db.disconnect()


def test_lifecycle_outbox_delivery_is_idempotent_and_guards_cleanup(
    fresh_runtime_schema,
    monkeypatch,
) -> None:
    db = PostgresDB()
    from database import order as order_db
    monkeypatch.setattr(order_db, "DB_CLIENT", db)
    initialize_database_schema()
    stealth_order_id = str(uuid.uuid4())
    event_id = str(uuid.uuid4())
    transition = StealthLifecycleTransition(
        event_id=event_id,
        client_order_id=stealth_order_id,
        root_client_order_id=stealth_order_id,
        event=StealthLifecycleEvent.CANCELLED,
        status_from=StealthOrderStatus.TRIGGERED,
        status_to=StealthOrderStatus.CANCELLED,
        occurred_at=datetime.now(timezone.utc),
        context={"source": "regression"},
        contract_version=2,
    )
    try:
        _seed_stealth_placement_root(db, stealth_order_id)
        with db.get_cursor() as cursor:
            outbox_id = _insert_stealth_lifecycle_outbox_with_cursor(
                cursor,
                transition,
            )

        with pytest.raises(Exception):
            with db.get_cursor() as cursor:
                _insert_stealth_lifecycle_outbox_with_cursor(
                    cursor,
                    transition,
                )

        stored = db.execute_query(
            """
            SELECT outbox_id, event_id::text AS event_id,
                   lifecycle_event, status_from, status_to, context_json
              FROM stealth_lifecycle_outbox
             WHERE client_order_id = %s
            """,
            (stealth_order_id,),
        )
        assert stored == [{
            "outbox_id": outbox_id,
            "event_id": event_id,
            "lifecycle_event": StealthLifecycleEvent.CANCELLED.value,
            "status_from": StealthOrderStatus.TRIGGERED.value,
            "status_to": StealthOrderStatus.CANCELLED.value,
            "context_json": {"source": "regression"},
        }]

        db.execute_update(
            "UPDATE stealth_orders SET status = 'CANCELLED' "
            "WHERE stealth_order_id = %s",
            (stealth_order_id,),
        )
        result = clear_all_stealth_orders(db_client=db)

        assert result["success"] is False
        assert result["blocked"] is True
        assert result["pending_lifecycle_rows"] == 1

        persistence = DatabaseOrderPersistenceAdapter(db)
        delivery_now = datetime.now(timezone.utc)
        claimed = persistence.claim_stealth_lifecycle_outbox(
            lease_owner="regression-worker",
            now=delivery_now,
            limit=10,
            lease_seconds=30,
        )
        assert [record.outbox_id for record in claimed] == [outbox_id]
        assert claimed[0].attempt_count == 1
        assert persistence.deliver_stealth_lifecycle_outbox(
            outbox_id=outbox_id,
            event_id=event_id,
            lease_owner="regression-worker",
            now=delivery_now,
        ) is True

        # Simulate retry after an acknowledgement ambiguity. Projection
        # identities make all three inserts and the latest marker idempotent.
        db.execute_update(
            """
            UPDATE stealth_lifecycle_outbox
               SET delivery_status = 'LEASED',
                   lease_owner = 'regression-worker',
                   lease_expires_at = %s
             WHERE outbox_id = %s
            """,
            (delivery_now + timedelta(seconds=30), outbox_id),
        )
        assert persistence.deliver_stealth_lifecycle_outbox(
            outbox_id=outbox_id,
            event_id=event_id,
            lease_owner="regression-worker",
            now=delivery_now,
        ) is True
        assert db.execute_query(
            "SELECT COUNT(*) AS count FROM order_event_stream "
            "WHERE event_id = %s::uuid",
            (event_id,),
        ) == [{"count": 1}]
        assert db.execute_query(
            "SELECT COUNT(*) AS count FROM stealth_order_lifecycle_history "
            "WHERE event_id = %s::uuid",
            (event_id,),
        ) == [{"count": 1}]
        assert db.execute_query(
            """
            SELECT last_lifecycle_event_id::text AS event_id,
                   last_lifecycle_outbox_id,
                   failure_reason,
                   last_lifecycle_failure_reason
              FROM stealth_orders
             WHERE stealth_order_id = %s
            """,
            (stealth_order_id,),
        ) == [{
            "event_id": event_id,
            "last_lifecycle_outbox_id": outbox_id,
            "failure_reason": None,
            "last_lifecycle_failure_reason": None,
        }]

        result = clear_all_stealth_orders(db_client=db)
        assert result["success"] is True
        assert db.execute_query(
            "SELECT event_id::text AS event_id, delivery_status "
            "FROM stealth_lifecycle_outbox"
        ) == [{"event_id": event_id, "delivery_status": "DELIVERED"}]
    finally:
        db.disconnect()


def test_v3_delivery_uses_event_time_context_and_survives_cleanup(
    fresh_runtime_schema,
    monkeypatch,
) -> None:
    db = PostgresDB()
    from database import order as order_db
    monkeypatch.setattr(order_db, "DB_CLIENT", db)
    initialize_database_schema()
    stealth_order_id = str(uuid.uuid4())
    event_id = str(uuid.uuid4())
    event_time = datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)
    condition_time = datetime(2026, 11, 30, 14, 59, tzinfo=timezone.utc)
    transition = _state_transition(
        stealth_order_id,
        event=StealthLifecycleEvent.CONDITION_MET,
        status_from=StealthOrderStatus.PENDING,
        status_to=StealthOrderStatus.TRIGGERED,
        event_id=event_id,
        context_overrides={
            "product_id": "EVENT-USDC",
            "side": "SELL",
            "size": Decimal("0.25"),
            "total_size": Decimal("2"),
            "revealed_size": Decimal("0.25"),
            "remaining_size": Decimal("1.75"),
            "executed_size": Decimal("0.5"),
            "limit_price": Decimal("123.45"),
            "reveal_condition": {
                "type": "price_threshold",
                "price_threshold": Decimal("124"),
            },
            "condition_first_met_at": condition_time,
            "condition_confirmed_at": event_time,
            "market_price": Decimal("123.50"),
            "market_bid": Decimal("123.40"),
            "market_ask": Decimal("123.60"),
            "market_spread": Decimal("0.20"),
            "market_volume_1m": Decimal("42"),
            "market_source": "event-snapshot",
        },
    )
    try:
        _seed_stealth_placement_root(db, stealth_order_id)
        with db.get_cursor() as cursor:
            _insert_stealth_lifecycle_outbox_with_cursor(
                cursor,
                transition,
            )
        db.execute_update(
            """
            UPDATE stealth_orders
               SET product_id = 'LATER-USDC', side = 'BUY',
                   total_size = 99, revealed_size = 88,
                   remaining_size = 77, executed_size = 66,
                   limit_price = 999,
                   condition_first_met_at = %s
             WHERE stealth_order_id = %s
            """,
            (event_time + timedelta(days=1), stealth_order_id),
        )

        persistence = DatabaseOrderPersistenceAdapter(db)
        delivery_now = datetime.now(timezone.utc)
        claimed = persistence.claim_stealth_lifecycle_outbox(
            lease_owner="event-time-worker",
            now=delivery_now,
            limit=1,
            lease_seconds=30,
        )
        assert [record.transition.event_id for record in claimed] == [event_id]
        assert persistence.deliver_stealth_lifecycle_outbox(
            outbox_id=claimed[0].outbox_id,
            event_id=event_id,
            lease_owner="event-time-worker",
            now=delivery_now,
        ) is True

        assert db.execute_query(
            """
            SELECT product_id, side, price, size,
                   cumulative_filled_size, leaves_size
              FROM order_event_stream
             WHERE event_id = %s::uuid
            """,
            (event_id,),
        ) == [{
            "product_id": "EVENT-USDC",
            "side": "SELL",
            "price": Decimal("123.45"),
            "size": Decimal("0.25"),
            "cumulative_filled_size": Decimal("0.5"),
            "leaves_size": Decimal("1.75"),
        }]
        assert db.execute_query(
            """
            SELECT product_id, side, size, total_size, limit_price
              FROM stealth_order_lifecycle_history
             WHERE event_id = %s::uuid
            """,
            (event_id,),
        ) == [{
            "product_id": "EVENT-USDC",
            "side": "SELL",
            "size": Decimal("0.25"),
            "total_size": Decimal("2"),
            "limit_price": Decimal("123.45"),
        }]
        assert db.execute_query(
            """
            SELECT revealed_size, remaining_size, executed_size,
                   condition_first_met_at, market_price,
                   market_bid, market_ask, market_spread, market_volume_1m
              FROM stealth_order_snapshots
             WHERE event_id = %s::uuid
            """,
            (event_id,),
        ) == [{
            "revealed_size": Decimal("0.25"),
            "remaining_size": Decimal("1.75"),
            "executed_size": Decimal("0.5"),
            "condition_first_met_at": condition_time.replace(tzinfo=None),
            "market_price": Decimal("123.50"),
            "market_bid": Decimal("123.40"),
            "market_ask": Decimal("123.60"),
            "market_spread": Decimal("0.20"),
            "market_volume_1m": Decimal("42"),
        }]

        cancelled_event_id = str(uuid.uuid4())
        cancelled_transition = _state_transition(
            stealth_order_id,
            event=StealthLifecycleEvent.CANCELLED,
            status_from=StealthOrderStatus.TRIGGERED,
            status_to=StealthOrderStatus.CANCELLED,
            event_id=cancelled_event_id,
        )
        assert persistence.commit_stealth_order_state(
            _canonical_state(
                stealth_order_id,
                StealthOrderStatus.CANCELLED,
            ),
            expected_status=StealthOrderStatus.TRIGGERED,
            transitions=(cancelled_transition,),
        ) is True
        cleanup_delivery_now = datetime.now(timezone.utc) + timedelta(seconds=1)
        cleanup_claim = persistence.claim_stealth_lifecycle_outbox(
            lease_owner="cleanup-retention-worker",
            now=cleanup_delivery_now,
            limit=1,
            lease_seconds=30,
        )
        assert [
            record.transition.event_id for record in cleanup_claim
        ] == [cancelled_event_id]
        assert persistence.deliver_stealth_lifecycle_outbox(
            outbox_id=cleanup_claim[0].outbox_id,
            event_id=cancelled_event_id,
            lease_owner="cleanup-retention-worker",
            now=cleanup_delivery_now,
        ) is True
        db.execute_update(
            """
            INSERT INTO stealth_order_reveal_history (
                stealth_order_id, reveal_number, revealed_size
            ) VALUES (%s, 1, 0.25)
            """,
            (stealth_order_id,),
        )

        cleanup_result = clear_all_stealth_orders(db_client=db)

        assert cleanup_result["success"] is True
        assert "lifecycle audit evidence retained" in cleanup_result["message"]
        assert db.execute_query(
            "SELECT COUNT(*) AS count FROM stealth_orders"
        ) == [{"count": 0}]
        assert db.execute_query(
            "SELECT event_id::text AS event_id "
            "FROM stealth_order_lifecycle_history ORDER BY outbox_id, id"
        ) == [
            {"event_id": event_id},
            {"event_id": cancelled_event_id},
        ]
        assert db.execute_query(
            "SELECT event_id::text AS event_id FROM stealth_order_snapshots"
        ) == [{"event_id": event_id}]
        assert db.execute_query(
            "SELECT event_id::text AS event_id FROM order_event_stream "
            "WHERE event_id = ANY(%s::uuid[]) ORDER BY id",
            ([event_id, cancelled_event_id],),
        ) == [
            {"event_id": event_id},
            {"event_id": cancelled_event_id},
        ]
        assert db.execute_query(
            "SELECT event_id::text AS event_id, delivery_status "
            "FROM stealth_lifecycle_outbox ORDER BY outbox_id"
        ) == [
            {"event_id": event_id, "delivery_status": "DELIVERED"},
            {
                "event_id": cancelled_event_id,
                "delivery_status": "DELIVERED",
            },
        ]
        assert db.execute_query(
            "SELECT COUNT(*) AS count FROM stealth_order_reveal_history"
        ) == [{"count": 0}]
    finally:
        db.disconnect()


def test_lifecycle_delivery_preserves_lane_order_and_exact_requeue(
    fresh_runtime_schema,
    monkeypatch,
) -> None:
    db = PostgresDB()
    from database import order as order_db
    monkeypatch.setattr(order_db, "DB_CLIENT", db)
    initialize_database_schema()
    stealth_order_id = str(uuid.uuid4())
    first_event_id = str(uuid.uuid4())
    second_event_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    try:
        _seed_stealth_placement_root(db, stealth_order_id)
        transitions = (
            StealthLifecycleTransition(
                event_id=first_event_id,
                client_order_id=stealth_order_id,
                root_client_order_id=stealth_order_id,
                event=StealthLifecycleEvent.CONDITION_WATCHING,
                status_from=StealthOrderStatus.HIDDEN,
                status_to=StealthOrderStatus.PENDING,
                occurred_at=now,
                contract_version=2,
            ),
            StealthLifecycleTransition(
                event_id=second_event_id,
                client_order_id=stealth_order_id,
                root_client_order_id=stealth_order_id,
                event=StealthLifecycleEvent.CONDITION_MET,
                status_from=StealthOrderStatus.PENDING,
                status_to=StealthOrderStatus.TRIGGERED,
                occurred_at=now + timedelta(milliseconds=1),
                contract_version=2,
            ),
        )
        with db.get_cursor() as cursor:
            for transition in transitions:
                _insert_stealth_lifecycle_outbox_with_cursor(
                    cursor,
                    transition,
                )

        persistence = DatabaseOrderPersistenceAdapter(db)
        claimed = persistence.claim_stealth_lifecycle_outbox(
            lease_owner="lane-worker",
            now=now + timedelta(seconds=1),
            limit=10,
            lease_seconds=30,
        )
        assert [
            record.transition.event_id for record in claimed
        ] == [first_event_id]
        status = persistence.mark_stealth_lifecycle_delivery_failed(
            outbox_id=claimed[0].outbox_id,
            event_id=first_event_id,
            lease_owner="lane-worker",
            error="projection defect",
            now=now + timedelta(seconds=1),
            next_attempt_at=now + timedelta(seconds=2),
            max_attempts=1,
        )
        assert status.value == "QUARANTINED"
        assert persistence.claim_stealth_lifecycle_outbox(
            lease_owner="lane-worker",
            now=now + timedelta(seconds=3),
            limit=10,
            lease_seconds=30,
        ) == []

        requeued = persistence.requeue_stealth_lifecycle_outbox(
            first_event_id,
            now=now + timedelta(seconds=4),
        )
        assert requeued.changed is True
        assert requeued.delivery_status.value == "RETRY"
        replay = persistence.requeue_stealth_lifecycle_outbox(
            first_event_id,
            now=now + timedelta(seconds=4),
        )
        assert replay.changed is False
        assert replay.delivery_status.value == "RETRY"
        reclaimed = persistence.claim_stealth_lifecycle_outbox(
            lease_owner="lane-worker",
            now=now + timedelta(seconds=5),
            limit=10,
            lease_seconds=30,
        )
        assert [
            record.transition.event_id for record in reclaimed
        ] == [first_event_id]
        assert reclaimed[0].attempt_count == 1
    finally:
        db.disconnect()


def test_schema_bootstrap_does_not_import_live_runtime_configuration():
    source = (PROJECT_ROOT / "database" / "order.py").read_text(encoding="utf-8")

    assert "from configuration import DEFAULT_MAX_ORDER_REPLACEMENT" not in source
    assert "from core.constants import DEFAULT_MAX_ORDER_REPLACEMENT" in source

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import database.schema; "
                "assert 'configuration' not in sys.modules"
            ),
        ],
        cwd=PROJECT_ROOT,
        env=os.environ.copy(),
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_runtime_database_bootstrap_requires_explicit_environment():
    environment = os.environ.copy()
    for variable_name in RUNTIME_DATABASE_VARIABLES:
        environment.pop(variable_name, None)

    result = subprocess.run(
        [str(RUNTIME_BOOTSTRAP_SCRIPT)],
        cwd=PROJECT_ROOT,
        env=environment,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )

    assert result.returncode != 0
    assert (
        "COINBASE_DB_HOST must be set explicitly and cannot be empty"
        in result.stderr
    )


def test_runtime_database_bootstrap_rejects_arguments_before_connect():
    environment = os.environ.copy()
    environment["COINBASE_DB_HOST"] = "invalid.example.test"
    environment["COINBASE_DB_PORT"] = "6543"
    environment["COINBASE_DB_NAME"] = "wrong_confirmation_guard"
    environment["COINBASE_DB_USER"] = "nobody"
    environment["COINBASE_DB_PASSWORD"] = "not-used"

    result = subprocess.run(
        [
            str(RUNTIME_BOOTSTRAP_SCRIPT),
            "--confirm-target",
            "definitely-not-the-configured-target",
        ],
        cwd=PROJECT_ROOT,
        env=environment,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )

    assert result.returncode != 0
    assert "does not accept arguments" in result.stderr
    assert "Connected database identity" not in result.stdout


def test_runtime_database_bootstrap_rejects_unknown_mode_before_connect():
    environment = os.environ.copy()
    environment["COINBASE_DB_HOST"] = "invalid.example.test"
    environment["COINBASE_DB_PORT"] = "6543"
    environment["COINBASE_DB_NAME"] = "wrong_mode_guard"
    environment["COINBASE_DB_USER"] = "nobody"
    environment["COINBASE_DB_PASSWORD"] = "not-used"
    environment["DEPLOYMENT_DATABASE_MODE"] = "reuse"

    result = subprocess.run(
        [str(RUNTIME_BOOTSTRAP_SCRIPT)],
        cwd=PROJECT_ROOT,
        env=environment,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )

    assert result.returncode != 0
    assert (
        "DEPLOYMENT_DATABASE_MODE must be exactly fresh or existing"
        in result.stderr
    )
    assert "Connected database identity" not in result.stdout


def test_runtime_database_bootstrap_verifies_target_and_required_schema(
    fresh_runtime_schema,
):
    environment = os.environ.copy()
    configured_target = (
        f"{environment['COINBASE_DB_HOST']}:"
        f"{environment['COINBASE_DB_PORT']}/"
        f"{environment['COINBASE_DB_NAME']}"
    )

    result = subprocess.run(
        [str(RUNTIME_BOOTSTRAP_SCRIPT)],
        cwd=PROJECT_ROOT,
        env=environment,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert f"Configured runtime database: {configured_target}" in result.stdout
    assert "Connected database identity:" in result.stdout
    assert "Fresh trading-state check:" in result.stdout
    assert "15 required tables verified" in result.stdout
    assert (
        f"Runtime database schema bootstrap complete for {configured_target}."
        in result.stdout
    )


def test_runtime_database_existing_mode_preserves_populated_canonical_state(
    fresh_runtime_schema,
):
    environment = os.environ.copy()
    fresh_result = subprocess.run(
        [str(RUNTIME_BOOTSTRAP_SCRIPT)],
        cwd=PROJECT_ROOT,
        env=environment,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert fresh_result.returncode == 0, fresh_result.stderr

    client_order_id = str(uuid.uuid4())
    runtime_db = PostgresDB()
    try:
        with runtime_db.get_cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO order_parent (
                    client_order_id,
                    product_id,
                    side,
                    size,
                    price,
                    status
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    client_order_id,
                    "BTC-USD",
                    OrderSide.BUY.value,
                    Decimal("1"),
                    Decimal("100"),
                    OrderStatus.PENDING.value,
                ),
            )

        fresh_retry = subprocess.run(
            [str(RUNTIME_BOOTSTRAP_SCRIPT)],
            cwd=PROJECT_ROOT,
            env=environment,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert fresh_retry.returncode != 0
        assert "order_parent=1" in fresh_retry.stderr

        existing_environment = {
            **environment,
            "DEPLOYMENT_DATABASE_MODE": "existing",
        }
        existing_result = subprocess.run(
            [str(RUNTIME_BOOTSTRAP_SCRIPT)],
            cwd=PROJECT_ROOT,
            env=existing_environment,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert existing_result.returncode == 0, existing_result.stderr
        assert "mode=existing" in existing_result.stdout
        assert "Existing trading-state check:" in existing_result.stdout
        assert (
            "Existing trading-state preservation check: "
            "15 required table(s), 1 total row(s) unchanged"
            in existing_result.stdout
        )
        rows = runtime_db.execute_query(
            """
            SELECT client_order_id, product_id, side, size, price, status
              FROM order_parent
             WHERE client_order_id = %s
            """,
            (client_order_id,),
        )
    finally:
        runtime_db.disconnect()

    assert rows == [
        {
            "client_order_id": client_order_id,
            "product_id": "BTC-USD",
            "side": OrderSide.BUY.value,
            "size": Decimal("1"),
            "price": Decimal("100"),
            "status": OrderStatus.PENDING.value,
        }
    ]


def test_fresh_runtime_verifier_allows_empty_runtime_and_telemetry_tables(
    fresh_runtime_schema,
):
    runtime_db = PostgresDB()
    try:
        with runtime_db.get_cursor() as cursor:
            for table_name in (*REQUIRED_TABLES, *ALLOWED_DEPLOYMENT_TABLES):
                cursor.execute(
                    sql.SQL("CREATE TABLE {} (id INTEGER)").format(
                        sql.Identifier(table_name)
                    )
                )
            for table_name in ALLOWED_DEPLOYMENT_TABLES:
                cursor.execute(
                    sql.SQL("INSERT INTO {} (id) VALUES (1)").format(
                        sql.Identifier(table_name)
                    )
                )

        counts = verify_fresh_runtime_database(runtime_db)
    finally:
        runtime_db.disconnect()

    assert set(counts) == set(REQUIRED_TABLES)
    assert set(ALLOWED_DEPLOYMENT_TABLES) == {
        "market_candle_1m",
        "market_tick",
    }
    assert all(row_count == 0 for row_count in counts.values())


def test_fresh_runtime_verifier_rejects_existing_trading_state(
    fresh_runtime_schema,
):
    runtime_db = PostgresDB()
    try:
        with runtime_db.get_cursor() as cursor:
            cursor.execute("CREATE TABLE order_parent (id INTEGER)")
            cursor.execute("INSERT INTO order_parent (id) VALUES (1)")

        with pytest.raises(RuntimeError, match="order_parent=1"):
            verify_fresh_runtime_database(runtime_db)
    finally:
        runtime_db.disconnect()


def test_fresh_runtime_verifier_rejects_unknown_public_table(
    fresh_runtime_schema,
):
    runtime_db = PostgresDB()
    table_name = f"deployment_unknown_{uuid.uuid4().hex}"

    try:
        with runtime_db.get_cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE TABLE {} (id INTEGER)").format(
                    sql.Identifier(table_name)
                )
            )

        with pytest.raises(RuntimeError, match="unsupported public tables"):
            verify_fresh_runtime_database(runtime_db)
    finally:
        runtime_db.disconnect()


def test_existing_runtime_verifier_requires_complete_populated_schema(
    fresh_runtime_schema,
):
    runtime_db = PostgresDB()
    try:
        with runtime_db.get_cursor() as cursor:
            cursor.execute("CREATE TABLE order_parent (id INTEGER)")
            cursor.execute("INSERT INTO order_parent (id) VALUES (1)")

        with pytest.raises(RuntimeError, match="missing required tables"):
            verify_existing_runtime_database(runtime_db)
    finally:
        runtime_db.disconnect()


def test_existing_runtime_verifier_rejects_empty_canonical_schema(
    fresh_runtime_schema,
):
    environment = {
        **os.environ,
        "DEPLOYMENT_DATABASE_MODE": "existing",
    }
    fresh_result = subprocess.run(
        [str(RUNTIME_BOOTSTRAP_SCRIPT)],
        cwd=PROJECT_ROOT,
        env=os.environ.copy(),
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert fresh_result.returncode == 0, fresh_result.stderr

    existing_result = subprocess.run(
        [str(RUNTIME_BOOTSTRAP_SCRIPT)],
        cwd=PROJECT_ROOT,
        env=environment,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )

    assert existing_result.returncode != 0
    assert "contains no trading state" in existing_result.stderr


def test_guarded_execution_status_update_keeps_exact_and_logical_truth():
    initialize_database_schema()
    db = PostgresDB()
    root = str(uuid.uuid4())
    logical_child = str(uuid.uuid4())
    placement = str(uuid.uuid4())
    rows = (
        (root, None, root),
        (logical_child, root, logical_child),
        (placement, root, logical_child),
    )

    try:
        for client_order_id, parent_order_id, owner_id in rows:
            db.execute_query(
                """
                INSERT INTO order_parent (
                    client_order_id,
                    product_id,
                    side,
                    size,
                    price,
                    status,
                    target_movement,
                    target_movement_type,
                    parent_order_id,
                    execution_owner_client_order_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    client_order_id,
                    "BTC-USDC",
                    OrderSide.BUY.value,
                    1,
                    100,
                    OrderStatus.PENDING.value,
                    1,
                    TargetMovementType.PERCENTAGE.value,
                    parent_order_id,
                    owner_id,
                ),
            )

        projected = update_order_parent_execution_statuses(
            placement,
            OrderStatus.OPEN.value,
            expected_execution_owner_client_order_id=logical_child,
        )
        assert projected["placement_updated"] is True
        assert projected["execution_owner_valid"] is True
        assert projected["execution_owner_updated"] is True

        statuses = {
            row["client_order_id"]: row["status"]
            for row in db.execute_query(
                """
                SELECT client_order_id, status
                  FROM order_parent
                 WHERE client_order_id = ANY(%s)
                """,
                ([root, logical_child, placement],),
            )
        }
        assert statuses == {
            root: OrderStatus.PENDING.value,
            logical_child: OrderStatus.OPEN.value,
            placement: OrderStatus.OPEN.value,
        }

        conflicted = update_order_parent_execution_statuses(
            placement,
            OrderStatus.CANCELLED.value,
            expected_execution_owner_client_order_id=root,
        )
        assert conflicted["placement_updated"] is True
        assert conflicted["execution_owner_conflict"] is True
        assert conflicted["execution_owner_valid"] is False
        assert conflicted["execution_owner_updated"] is False

        statuses = {
            row["client_order_id"]: row["status"]
            for row in db.execute_query(
                """
                SELECT client_order_id, status
                  FROM order_parent
                 WHERE client_order_id = ANY(%s)
                """,
                ([root, logical_child, placement],),
            )
        }
        assert statuses == {
            root: OrderStatus.PENDING.value,
            logical_child: OrderStatus.OPEN.value,
            placement: OrderStatus.CANCELLED.value,
        }

        rearmed = update_order_parent_execution_statuses(
            placement,
            OrderStatus.CANCELLED.value,
            logical_status=OrderStatus.PENDING.value,
            expected_execution_owner_client_order_id=logical_child,
        )
        assert rearmed["placement_updated"] is True
        assert rearmed["execution_owner_updated"] is True
        statuses = {
            row["client_order_id"]: row["status"]
            for row in db.execute_query(
                """
                SELECT client_order_id, status
                  FROM order_parent
                 WHERE client_order_id = ANY(%s)
                """,
                ([root, logical_child, placement],),
            )
        }
        assert statuses == {
            root: OrderStatus.PENDING.value,
            logical_child: OrderStatus.PENDING.value,
            placement: OrderStatus.CANCELLED.value,
        }
    finally:
        db.execute_update(
            "DELETE FROM order_parent WHERE client_order_id = ANY(%s)",
            ([placement, logical_child, root],),
        )
