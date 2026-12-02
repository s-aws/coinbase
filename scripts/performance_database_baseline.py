#!/usr/bin/env python3
"""Run the isolated-database Stage 10.2B/10.3 attributable baseline."""

from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Callable, Sequence
from uuid import uuid4


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

# This import must remain first among project modules. It installs the
# exchange-free configuration facade and refuses non-loopback/port-5432
# databases before database or runtime modules resolve their globals.
from scripts import stress_cancel_pipeline as cancel_pipeline  # noqa: E402

import dashboard_server  # noqa: E402
from business.stealth_lifecycle_delivery import (  # noqa: E402
    DEFAULT_POLL_SECONDS,
    StealthLifecycleDispatcher,
    StealthLifecycleWakeSignal,
)
from core.enums import (  # noqa: E402
    FollowUpRevealDirection,
    OrderSide,
    OrderStatus,
    RevealConditionType,
    RevealPricingPolicy,
    StealthLifecycleDeliveryStatus,
    StealthLifecycleEvent,
    StealthOrderStatus,
    TargetMovementType,
    UserFeedPhase,
    WebSocketEventType,
)
from core.models import (  # noqa: E402
    StealthLifecycleTransition,
    StealthOrderStateSnapshot,
)
from database import order as order_database  # noqa: E402
from database.execution_persistence import (  # noqa: E402
    DatabaseOrderPersistenceAdapter,
)
from database.schema import initialize_database_schema  # noqa: E402
from scripts.performance_reporting import (  # noqa: E402
    PreparedWorkload,
    WorkloadObservation,
    build_report,
    serialize_report,
    write_report,
)
from scripts.stress_cancel_burst import (  # noqa: E402
    FastDashboardClient,
    _fresh_operator_projection,
    _fresh_operator_transport,
    _wait_for_publisher,
)
from scripts.stress_user_recovery import RecoveryTrial  # noqa: E402


_MAX_REPETITIONS = 50
_MAX_ITEMS = 10_000
_PRODUCT_ID = "BTC-USDC"
_LIMIT_PRICE = Decimal("100.00")


def _bounded_int(minimum: int, maximum: int) -> Callable[[str], int]:
    def parse(value: str) -> int:
        parsed = int(value)
        if parsed < minimum or parsed > maximum:
            raise argparse.ArgumentTypeError(
                f"must be between {minimum} and {maximum}"
            )
        return parsed

    return parse


def _bounded_float(minimum: float, maximum: float) -> Callable[[str], float]:
    def parse(value: str) -> float:
        parsed = float(value)
        if not math.isfinite(parsed) or parsed < minimum or parsed > maximum:
            raise argparse.ArgumentTypeError(
                f"must be finite and between {minimum} and {maximum}"
            )
        return parsed

    return parse


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run the exchange-free Stage 10.2B/10.3 test-database performance "
            "baseline and emit performance-baseline/v1 JSON."
        ),
    )
    parser.add_argument(
        "--profile",
        choices=("smoke", "baseline"),
        default="baseline",
    )
    parser.add_argument(
        "--repetitions",
        type=_bounded_int(1, _MAX_REPETITIONS),
    )
    parser.add_argument(
        "--cursor-workers",
        type=_bounded_int(2, 64),
    )
    parser.add_argument(
        "--cursor-hold-ms",
        type=_bounded_float(0.01, 100.0),
        default=0.5,
    )
    parser.add_argument(
        "--lifecycle-events",
        type=_bounded_int(1, _MAX_ITEMS),
    )
    parser.add_argument(
        "--lifecycle-batch-size",
        type=_bounded_int(1, 1_000),
        default=8,
    )
    parser.add_argument(
        "--private-orders-per-batch",
        type=_bounded_int(1, _MAX_ITEMS),
    )
    parser.add_argument(
        "--private-batches",
        type=_bounded_int(1, _MAX_ITEMS),
    )
    parser.add_argument(
        "--private-warmup-orders",
        type=_bounded_int(1, _MAX_ITEMS),
    )
    parser.add_argument(
        "--recovery-cycles",
        type=_bounded_int(1, _MAX_ITEMS),
    )
    parser.add_argument(
        "--recovery-orders",
        type=_bounded_int(1, _MAX_ITEMS),
    )
    parser.add_argument(
        "--recovery-orders-per-envelope",
        type=_bounded_int(1, _MAX_ITEMS),
    )
    parser.add_argument(
        "--settle-timeout-seconds",
        type=_bounded_float(0.1, 120.0),
        default=30.0,
    )
    parser.add_argument("--output", type=Path)
    return parser


