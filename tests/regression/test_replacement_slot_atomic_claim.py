"""Regression coverage for durable terminal follow-up origination.

The database transaction, not process-local reservation state, owns replay,
replacement-cap admission, child creation, lineage, and root-count mutation.
"""

from __future__ import annotations

import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from psycopg2.errors import UniqueViolation

from core.enums import (
    FollowUpKind,
    OrderStatus,
    StealthLifecycleEvent,
    StealthOrderStatus,
    TerminalFollowUpDecision,
)
from core.models import (
    StealthLifecycleTransition,
    TerminalFollowUpChildIntent,
    TerminalFollowUpOrigin,
)
from database import order as order_db
from database.database import PostgresDB
from database.execution_persistence import DatabaseOrderPersistenceAdapter


def _uuid() -> str:
    return str(uuid.uuid4())


def _insert_parent(
    db: PostgresDB,
    client_order_id: str,
    *,
    status: str,
    root_client_order_id: str | None,
    execution_owner_client_order_id: str,
    max_replacements: int = 0,
    current_replacements: int = 0,
) -> None:
    inserted = order_db.insert_order_parent(
        client_order_id=client_order_id,
        product_id="BTC-USDC",
        side="BUY",
        size=1.0,
        price=100.0,
        target_movement=0.01,
        target_movement_type="P",
        max_order_replacement=max_replacements,
        current_order_replacement=current_replacements,
        status=status,
        parent_order_id=root_client_order_id,
        execution_owner_client_order_id=execution_owner_client_order_id,
        reject_existing=True,
        db_client=db,
    )
    assert inserted is not None


def _setup_strategy(
    db: PostgresDB,
    *,
    source_statuses: tuple[str, ...],
    max_replacements: int,
    current_replacements: int = 0,
) -> tuple[str, str, tuple[str, ...]]:
    root_client_order_id = _uuid()
    source_stealth_order_id = root_client_order_id
    source_client_order_ids = tuple(_uuid() for _ in source_statuses)

    _insert_parent(
        db,
        root_client_order_id,
        status=OrderStatus.PENDING.value,
        root_client_order_id=None,
        execution_owner_client_order_id=source_stealth_order_id,
        max_replacements=max_replacements,
        current_replacements=current_replacements,
    )
    assert order_db.insert_stealth_order(
        stealth_order_id=source_stealth_order_id,
        product_id="BTC-USDC",
        side="BUY",
        total_size=1.0,
        remaining_size=0.0,
        limit_price=100.0,
        status=StealthOrderStatus.EXECUTED.value,
        reveal_condition_type="time_delay",
        reveal_condition_json=json.dumps(
            {"type": "time_delay", "delay_seconds": 0}
        ),
        reveal_pricing_policy="configured_limit",
        follow_up_reveal_direction="opposite",
        sizing_strategy_json=json.dumps({"strategy": "single"}),
        reason="terminal_follow_up_regression_source",
        notes="terminal follow-up regression source",
        parent_order_id=None,
        anchor_repricing_policy_json="{}",
        anchor_repricing_state_json="{}",
        failure_reason=None,
        db_client=db,
    )

    for source_client_order_id, status in zip(
        source_client_order_ids,
        source_statuses,
        strict=True,
    ):
        _insert_parent(
            db,
            source_client_order_id,
            status=status,
            root_client_order_id=root_client_order_id,
            execution_owner_client_order_id=source_stealth_order_id,
        )

    return (
        root_client_order_id,
        source_stealth_order_id,
        source_client_order_ids,
    )


def _origin(
    *,
    source_client_order_id: str,
    source_stealth_order_id: str,
    root_client_order_id: str,
    kind: FollowUpKind,
) -> TerminalFollowUpOrigin:
    return TerminalFollowUpOrigin(
        source_client_order_id=source_client_order_id,
        follow_up_kind=kind,
        source_exchange_order_id=f"exchange-{source_client_order_id}",
        source_stealth_order_id=source_stealth_order_id,
        root_client_order_id=root_client_order_id,
    )


