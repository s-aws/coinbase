#!/usr/bin/env python3
"""Stress private-feed reconnect fencing and database-backed restart recovery."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import redirect_stdout
from dataclasses import dataclass, field
import gc
import json
from pathlib import Path
import sys
import threading
import time
import tracemalloc
from typing import Any
from uuid import uuid4


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from scripts.stress_cancel_pipeline import (
    MIB,
    _cleanup_database,
    _feed_envelope,
    _make_cancelled_order,
    _wait_for_engine_quiescence,
    build_pipeline_engine,
)
from scripts.stress_cancel_burst import (
    FastDashboardClient,
    _current_rss_bytes,
    _fresh_operator_projection,
    _fresh_operator_transport,
    _open_fd_count,
    _positive_float,
    _positive_int,
    _wait_for_publisher,
)

import dashboard_server
from core.enums import ChannelType, OrderStatus, UserFeedPhase, WebSocketEventType
from database import order as order_database
from database.schema import initialize_database_schema


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Stress user-feed reconnect and process-restart recovery.",
    )
    parser.add_argument("--reconnect-cycles", type=_positive_int, default=100)
    parser.add_argument("--restart-orders", type=_positive_int, default=100)
    parser.add_argument("--orders-per-envelope", type=_positive_int, default=25)
    parser.add_argument("--settle-timeout-seconds", type=_positive_float, default=30.0)
    parser.add_argument("--idle-window-seconds", type=_positive_float, default=0.5)
    parser.add_argument("--max-wall-seconds", type=_positive_float, default=60.0)
    parser.add_argument("--max-reconnect-seconds", type=_positive_float, default=10.0)
    parser.add_argument("--max-recovery-seconds", type=_positive_float, default=30.0)
    parser.add_argument("--max-idle-cpu-seconds", type=_positive_float, default=0.05)
    parser.add_argument("--max-rss-growth-mib", type=_positive_float, default=64.0)
    parser.add_argument("--max-traced-growth-mib", type=_positive_float, default=24.0)
    return parser


def _wire_message(sequence_num: int, event: dict[str, Any]) -> str:
    return json.dumps({
        "channel": ChannelType.USER.value,
        "sequence_num": sequence_num,
        "timestamp": "2026-11-22T12:00:00Z",
        "events": [event],
    })


def _open_order(run_id: str, index: int) -> dict[str, Any]:
    order = _make_cancelled_order(run_id, 0, index)
    order.update({
        "status": OrderStatus.OPEN.value,
        "leaves_quantity": "1",
    })
    return order


def _chunks(values: list[dict[str, Any]], size: int):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def _database_status_count(client_order_ids: list[str], status: str) -> int:
    rows = order_database.DB_CLIENT.execute_query(
        "SELECT COUNT(*) AS count FROM order_parent "
        "WHERE client_order_id = ANY(%s) "
        "AND externally_created IS TRUE AND status = %s",
        (client_order_ids, status),
    )
    return int(rows[0]["count"])


def _pending_execution_count(client_order_ids: list[str]) -> int:
    rows = order_database.DB_CLIENT.execute_query(
        "SELECT COUNT(*) AS count FROM order_execution_state "
        "WHERE client_order_id = ANY(%s) "
        "AND provisional_status = %s AND sync_status = 'PENDING'",
        (client_order_ids, OrderStatus.CANCELLED.value),
    )
    return int(rows[0]["count"])


def _stop_engine(engine) -> None:
    if engine is None:
        return
    engine.stop()
    engine.event_executor.shutdown(wait=True, cancel_futures=False)


async def _send_live_batches(
    engine,
    *,
    operator_transport: dashboard_server.OperatorWebSocketTransport,
    generation: int,
    first_sequence: int,
    orders: list[dict[str, Any]],
    orders_per_envelope: int,
    timeout_seconds: float,
    timing_samples_ms: list[float] | None = None,
) -> int:
    sequence = first_sequence
    for batch in _chunks(orders, orders_per_envelope):
        batch_started = time.perf_counter_ns()
        _feed_envelope(
            engine,
            generation=generation,
            sequence_num=sequence,
            event={
                "type": WebSocketEventType.PATCH.value,
                "orders": batch,
            },
        )
        await _wait_for_engine_quiescence(
            engine,
            operator_transport,
            timeout_seconds,
        )
        if timing_samples_ms is not None:
            timing_samples_ms.append(
                (time.perf_counter_ns() - batch_started) / 1_000_000
            )
        sequence += 1
    return sequence


def _hydrate_snapshot(
    engine,
    *,
    generation: int,
    orders: list[dict[str, Any]],
) -> int:
    sequence = 1
    pages = list(_chunks(orders, 50))
    if not pages:
        pages = [[]]
    for index, page in enumerate(pages):
        _feed_envelope(
            engine,
            generation=generation,
            sequence_num=sequence,
            event={
                "type": (
                    WebSocketEventType.SNAPSHOT.value
                    if index == 0
                    else WebSocketEventType.PATCH.value
                ),
                "orders": page,
            },
        )
        sequence += 1
    if pages and len(pages[-1]) == 50:
        _feed_envelope(
            engine,
            generation=generation,
            sequence_num=sequence,
            event={
                "type": WebSocketEventType.PATCH.value,
                "orders": [],
            },
        )
        sequence += 1
    return sequence


@dataclass(slots=True)
class RecoveryTrial:
    """One exchange-free recovery scenario shared by stress and baseline CLIs."""

    args: argparse.Namespace
    client: FastDashboardClient
    operator_transport: dashboard_server.OperatorWebSocketTransport
    run_id: str
    open_orders: list[dict[str, Any]]
    cancelled_orders: list[dict[str, Any]]
    client_order_ids: list[str]
    engine: Any = field(default=None, init=False)
    restart_engine: Any = field(default=None, init=False)
    _ran: bool = field(default=False, init=False)
    _closed: bool = field(default=False, init=False)

    @classmethod
    def create(
        cls,
        args: argparse.Namespace,
        *,
        event_loop: asyncio.AbstractEventLoop,
    ) -> "RecoveryTrial":
        client = FastDashboardClient()
        projection = _fresh_operator_projection()
        operator_transport = _fresh_operator_transport(projection)
        operator_transport.connected_clients.add(client)
        operator_transport.has_clients.set()
        operator_transport.server_event_loop = event_loop

        run_id = str(uuid4())
        open_orders = [
            _open_order(run_id, index)
            for index in range(args.restart_orders)
        ]
        client_order_ids = [
            order["client_order_id"]
            for order in open_orders
        ]
        cancelled_orders = [
            {
                **order,
                "status": OrderStatus.CANCELLED.value,
                "leaves_quantity": "0",
            }
            for order in open_orders
        ]
        return cls(
            args=args,
            client=client,
            operator_transport=operator_transport,
            run_id=run_id,
            open_orders=open_orders,
            cancelled_orders=cancelled_orders,
            client_order_ids=client_order_ids,
        )

    async def run(self) -> dict[str, Any]:
        """Run once and return attributable timings plus quiescence evidence."""

        if self._ran:
            raise RuntimeError("recovery trial can only run once")
        if self._closed:
            raise RuntimeError("recovery trial is already closed")
        self._ran = True

        args = self.args
        reconnect_cycle_ms: list[float] = []
        active_event_to_quiescence_ms: list[float] = []
        terminal_event_to_quiescence_ms: list[float] = []
        trial_started = time.perf_counter_ns()

        self.engine, orderbook = build_pipeline_engine(
            operator_transport=self.operator_transport,
            max_workers=min(16, args.restart_orders),
            queue_maxsize=max(1_000, args.restart_orders * 2),
        )
        reconnect_event = threading.Event()
        generation = self.engine._begin_user_stream_generation(reconnect_event)
        _hydrate_snapshot(self.engine, generation=generation, orders=[])
        if self.engine._user_feed_phase is not UserFeedPhase.LIVE:
            raise RuntimeError("initial empty snapshot did not enter LIVE")

        stale_messages_dropped = 0
        for _cycle in range(args.reconnect_cycles):
            cycle_started = time.perf_counter_ns()
            self.engine.on_user_message(
                _wire_message(
                    3,
                    {"type": WebSocketEventType.PATCH.value, "orders": []},
                ),
                generation=generation,
            )
            if (
                self.engine._user_feed_phase is not UserFeedPhase.DESYNCHRONIZED
                or not reconnect_event.is_set()
            ):
                raise RuntimeError("sequence gap did not request reconnect")

            old_generation = generation
            reconnect_event = threading.Event()
            generation = self.engine._begin_user_stream_generation(reconnect_event)
            queue_depth = self.engine.event_queue[ChannelType.USER.value].qsize()
            self.engine.on_user_message(
                _wire_message(
                    2,
                    {"type": WebSocketEventType.PATCH.value, "orders": []},
                ),
                generation=old_generation,
            )
            if self.engine.event_queue[ChannelType.USER.value].qsize() != queue_depth:
                raise RuntimeError("stale generation message entered reducer queue")
            stale_messages_dropped += 1
            _hydrate_snapshot(self.engine, generation=generation, orders=[])
            if self.engine._user_feed_phase is not UserFeedPhase.LIVE:
                raise RuntimeError("new generation did not recover to LIVE")
            reconnect_cycle_ms.append(
                (time.perf_counter_ns() - cycle_started) / 1_000_000
            )

        next_sequence = await _send_live_batches(
            self.engine,
            operator_transport=self.operator_transport,
            generation=generation,
            first_sequence=2,
            orders=self.open_orders,
            orders_per_envelope=args.orders_per_envelope,
            timeout_seconds=args.settle_timeout_seconds,
            timing_samples_ms=active_event_to_quiescence_ms,
        )
        if next_sequence <= 2:
            raise RuntimeError("active order workload was not submitted")
        if (
            _database_status_count(
                self.client_order_ids,
                OrderStatus.OPEN.value,
            )
            != args.restart_orders
        ):
            raise RuntimeError(
                "active external orders were not persisted before restart"
            )
        if len(orderbook.parent_order_ids) != args.restart_orders:
            raise RuntimeError(
                "active parent cache did not match persisted workload"
            )

        _stop_engine(self.engine)
        self.engine = None
        del orderbook
        gc.collect()

        recovery_started = time.perf_counter_ns()
        self.restart_engine, restart_orderbook = build_pipeline_engine(
            operator_transport=self.operator_transport,
            max_workers=min(16, args.restart_orders),
            queue_maxsize=max(1_000, args.restart_orders * 2),
        )
        self.restart_engine.load_parent_child_order_ids()
        missing_reloaded_parents = set(self.client_order_ids).difference(
            restart_orderbook.parent_order_ids
        )
        if missing_reloaded_parents:
            raise RuntimeError(
                "restart did not reload every generated active parent: "
                f"missing {len(missing_reloaded_parents)}"
            )
        if not all(
            restart_orderbook.parent_order_ids[client_order_id].get(
                "externally_created"
            ) is True
            for client_order_id in self.client_order_ids
        ):
            raise RuntimeError("restart lost external-order provenance")

        restart_generation = self.restart_engine._begin_user_stream_generation(
            threading.Event()
        )
        next_sequence = _hydrate_snapshot(
            self.restart_engine,
            generation=restart_generation,
            orders=self.open_orders,
        )
        if self.restart_engine._user_feed_phase is not UserFeedPhase.LIVE:
            raise RuntimeError("restart snapshot did not enter LIVE")
        if len(restart_orderbook.order) != args.restart_orders:
            raise RuntimeError(
                "restart snapshot did not hydrate every live order"
            )
        recovery_ms = (time.perf_counter_ns() - recovery_started) / 1_000_000

        await _send_live_batches(
            self.restart_engine,
            operator_transport=self.operator_transport,
            generation=restart_generation,
            first_sequence=next_sequence,
            orders=self.cancelled_orders,
            orders_per_envelope=args.orders_per_envelope,
            timeout_seconds=args.settle_timeout_seconds,
            timing_samples_ms=terminal_event_to_quiescence_ms,
        )
        await _wait_for_publisher(
            self.operator_transport,
            args.settle_timeout_seconds,
        )
        if _pending_execution_count(self.client_order_ids) != args.restart_orders:
            raise RuntimeError(
                "recovered terminal observations did not persist exact work"
            )
        if (
            _database_status_count(
                self.client_order_ids,
                OrderStatus.OPEN.value,
            )
            != args.restart_orders
        ):
            raise RuntimeError(
                "provisional terminal observations mutated lifecycle truth"
            )

        user_feed_metrics = self.restart_engine.get_user_feed_metrics()
        with restart_orderbook._follow_up_ledger._lock:
            follow_up_claims = sum(
                len(slots)
                for slots in restart_orderbook._follow_up_ledger._slots.values()
            )
        user_feed_phase = UserFeedPhase(user_feed_metrics["phase"])
        retained_generated_parent_entries = sum(
            client_order_id in restart_orderbook.parent_order_ids
            for client_order_id in self.client_order_ids
        )
        retained_generated_live_orders = sum(
            client_order_id in restart_orderbook.order
            for client_order_id in self.client_order_ids
        )
        retained_coid_locks = len(self.restart_engine._coid_handler_locks)

        _stop_engine(self.restart_engine)
        self.restart_engine = None
        await _wait_for_publisher(
            self.operator_transport,
            args.settle_timeout_seconds,
        )
        del restart_orderbook
        gc.collect()

        end_to_end_ms = (time.perf_counter_ns() - trial_started) / 1_000_000
        measurements = {
            "wall_seconds": end_to_end_ms / 1_000.0,
            "reconnect_seconds": sum(reconnect_cycle_ms) / 1_000.0,
            "recovery_seconds": recovery_ms / 1_000.0,
            "stale_messages_dropped": stale_messages_dropped,
            "active_generation": user_feed_metrics["generation"],
            "user_feed_phase": user_feed_phase.value,
            "user_queue_depth": user_feed_metrics["queue_depth"],
            "dispatcher_pending": user_feed_metrics["dispatcher_pending"],
            "dispatcher_queues": user_feed_metrics["dispatcher_queues"],
            "dispatcher_active_keys": user_feed_metrics[
                "dispatcher_active_keys"
            ],
            "pending_authoritative_parent_entries": (
                retained_generated_parent_entries
            ),
            "pending_authoritative_live_orders": (
                retained_generated_live_orders
            ),
            "retained_follow_up_claims": follow_up_claims,
            "retained_coid_locks": retained_coid_locks,
            "retained_generation_inflight": user_feed_metrics[
                "generation_inflight"
            ],
            "publisher_scheduled": (
                self.operator_transport.state_publish_scheduled
            ),
            "publisher_dirty": self.operator_transport.state_publish_dirty,
            "publisher_messages": self.client.messages_sent,
            "bytes_sent": self.client.bytes_sent,
            "active_batch_count": len(active_event_to_quiescence_ms),
            "terminal_batch_count": len(terminal_event_to_quiescence_ms),
        }
        correctness = {
            "stale_generation_fenced": (
                stale_messages_dropped == args.reconnect_cycles
            ),
            "feed_live_after_recovery": user_feed_phase is UserFeedPhase.LIVE,
            "queues_drained": all(
                measurements[name] == 0
                for name in (
                    "user_queue_depth",
                    "dispatcher_pending",
                    "dispatcher_queues",
                    "dispatcher_active_keys",
                )
            ),
            "runtime_claims_released": all(
                measurements[name] == 0
                for name in (
                    "retained_follow_up_claims",
                    "retained_coid_locks",
                    "retained_generation_inflight",
                )
            ),
            "parents_reloaded": (
                retained_generated_parent_entries == args.restart_orders
            ),
            "live_orders_rehydrated": (
                retained_generated_live_orders == args.restart_orders
            ),
            "publisher_quiescent": not (
                self.operator_transport.state_publish_scheduled
                or self.operator_transport.state_publish_dirty
            ),
        }
        return {
            "item_count": args.restart_orders,
            "timings_ms": {
                "reconnect_cycle": reconnect_cycle_ms,
                "active_event_to_quiescence": active_event_to_quiescence_ms,
                "restart_recovery": [recovery_ms],
                "recovered_terminal_event_to_quiescence": (
                    terminal_event_to_quiescence_ms
                ),
                "end_to_end": [end_to_end_ms],
            },
            "correctness": correctness,
            "measurements": measurements,
        }

    def close(self) -> None:
        """Release worker pools and remove only this trial's generated rows."""

        if self._closed:
            return
        self._closed = True
        self.operator_transport.connected_clients.clear()
        self.operator_transport.has_clients.clear()
        _stop_engine(self.engine)
        _stop_engine(self.restart_engine)
        self.engine = None
        self.restart_engine = None
        _cleanup_database(self.client_order_ids)