def _resolve_configuration(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> dict[str, Any]:
    smoke = args.profile == "smoke"
    repetitions = (
        args.repetitions
        if args.repetitions is not None
        else (1 if smoke else 5)
    )
    if not smoke and repetitions < 5:
        parser.error("baseline profile requires at least five repetitions")

    return {
        "profile": args.profile,
        "repetitions": repetitions,
        "cursor_workers": (
            args.cursor_workers
            if args.cursor_workers is not None
            else (4 if smoke else 8)
        ),
        "cursor_hold_ms": args.cursor_hold_ms,
        "lifecycle_events": (
            args.lifecycle_events
            if args.lifecycle_events is not None
            else (4 if smoke else 32)
        ),
        "lifecycle_batch_size": args.lifecycle_batch_size,
        "private_orders_per_batch": (
            args.private_orders_per_batch
            if args.private_orders_per_batch is not None
            else (4 if smoke else 25)
        ),
        "private_batches": (
            args.private_batches
            if args.private_batches is not None
            else (2 if smoke else 4)
        ),
        "private_warmup_orders": (
            args.private_warmup_orders
            if args.private_warmup_orders is not None
            else (2 if smoke else 8)
        ),
        "recovery_cycles": (
            args.recovery_cycles
            if args.recovery_cycles is not None
            else (3 if smoke else 20)
        ),
        "recovery_orders": (
            args.recovery_orders
            if args.recovery_orders is not None
            else (4 if smoke else 25)
        ),
        "recovery_orders_per_envelope": (
            args.recovery_orders_per_envelope
            if args.recovery_orders_per_envelope is not None
            else (4 if smoke else 10)
        ),
        "settle_timeout_seconds": args.settle_timeout_seconds,
        "database_host": os.environ["COINBASE_DB_HOST"],
        "database_port": int(os.environ["COINBASE_DB_PORT"]),
        "exchange_access": "disabled",
    }


def _prepare_cursor_contention(
    _repetition: int,
    *,
    workers: int,
    hold_ms: float,
    timeout_seconds: float,
) -> PreparedWorkload:
    database = order_database.DB_CLIENT
    database.execute_query("SELECT 1 AS ready")
    executor = ThreadPoolExecutor(
        max_workers=workers,
        thread_name_prefix="performance-db-cursor",
    )

    def run() -> WorkloadObservation:
        barrier = threading.Barrier(workers + 1)
        trace_lock = threading.Lock()
        active = 0
        max_active = 0
        traces: dict[int, dict[str, int]] = {}

        def execute(index: int) -> None:
            nonlocal active, max_active
            submitted_ns = time.perf_counter_ns()
            barrier.wait(timeout=timeout_seconds)
            attempted_ns = time.perf_counter_ns()
            with database.get_cursor() as cursor:
                acquired_ns = time.perf_counter_ns()
                with trace_lock:
                    active += 1
                    max_active = max(max_active, active)
                cursor.execute(
                    "SELECT %s::integer, pg_sleep(%s)",
                    (index, hold_ms / 1_000.0),
                )
                selected_index = int(cursor.fetchone()[0])
                statement_done_ns = time.perf_counter_ns()
                with trace_lock:
                    active -= 1
            completed_ns = time.perf_counter_ns()
            with trace_lock:
                traces[index] = {
                    "submitted": submitted_ns,
                    "attempted": attempted_ns,
                    "acquired": acquired_ns,
                    "statement_done": statement_done_ns,
                    "completed": completed_ns,
                    "selected_index": selected_index,
                }

        futures = [executor.submit(execute, index) for index in range(workers)]
        barrier.wait(timeout=timeout_seconds)
        for future in futures:
            future.result(timeout=timeout_seconds)

        ordered = [traces[index] for index in range(workers)]

        def elapsed(row: dict[str, int], start: str, end: str) -> float:
            return (row[end] - row[start]) / 1_000_000

        return WorkloadObservation(
            name="shared_cursor_contention",
            item_count=workers,
            timings_ms={
                "lock_wait": [
                    elapsed(row, "attempted", "acquired") for row in ordered
                ],
                "statement": [
                    elapsed(row, "acquired", "statement_done")
                    for row in ordered
                ],
                "commit_and_release": [
                    elapsed(row, "statement_done", "completed")
                    for row in ordered
                ],
                "transaction_hold": [
                    elapsed(row, "acquired", "completed") for row in ordered
                ],
                "end_to_end": [
                    elapsed(row, "submitted", "completed") for row in ordered
                ],
            },
            parameters={
                "workers": workers,
                "database_hold_ms": hold_ms,
            },
            correctness={
                "all_workers_completed": len(ordered) == workers,
                "shared_cursor_serialized": max_active == 1,
                "query_results_preserved": all(
                    row["selected_index"] == index
                    for index, row in enumerate(ordered)
                ),
                "database_is_test_port": database.port != 5432,
            },
            measurements={
                "max_active_transactions": max_active,
                "shared_connection_count": 1,
                "exchange_calls": 0,
            },
        )

    return PreparedWorkload(run=run, close=executor.shutdown)


def _lifecycle_context(status: StealthOrderStatus) -> dict[str, Any]:
    return {
        "product_id": _PRODUCT_ID,
        "side": OrderSide.BUY.value,
        "status": status.value,
        "size": Decimal("0"),
        "total_size": Decimal("1"),
        "revealed_size": Decimal("0"),
        "remaining_size": Decimal("1"),
        "executed_size": Decimal("0"),
        "limit_price": _LIMIT_PRICE,
        "reveal_condition": {"type": RevealConditionType.TIME_DELAY.value},
        "condition_first_met_at": None,
        "condition_confirmed_at": None,
        "market_price": None,
        "market_bid": None,
        "market_ask": None,
        "market_spread": None,
        "market_volume_1m": None,
        "market_source": "performance_baseline",
    }


def _seed_lifecycle_order(
    persistence: DatabaseOrderPersistenceAdapter,
    client_order_id: str,
) -> None:
    inserted_parent = persistence.insert_order_parent(
        client_order_id=client_order_id,
        product_id=_PRODUCT_ID,
        side=OrderSide.BUY.value,
        size=1.0,
        price=float(_LIMIT_PRICE),
        target_movement=0.004,
        target_movement_type=TargetMovementType.PERCENTAGE.value,
        status=OrderStatus.PENDING.value,
        execution_owner_client_order_id=client_order_id,
        reject_existing=True,
    )
    if inserted_parent is None:
        raise RuntimeError("lifecycle parent seed was not inserted")
    if not persistence.insert_stealth_order(
        stealth_order_id=client_order_id,
        product_id=_PRODUCT_ID,
        side=OrderSide.BUY.value,
        total_size=1.0,
        remaining_size=1.0,
        limit_price=float(_LIMIT_PRICE),
        status=StealthOrderStatus.HIDDEN.value,
        reveal_condition_type=RevealConditionType.TIME_DELAY.value,
        reveal_condition_json=json.dumps({"type": "time_delay"}),
        reveal_pricing_policy=RevealPricingPolicy.CONFIGURED_LIMIT.value,
        follow_up_reveal_direction=FollowUpRevealDirection.SAME.value,
        sizing_strategy_json="{}",
        reason="performance_baseline",
        notes="isolated test database workload",
        parent_order_id=client_order_id,
        anchor_repricing_policy_json="{}",
        anchor_repricing_state_json="{}",
        failure_reason=None,
    ):
        raise RuntimeError("lifecycle stealth seed was not inserted")


def _lifecycle_mutation(
    client_order_id: str,
) -> tuple[StealthOrderStateSnapshot, StealthLifecycleTransition]:
    occurred_at = datetime.now(timezone.utc)
    condition = {"type": RevealConditionType.TIME_DELAY.value}
    state = StealthOrderStateSnapshot(
        client_order_id=client_order_id,
        status=StealthOrderStatus.PENDING,
        revealed_size=Decimal("0"),
        remaining_size=Decimal("1"),
        executed_size=Decimal("0"),
        visibility_score=Decimal("0"),
        revealed_orders=(),
        last_placement_at=None,
        limit_price=_LIMIT_PRICE,
        reveal_condition=condition,
        reveal_pricing_policy=RevealPricingPolicy.CONFIGURED_LIMIT.value,
        anchor_repricing_policy={},
        anchor_repricing_state={},
        condition_first_met_at=occurred_at,
        condition_confirmed_at=None,
        failure_reason=None,
    )
    context = _lifecycle_context(StealthOrderStatus.PENDING)
    context["condition_first_met_at"] = occurred_at
    transition = StealthLifecycleTransition(
        event_id=str(uuid4()),
        client_order_id=client_order_id,
        root_client_order_id=client_order_id,
        event=StealthLifecycleEvent.CONDITION_WATCHING,
        status_from=StealthOrderStatus.HIDDEN,
        status_to=StealthOrderStatus.PENDING,
        occurred_at=occurred_at,
        context=context,
    )
    return state, transition


class _TimedLifecyclePersistence:
    """Delegate canonical lifecycle persistence while recording stage bounds."""

    def __init__(self, delegate: DatabaseOrderPersistenceAdapter) -> None:
        self._delegate = delegate
        self._lock = threading.Lock()
        self._idle_cycle_event = threading.Event()
        self._append: dict[str, tuple[int, int]] = {}
        self._claimed: dict[str, int] = {}
        self._delivered: dict[str, int] = {}
        self._claim_batches_ms: list[float] = []
        self._delivery_ms: dict[str, float] = {}
        self._claim_calls = 0
        self._empty_claim_calls = 0
        self._idle_cycle_completed_ns: int | None = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._delegate, name)

    def register_append(
        self,
        event_id: str,
        started_ns: int,
        completed_ns: int,
    ) -> None:
        with self._lock:
            self._append[event_id] = (started_ns, completed_ns)

    def reset(self) -> None:
        with self._lock:
            self._append.clear()
            self._claimed.clear()
            self._delivered.clear()
            self._claim_batches_ms.clear()
            self._delivery_ms.clear()
            self._claim_calls = 0
            self._empty_claim_calls = 0
            self._idle_cycle_completed_ns = None
            self._idle_cycle_event.clear()

    def claim_stealth_lifecycle_outbox(self, **kwargs: Any) -> Sequence[Any]:
        started_ns = time.perf_counter_ns()
        records = self._delegate.claim_stealth_lifecycle_outbox(**kwargs)
        completed_ns = time.perf_counter_ns()
        with self._lock:
            self._claim_calls += 1
            if records:
                self._claim_batches_ms.append(
                    (completed_ns - started_ns) / 1_000_000
                )
                for record in records:
                    self._claimed[record.transition.event_id] = completed_ns
            else:
                self._empty_claim_calls += 1
        return records

    def get_stealth_lifecycle_delivery_health(self) -> Any:
        health = self._delegate.get_stealth_lifecycle_delivery_health()
        idle_cycle_completed = False
        with self._lock:
            if (
                self._empty_claim_calls > 0
                and self._idle_cycle_completed_ns is None
            ):
                self._idle_cycle_completed_ns = time.perf_counter_ns()
                idle_cycle_completed = True
        if idle_cycle_completed:
            self._idle_cycle_event.set()
        return health

    def wait_for_idle_cycle(self, *, timeout_seconds: float) -> None:
        if not self._idle_cycle_event.wait(timeout=timeout_seconds):
            raise TimeoutError(
                "lifecycle dispatcher did not complete an idle poll cycle"
            )

    def claim_activity(self) -> dict[str, int | None]:
        with self._lock:
            return {
                "claim_calls": self._claim_calls,
                "empty_claim_calls": self._empty_claim_calls,
                "idle_cycle_completed_ns": self._idle_cycle_completed_ns,
            }

    def deliver_stealth_lifecycle_outbox(self, **kwargs: Any) -> bool:
        event_id = str(kwargs["event_id"])
        started_ns = time.perf_counter_ns()
        delivered = self._delegate.deliver_stealth_lifecycle_outbox(**kwargs)
        completed_ns = time.perf_counter_ns()
        with self._lock:
            self._delivery_ms[event_id] = (
                completed_ns - started_ns
            ) / 1_000_000
            self._delivered[event_id] = completed_ns
        return delivered

    def snapshot(
        self,
        event_ids: Sequence[str],
    ) -> tuple[dict[str, list[float]], dict[str, int]]:
        with self._lock:
            append = dict(self._append)
            claimed = dict(self._claimed)
            delivered = dict(self._delivered)
            claim_batches = list(self._claim_batches_ms)
            delivery_ms = dict(self._delivery_ms)

        return (
            {
                "append_transaction": [
                    (append[event_id][1] - append[event_id][0]) / 1_000_000
                    for event_id in event_ids
                    if event_id in append
                ],
                "append_to_claim": [
                    (claimed[event_id] - append[event_id][1]) / 1_000_000
                    for event_id in event_ids
                    if event_id in append and event_id in claimed
                ],
                "claim_batch": claim_batches,
                "delivery_transaction": [
                    delivery_ms[event_id]
                    for event_id in event_ids
                    if event_id in delivery_ms
                ],
                "enqueue_to_delivery": [
                    (delivered[event_id] - append[event_id][1]) / 1_000_000
                    for event_id in event_ids
                    if event_id in append and event_id in delivered
                ],
                "creation_to_delivery": [
                    (delivered[event_id] - append[event_id][0]) / 1_000_000
                    for event_id in event_ids
                    if event_id in append and event_id in delivered
                ],
            },
            {
                "appended": sum(event_id in append for event_id in event_ids),
                "claimed": sum(event_id in claimed for event_id in event_ids),
                "delivered": sum(event_id in delivered for event_id in event_ids),
            },
        )