def _child(
    child_client_order_id: str,
    root_client_order_id: str,
) -> TerminalFollowUpChildIntent:
    return TerminalFollowUpChildIntent(
        child_client_order_id=child_client_order_id,
        product_id="BTC-USDC",
        side="SELL",
        total_size=1.0,
        remaining_size=1.0,
        limit_price=101.0,
        reveal_condition_type="time_delay",
        reveal_condition_json=json.dumps(
            {"type": "time_delay", "delay_seconds": 0}
        ),
        reveal_pricing_policy="configured_limit",
        follow_up_reveal_direction="same",
        sizing_strategy_json=json.dumps({"strategy": "single"}),
        reason="terminal_follow_up_regression_child",
        notes="terminal follow-up regression child",
        parent_order_id=root_client_order_id,
        anchor_repricing_policy_json="{}",
        anchor_repricing_state_json="{}",
        target_movement=0.01,
        target_movement_type="P",
    )


def _created_transition(
    child: TerminalFollowUpChildIntent,
) -> StealthLifecycleTransition:
    return StealthLifecycleTransition(
        event_id=_uuid(),
        client_order_id=child.child_client_order_id,
        root_client_order_id=child.parent_order_id,
        event=StealthLifecycleEvent.CREATED,
        status_from=None,
        status_to=StealthOrderStatus.HIDDEN,
        occurred_at=datetime.now(timezone.utc),
        context={
            "product_id": child.product_id,
            "side": child.side,
            "status": StealthOrderStatus.HIDDEN.value,
            "size": 0.0,
            "total_size": child.total_size,
            "revealed_size": 0.0,
            "remaining_size": child.remaining_size,
            "executed_size": 0.0,
            "limit_price": child.limit_price,
            "reveal_condition": json.loads(child.reveal_condition_json),
            "condition_first_met_at": None,
            "condition_confirmed_at": None,
            "market_price": None,
            "market_bid": None,
            "market_ask": None,
            "market_spread": None,
            "market_volume_1m": None,
            "market_source": None,
        },
    )


def _cleanup_strategy(db: PostgresDB, root_client_order_id: str) -> None:
    db.execute_update(
        "DELETE FROM stealth_lifecycle_outbox "
        "WHERE root_client_order_id = %s",
        (root_client_order_id,),
    )
    db.execute_update(
        "DELETE FROM terminal_follow_up_decisions "
        "WHERE root_client_order_id = %s",
        (root_client_order_id,),
    )
    db.execute_update(
        "DELETE FROM order_parent "
        "WHERE client_order_id = %s OR parent_order_id = %s",
        (root_client_order_id, root_client_order_id),
    )
    db.execute_update(
        "DELETE FROM stealth_orders "
        "WHERE stealth_order_id = %s::uuid OR parent_order_id = %s::uuid",
        (root_client_order_id, root_client_order_id),
    )


@pytest.mark.regression
def test_cancelled_terminal_creation_replays_the_first_committed_child() -> None:
    db = PostgresDB()
    root, source_stealth, (source,) = _setup_strategy(
        db,
        source_statuses=(OrderStatus.CANCELLED.value,),
        max_replacements=3,
    )
    persistence = DatabaseOrderPersistenceAdapter(db)
    origin = _origin(
        source_client_order_id=source,
        source_stealth_order_id=source_stealth,
        root_client_order_id=root,
        kind=FollowUpKind.CANCELLED,
    )
    first_child = _uuid()
    losing_child = _uuid()

    try:
        first_intent = _child(first_child, root)
        first = persistence.commit_terminal_follow_up_creation(
            origin,
            first_intent,
            _created_transition(first_intent),
        )
        losing_intent = _child(losing_child, root)
        replay = persistence.commit_terminal_follow_up_creation(
            origin,
            losing_intent,
            _created_transition(losing_intent),
        )

        assert first.decision is TerminalFollowUpDecision.CHILD_CREATED
        assert first.follow_up_client_order_id == first_child
        assert first.root_replacement_count == 1
        assert first.replayed is False
        assert replay.follow_up_client_order_id == first_child
        assert replay.root_replacement_count == 1
        assert replay.replayed is True
        assert db.execute_query(
            "SELECT client_order_id FROM order_parent "
            "WHERE client_order_id = ANY(%s)",
            ([first_child, losing_child],),
        ) == [{"client_order_id": first_child}]
    finally:
        _cleanup_strategy(db, root)
        db.disconnect()