async def _run_stress(args: argparse.Namespace) -> dict[str, Any]:
    initialize_database_schema()
    trial = RecoveryTrial.create(
        args,
        event_loop=asyncio.get_running_loop(),
    )
    report: dict[str, Any] | None = None
    tracemalloc.start()
    gc.collect()
    rss_before = _current_rss_bytes()
    traced_before, _ = tracemalloc.get_traced_memory()
    threads_before = threading.active_count()
    fds_before = _open_fd_count()
    wall_started = time.perf_counter()
    try:
        trial_result = await trial.run()
        measurements = dict(trial_result["measurements"])
        gc.collect()
        rss_after = _current_rss_bytes()
        traced_after, traced_peak = tracemalloc.get_traced_memory()
        idle_cpu_started = time.process_time()
        await asyncio.sleep(args.idle_window_seconds)
        idle_cpu_seconds = time.process_time() - idle_cpu_started
        wall_seconds = time.perf_counter() - wall_started
        measurements.update({
            "wall_seconds": wall_seconds,
            "idle_cpu_seconds": idle_cpu_seconds,
            "rss_growth_bytes": max(0, rss_after - rss_before),
            "traced_growth_bytes": max(0, traced_after - traced_before),
            "traced_peak_growth_bytes": max(0, traced_peak - traced_before),
            "thread_growth": threading.active_count() - threads_before,
            "fd_growth": _open_fd_count() - fds_before,
        })
        limits = {
            "wall_seconds": args.max_wall_seconds,
            "reconnect_seconds": args.max_reconnect_seconds,
            "recovery_seconds": args.max_recovery_seconds,
            "idle_cpu_seconds": args.max_idle_cpu_seconds,
            "rss_growth_bytes": int(args.max_rss_growth_mib * MIB),
            "traced_growth_bytes": int(args.max_traced_growth_mib * MIB),
            "thread_growth": 0,
            "fd_growth": 0,
        }
        violations = [
            f"{metric}: measured {measurements[metric]}, limit {limit}"
            for metric, limit in limits.items()
            if measurements[metric] > limit
        ]
        expected_zero = (
            "user_queue_depth",
            "dispatcher_pending",
            "dispatcher_queues",
            "dispatcher_active_keys",
            "retained_follow_up_claims",
            "retained_coid_locks",
            "retained_generation_inflight",
        )
        for metric in expected_zero:
            if measurements[metric] != 0:
                violations.append(
                    f"{metric}: expected 0, measured {measurements[metric]}"
                )
        if (
            measurements["pending_authoritative_parent_entries"]
            != args.restart_orders
        ):
            violations.append(
                "pending_authoritative_parent_entries: expected "
                f"{args.restart_orders}, measured "
                f"{measurements['pending_authoritative_parent_entries']}"
            )
        if (
            measurements["pending_authoritative_live_orders"]
            != args.restart_orders
        ):
            violations.append(
                "pending_authoritative_live_orders: expected "
                f"{args.restart_orders}, measured "
                f"{measurements['pending_authoritative_live_orders']}"
            )
        if measurements["stale_messages_dropped"] != args.reconnect_cycles:
            violations.append(
                "stale_messages_dropped: expected "
                f"{args.reconnect_cycles}, measured "
                f"{measurements['stale_messages_dropped']}"
            )
        if measurements["user_feed_phase"] != UserFeedPhase.LIVE.value:
            violations.append(
                "user_feed_phase: expected live, measured "
                f"{measurements['user_feed_phase']}"
            )
        if measurements["publisher_scheduled"]:
            violations.append("dashboard publisher remained scheduled")
        if measurements["publisher_dirty"]:
            violations.append("dashboard publisher remained dirty")

        report = {
            "status": "fail" if violations else "pass",
            "scope": (
                "private_feed_reconnect_and_provisional_execution_recovery"
            ),
            "workload": {
                "reconnect_cycles": args.reconnect_cycles,
                "restart_orders": args.restart_orders,
                "orders_per_envelope": args.orders_per_envelope,
            },
            "measurements": measurements,
            "limits": limits,
            "violations": violations,
        }
    finally:
        trial.close()
        order_database.DB_CLIENT.disconnect()
        tracemalloc.stop()

    if report is None:
        raise RuntimeError("recovery stress report was not produced")
    return report


def main() -> int:
    args = _build_parser().parse_args()
    with redirect_stdout(sys.stderr):
        report = asyncio.run(_run_stress(args))
    print(json.dumps(report, indent=2, sort_keys=True))
    return 1 if report["violations"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