class _TimedLifecycleWakeSignal(StealthLifecycleWakeSignal):
    """Record the post-commit boundary immediately before the wake is set."""

    def __init__(self) -> None:
        super().__init__()
        self._timing_lock = threading.Lock()
        self._notification_ns: list[int] = []

    def notify_lifecycle_delivery(self) -> None:
        notified_ns = time.perf_counter_ns()
        with self._timing_lock:
            self._notification_ns.append(notified_ns)
        super().notify_lifecycle_delivery()

    def reset_notifications(self) -> None:
        with self._timing_lock:
            self._notification_ns.clear()

    def notification_snapshot(self) -> list[int]:
        with self._timing_lock:
            return list(self._notification_ns)


def _wait_for_lifecycle_delivery(
    event_ids: Sequence[str],
    *,
    timeout_seconds: float,
) -> list[dict[str, Any]]:
    deadline = time.monotonic() + timeout_seconds
    while True:
        rows = order_database.DB_CLIENT.execute_query(
            "SELECT event_id::text AS event_id, delivery_status, "
            "EXTRACT(EPOCH FROM (delivered_at - enqueued_at)) * 1000 "
            "AS durable_latency_ms "
            "FROM stealth_lifecycle_outbox "
            "WHERE event_id = ANY(%s::uuid[]) ORDER BY outbox_id",
            (list(event_ids),),
        )
        if len(rows) == len(event_ids) and all(
            row["delivery_status"]
            == StealthLifecycleDeliveryStatus.DELIVERED.value
            for row in rows
        ):
            return rows
        if time.monotonic() >= deadline:
            raise TimeoutError("lifecycle outbox did not reach durable delivery")
        time.sleep(0.005)