@pytest.mark.regression
def test_filled_and_cancelled_decisions_are_independent_for_one_source() -> None:
    db = PostgresDB()
    root, source_stealth, (source,) = _setup_strategy(
        db,
        source_statuses=(OrderStatus.FILLED.value,),
        max_replacements=2,
    )
    persistence = DatabaseOrderPersistenceAdapter(db)
    filled_origin = _origin(
        source_client_order_id=source,
        source_stealth_order_id=source_stealth,
        root_client_order_id=root,
        kind=FollowUpKind.FILLED,
    )
    cancelled_origin = _origin(
        source_client_order_id=source,
        source_stealth_order_id=source_stealth,
        root_client_order_id=root,
        kind=FollowUpKind.CANCELLED,
    )
    filled_child = _uuid()
    cancelled_child = _uuid()

    try:
        filled_intent = _child(filled_child, root)
        filled = persistence.commit_terminal_follow_up_creation(
            filled_origin,
            filled_intent,
            _created_transition(filled_intent),
        )
        db.execute_update(
            "UPDATE order_parent SET status = %s WHERE client_order_id = %s",
            (OrderStatus.CANCELLED.value, source),
        )
        cancelled_intent = _child(cancelled_child, root)
        cancelled = persistence.commit_terminal_follow_up_creation(
            cancelled_origin,
            cancelled_intent,
            _created_transition(cancelled_intent),
        )

        assert filled.follow_up_client_order_id == filled_child
        assert filled.root_replacement_count is None
        assert cancelled.follow_up_client_order_id == cancelled_child
        assert cancelled.root_replacement_count == 1
        decisions = db.execute_query(
            """
            SELECT follow_up_kind, follow_up_client_order_id::text
              FROM terminal_follow_up_decisions
             WHERE source_client_order_id = %s
             ORDER BY follow_up_kind
            """,
            (source,),
        )
        assert decisions == [
            {
                "follow_up_kind": FollowUpKind.CANCELLED.value,
                "follow_up_client_order_id": cancelled_child,
            },
            {
                "follow_up_kind": FollowUpKind.FILLED.value,
                "follow_up_client_order_id": filled_child,
            },
        ]
    finally:
        _cleanup_strategy(db, root)
        db.disconnect()


@pytest.mark.regression
def test_concurrent_cancelled_sources_cannot_overrun_the_root_cap() -> None:
    setup_db = PostgresDB()
    root, source_stealth, sources = _setup_strategy(
        setup_db,
        source_statuses=(
            OrderStatus.CANCELLED.value,
            OrderStatus.CANCELLED.value,
        ),
        max_replacements=1,
    )
    barrier = threading.Barrier(len(sources))

    def commit(source: str):
        worker_db = PostgresDB()
        try:
            persistence = DatabaseOrderPersistenceAdapter(worker_db)
            barrier.wait(timeout=10)
            child = _child(_uuid(), root)
            return persistence.commit_terminal_follow_up_creation(
                _origin(
                    source_client_order_id=source,
                    source_stealth_order_id=source_stealth,
                    root_client_order_id=root,
                    kind=FollowUpKind.CANCELLED,
                ),
                child,
                _created_transition(child),
            )
        finally:
            worker_db.disconnect()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(commit, sources))

        assert {result.decision for result in results} == {
            TerminalFollowUpDecision.CHILD_CREATED,
            TerminalFollowUpDecision.REPLACEMENT_CAP_EXHAUSTED,
        }
        db_count = setup_db.execute_query(
            "SELECT current_order_replacement FROM order_parent "
            "WHERE client_order_id = %s",
            (root,),
        )
        assert db_count[0]["current_order_replacement"] == 1
        assert setup_db.execute_query(
            """
            SELECT count(*) AS child_count
              FROM terminal_follow_up_decisions
             WHERE root_client_order_id = %s
               AND decision = %s
            """,
            (root, TerminalFollowUpDecision.CHILD_CREATED.value),
        )[0]["child_count"] == 1
    finally:
        _cleanup_strategy(setup_db, root)
        setup_db.disconnect()