def _lifecycle_projection_counts(event_ids: Sequence[str]) -> dict[str, int]:
    counts = {}
    for name, table in (
        ("outbox", "stealth_lifecycle_outbox"),
        ("history", "stealth_order_lifecycle_history"),
        ("event_stream", "order_event_stream"),
        ("snapshots", "stealth_order_snapshots"),
    ):
        rows = order_database.DB_CLIENT.execute_query(
            f"SELECT COUNT(*) AS count FROM {table} "
            "WHERE event_id = ANY(%s::uuid[])",
            (list(event_ids),),
        )
        counts[name] = int(rows[0]["count"])
    rows = order_database.DB_CLIENT.execute_query(
        "SELECT COUNT(*) AS count FROM stealth_lifecycle_outbox "
        "WHERE event_id = ANY(%s::uuid[]) AND delivery_status = %s",
        (
            list(event_ids),
            StealthLifecycleDeliveryStatus.QUARANTINED.value,
        ),
    )
    counts["quarantined"] = int(rows[0]["count"])
    return counts


def _cleanup_lifecycle(
    client_order_ids: Sequence[str],
    event_ids: Sequence[str],
) -> None:
    database = order_database.DB_CLIENT
    event_params = (list(event_ids),)
    client_params = (list(client_order_ids),)
    for table in (
        "stealth_order_snapshots",
        "stealth_order_lifecycle_history",
        "order_event_stream",
        "stealth_lifecycle_outbox",
    ):
        database.execute_update(
            f"DELETE FROM {table} WHERE event_id = ANY(%s::uuid[])",
            event_params,
        )
    database.execute_update(
        "DELETE FROM stealth_orders "
        "WHERE stealth_order_id = ANY(%s::uuid[])",
        client_params,
    )
    database.execute_update(
        "DELETE FROM order_parent WHERE client_order_id = ANY(%s)",
        client_params,
    )
    residue = _lifecycle_projection_counts(event_ids)
    remaining_orders = database.execute_query(
        "SELECT "
        "(SELECT COUNT(*) FROM stealth_orders "
        " WHERE stealth_order_id = ANY(%s::uuid[])) + "
        "(SELECT COUNT(*) FROM order_parent "
        " WHERE client_order_id = ANY(%s)) AS count",
        (list(client_order_ids), list(client_order_ids)),
    )
    if any(residue.values()) or int(remaining_orders[0]["count"]) != 0:
        raise RuntimeError("lifecycle benchmark cleanup left generated rows")


def _assert_lifecycle_outbox_is_idle() -> None:
    preexisting = order_database.DB_CLIENT.execute_query(
        "SELECT COUNT(*) AS count FROM stealth_lifecycle_outbox "
        "WHERE delivery_status <> %s",
        (StealthLifecycleDeliveryStatus.DELIVERED.value,),
    )
    if int(preexisting[0]["count"]) != 0:
        raise RuntimeError(
            "refusing to benchmark with unrelated undelivered lifecycle rows"
        )


def _warm_lifecycle_delivery(
    persistence: DatabaseOrderPersistenceAdapter,
    client_order_id: str,
    *,
    event_ids: list[str],
) -> None:
    state, transition = _lifecycle_mutation(client_order_id)
    event_ids.append(transition.event_id)
    persistence.commit_stealth_order_state(
        state,
        expected_status=StealthOrderStatus.HIDDEN,
        transitions=(transition,),
    )
    claimed = persistence.claim_stealth_lifecycle_outbox(
        lease_owner=f"performance-warmup-{uuid4()}",
        now=datetime.now(timezone.utc),
        limit=1,
        lease_seconds=30,
    )
    if len(claimed) != 1:
        raise RuntimeError("lifecycle warm-up did not claim its event")
    persistence.deliver_stealth_lifecycle_outbox(
        outbox_id=claimed[0].outbox_id,
        event_id=claimed[0].transition.event_id,
        lease_owner=claimed[0].lease_owner or "",
        now=datetime.now(timezone.utc),
    )


def _prepare_lifecycle_delivery(
    _repetition: int,
    *,
    event_count: int,
    batch_size: int,
    timeout_seconds: float,
) -> PreparedWorkload:
    _assert_lifecycle_outbox_is_idle()

    database = order_database.DB_CLIENT
    wake_signal = StealthLifecycleWakeSignal()
    persistence = DatabaseOrderPersistenceAdapter(
        database,
        lifecycle_wake_notifier=wake_signal,
    )
    timed = _TimedLifecyclePersistence(persistence)
    client_order_ids = [str(uuid4()) for _ in range(event_count + 1)]
    event_ids: list[str] = []
    dispatcher: StealthLifecycleDispatcher | None = None
    try:
        for client_order_id in client_order_ids:
            _seed_lifecycle_order(persistence, client_order_id)

        _warm_lifecycle_delivery(
            persistence,
            client_order_ids[0],
            event_ids=event_ids,
        )
        timed.reset()
        dispatcher = StealthLifecycleDispatcher(
            persistence=timed,
            batch_size=batch_size,
            poll_seconds=0.005,
            lease_seconds=30,
            stop_join_seconds=timeout_seconds,
            wake_signal=wake_signal,
        )
    except BaseException:
        if dispatcher is not None:
            dispatcher.stop()
        _cleanup_lifecycle(client_order_ids, event_ids)
        raise

    measured_client_ids = client_order_ids[1:]
    measured_event_ids: list[str] = []

    def run() -> WorkloadObservation:
        for client_order_id in measured_client_ids:
            state, transition = _lifecycle_mutation(client_order_id)
            measured_event_ids.append(transition.event_id)
            event_ids.append(transition.event_id)
            started_ns = time.perf_counter_ns()
            persistence.commit_stealth_order_state(
                state,
                expected_status=StealthOrderStatus.HIDDEN,
                transitions=(transition,),
            )
            completed_ns = time.perf_counter_ns()
            timed.register_append(
                transition.event_id,
                started_ns,
                completed_ns,
            )

        assert dispatcher is not None
        dispatcher.start()
        delivered_rows = _wait_for_lifecycle_delivery(
            measured_event_ids,
            timeout_seconds=timeout_seconds,
        )
        timings, trace_counts = timed.snapshot(measured_event_ids)
        timings["database_enqueue_to_delivery"] = [
            float(row["durable_latency_ms"])
            for row in delivered_rows
        ]
        projection_counts = _lifecycle_projection_counts(measured_event_ids)
        expected = len(measured_event_ids)
        return WorkloadObservation(
            name="stealth_lifecycle_delivery",
            item_count=expected,
            timings_ms=timings,
            parameters={
                "events": event_count,
                "dispatcher_batch_size": batch_size,
                "warmup_events": 1,
            },
            correctness={
                "all_appends_recorded": trace_counts["appended"] == expected,
                "all_events_claimed": trace_counts["claimed"] == expected,
                "all_events_delivered": trace_counts["delivered"] == expected,
                "outbox_rows_exact": projection_counts["outbox"] == expected,
                "history_rows_exact": projection_counts["history"] == expected,
                "event_stream_rows_exact": (
                    projection_counts["event_stream"] == expected
                ),
                "snapshot_rows_exact": (
                    projection_counts["snapshots"] == expected
                ),
                "no_quarantines": projection_counts["quarantined"] == 0,
            },
            measurements={
                "trace_counts": trace_counts,
                "projection_counts": projection_counts,
                "dispatcher_running": dispatcher.is_running,
                "exchange_calls": 0,
            },
        )

    def close() -> None:
        assert dispatcher is not None
        dispatcher.stop()
        _cleanup_lifecycle(client_order_ids, event_ids)

    return PreparedWorkload(run=run, close=close)