@pytest.mark.regression
def test_filled_terminal_creation_bypasses_a_full_replacement_cap() -> None:
    db = PostgresDB()
    root, source_stealth, (source,) = _setup_strategy(
        db,
        source_statuses=(OrderStatus.FILLED.value,),
        max_replacements=1,
        current_replacements=1,
    )
    child = _uuid()

    try:
        child_intent = _child(child, root)
        result = DatabaseOrderPersistenceAdapter(
            db
        ).commit_terminal_follow_up_creation(
            _origin(
                source_client_order_id=source,
                source_stealth_order_id=source_stealth,
                root_client_order_id=root,
                kind=FollowUpKind.FILLED,
            ),
            child_intent,
            _created_transition(child_intent),
        )

        assert result.decision is TerminalFollowUpDecision.CHILD_CREATED
        assert result.follow_up_client_order_id == child
        assert result.root_replacement_count is None
        assert db.execute_query(
            "SELECT current_order_replacement FROM order_parent "
            "WHERE client_order_id = %s",
            (root,),
        ) == [{"current_order_replacement": 1}]
    finally:
        _cleanup_strategy(db, root)
        db.disconnect()


@pytest.mark.regression
def test_child_parent_collision_rolls_back_every_terminal_side_effect() -> None:
    db = PostgresDB()
    root, source_stealth, (source,) = _setup_strategy(
        db,
        source_statuses=(OrderStatus.CANCELLED.value,),
        max_replacements=2,
    )
    colliding_child = _uuid()
    _insert_parent(
        db,
        colliding_child,
        status=OrderStatus.PENDING.value,
        root_client_order_id=root,
        execution_owner_client_order_id=colliding_child,
    )

    try:
        colliding_intent = _child(colliding_child, root)
        with pytest.raises(UniqueViolation):
            DatabaseOrderPersistenceAdapter(
                db
            ).commit_terminal_follow_up_creation(
                _origin(
                    source_client_order_id=source,
                    source_stealth_order_id=source_stealth,
                    root_client_order_id=root,
                    kind=FollowUpKind.CANCELLED,
                ),
                colliding_intent,
                _created_transition(colliding_intent),
            )

        assert db.execute_query(
            "SELECT stealth_order_id FROM stealth_orders "
            "WHERE stealth_order_id = %s::uuid",
            (colliding_child,),
        ) == []
        assert db.execute_query(
            "SELECT decision FROM terminal_follow_up_decisions "
            "WHERE source_client_order_id = %s",
            (source,),
        ) == []
        assert db.execute_query(
            "SELECT current_order_replacement FROM order_parent "
            "WHERE client_order_id = %s",
            (root,),
        ) == [{"current_order_replacement": 0}]
    finally:
        _cleanup_strategy(db, root)
        db.disconnect()


@pytest.mark.regression
def test_no_child_terminal_decision_is_immutable() -> None:
    db = PostgresDB()
    root, source_stealth, (source,) = _setup_strategy(
        db,
        source_statuses=(OrderStatus.CANCELLED.value,),
        max_replacements=1,
    )
    persistence = DatabaseOrderPersistenceAdapter(db)
    origin = _origin(
        source_client_order_id=source,
        source_stealth_order_id=source_stealth,
        root_client_order_id=root,
        kind=FollowUpKind.CANCELLED,
    )

    try:
        first = persistence.record_terminal_follow_up_decision(
            origin,
            TerminalFollowUpDecision.POLICY_DISABLED,
            context={"reason": "test"},
        )
        replay = persistence.record_terminal_follow_up_decision(
            origin,
            TerminalFollowUpDecision.OPERATOR_STOPPED,
            context={"reason": "losing decision"},
        )

        assert first.decision is TerminalFollowUpDecision.POLICY_DISABLED
        assert first.replayed is False
        assert replay.decision is TerminalFollowUpDecision.POLICY_DISABLED
        assert replay.replayed is True
    finally:
        _cleanup_strategy(db, root)
        db.disconnect()