def _prepare_lifecycle_idle_poll(
    _repetition: int,
    *,
    batch_size: int,
    timeout_seconds: float,
) -> PreparedWorkload:
    _assert_lifecycle_outbox_is_idle()

    database = order_database.DB_CLIENT
    wake_signal = _TimedLifecycleWakeSignal()
    persistence = DatabaseOrderPersistenceAdapter(
        database,
        lifecycle_wake_notifier=wake_signal,
    )
    timed = _TimedLifecyclePersistence(persistence)
    client_order_ids = [str(uuid4()) for _ in range(2)]
    event_ids: list[str] = []
    dispatcher: StealthLifecycleDispatcher | None = None
    try:
        for client_order_id in client_order_ids:
            _seed_lifecycle_order(persistence, client_order_id)
        _warm_lifecycle_delivery(
            persistence,
            client_order_ids[0],
            event_ids=event_ids,
        )
        timed.reset()
        dispatcher = StealthLifecycleDispatcher(
            persistence=timed,
            batch_size=batch_size,
            lease_seconds=30,
            stop_join_seconds=timeout_seconds,
            wake_signal=wake_signal,
        )
        dispatcher.start()
        timed.wait_for_idle_cycle(timeout_seconds=timeout_seconds)
        wake_signal.reset_notifications()
    except BaseException:
        if dispatcher is not None:
            dispatcher.stop()
        _cleanup_lifecycle(client_order_ids, event_ids)
        raise

    measured_client_order_id = client_order_ids[1]

    def run() -> WorkloadObservation:
        state, transition = _lifecycle_mutation(measured_client_order_id)
        measured_event_ids = [transition.event_id]
        event_ids.append(transition.event_id)
        idle_activity = timed.claim_activity()
        started_ns = time.perf_counter_ns()
        persistence.commit_stealth_order_state(
            state,
            expected_status=StealthOrderStatus.HIDDEN,
            transitions=(transition,),
        )
        returned_ns = time.perf_counter_ns()
        notifications = wake_signal.notification_snapshot()
        if len(notifications) != 1:
            raise RuntimeError(
                "measured lifecycle append did not emit one wake hint"
            )
        completed_ns = notifications[0]
        timed.register_append(
            transition.event_id,
            started_ns,
            completed_ns,
        )

        delivered_rows = _wait_for_lifecycle_delivery(
            measured_event_ids,
            timeout_seconds=timeout_seconds,
        )
        timings, trace_counts = timed.snapshot(measured_event_ids)
        timings["database_enqueue_to_delivery"] = [
            float(row["durable_latency_ms"])
            for row in delivered_rows
        ]
        projection_counts = _lifecycle_projection_counts(measured_event_ids)
        idle_completed_ns = idle_activity["idle_cycle_completed_ns"]
        return WorkloadObservation(
            name="stealth_lifecycle_idle_poll",
            item_count=1,
            timings_ms=timings,
            parameters={
                "events": 1,
                "dispatcher_batch_size": batch_size,
                "dispatcher_poll_seconds": DEFAULT_POLL_SECONDS,
                "post_commit_wake_hint": True,
                "prestart_warmup_events": 1,
            },
            correctness={
                "dispatcher_idle_before_append": (
                    isinstance(idle_completed_ns, int)
                    and idle_completed_ns <= started_ns
                ),
                "empty_claim_observed_before_append": (
                    int(idle_activity["empty_claim_calls"] or 0) >= 1
                ),
                "only_empty_claims_before_append": (
                    idle_activity["claim_calls"]
                    == idle_activity["empty_claim_calls"]
                ),
                "all_appends_recorded": trace_counts["appended"] == 1,
                "one_post_commit_wake_hint": len(notifications) == 1,
                "wake_hint_before_producer_return": (
                    completed_ns <= returned_ns
                ),
                "all_events_claimed": trace_counts["claimed"] == 1,
                "all_events_delivered": trace_counts["delivered"] == 1,
                "outbox_rows_exact": projection_counts["outbox"] == 1,
                "history_rows_exact": projection_counts["history"] == 1,
                "event_stream_rows_exact": (
                    projection_counts["event_stream"] == 1
                ),
                "snapshot_rows_exact": projection_counts["snapshots"] == 1,
                "no_quarantines": projection_counts["quarantined"] == 0,
            },
            measurements={
                "trace_counts": trace_counts,
                "projection_counts": projection_counts,
                "claim_calls_before_append": idle_activity["claim_calls"],
                "empty_claim_calls_before_append": idle_activity[
                    "empty_claim_calls"
                ],
                "dispatcher_running": (
                    dispatcher is not None and dispatcher.is_running
                ),
                "exchange_calls": 0,
            },
        )

    def close() -> None:
        assert dispatcher is not None
        dispatcher.stop()
        _cleanup_lifecycle(client_order_ids, event_ids)

    return PreparedWorkload(run=run, close=close)


@dataclass(slots=True)
class _PrivatePipelineState:
    runner: asyncio.Runner
    client: FastDashboardClient
    projection: Any
    operator_transport: dashboard_server.OperatorWebSocketTransport
    engine: Any
    orderbook: Any
    generation: int
    run_id: str
    generated_ids: list[str]


def _prepare_private_pipeline(
    _repetition: int,
    *,
    orders_per_batch: int,
    batches: int,
    warmup_orders: int,
    timeout_seconds: float,
) -> PreparedWorkload:
    runner = asyncio.Runner()

    async def setup() -> _PrivatePipelineState:
        client = FastDashboardClient()
        projection = _fresh_operator_projection()
        operator_transport = _fresh_operator_transport(projection)
        operator_transport.connected_clients.add(client)
        operator_transport.has_clients.set()
        operator_transport.server_event_loop = asyncio.get_running_loop()
        engine, orderbook = cancel_pipeline.build_pipeline_engine(
            operator_transport=operator_transport,
            max_workers=min(16, max(orders_per_batch, warmup_orders)),
            queue_maxsize=max(1_000, orders_per_batch * 2),
        )
        generated_ids: list[str] = []
        run_id = str(uuid4())
        generation = engine._begin_user_stream_generation()
        cancel_pipeline._feed_envelope(
            engine,
            generation=generation,
            sequence_num=1,
            event={
                "type": WebSocketEventType.SNAPSHOT.value,
                "orders": [],
            },
        )
        if engine._user_feed_phase is not UserFeedPhase.LIVE:
            raise RuntimeError("private pipeline snapshot did not enter LIVE")
        await cancel_pipeline._run_batch(
            engine,
            operator_transport=operator_transport,
            generation=generation,
            sequence_num=2,
            run_id=run_id,
            batch=-1,
            order_count=warmup_orders,
            generated_ids=generated_ids,
            timeout_seconds=timeout_seconds,
        )
        return _PrivatePipelineState(
            runner=runner,
            client=client,
            projection=projection,
            operator_transport=operator_transport,
            engine=engine,
            orderbook=orderbook,
            generation=generation,
            run_id=run_id,
            generated_ids=generated_ids,
        )

    try:
        state = runner.run(setup())
    except BaseException:
        runner.close()
        raise

    async def measured_run() -> WorkloadObservation:
        durable_quiescence_ms = []
        dispatcher_pending_high_water = 0
        for batch in range(batches):
            orders = [
                cancel_pipeline._make_cancelled_order(
                    state.run_id,
                    batch,
                    index,
                )
                for index in range(orders_per_batch)
            ]
            state.generated_ids.extend(
                order["client_order_id"] for order in orders
            )
            started_ns = time.perf_counter_ns()
            cancel_pipeline._feed_envelope(
                state.engine,
                generation=state.generation,
                sequence_num=batch + 3,
                event={
                    "type": WebSocketEventType.PATCH.value,
                    "orders": orders,
                },
            )
            with state.engine._user_order_dispatcher._lock:
                dispatcher_pending_high_water = max(
                    dispatcher_pending_high_water,
                    state.engine._user_order_dispatcher._pending_count,
                )
            await cancel_pipeline._wait_for_dispatch_quiescence(
                state.engine,
                timeout_seconds,
            )
            durable_quiescence_ms.append(
                (time.perf_counter_ns() - started_ns) / 1_000_000
            )
            await _wait_for_publisher(
                state.operator_transport,
                timeout_seconds,
            )

        expected_total = warmup_orders + orders_per_batch * batches
        database_counts = cancel_pipeline._database_counts(
            state.generated_ids
        )
        metrics = state.engine.get_user_feed_metrics()
        with state.orderbook._follow_up_ledger._lock:
            follow_up_claims = sum(
                len(slots)
                for slots in state.orderbook._follow_up_ledger._slots.values()
            )
        measured_orders = orders_per_batch * batches
        return WorkloadObservation(
            name="private_event_durable_quiescence",
            item_count=measured_orders,
            timings_ms={
                "batch_event_to_durable_quiescence": durable_quiescence_ms,
                "per_order_amortized_durable_quiescence": [
                    duration / orders_per_batch
                    for duration in durable_quiescence_ms
                ],
            },
            parameters={
                "orders_per_batch": orders_per_batch,
                "batches": batches,
                "warmup_orders": warmup_orders,
            },
            correctness={
                "feed_remained_live": (
                    state.engine._user_feed_phase is UserFeedPhase.LIVE
                ),
                "dispatcher_drained": all(
                    metrics[name] == 0
                    for name in (
                        "dispatcher_pending",
                        "dispatcher_queues",
                        "dispatcher_active_keys",
                    )
                ),
                "user_queue_drained": metrics["queue_depth"] == 0,
                "runtime_claims_released": (
                    follow_up_claims == 0
                    and len(state.engine._coid_handler_locks) == 0
                ),
                "parent_rows_exact": (
                    database_counts["order_parent"] == expected_total
                ),
                "external_parent_rows_exact": (
                    database_counts["external_order_parent"] == expected_total
                ),
                "execution_rows_exact": (
                    database_counts["order_execution_state"]
                    == expected_total
                ),
                "audit_rows_exact": (
                    database_counts["order_observation_audit"]
                    == expected_total
                ),
                "event_stream_complete": (
                    database_counts["order_event_stream"] >= expected_total
                ),
                "no_synthetic_fills": database_counts["fill_ledger"] == 0,
                "publisher_quiescent": not (
                    state.operator_transport.state_publish_scheduled
                    or state.operator_transport.state_publish_dirty
                ),
            },
            measurements={
                "database_counts": database_counts,
                "dispatcher_pending_high_water": (
                    dispatcher_pending_high_water
                ),
                "pending_authoritative_parent_entries": len(
                    state.orderbook.parent_order_ids
                ),
                "retained_live_orders": len(state.orderbook.order),
                "retained_follow_up_claims": follow_up_claims,
                "retained_coid_locks": len(state.engine._coid_handler_locks),
                "publisher_messages": state.client.messages_sent,
                "exchange_calls": 0,
            },
        )

    def run() -> WorkloadObservation:
        return runner.run(measured_run())

    def close() -> None:
        async def shutdown() -> None:
            state.operator_transport.connected_clients.clear()
            state.operator_transport.has_clients.clear()
            state.engine.stop()
            state.engine.event_executor.shutdown(
                wait=True,
                cancel_futures=False,
            )

        try:
            runner.run(shutdown())
            cancel_pipeline._cleanup_database(state.generated_ids)
            residue = cancel_pipeline._database_counts(state.generated_ids)
            if any(residue.values()):
                raise RuntimeError(
                    "private pipeline benchmark cleanup left generated rows"
                )
        finally:
            runner.close()

    return PreparedWorkload(run=run, close=close)


def _recovery_args(
    *,
    reconnect_cycles: int,
    restart_orders: int,
    orders_per_envelope: int,
    timeout_seconds: float,
) -> argparse.Namespace:
    return argparse.Namespace(
        reconnect_cycles=reconnect_cycles,
        restart_orders=restart_orders,
        orders_per_envelope=orders_per_envelope,
        settle_timeout_seconds=timeout_seconds,
    )


def _assert_recovery_cleanup(trial: RecoveryTrial) -> None:
    residue = cancel_pipeline._database_counts(trial.client_order_ids)
    if any(residue.values()):
        raise RuntimeError("recovery benchmark cleanup left generated rows")


def _prepare_recovery(
    _repetition: int,
    *,
    reconnect_cycles: int,
    restart_orders: int,
    orders_per_envelope: int,
    timeout_seconds: float,
) -> PreparedWorkload:
    runner = asyncio.Runner()

    async def create_trial(args: argparse.Namespace) -> RecoveryTrial:
        return RecoveryTrial.create(
            args,
            event_loop=asyncio.get_running_loop(),
        )

    warmup = runner.run(create_trial(_recovery_args(
        reconnect_cycles=1,
        restart_orders=1,
        orders_per_envelope=1,
        timeout_seconds=timeout_seconds,
    )))
    try:
        runner.run(warmup.run())
    finally:
        warmup.close()
        _assert_recovery_cleanup(warmup)

    args = _recovery_args(
        reconnect_cycles=reconnect_cycles,
        restart_orders=restart_orders,
        orders_per_envelope=orders_per_envelope,
        timeout_seconds=timeout_seconds,
    )
    trial = runner.run(create_trial(args))

    def run() -> WorkloadObservation:
        result = runner.run(trial.run())
        correctness = dict(result["correctness"])
        correctness.update({
            "parent_rows_remain_authoritative": (
                result["measurements"][
                    "pending_authoritative_parent_entries"
                ]
                == restart_orders
            ),
            "live_rows_rehydrated": (
                result["measurements"][
                    "pending_authoritative_live_orders"
                ]
                == restart_orders
            ),
        })
        return WorkloadObservation(
            name="restart_recovery",
            item_count=int(result["item_count"]),
            timings_ms=dict(result["timings_ms"]),
            parameters={
                "reconnect_cycles": reconnect_cycles,
                "restart_orders": restart_orders,
                "orders_per_envelope": orders_per_envelope,
                "warmup_trials": 1,
            },
            correctness=correctness,
            measurements={
                **dict(result["measurements"]),
                "exchange_calls": 0,
            },
        )

    def close() -> None:
        try:
            trial.close()
            _assert_recovery_cleanup(trial)
        finally:
            runner.close()

    return PreparedWorkload(run=run, close=close)


def _run_workloads(configuration: dict[str, Any]) -> list[dict[str, Any]]:
    repetitions = int(configuration["repetitions"])
    timeout_seconds = float(configuration["settle_timeout_seconds"])
    workloads = []

    from scripts.performance_reporting import run_repeated_workload

    workloads.append(run_repeated_workload(
        name="shared_cursor_contention",
        repetitions=repetitions,
        prepare=lambda repetition: _prepare_cursor_contention(
            repetition,
            workers=int(configuration["cursor_workers"]),
            hold_ms=float(configuration["cursor_hold_ms"]),
            timeout_seconds=timeout_seconds,
        ),
    ))
    workloads.append(run_repeated_workload(
        name="stealth_lifecycle_delivery",
        repetitions=repetitions,
        prepare=lambda repetition: _prepare_lifecycle_delivery(
            repetition,
            event_count=int(configuration["lifecycle_events"]),
            batch_size=int(configuration["lifecycle_batch_size"]),
            timeout_seconds=timeout_seconds,
        ),
    ))
    workloads.append(run_repeated_workload(
        name="stealth_lifecycle_idle_poll",
        repetitions=repetitions,
        prepare=lambda repetition: _prepare_lifecycle_idle_poll(
            repetition,
            batch_size=int(configuration["lifecycle_batch_size"]),
            timeout_seconds=timeout_seconds,
        ),
    ))
    workloads.append(run_repeated_workload(
        name="private_event_durable_quiescence",
        repetitions=repetitions,
        prepare=lambda repetition: _prepare_private_pipeline(
            repetition,
            orders_per_batch=int(
                configuration["private_orders_per_batch"]
            ),
            batches=int(configuration["private_batches"]),
            warmup_orders=int(configuration["private_warmup_orders"]),
            timeout_seconds=timeout_seconds,
        ),
    ))
    workloads.append(run_repeated_workload(
        name="restart_recovery",
        repetitions=repetitions,
        prepare=lambda repetition: _prepare_recovery(
            repetition,
            reconnect_cycles=int(configuration["recovery_cycles"]),
            restart_orders=int(configuration["recovery_orders"]),
            orders_per_envelope=int(
                configuration["recovery_orders_per_envelope"]
            ),
            timeout_seconds=timeout_seconds,
        ),
    ))
    return workloads


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()
    configuration = _resolve_configuration(parser, args)
    report: dict[str, Any]
    try:
        # Schema bootstrap is deliberately outside every measured interval.
        with redirect_stdout(sys.stderr):
            initialize_database_schema()
            workloads = _run_workloads(configuration)
        report = build_report(
            project_root=PROJECT_ROOT,
            profile=str(configuration["profile"]),
            repetitions=int(configuration["repetitions"]),
            configuration=configuration,
            workloads=workloads,
        )
        if args.output is not None:
            write_report(args.output, report)
        print(serialize_report(report), end="")
        return 0 if report["status"] == "pass" else 1
    finally:
        order_database.DB_CLIENT.disconnect()


if __name__ == "__main__":
    raise SystemExit(main())
